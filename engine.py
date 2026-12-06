"""Muse 生成引擎：用真实网页会话驱动 muse.ai 完成生图/生视频。

已验证流程：
  注入 cookie -> 打开 https://muse.ai/ -> 定位 textarea(placeholder=消息)
  -> Input.insertText 填入 -> 点「发送」
  -> 等待新的附件容器 [data-testid^=hatch-chat-attachment-presentation-]
  -> 从该容器内的 img/video 取 blob 字节 -> 落盘
"""
from __future__ import annotations

import base64
import binascii
import copy
import hashlib
import http.client
import ipaddress
import mimetypes
import math
import urllib.error
import urllib.parse
import urllib.request
import json
import logging
import os
import re
import shutil
import struct
import socket
import subprocess
import tempfile
import threading
import time
import uuid
import unicodedata

from starlette.exceptions import HTTPException
from websocket import WebSocketException

from cdp import CDP, CDPError, http_json
from media_storage import new_media_name, save_media
from proxy import HTTPProxyRelay, request_proxy_context

log = logging.getLogger("muse2api")

ATT_SEL = '[data-testid^="hatch-chat-attachment-presentation-"]'
# Attach one file per picker operation and verify the entire composer before sending.
MAX_REFERENCE_IMAGES = 20
MAX_VIDEO_REFERENCES = 10
MAX_REFERENCE_IMAGE_BYTES = 40 * 1024 * 1024
MAX_REFERENCE_TOTAL_BYTES = 100 * 1024 * 1024
MAX_REFERENCE_VIDEO_SECONDS = 120
_MIB = 1024 * 1024

# 允许上传到 muse 输入框的素材类型 -> 落盘扩展名。
# 图片/视频/文档取自 muse 前端白名单；音频不在白名单里，但输入框接受，
# 且实测模型能读出 wav 的内容，所以一并放开。
REFERENCE_MIME_EXT = {
    "image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif",
    "image/webp": ".webp", "image/heic": ".heic", "image/heif": ".heif",
    "image/avif": ".avif",
    "video/mp4": ".mp4", "video/quicktime": ".mov", "video/webm": ".webm",
    "video/3gpp": ".3gp",
    "audio/mpeg": ".mp3", "audio/wav": ".wav", "audio/mp4": ".m4a",
    "audio/ogg": ".ogg", "audio/flac": ".flac", "audio/aac": ".aac",
    "audio/opus": ".opus",
    "application/pdf": ".pdf", "application/msword": ".doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
}
_MIME_ALIASES = {
    "image/jpg": "image/jpeg", "image/pjpeg": "image/jpeg",
    "video/x-m4v": "video/mp4", "video/mov": "video/quicktime",
    "audio/mp3": "audio/mpeg", "audio/x-mp3": "audio/mpeg", "audio/mpeg3": "audio/mpeg",
    "audio/x-wav": "audio/wav", "audio/wave": "audio/wav", "audio/vnd.wave": "audio/wav",
    "audio/x-m4a": "audio/mp4", "audio/m4a": "audio/mp4", "audio/x-flac": "audio/flac",
    "audio/x-aac": "audio/aac", "audio/aacp": "audio/aac",
}
# 这些声明类型不可信，按文件头识别
_GENERIC_MIMES = {"", "application/octet-stream", "binary/octet-stream",
                  "application/binary", "application/unknown"}


def reference_kind(mime: str) -> str:
    """image / video / audio / document。"""
    head = (mime or "").split("/", 1)[0]
    return head if head in ("image", "video", "audio") else "document"


def _sniff_mime(data: bytes) -> str | None:
    """按文件头识别素材类型；识别不了返回 None。"""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "audio/wav"
    if data[4:8] == b"ftyp":
        brand = data[8:12]
        if brand == b"qt  ":
            return "video/quicktime"
        if brand in (b"M4A ", b"M4B "):
            return "audio/mp4"
        if brand in (b"heic", b"heix", b"hevc", b"heim", b"heis"):
            return "image/heic"
        if brand in (b"mif1", b"msf1", b"heif"):
            return "image/heif"
        if brand in (b"avif", b"avis"):
            return "image/avif"
        if brand.startswith(b"3g"):
            return "video/3gpp"
        return "video/mp4"
    if data.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm"
    if data.startswith(b"ID3") or data[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return "audio/mpeg"
    if data[:2] in (b"\xff\xf1", b"\xff\xf9"):
        return "audio/aac"
    if data.startswith(b"OggS"):
        return "audio/opus" if b"OpusHead" in data[:64] else "audio/ogg"
    if data.startswith(b"fLaC"):
        return "audio/flac"
    if data.startswith(b"%PDF"):
        return "application/pdf"
    return None


def _mp4_duration(data: bytes) -> float | None:
    """读 mp4/mov 的 moov/mvhd 时长（秒）；解析不了返回 None。"""
    def boxes(start: int, end: int):
        pos = start
        while pos + 8 <= end:
            size = int.from_bytes(data[pos:pos + 4], "big")
            kind = data[pos + 4:pos + 8]
            header = 8
            if size == 1 and pos + 16 <= end:
                size = int.from_bytes(data[pos + 8:pos + 16], "big")
                header = 16
            elif size == 0:
                size = end - pos
            if size < header or pos + size > end:
                return
            yield kind, pos + header, pos + size
            pos += size

    for kind, body, end in boxes(0, len(data)):
        if kind != b"moov":
            continue
        for sub, sbody, send in boxes(body, end):
            if sub != b"mvhd" or send - sbody < 20:
                continue
            if data[sbody] == 1:
                if send - sbody < 32:
                    return None
                scale = int.from_bytes(data[sbody + 20:sbody + 24], "big")
                duration = int.from_bytes(data[sbody + 24:sbody + 32], "big")
            else:
                scale = int.from_bytes(data[sbody + 12:sbody + 16], "big")
                duration = int.from_bytes(data[sbody + 16:sbody + 20], "big")
            return duration / scale if scale else None
    return None


def _webm_duration(data: bytes) -> float | None:
    """Read EBML Segment/Info duration; unknown or malformed metadata fails closed."""
    def vint(pos, end, keep_marker=False):
        if pos >= end or not data[pos]:
            raise ValueError("invalid EBML integer")
        width = 1
        while width <= 8 and not (data[pos] & (0x80 >> (width - 1))):
            width += 1
        if width > 8 or pos + width > end:
            raise ValueError("truncated EBML integer")
        value = int.from_bytes(data[pos:pos + width], "big")
        if not keep_marker:
            value &= (1 << (7 * width)) - 1
            if value == (1 << (7 * width)) - 1:
                value = None
        return value, pos + width

    def elements(start, end):
        while start < end:
            tag, pos = vint(start, end, True)
            size, body = vint(pos, end)
            stop = end if size is None else body + size
            if stop > end or stop <= start:
                raise ValueError("invalid EBML element size")
            yield tag, body, stop
            start = stop

    try:
        for tag, body, end in elements(0, len(data)):
            if tag != 0x18538067:  # Segment
                continue
            for tag, body, end in elements(body, end):
                if tag != 0x1549A966:  # Info
                    continue
                scale, duration = 1000000, None
                for tag, body, end in elements(body, end):
                    if tag == 0x2AD7B1 and 0 < end - body <= 8:
                        scale = int.from_bytes(data[body:end], "big")
                    elif tag == 0x4489 and end - body in (4, 8):
                        duration = struct.unpack(">f" if end - body == 4 else ">d", data[body:end])[0]
                return duration * scale / 1e9 if duration is not None and scale else None
    except (ValueError, struct.error):
        return None
    return None


# 决定账号生死的核心 cookie（缺失或过期 = 会话失效）
# hatch_sess 是登录凭据；hatch_vml 可由工作区签发，缺少不阻止导入
ESSENTIAL_COOKIES = ("hatch_sess",)


class MuseAuthError(RuntimeError):
    pass


class MuseGenerationError(RuntimeError):
    pass


class MusePostSendError(MuseGenerationError):
    """The site may already be acting on this request, so do not submit it again."""


class MuseProxyError(MuseGenerationError):
    """The account's configured proxy failed; this is not Cookie invalidation."""


class MuseSessionUnavailable(MuseGenerationError):
    """/api/session returned 200 without an assigned workspace.

    muse.ai may rotate hatch_sess / hatch_gw in that same response and revoke the old
    values, so the merged cookies are carried here and callers must keep using them.
    """

    def __init__(self, message: str, cookies: dict | None = None,
                 cookies_exp: dict | None = None, rotated: bool = False):
        super().__init__(message)
        self.cookies = cookies or {}
        self.cookies_exp = cookies_exp or {}
        self.rotated = rotated


class MusePageUnavailable(MuseGenerationError):
    """Muse's composer did not become ready before any prompt was sent."""

    def __init__(self, message: str, *, retry_reload: bool = False,
                 code: str = "MUSE_PAGE_NOT_READY", confirmed: int | None = None):
        super().__init__(message)
        self.retry_reload = retry_reload
        self.code = code
        self.confirmed = confirmed


class MuseReferenceUploadError(MuseGenerationError):
    """The current composer did not confirm the expected references before sending."""

    def __init__(self, expected: int, confirmed: int):
        super().__init__(f"Muse chưa xác nhận đúng số tệp tham chiếu ({confirmed}/{expected}). "
                         "Đã dừng trước khi gửi yêu cầu tạo nội dung.")
        self.confirmed = confirmed


class MuseModelRefusalError(MuseGenerationError):
    """Muse completed the turn with text instead of the requested media."""

    def __init__(self, message: str, *, code: str | None = None):
        super().__init__(message)
        self.code = code


class RefImageSafetyError(MuseGenerationError):
    """A reference image source is forbidden by the configured input policy."""


class _RefImageHTTPHandler(urllib.request.HTTPHandler, urllib.request.HTTPSHandler):
    def __init__(self, address: str):
        super().__init__()
        self.address = address

    def _connection(self, host, connection_type, **kwargs):
        connection = connection_type(host, **kwargs)

        def create_connection(address, timeout, source_address):
            return socket.create_connection((self.address, address[1]), timeout, source_address)

        # Keep the original host for Host, TLS SNI and certificate validation;
        # only the socket destination is pinned to the checked address.
        connection._create_connection = create_connection
        return connection

    def http_open(self, req):
        return self.do_open(lambda host, **kw: self._connection(
            host, http.client.HTTPConnection, **kw), req)

    def https_open(self, req):
        return self.do_open(lambda host, **kw: self._connection(
            host, http.client.HTTPSConnection, **kw), req)


class _NoRefImageRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _open_public_ref_image(url: str):
    """Open one public HTTP(S) URL with DNS rebinding and redirect checks."""
    for _ in range(11):
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise RefImageSafetyError("参考图重定向仅允许有效的 http(s) URL")
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        addresses = socket.getaddrinfo(parsed.hostname, port, type=socket.SOCK_STREAM)
        checked = []
        for address in addresses:
            ip = ipaddress.ip_address(address[4][0])
            if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
                ip = ip.ipv4_mapped
            if not ip.is_global:
                raise RefImageSafetyError(
                    "参考图地址被拒绝：仅允许公网地址；如确需私网抓取，请显式设置 "
                    "MUSE2API_REF_IMAGE_PRIVATE_FETCH=1")
            checked.append(str(ip))
        if not checked:
            raise urllib.error.URLError("参考图域名未解析到地址")
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _NoRefImageRedirect(),
            _RefImageHTTPHandler(checked[0]))
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            return opener.open(req, timeout=20)
        except urllib.error.HTTPError as exc:
            location = exc.headers.get("Location")
            if exc.code not in (301, 302, 303, 307, 308) or not location:
                raise
            exc.close()
            url = urllib.parse.urljoin(url, location)
    raise urllib.error.URLError("参考图重定向次数过多")


class MuseEngine:
    def __init__(self, cfg):
        self.cfg = cfg
        self.proc: subprocess.Popen | None = None
        self.browser: CDP | None = None
        self._local = threading.local()
        self._start_lock = threading.Lock()
        self._active_contexts: set[str] = set()
        self._contexts_lock = threading.Lock()
        self._proxy_relays: set[HTTPProxyRelay] = set()
        self._download_dirs: set[str] = set()
        self.proxy_resolver = None
        self._last_http_renew: dict[str, float] = {}
        self._log = None
        os.makedirs(cfg.profile_dir, exist_ok=True)

    def _ensure_local(self):
        local = getattr(self, "_local", None)
        if local is None:
            local = threading.local()
            self._local = local
        return local

    @property
    def page(self) -> CDP | None:
        return getattr(self._ensure_local(), "page", None)

    @page.setter
    def page(self, val: CDP | None):
        self._ensure_local().page = val

    @property
    def current_acc_id(self) -> str | None:
        return getattr(self._ensure_local(), "current_acc_id", None)

    @current_acc_id.setter
    def current_acc_id(self, val: str | None):
        self._ensure_local().current_acc_id = val

    @property
    def current_context_id(self) -> str | None:
        return getattr(self._ensure_local(), "current_context_id", None)

    @current_context_id.setter
    def current_context_id(self, val: str | None):
        self._ensure_local().current_context_id = val

    # ---------------- 浏览器生命周期 ----------------
    def _debug_url(self):
        return f"http://127.0.0.1:{self.cfg.cdp_port}/json/version"

    def start(self):
        with self._start_lock:
            if self.proc and self.proc.poll() is None and self.browser:
                return
            env = dict(os.environ)
            env.setdefault("HOME", self.cfg.home_dir)
            env["PATH"] = (self.cfg.extra_path + os.pathsep + env.get("PATH", "")) if self.cfg.extra_path else env.get("PATH", "")
            args = [
                self.cfg.chromium,
                "--headless=new", "--no-sandbox", "--disable-gpu",
                "--disable-dev-shm-usage", "--disable-background-networking",
                "--no-first-run", "--no-default-browser-check",
                "--autoplay-policy=no-user-gesture-required",
                "--window-size=1440,2400",
                f"--remote-debugging-port={self.cfg.cdp_port}",
                "--remote-allow-origins=*",
                f"--user-data-dir={self.cfg.profile_dir}",
                "about:blank",
            ]
            # 尝试复用已有健康 CDP
            if not self.proc:
                try:
                    v = http_json(self._debug_url(), timeout=1)
                    if v and "webSocketDebuggerUrl" in v:
                        self.browser = CDP(v["webSocketDebuggerUrl"], timeout=180)
                        return
                except Exception:
                    pass

            # 清理残留锁
            for lock_name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
                lp = os.path.join(self.cfg.profile_dir, lock_name)
                if os.path.exists(lp) or os.path.islink(lp):
                    try:
                        os.unlink(lp)
                    except Exception:
                        pass

            os.makedirs(self.cfg.data_dir, exist_ok=True)
            if self._log is not None:
                self._log.close()
            self._log = open(os.path.join(self.cfg.data_dir, "chromium.log"), "ab", buffering=0)
            cwd_dir = self.cfg.home_dir if (self.cfg.home_dir and os.path.isdir(self.cfg.home_dir)) else None
            self.proc = subprocess.Popen(args, stdout=self._log, stderr=subprocess.STDOUT,
                                         env=env, cwd=cwd_dir)
            last = None
            for _ in range(90):
                try:
                    v = http_json(self._debug_url(), timeout=2)
                    self.browser = CDP(v["webSocketDebuggerUrl"], timeout=180)
                    return
                except Exception as exc:  # noqa: BLE001
                    last = exc
                    time.sleep(1)
            raise MuseGenerationError(f"Chromium 启动失败: {last}")

    def stop(self):
        with self._start_lock:
            self._close_page()
            if self.browser:
                with self._contexts_lock:
                    for ctx_id in list(self._active_contexts):
                        try:
                            self.browser.send("Target.disposeBrowserContext", {"browserContextId": ctx_id})
                        except Exception:
                            pass
                    self._active_contexts.clear()
                try:
                    self.browser.close()
                except Exception:
                    pass
                self.browser = None
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=5)
            self.proc = None
            if self._log is not None:
                self._log.close()
                self._log = None
            with self._contexts_lock:
                relays = list(self._proxy_relays)
                self._proxy_relays.clear()
            for relay in relays:
                relay.close()
            with self._contexts_lock:
                download_dirs = list(self._download_dirs)
                self._download_dirs.clear()
            for directory in download_dirs:
                shutil.rmtree(directory, ignore_errors=True)

    # ---------------- 页面 ----------------
    @property
    def download_dir(self) -> str:
        return getattr(self._ensure_local(), "download_dir", None) or self.cfg.download_dir

    def _new_download_dir(self) -> str:
        os.makedirs(self.cfg.download_dir, exist_ok=True)
        directory = tempfile.mkdtemp(prefix="context-", dir=self.cfg.download_dir)
        self._ensure_local().download_dir = directory
        with self._contexts_lock:
            self._download_dirs.add(directory)
        return directory

    def _close_page(self):
        """关闭当前线程专属的页面并销毁隔离的 BrowserContext，彻底释放内存与 Session。"""
        p = self.page
        ctx_id = self.current_context_id
        if p:
            try:
                p.close()
            except Exception:
                pass
            self.page = None
        if ctx_id and self.browser:
            try:
                self.browser.send("Target.disposeBrowserContext", {"browserContextId": ctx_id})
            except Exception:
                pass
            with self._contexts_lock:
                self._active_contexts.discard(ctx_id)
            self.current_context_id = None
        self.current_acc_id = None
        local = self._ensure_local()
        relay = getattr(local, "proxy_relay", None)
        if relay:
            relay.close()
            with self._contexts_lock:
                self._proxy_relays.discard(relay)
            local.proxy_relay = None
        local.proxy_config = None
        directory = getattr(local, "download_dir", None)
        if directory:
            shutil.rmtree(directory, ignore_errors=True)
            with self._contexts_lock:
                self._download_dirs.discard(directory)
            local.download_dir = None

    def _open_page(self, proxy: dict | None = None):
        """Create an isolated account context; never fall back to shared cookies."""
        if not self.browser:
            error = MuseProxyError if proxy else MuseGenerationError
            raise error("浏览器未连接，无法创建独立账号会话；未回退共享标签页")
        page = None
        try:
            if proxy:
                relay = HTTPProxyRelay(proxy)
                self._ensure_local().proxy_relay = relay
                with self._contexts_lock:
                    self._proxy_relays.add(relay)
                res = self.browser.send("Target.createBrowserContext", {
                    "proxyServer": relay.url,
                    "proxyBypassList": "<-loopback>",
                })
            else:
                res = self.browser.send("Target.createBrowserContext")
            ctx_id = res.get("result", {}).get("browserContextId")
            if not ctx_id:
                raise MuseGenerationError("Chromium 未返回独立上下文 ID")
            self.current_context_id = ctx_id
            with self._contexts_lock:
                self._active_contexts.add(ctx_id)
            t_res = self.browser.send("Target.createTarget", {
                "url": "about:blank", "browserContextId": ctx_id,
            })
            target_id = t_res.get("result", {}).get("targetId")
            if not target_id:
                raise MuseGenerationError("Chromium 未返回独立页面 ID")
            ws_url = f"ws://127.0.0.1:{self.cfg.cdp_port}/devtools/page/{target_id}"
            page = CDP(ws_url, timeout=180)
            page.send("Network.enable")
            page.send("Page.enable")
            page.send("Runtime.enable")
            page.send("Browser.setDownloadBehavior", {
                "behavior": "allow", "downloadPath": self._new_download_dir(),
                "browserContextId": ctx_id,
            })
            return page
        except Exception:
            if page:
                try:
                    page.close()
                except Exception:
                    pass
            self._close_page()
            error = MuseProxyError if proxy else MuseGenerationError
            raise error("无法创建该账号的独立浏览器会话；未回退共享标签页或直连") from None

    @staticmethod
    def renew_session_http(cookies: dict, expires: dict | None = None,
                           wake_vm: bool = True, proxy: dict | None = None) -> dict:
        """直接调用 muse.ai/api/session 续签 hatch_vml (+48h) / hatch_sess (+30d) / hatch_gw (+1y)，
        并按需调用 /api/hatch/vm/wake 唤醒云端工作区 VM。"""
        import requests
        with request_proxy_context(proxy) as proxy_options:
            cur_cookies = dict(cookies or {})
            cur_exp = dict(expires or {})
            headers = {
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36",
                "Origin": "https://muse.ai",
                "Referer": "https://muse.ai/thread/new",
                "Sec-Fetch-Site": "same-origin",
                "Sec-Fetch-Mode": "cors",
                "Sec-Fetch-Dest": "empty",
                "Cookie": "; ".join(f"{k}={v}" for k, v in cur_cookies.items() if v),
            }
            try:
                r = requests.get("https://muse.ai/api/session", headers=headers,
                                 timeout=12, allow_redirects=False, **proxy_options)
            except requests.RequestException as exc:
                # 不回显请求内容：异常可能包含带凭据的代理 URL。
                if proxy:
                    raise MuseProxyError(
                        f"账号代理请求失败 ({type(exc).__name__})；请检查代理连接或认证，未回退直连") from None
                raise MuseGenerationError(
                    f"/api/session 网络请求失败 ({type(exc).__name__})；请检查服务器网络/代理后重试") from None
            if proxy and r.status_code == 407:
                raise MuseProxyError("账号代理认证失败 (HTTP 407)，请检查代理用户名和密码")
            if r.status_code == 401:
                raise MuseAuthError("会话认证失败 (/api/session HTTP 401)，请在官网确认登录后重新导入 cookie")
            if r.status_code != 200:
                hint = ("访问被拒绝，请检查服务器出口/地区/访问限制；不能据此判定 Cookie 失效"
                        if r.status_code == 403 else "上游请求未成功，请稍后重试并检查服务器网络")
                raise MuseGenerationError(f"/api/session HTTP {r.status_code}：{hint}")
            try:
                sj = r.json()
            except ValueError:
                raise MuseGenerationError("/api/session HTTP 200 返回非 JSON；会话状态未确认") from None
            if not isinstance(sj, dict):
                raise MuseGenerationError("/api/session HTTP 200 未返回 assigned 会话；请在官网检查账号/工作区状态")
            # A genuine session answer may rotate credentials even when no workspace is
            # assigned. Harvest Set-Cookie before evaluating the workspace status.
            rotated = False
            for c in r.cookies:
                if c.value:
                    if cur_cookies.get(c.name) != c.value:
                        rotated = True
                    cur_cookies[c.name] = c.value
                if c.expires:
                    cur_exp[c.name] = int(float(c.expires))
            if sj.get("status") != "assigned":
                status = sj.get("status")
                raise MuseSessionUnavailable(
                    f"/api/session HTTP 200 未返回 assigned 会话（status={status}）；"
                    f"工作区暂未分配，已保留 muse.ai 轮换下发的新 cookie",
                    cur_cookies, cur_exp, rotated)
            vm_id = sj.get("vm_id")
            vm_state = sj.get("vm_state")
            wake_ok = False
            wake_requested = False
            if wake_vm and vm_id and vm_state != "DISABLED":
                try:
                    headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cur_cookies.items() if v)
                    rw = requests.post("https://muse.ai/api/hatch/vm/wake", headers=headers, json={
                        "vm_id": vm_id,
                        "retry_count": 0,
                        "connect_attempt_id": str(uuid.uuid4()),
                    }, timeout=8, allow_redirects=False, **proxy_options)
                    if proxy and rw.status_code == 407:
                        raise MuseProxyError("账号代理认证失败 (HTTP 407)，未完成 VM 唤醒")
                    wake_requested = rw.status_code == 200
                    for c in rw.cookies:
                        if c.value:
                            cur_cookies[c.name] = c.value
                        if c.expires:
                            cur_exp[c.name] = int(float(c.expires))
                    headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cur_cookies.items() if v)
                    if wake_requested:
                        # HTTP 200 acknowledges the request; only session state confirms the VM woke.
                        verify = requests.get("https://muse.ai/api/session", headers=headers,
                                              timeout=12, allow_redirects=False, **proxy_options)
                        if proxy and verify.status_code == 407:
                            raise MuseProxyError("账号代理认证失败 (HTTP 407)，未完成 VM 状态确认")
                        for c in verify.cookies:
                            if c.value:
                                cur_cookies[c.name] = c.value
                            if c.expires:
                                cur_exp[c.name] = int(float(c.expires))
                        if verify.status_code == 200:
                            verified_session = verify.json()
                            if isinstance(verified_session, dict) and verified_session.get("status") == "assigned":
                                vm_state = verified_session.get("vm_state") or vm_state
                                wake_ok = vm_state == "RUNNING"
                except MuseProxyError:
                    raise
                except requests.RequestException as exc:
                    if proxy:
                        raise MuseProxyError(
                            f"经账号代理唤醒或确认 VM 失败 ({type(exc).__name__})；未回退直连") from None
                except Exception:
                    pass
            return {
                "ok": sj.get("status") == "assigned",
                "status": sj.get("status"),
                "vm_id": vm_id,
                "vm_state": vm_state,
                "wake_ok": wake_ok,
                "wake_requested": wake_requested,
                "cookies": cur_cookies,
                "cookies_exp": cur_exp,
            }

    def _apply_cookies(self, page: CDP, cookies: dict, expires: dict | None = None):
        """注入 cookie。彻底清空旧账号 cookie 保证隔离，且绝不传入过去时间的 expires 防止 Chromium 丢弃 hatch_vml。"""
        try:
            page.send("Network.clearBrowserCookies")
        except Exception:
            pass
        now = time.time()
        for name, value in cookies.items():
            if not value:
                continue
            exp = (expires or {}).get(name)
            try:
                exp_val = float(exp) if exp and float(exp) > now + 3600 else (now + 7 * 86400)
            except (TypeError, ValueError):
                exp_val = now + 7 * 86400
            for dom in (".muse.ai", "muse.ai"):
                params = {
                    "name": name,
                    "value": value,
                    "domain": dom,
                    "path": "/",
                    "secure": True,
                    "expires": exp_val,
                }
                try:
                    page.send("Network.setCookie", params)
                except Exception:  # noqa: BLE001
                    pass

    def read_cookies(self) -> dict[str, dict]:
        """从当前页面读回 cookie（**包含 httpOnly**，这是网页 JS 做不到的）。

        返回 {name: {"value":..., "expires": unix秒 或 -1}}。
        用途：muse.ai 在访问时会续期部分 cookie，生成完读回来写进账号池，
        账号就不容易过期。
        """
        if not self.page:
            return {}
        try:
            msg = self.page.send("Network.getCookies",
                                 {"urls": [self.cfg.site_url]}, timeout=20)
        except Exception:  # noqa: BLE001
            return {}
        out: dict[str, dict] = {}
        for c in (msg.get("result", {}).get("cookies") or []):
            name = c.get("name")
            if not name:
                continue
            try:
                exp = int(float(c.get("expires", -1)))
            except (TypeError, ValueError):
                exp = -1
            out[name] = {"value": c.get("value", ""), "expires": exp}
        return out

    _FIND_COMPOSER_JS = """((editableOnly) => {
        function matchesComposer(field) {
            if (!field?.matches('textarea') || !field.getClientRects().length
                || getComputedStyle(field).visibility !== 'visible'
                || field.closest('aside,nav,[role="navigation"],dialog,[role="dialog"],'
                    + 'div[class*="chat-user-bubble"],div[class*="group/msg"],'
                    + 'div[class*="hatch-chat-groupable-bubble"]')) return false;
            return !editableOnly || (!field.matches(':disabled') && !field.readOnly
                && !field.closest('[inert],[aria-disabled="true"],[aria-readonly="true"]'));
        }
        const active = document.activeElement;
        return matchesComposer(active) ? active : Array.from(document.querySelectorAll('textarea')).find(matchesComposer);
    })(%s)"""
    _COMPOSER_FIELD_JS = _FIND_COMPOSER_JS % "true"
    _COMPOSER_PRESENT_JS = _FIND_COMPOSER_JS % "false"

    _COMPOSER_READY_JS = r"""(function(){
        if (document.readyState === 'loading') return 'loading';
        if (location.hostname !== 'muse.ai' && location.hostname !== 'www.muse.ai') return 'wrong-site';
        var h = document.querySelector('[data-hatch-shell-hydration-state]');
        if (h && h.getAttribute('data-hatch-shell-hydration-state') !== 'hydrated') return 'hydrating';
        var b = document.body ? (document.body.innerText || '') : '';
        if (/^\s*(?:Connecting(?:\.\.\.|…)|Đang kết nối(?:\.\.\.|…)|正在连接(?:\.\.\.|…))\s*$/im.test(b)) return 'connecting';
        if (""" + _COMPOSER_FIELD_JS + """) return 'ready';
        return (""" + _COMPOSER_PRESENT_JS + """) ? 'input-disabled' : 'no-ta';
    })()"""

    def _wait_ws_ready(self, page: CDP, timeout: float = 15.0) -> bool:
        """等待 muse.ai 页面完成 React hydration 且不再处于 Connecting... 状态。"""
        deadline = time.monotonic() + timeout
        while (remaining := deadline - time.monotonic()) > 0:
            try:
                st = page.js(self._COMPOSER_READY_JS, timeout=min(remaining, 2.0))
                if st == "ready":
                    return True
            except TimeoutError:
                pass
            time.sleep(max(0, min(0.1, deadline - time.monotonic())))
        return False

    @staticmethod
    def _check_muse_page(page: CDP, timeout: float, proxy: dict | None):
        """Open the composer with a bounded retry for transient navigation errors."""
        deadline = time.monotonic() + (timeout if timeout > 0 else 1)
        for attempt in range(2):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                response = page.send("Page.navigate", {"url": "https://muse.ai/thread/new"}, timeout=remaining)
            except (CDPError, OSError, WebSocketException) as exc:
                raise MusePageUnavailable(
                    "Chrome không mở được trang Muse.ai trước khi gửi yêu cầu. Hãy kiểm tra kết nối và thử lại."
                ) from exc
            result = response.get("result", {}) if isinstance(response, dict) else {}
            code = result.get("errorText") if isinstance(result, dict) else None
            if not isinstance(code, str) or not code:
                return max(0, deadline - time.monotonic()) if timeout > 0 else 0
            if proxy and re.search(r"ERR_(?:PROXY_|TUNNEL_|NO_SUPPORTED_PROXIES)", code, re.I):
                raise MuseProxyError("Chrome không kết nối được qua proxy của tài khoản Muse. Hãy kiểm tra proxy và thông tin xác thực.")
            if attempt == 0 and code in {"net::ERR_ABORTED", "net::ERR_CONNECTION_RESET", "net::ERR_NETWORK_CHANGED"}:
                continue
            safe_code = re.fullmatch(r"(?:net::)?(ERR_[A-Z0-9_]+)", code)
            suffix = f" ({safe_code[1]})" if safe_code else ""
            raise MusePageUnavailable(
                f"Chrome không tải được Muse.ai{suffix}. Tác vụ dừng trước khi gửi. Hãy kiểm tra mạng hoặc proxy của máy chạy mac2API."
            )
        raise MusePageUnavailable("Hết thời gian mở Muse.ai. Tác vụ dừng trước khi gửi yêu cầu.")

    @staticmethod
    def _muse_page_not_ready(page: CDP, proxy: dict | None, timeout: float = 2):
        try:
            state = page.js("""(() => ({
                hostname: location.hostname, path: location.pathname,
                readyState: document.readyState,
                hasComposer: Boolean(""" + MuseEngine._COMPOSER_PRESENT_JS + """),
                loginForm: Boolean(document.querySelector('input[type="password"]')),
                body: document.body ? document.body.innerText.slice(0,1200) : ''
            }))()""", timeout=timeout)
        except (CDPError, OSError, WebSocketException):
            state = None
        state = state if isinstance(state, dict) else {}
        body = str(state.get("body") or "")
        if proxy and re.search(r"err_(?:proxy|tunnel)|proxy authentication|代理认证失败", body, re.I):
            raise MuseProxyError("Chrome không kết nối được qua proxy của tài khoản Muse. Hãy kiểm tra proxy và thông tin xác thực.")
        path = str(state.get("path") or "")
        is_muse = state.get("hostname") in {"muse.ai", "www.muse.ai"}
        if is_muse and (
            re.match(r"^/(?:log-?in|sign-?in|auth/(?:login|signin))(?:/|$)", path, re.I)
            or state.get("loginForm")
        ):
            raise MuseAuthError("Muse.ai đã mở trang đăng nhập. Hãy đăng nhập lại và nhập lại cookie của tài khoản.")
        if re.search(r"^\s*(?:Connecting|Đang kết nối|正在连接)(?:\.\.\.|…)\s*$", body, re.I | re.M):
            raise MusePageUnavailable("Muse.ai vẫn đang kết nối với không gian làm việc. Tác vụ dừng trước khi gửi yêu cầu.")
        retry_reload = is_muse and state.get("readyState") in {"interactive", "complete"}
        if state.get("hasComposer"):
            raise MusePageUnavailable(
                "Ô chat Muse.ai đã xuất hiện nhưng chưa cho phép nhập. Tác vụ dừng trước khi gửi yêu cầu. "
                "Hãy bấm Kiểm tra tài khoản Muse rồi thử lại.", retry_reload=retry_reload)
        raise MusePageUnavailable(
            "Hết thời gian tải Muse.ai vì ô chat chưa xuất hiện. Tác vụ dừng trước khi gửi yêu cầu. "
            "Hãy kiểm tra mạng hoặc proxy của máy chạy mac2API. Chưa xác định phiên đăng nhập hết hiệu lực.",
            retry_reload=retry_reload,
        )

    def _wait_muse_composer(self, page: CDP, remaining: float, proxy: dict | None):
        deadline = time.monotonic() + remaining
        reserve = min(20, remaining / 3) if remaining >= 9 else 0
        if self._wait_ws_ready(page, timeout=remaining - reserve):
            return
        reloaded = False
        if reserve and (left := deadline - time.monotonic()) > 0:
            try:
                self._muse_page_not_ready(page, proxy, timeout=min(2, left))
            except MusePageUnavailable as exc:
                if exc.retry_reload and (left := deadline - time.monotonic()) > 0:
                    self._check_muse_page(page, left, proxy)
                    reloaded = True
            if (left := deadline - time.monotonic()) > 0 and self._wait_ws_ready(page, timeout=left):
                return
        try:
            self._muse_page_not_ready(page, proxy)
        except MusePageUnavailable as exc:
            if reloaded:
                raise MusePageUnavailable(f"{exc} Đã tải lại trang một lần trong cùng phiên.",
                                          code=exc.code, confirmed=exc.confirmed) from exc
            raise

    def reset_thread(self, for_chat: bool = False):
        """关闭残留弹窗并确保处于干净会话且 WebSocket 已就绪。
        对于纯文本对话（for_chat=True），若当前热页面无附件、无卡死且气泡数较少，直接复用现有热连接以实现 2s 级秒回。"""
        if not self.page:
            return
        try:
            needs_nav = self.page.js("""(function(forChat){
                var d = document.querySelector('[role="dialog"]');
                if (d) {
                    var b = d.querySelector('button[aria-label*="close" i], button');
                    if (b) b.click();
                }
                var scope = document.querySelector('main,[class*="chat-scroll"],[class*="hatch-chat-scroll"]') || document.body;
                var bubbleCount = scope ? scope.querySelectorAll('div[class*="hatch-chat-groupable-bubble"]').length : 0;
                var hasAtts = document.querySelectorAll('[data-testid^="hatch-chat-attachment-presentation-"]').length > 0;
                var hasStop = !!(document.querySelector('[data-testid="hatch-composer-stop-button"]')
                    || document.querySelector('button[aria-label*="Stop" i]')
                    || document.querySelector('button[aria-label*="停止"]'));
                var bodyTxt = document.body ? (document.body.innerText || '') : '';
                var hasStuck = bodyTxt.indexOf('Still sending') !== -1 || bodyTxt.indexOf('Connecting...') !== -1;
                if (hasStop || hasStuck || hasAtts) return true;
                if (forChat) {
                    return bubbleCount >= 24;
                }
                return (window.location.pathname !== '/thread/new') || bubbleCount > 0;
            })(%s)""" % ("true" if for_chat else "false"))
            if needs_nav:
                self.page.send("Page.navigate", {"url": "https://muse.ai/thread/new"})
                t_end = time.time() + 10.0
                while time.time() < t_end:
                    time.sleep(0.08)
                    ready = self.page.js("""(function(){
                        return document.readyState === 'complete'
                            && !!document.querySelector('textarea')
                            && document.querySelectorAll('div[class*="hatch-chat-groupable-bubble"]').length === 0;
                    })()""")
                    if ready:
                        break
                self._wait_ws_ready(self.page, timeout=12.0)
        except Exception:
            pass

    # Set by the app: persist cookies that muse.ai rotated during an engine-side renewal.
    cookie_sink = None

    def _report_rotated_cookies(self, account_id, cookies: dict, expires: dict | None):
        sink = self.cookie_sink
        if not (sink and account_id and cookies):
            return
        try:
            sink(account_id, dict(cookies), dict(expires or {}))
        except Exception as e:  # noqa: BLE001
            log.warning("保存轮换后的 cookie 失败 %s: %s", account_id, e)

    def ensure_page(self, cookies: dict, expires: dict | None = None, account_id: str | None = None):
        resolver = getattr(self, "proxy_resolver", None)
        local = self._ensure_local()
        # A lease snapshots routing; a concurrent config edit must never change its exit.
        proxy = copy.deepcopy(local.proxy_snapshot if hasattr(local, "proxy_snapshot")
                              else resolver(account_id) if resolver and account_id else None)
        if (self.page is not None
                and getattr(self._ensure_local(), "proxy_config", None) == proxy
                and (account_id is None or getattr(self, "current_acc_id", None) == account_id)):
            try:
                if self._wait_ws_ready(self.page, timeout=8.0):
                    return self.page
            except Exception:
                pass
        self._close_page()
        # 仅当距离上次 HTTP 续签超过 10 分钟时才在主链路调用 /api/session，避免每次切号重复阻塞
        last_map = getattr(self, "_last_http_renew", None)
        if last_map is None:
            last_map = {}
            self._last_http_renew = last_map
        now_ts = time.time()
        if not account_id or (now_ts - last_map.get(account_id, 0) > 600):
            try:
                renewed = self.renew_session_http(cookies, expires, wake_vm=True,
                                                  **({"proxy": proxy} if proxy else {}))
                old_cookies, old_expires = cookies, expires
                cookies = renewed.get("cookies") or cookies
                expires = renewed.get("cookies_exp") or expires
                if cookies != old_cookies or expires != old_expires:
                    self._report_rotated_cookies(account_id, cookies, expires)
                if account_id:
                    last_map[account_id] = now_ts
            except (MuseAuthError, MuseProxyError):
                raise
            except MuseSessionUnavailable as e:
                if e.cookies:
                    cookies = e.cookies
                    expires = e.cookies_exp or expires
                    if e.rotated:
                        self._report_rotated_cookies(account_id, cookies, expires)
                if account_id:
                    last_map[account_id] = now_ts
                log.warning("预续签 /api/session 未分配工作区（继续用%s cookie 加载页面）: %s",
                            "轮换后的新" if e.rotated else "现有", e)
            except Exception as e:
                log.warning("预续签 /api/session 失败（继续尝试浏览器加载）: %s", e)

        page = self._open_page(proxy=proxy) if proxy else self._open_page()
        self.page = page  # Cleanup must also own pages that never become ready.
        self._ensure_local().proxy_config = proxy
        try:
            self._apply_cookies(page, cookies, expires)
            remaining = self._check_muse_page(page, self.cfg.login_wait, proxy)
            try:
                self._wait_muse_composer(page, remaining, proxy)
            except (CDPError, OSError, WebSocketException) as exc:
                raise MusePageUnavailable(
                    "Chrome mất kết nối với trang Muse.ai trước khi ô chat sẵn sàng. Tác vụ dừng trước khi gửi yêu cầu."
                ) from exc
            self.current_acc_id = account_id
            return page
        except Exception:
            self._close_page()
            raise

    def close_current_page(self):
        """显式释放当前线程所持有的页面和隔离上下文。"""
        self._close_page()

    def refresh(self, cookies: dict, expires: dict | None = None, account_id: str | None = None):
        self._close_page()
        return self.ensure_page(cookies, expires, account_id=account_id)

    # ---------------- 额度查询（Settings 面板） ----------------
    # muse.ai 的额度在底部 Settings 菜单 → Settings 项 → 设置面板的
    # General → Usage 区块里，形如：
    #   Free plan
    #   Weekly limit resets on Sep 30
    #   1% used
    #   Additional tokens / Never expires / 0% used (2B tokens left)
    def _click_point(self, x: int, y: int):
        for t in ("mousePressed", "mouseReleased"):
            self.page.send("Input.dispatchMouseEvent",
                           {"type": t, "x": x, "y": y,
                            "button": "left", "clickCount": 1})

    _CLICK_JS = (
        "(function(){var sel=%s;"
        "var b=[...document.querySelectorAll(sel)]"
        ".filter(function(x){return x.offsetParent!==null;})[0];"
        "if(!b)return null;var r=b.getBoundingClientRect();"
        "return JSON.stringify({x:Math.round(r.x+r.width/2),"
        "y:Math.round(r.y+r.height/2)});})()")

    _QUOTA_SETTINGS_JS = r"""(() => {
        const visible = e => e.getClientRects().length > 0
            && getComputedStyle(e).visibility !== 'hidden';
        const labels = ['Settings', '設定', '设置', 'Cài đặt'];
        const b = [...document.querySelectorAll('[data-testid="hatch-dock-more"]')].find(visible)
            || [...document.querySelectorAll('button,[role=button]')].find(e =>
                visible(e) && labels.includes((e.getAttribute('aria-label') || '').trim()));
        if (!b) return null;
        const r = b.getBoundingClientRect();
        return JSON.stringify({x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2)});
    })()"""

    _QUOTA_MENU_JS = r"""(() => {
        const visible = e => e.getClientRects().length > 0
            && getComputedStyle(e).visibility !== 'hidden';
        const labels = ['Settings', '設定', '设置', 'Cài đặt'];
        const exact = e => labels.includes((e.textContent || '').trim());
        // Menu items include a shortcut suffix (for example 設定Ctrl+,).
        const b = [...document.querySelectorAll('[role=menuitem]')].find(e =>
            visible(e) && (exact(e) || [...e.querySelectorAll('span,div')].some(exact)))
            || [...document.querySelectorAll('[role=menu] button,[role=menu] span,[role=menu] div')]
                .find(e => visible(e) && exact(e));
        if (!b) return null;
        const r = b.getBoundingClientRect();
        return JSON.stringify({x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2)});
    })()"""

    _QUOTA_DIALOG_JS = r"""(() => {
        const d = [...document.querySelectorAll('[role=dialog],[aria-modal=true]')]
            .find(e => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden');
        return d ? (d.innerText || '') : '';
    })()"""

    _QUOTA_USAGE_JS = r"""(() => {
        const visible = e => e.getClientRects().length > 0
            && getComputedStyle(e).visibility !== 'hidden';
        const dialog = [...document.querySelectorAll('[role=dialog],[aria-modal=true]')].find(visible);
        const labels = ['Usage', '用量', '使用量', 'Mức sử dụng'];
        const exact = e => labels.includes((e.textContent || '').trim())
            || labels.includes((e.getAttribute('aria-label') || '').trim());
        const control = dialog && [...dialog.querySelectorAll('button,[role=button],[role=tab],a')]
            .find(e => visible(e) && e.getAttribute('aria-selected') !== 'true'
                && (exact(e) || [...e.querySelectorAll('span,div')].some(exact)));
        if (!control) return null;
        const r = control.getBoundingClientRect();
        return JSON.stringify({x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2)});
    })()"""

    def _quota_click(self, expr: str, error: str, timeout: float = 8.0):
        deadline = time.monotonic() + timeout
        while True:
            raw = self.page.js(expr)
            if raw:
                pt = json.loads(raw)
                self._click_point(pt['x'], pt['y'])
                return
            if time.monotonic() >= deadline:
                raise MuseGenerationError(error)
            time.sleep(0.15)

    def _dismiss_quota_ui(self):
        # A failed lookup can leave a menu open; clean up menus and dialogs.
        for _ in range(2):
            for typ in ('keyDown', 'keyUp'):
                self.page.send('Input.dispatchKeyEvent',
                               {'type': typ, 'key': 'Escape', 'code': 'Escape',
                                'windowsVirtualKeyCode': 27, 'nativeVirtualKeyCode': 27})
            time.sleep(0.1)  # Let the UI finish closing before the next interaction.

    def quota(self, cookies: dict, expires: dict | None = None,
              account_id: str | None = None) -> dict:
        """Read one account's quota in a fresh, disposable browser context."""
        # Muse's Settings menu can remain in a half-closed React state after a read.
        # A disposable context is slower, but prevents consecutive reads from
        # inheriting stale UI and keeps account cookies strictly isolated.
        self._close_page()
        try:
            self.ensure_page(cookies, expires, account_id=account_id)
            self._quota_click(self._QUOTA_SETTINGS_JS, '找不到设置入口（Settings／設定／设置／Cài đặt）')
            self._quota_click(self._QUOTA_MENU_JS, '设置菜单未出现可识别的设置项')
            deadline = time.monotonic() + 12.0
            usage_opened = False
            while True:
                parsed = self._parse_quota(self.page.js(self._QUOTA_DIALOG_JS) or '')
                if parsed['found']:
                    return parsed
                if not usage_opened:
                    point = self.page.js(self._QUOTA_USAGE_JS)
                    if point:
                        coordinates = json.loads(point)
                        self._click_point(coordinates["x"], coordinates["y"])
                        usage_opened = True
                if time.monotonic() >= deadline:
                    raise MuseGenerationError('额度面板未读到有效用量；旧缓存未覆盖')
                time.sleep(0.2)
        finally:
            self._close_page()

    @staticmethod
    def _parse_quota(txt: str) -> dict:
        """Parse English, Chinese and Vietnamese usage text."""
        normalized = unicodedata.normalize('NFKC', txt or '')
        lines = [ln.strip() for ln in normalized.splitlines() if ln.strip()]
        # Avoid unrelated account/profile text before the Usage section.
        start = next((i + 1 for i, ln in enumerate(lines)
                      if ln.lower() in ('usage', '用量', '使用量', 'mức sử dụng')), 0)
        lines = lines[start:]
        end = next((i for i, ln in enumerate(lines)
                    if ln.lower() in ('language', '语言', '語言', 'ngôn ngữ')), len(lines))
        lines = lines[:end]
        out: dict = {'raw': '\n'.join(lines[:40])}
        for ln in lines:
            if re.fullmatch(r'.{1,60}?(?:\s+plan|計劃|计划|方案)|(?:gói|gói dịch vụ)\s+.{1,60}', ln, re.I):
                out['plan'] = ln
                break
        text = '\n'.join(lines)
        reset = re.search(r'Weekly limit resets? on ([^\n]+)', text, re.I)
        if not reset:
            reset = re.search(
                r'(?:每(?:週|周|星期)|週|周)(?:上限|限額|限额|額度|额度)'
                r'(?:會|会|將|将)?(?:於|于|在)\s*([^\n]+?)\s*(?:重設|重置)', text)
        if not reset:
            reset = re.search(
                r'(?:hạn mức|giới hạn)\s+(?:hàng\s+tuần|hằng\s+tuần|mỗi\s+tuần|tuần)'
                r'\s+(?:sẽ\s+)?(?:được\s+)?đặt lại\s+(?:vào\s+)?([^\n]+)', text, re.I)
        if reset:
            out['weekly_reset'] = reset.group(1).strip()

        extra_at = next((i for i, ln in enumerate(lines) if re.match(
            r'^(?:(?:Additional|Extra)\s+tokens|(?:token|mã thông báo)\s+bổ sung|(?:額外|额外)(?:的)?(?:符元|符記|代幣|代币|令牌|憑證|凭证|tokens))',
            ln, re.I)), len(lines))

        def percentage(line):
            m = re.search(r'(\d+(?:[.,]\d+)?)\s*%\s*(?:used\b|已(?:使)?用|đã (?:sử dụng|dùng))', line, re.I)
            if not m:
                m = re.search(r'已(?:使)?用\s*(\d+(?:\.\d+)?)\s*%', line)
            if not m:
                m = re.search(r'đã\s+(?:sử dụng|dùng)\s*(\d+(?:[.,]\d+)?)\s*%', line, re.I)
            if not m:
                return None
            value = float(m.group(1).replace(",", "."))
            if not 0 <= value <= 100:
                return None
            return int(value) if value.is_integer() else value

        for ln in lines[:extra_at]:
            value = percentage(ln)
            if value is not None:
                out['weekly_used_pct'] = value
                break
        for ln in lines[extra_at:]:
            value = percentage(ln)
            if value is not None:
                out['extra_used_pct'] = value
                left = re.search(r'\(([^)]+)\)', ln)
                if left:
                    out['extra_left'] = left.group(1).strip()
                break
        if re.search(r'Never expires|永不過期|永不过期|không bao giờ hết hạn|không hết hạn', text, re.I):
            out['extra_expires'] = 'never'
        # A plan label alone is not a successful quota read. Preserve old cache.
        out['found'] = 'weekly_used_pct' in out
        return out

    # ---------------- 附件（生成结果） ----------------
    _ATT_JS = (
        "(function(){"
        "var list = []; var seen = new Set();"
        "function addEl(el, tid){"
        "  if(!el || seen.has(el)) return;"
        "  seen.add(el);"
        "  if(el.closest('form, [class*=chat-user-bubble], [class*=\"group/msg\"]')) return;"
        "  var v = el.querySelector('video') || (el.tagName === 'VIDEO' ? el : null);"
        "  var img = el.querySelector('img') || (el.tagName === 'IMG' ? el : null);"
        "  var isVid = (tid || '').includes('video') || !!v;"
        "  var primary = isVid ? (v || img) : (img || v);"
        "  var src = primary ? (primary.currentSrc || primary.src || '') : '';"
        "  if(src && !seen.has(src)){"
        "    seen.add(src);"
        "    list.push({"
        "      tid: tid || el.getAttribute('data-testid') || (isVid ? 'video' : 'image'),"
        "      hasVideo: !!v,"
        "      hasImg: !!img,"
        "      src: src,"
        "      vSrc: v ? (v.currentSrc || v.src || '') : '',"
        "      iSrc: img ? (img.currentSrc || img.src || '') : '',"
        "      w: primary ? (primary.videoWidth || primary.naturalWidth || 0) : 0,"
        "      h: primary ? (primary.videoHeight || primary.naturalHeight || 0) : 0"
        "    });"
        "  }"
        "}"
        "document.querySelectorAll('[data-testid^=\"hatch-chat-attachment-presentation-\"]').forEach(function(a){ addEl(a, a.getAttribute('data-testid')); });"
        "document.querySelectorAll('div[class*=\"hatch-agent-bubble-bg\"] img, div[class*=\"hatch-agent-bubble-bg\"] video').forEach(function(m){"
        "  var s = m.currentSrc || m.src || '';"
        "  if(s && !s.includes('avatar') && !s.includes('emoji')) addEl(m.parentElement || m, 'agent-media');"
        "});"
        "return JSON.stringify(list);"
        "})()"
    )

    def attachments(self) -> list[dict]:
        try:
            raw = self.page.js(self._ATT_JS)
            return json.loads(raw) if raw else []
        except Exception:  # noqa: BLE001
            return []

    # ---------------- 发送 ----------------
    # 检查「文字真的进了输入框 + Send 按钮真的被渲染出来」。
    # 两个条件缺一不可：Send 按钮只有 React state 里有文字才会渲染 ——
    # 它在，就说明 React 真的收到了输入（不是 DOM value 被改了而已）。
    _SEND_BUTTON_JS = r"""(function(){
        function visible(e){
            return e.getClientRects().length > 0
                && getComputedStyle(e).visibility !== 'hidden';
        }
        var ta = """ + _COMPOSER_FIELD_JS + r""";
        if (!ta) return null;
        var label = /^(?:send(?:\s+message)?|发送(?:消息)?|發送(?:訊息)?|傳送(?:訊息)?|送出|gửi(?:\s+tin nhắn)?)$/iu;
        var testId = /^(?:hatch-composer-send-button|composer-send-button|send-button)$/i;
        function isSend(b){
            // The Send button itself uses the bg-chat-user-bubble color class.
            // Exclude message containers, not buttons carrying that color token.
            if (!visible(b) || b.closest('aside,nav,[role="navigation"],'
                + 'div[class*="chat-user-bubble"],div[class*="group/msg"],'
                + 'div[class*="hatch-chat-groupable-bubble"]')) return false;
            return label.test((b.getAttribute('aria-label') || '').trim())
                || testId.test((b.getAttribute('data-testid') || '').trim())
                || label.test((b.innerText || '').trim());
        }
        // Search the nearest composer first. Never search the whole document:
        // a history preview may itself contain "send", "Resend" or "Send feedback".
        for (var r = ta.parentElement; r && r !== document.body; r = r.parentElement) {
            var b = Array.from(r.querySelectorAll('button,[role="button"]')).find(isSend);
            if (b) return b;
            if (r.matches('form,main,[role="main"]')) break;
        }
        return null;
    })()"""
    _SEND_DISABLED_JS = (
        "b.disabled || b.matches(':disabled')"
        " || b.getAttribute('aria-disabled') === 'true' || b.closest('[inert]')"
    )
    _SEND_STATE_JS = (
        "(function(){var ta=" + _COMPOSER_FIELD_JS + ";"
        "var b=" + _SEND_BUTTON_JS + ";"
        "return JSON.stringify({v:ta?ta.value:'',btn:b?("
        + _SEND_DISABLED_JS + "?2:1):0});})()"
    )
    _CLICK_SEND_JS = (
        "(function(){var b=" + _SEND_BUTTON_JS + ";"
        "if(!b)return 'no-button';"
        "if(" + _SEND_DISABLED_JS + ")return 'disabled';"
        "b.click();return 'clicked';})()"
    )

    _SET_COMPOSER_DRAFT_JS = (
        "(function(t){var ta=" + _COMPOSER_FIELD_JS + ";"
        "if(!ta) return null;"
        "ta.focus();"
        "var s=Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set;"
        "s.call(ta,t);"
        "ta.dispatchEvent(new Event('input',{bubbles:true}));"
        "ta.dispatchEvent(new Event('change',{bubbles:true}));"
        "return (ta.value||'').length;})(%s)"
    )

    def _send(self, prompt: str, *, expected_references: int | None = None, deadline: float | None = None,
              before_submit=None):
        if expected_references is not None:
            return self._send_media_draft(prompt, expected_references,
                                          deadline if deadline is not None else float("inf"), before_submit)

        # 1. 确保 textarea 滚动到视口中央并获得真实焦点
        try:
            self.page.js("""(function(){
                var ta = """ + self._COMPOSER_FIELD_JS + """;
                if (ta) {
                    ta.scrollIntoView({block: 'center', inline: 'nearest'});
                    ta.focus();
                }
            })()""")
        except Exception:
            pass
        time.sleep(0.1)

        rect = self.page.js(
            "(function(){var t=" + self._COMPOSER_FIELD_JS + ";if(!t)return null;"
            "var r=t.getBoundingClientRect();"
            "return JSON.stringify({x:Math.round(r.left+r.width/2),"
            "y:Math.round(r.top+r.height/2)});})()")
        if not rect:
            raise MuseGenerationError("找不到聊天输入框")
        c = json.loads(rect)
        for t in ("mousePressed", "mouseReleased"):
            self.page.send("Input.dispatchMouseEvent",
                           {"type": t, "x": c["x"], "y": c["y"],
                            "button": "left", "clickCount": 1})
        time.sleep(0.1)

        # 触发 React 18 原型 setter 以及 input/change 事件以同步发送按钮状态
        # （对于 DeepSeek/Codex 等 100KB+ 超长上下文，直接走原型 setter 仅需 <1s，避免 Input.insertText 逐字注入卡死）
        setter = self._SET_COMPOSER_DRAFT_JS % json.dumps(prompt)
        val_len = self.page.js(setter) or 0
        if not val_len and len(prompt) < 500:
            self.page.send("Input.insertText", {"text": prompt})
            self.page.js(setter)

        # 等待发送按钮就绪并点击
        clicked = "no-button"
        t_deadline = time.time() + 3.0
        while time.time() < t_deadline:
            if before_submit:
                before_submit()
            if self._click_send() == "clicked":
                clicked = "clicked"
                break
            time.sleep(0.08)

        if clicked != "clicked":
            # 兜底：Ctrl+Enter 或普通 Enter
            for combo in ({"modifiers": 1}, {}):
                if before_submit:
                    before_submit()
                for t in ("keyDown", "char", "keyUp"):
                    params = {"type": t, "key": "Enter", "code": "Enter",
                              "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13,
                              "modifiers": combo.get("modifiers", 0)}
                    if t == "char":
                        params["text"] = "\r"
                        params["unmodifiedText"] = "\r"
                    self.page.send("Input.dispatchKeyEvent", params)
                time.sleep(1.0)
                try:
                    if self.page.js("!(" + self._COMPOSER_FIELD_JS + "||{value:''}).value"):
                        clicked = "enter-sent"
                        break
                except Exception:
                    pass
        time.sleep(0.3)
        return clicked

    def _send_media_draft(self, prompt: str, expected: int, deadline: float, before_submit=None) -> str:
        # Recent uploads can keep Send disabled even after a preview is visible.
        deadline = min(deadline, time.monotonic() + 10)
        setter = self._SET_COMPOSER_DRAFT_JS % json.dumps(prompt)
        result = "draft-not-ready"
        writes_left = 2
        while (remaining := deadline - time.monotonic()) > 0:
            if result == "draft-not-ready" and writes_left:
                try:
                    written = self.page.js(setter, timeout=min(3, remaining))
                except (CDPError, OSError, WebSocketException) as exc:
                    raise MusePageUnavailable("Mất kết nối Chrome khi điền mô tả. Tác vụ dừng trước khi gửi.",
                                              code="MUSE_DRAFT_NOT_READY") from exc
                if type(written) is int:
                    writes_left -= 1
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if before_submit:
                before_submit()
            result = self._click_media_send(expected, prompt, timeout=min(3, remaining))
            if result == "clicked":
                return result
            time.sleep(min(0.15, max(0, deadline - time.monotonic())))

        if type(result) is int:
            raise MuseReferenceUploadError(expected, result)
        if result == "disabled":
            raise MusePageUnavailable("Nút Gửi của Muse vẫn bị khóa sau khi điền mô tả. Tác vụ dừng trước khi gửi.",
                                      code="MUSE_SEND_BUTTON_DISABLED", confirmed=expected)
        if result == "no-button":
            raise MusePageUnavailable("Không tìm thấy nút Gửi trong ô nhập Muse sau khi điền mô tả. Tác vụ dừng trước khi gửi.",
                                      code="MUSE_SEND_BUTTON_MISSING", confirmed=expected)
        raise MusePageUnavailable("Ô nhập Muse chưa giữ được đầy đủ mô tả. Tác vụ dừng trước khi gửi.",
                                  code="MUSE_DRAFT_NOT_READY")

    def _click_send(self) -> str:
        """只点当前输入框的发送按钮（不重新填字），不把点击等同于上游送达。"""
        try:
            return str(self.page.js(self._CLICK_SEND_JS))
        except Exception:  # noqa: BLE001
            return "error"

    def _click_media_send(self, expected: int, prompt: str, *, timeout: float = 3) -> str | int:
        # Check the actual composer and click in the same browser evaluation.
        draft = json.dumps(prompt.replace("\r\n", "\n").replace("\r", "\n"))
        result = self.page.js(
            "(function(){var field=" + self._COMPOSER_FIELD_JS + ";"
            f"if(!field||field.value!=={draft})return 'draft-not-ready';var n="
            + self._ATTACHED_COUNT_JS + ";"
            f"if(n!=={expected})return n;return " + self._CLICK_SEND_JS + ";})()", timeout=timeout)
        if type(result) is int or result in ("draft-not-ready", "no-button", "disabled", "clicked"):
            return result
        raise MusePostSendError("Chưa xác nhận được thao tác gửi trên Muse. Hãy đối chiếu tác vụ gốc.")

    # ---------------- 等待生成 ----------------
    def _last_attachment(self) -> dict | None:
        atts = self.attachments()
        return atts[-1] if atts else None

    def _scroll_bottom(self):
        """滚到聊天底部。muse.ai 的聊天滚动容器是内层 div（不是 document），
        虚拟列表按滚动位置渲染节点 —— 不滚到底，新消息根本不在 DOM 里。"""
        try:
            self.page.js(
                "(function(){"
                "var els=[...document.querySelectorAll('*')].filter(function(e){"
                "var s=getComputedStyle(e);"
                "return (s.overflowY==='auto'||s.overflowY==='scroll')"
                "&&e.scrollHeight>e.clientHeight+100;});"
                "els.sort(function(a,b){return b.scrollHeight-a.scrollHeight;});"
                "if(els[0])els[0].scrollTop=els[0].scrollHeight;"
                "var s=document.scrollingElement||document.body;"
                "s.scrollTop=s.scrollHeight;"
                "var el=document.querySelector('textarea');"
                "if(el)el.scrollIntoView({block:'end'});return 1;})()")
        except Exception:  # noqa: BLE001
            pass

    def _wait_attachment(self, baseline_src: str, timeout: int, expect: str,
                         on_progress=None, base_agent_cnt: int = 0,
                         base_att_cnt: int = 0, stop_event=None, baseline_sources=None) -> dict | None:
        baseline_sources = set(baseline_sources or ()) | {baseline_src}
        deadline = time.time() + timeout
        t_start = time.time()
        stable_src, stable_n = "", 0
        last_txt, txt_stable = "", 0
        refusal_last, refusal_stable = "", 0
        seen_stop = False
        previous_state = None
        last_activity = t_start
        progress_sent = 0
        while time.time() < deadline:
            if stop_event is not None and stop_event.is_set():
                raise MuseGenerationError("客户端已断开连接，终止生成任务")
            time.sleep(0.6)
            self._scroll_bottom()
            atts = self.attachments()
            # 严格按期望类型挑选附件，绝不接受跨模态兜底（如将视频请求降级为图片封面）
            matching_atts = []
            for a in atts:
                tid = (a.get("tid") or "").lower()
                has_video = bool(a.get("hasVideo"))
                src = a.get("src") or ""
                v_src = a.get("vSrc") or ""
                if expect == "video":
                    # tid 含 "video" 不足以命中：muse 会先把 data-testid 标成
                    # ...-presentation-video，此时 <video> 可能尚未挂上，_ATT_JS 的
                    # primary = v || img 会退回封面 img，src/w/h 全是静帧。
                    # 只认真正的视频源（vSrc / hasVideo / 视频扩展名）。
                    is_match = (
                        has_video
                        or bool(v_src)
                        or src.endswith((".mp4", ".webm", ".mov"))
                    )
                else:
                    is_match = ("image" in tid) or (not has_video and not src.endswith((".mp4", ".webm", ".mov")))
                if is_match:
                    matching_atts.append(a)

            att = matching_atts[-1] if matching_atts else None
            if att:
                src = att.get("src") or ""
                v_src = att.get("vSrc") or ""
                w = att.get("w", 0) or 0
                h = att.get("h", 0) or 0
                # 视频任务禁止用封面 src 冒充成品；无 vSrc 时仅接受显式视频后缀的 src
                if expect == "video":
                    check_src = v_src if v_src else (
                        src if src.endswith((".mp4", ".webm", ".mov")) else ""
                    )
                else:
                    check_src = src
                if check_src and check_src not in baseline_sources:
                    if w > 0 and h > 0:
                        return att
                    if check_src == stable_src:
                        stable_n += 1
                    else:
                        stable_src, stable_n = check_src, 0
                    if stable_n >= 1:
                        return att
            elapsed = time.time() - t_start
            cur_cnt = base_agent_cnt
            cur_txt = ""
            has_stop = False
            tail = ""
            try:
                st_raw = self.page.js("""(function(){
                    var bs=[].slice.call(document.querySelectorAll('div[class*="hatch-chat-groupable-bubble"]'))
                        .filter(function(b){return /hatch-agent-bubble-bg/.test(b.className||'');});
                    var lastTxt = bs.length ? (bs[bs.length-1].innerText||'').trim() : '';
                    var hasStop = !!(document.querySelector('[data-testid="hatch-composer-stop-button"]')
                        || document.querySelector('button[aria-label*="Stop" i]')
                        || document.querySelector('button[aria-label*="停止"]'));
                    var tail = document.body ? (document.body.innerText||'').slice(-1200) : '';
                    return JSON.stringify({cnt: bs.length, txt: lastTxt, stop: hasStop, tail: tail,
                        path: location.pathname || '', href: location.href || ''});
                })()""")
                st = json.loads(st_raw) if st_raw else {}
            except Exception:
                st = {}
            tail = st.get("tail") or ""
            cur_cnt = int(st.get("cnt") or 0)
            cur_txt = st.get("txt") or ""
            has_stop = bool(st.get("stop"))
            path = st.get("path") or ""
            seen_stop = seen_stop or has_stop
            state = (cur_cnt, cur_txt, len(atts), has_stop, path)
            if previous_state is None or state != previous_state:
                last_activity = time.time()
                previous_state = state

            if on_progress:
                milestone = 25 if seen_stop else 20
                if cur_cnt > base_agent_cnt:
                    milestone = 40
                if milestone > progress_sent:
                    try:
                        on_progress(milestone)
                        progress_sent = milestone
                    except Exception:
                        pass

            if re.search(r"额度不足|积分不足|out of credits|达到上限|token limit", tail, re.I):
                raise MuseGenerationError("账号额度不足")
            # A Stop button is also shown for messages never acknowledged by the gateway.
            if elapsed > 30.0 and cur_cnt == base_agent_cnt and re.search(
                    r"Still sending|Delivery not confirmed|正在发送|未确认送达", tail, re.I):
                raise MuseGenerationError(
                    "Muse chưa xác nhận đã nhận yêu cầu. Hãy đối chiếu tác vụ gốc trước khi gửi lại.")

            refusal_source = cur_txt if cur_cnt > base_agent_cnt else (
                tail if seen_stop and not has_stop and elapsed > 20.0 else "")
            refusal = self._media_refusal_text(refusal_source, expect)
            if refusal and not has_stop and len(atts) <= base_att_cnt:
                if refusal == refusal_last:
                    refusal_stable += 1
                else:
                    refusal_last, refusal_stable = refusal, 0
                if refusal_stable >= 4 and elapsed > 8.0:
                    raise self._media_text_error(refusal, expect)
            else:
                refusal_last, refusal_stable = "", 0

            if cur_cnt > base_agent_cnt and cur_txt and not has_stop and len(atts) <= base_att_cnt:
                # Media-status text can precede a real attachment; do not fail on it.
                is_media_report = self._media_status_pending(cur_txt)
                if not is_media_report:
                    if cur_txt == last_txt:
                        txt_stable += 1
                    else:
                        last_txt, txt_stable = cur_txt, 0
                    if txt_stable >= 15 and elapsed > 8.0:
                        raise self._media_text_error(cur_txt, expect)
                else:
                    txt_stable = 0
            else:
                txt_stable = 0

            # Muse accepted the click but never created a thread. Requiring a completed
            # Stop-button lifecycle, an idle page, no messages/attachments and /thread/new
            # avoids treating ordinary long video rendering as failure.
            if (expect == "video" and seen_stop and not has_stop
                    and path.rstrip("/").endswith("/thread/new")
                    and cur_cnt <= base_agent_cnt and len(atts) <= base_att_cnt
                    and elapsed >= 180.0 and time.time() - last_activity >= 90.0):
                raise MuseGenerationError(
                    "Muse 未建立视频任务线程，页面在提交结束后持续无响应（已提前停止等待）")
        return None

    @staticmethod
    def _clean_model_text(text: str, limit: int = 240) -> str:
        clean = re.sub(r"\s+", " ", text or "").strip()
        return clean[:limit]

    @staticmethod
    def _media_reply_code(text: str, expect: str | None = None) -> str | None:
        if expect in (None, "video") and re.search(
            r"tính năng tạo video\s+không (?:khả dụng|được hỗ trợ)"
            r"[^.!?。\n]{0,120}(?:quốc gia|khu vực)|"
            r"\bvideo (?:generation|creation) (?:is )?(?:not available|not supported|unavailable)"
            r"[^.!?。\n]{0,120}\b(?:country|region)\b|"
            r"(?:国家|地区)[^。！？\n]{0,80}(?:不支持|不可用|无法)[^。！？\n]{0,40}(?:视频|影片)",
            text, re.I,
        ):
            return "MUSE_VIDEO_UNAVAILABLE"
        if re.search(
            r"\b(?:chưa có|thiếu)\s+(?:ảnh|hình)(?:\s+tham chiếu)?\s+thứ\s+(?:2|hai)\b|"
            r"\b(?:missing|don't have)\s+(?:the |a )?second (?:reference )?(?:image|photo)\b|"
            r"(?:缺少|没有收到|未收到)第[二2]张(?:参考)?(?:图像|图片)",
            text, re.I,
        ):
            return "MUSE_REFERENCE_INCOMPLETE"
        if re.search(
            r"\bkhông (?:có|thấy|nhận được)\s+(?:bất kỳ\s+)?(?:ảnh|hình|tệp)"
            r"(?:\s+(?:nào|được)){0,2}\s+(?:đính kèm|tham chiếu)\b|"
            r"\b(?:no (?:source |reference )?(?:images?|files?) (?:was |were )?attached|"
            r"(?:can't|cannot|could not|don't) (?:see|find|receive) (?:any |the )?(?:attached |reference )"
            r"(?:images?|files?))\b|"
            r"(?:未收到|未看到|没有)[^。！？\n]{0,14}(?:参考图像|参考图片|图片附件)",
            text, re.I,
        ):
            return "MUSE_REFERENCES_NOT_SEEN"
        if re.search(
            r"\b(?:bạn duyệt giúp|bạn xác nhận phương án|(?:please|kindly) approve)\b|"
            r"\b(?:please|kindly) confirm (?:the|this) (?:plan|proposal|prompt)\b|"
            r"请(?:先|您)?确认[^。！？\n]{0,24}(?:方案|后再生成)|"
            r"^\s*(?:em|mình|tôi)\s+(?:(?:có thể|sẽ)\s+)?(?:tạo|vẽ|làm)\s+"
            r"[^.!?？\n]{0,120}\b(?:ảnh|hình|video|clip)\b[^.!?？\n]{0,120}\bnhé\s*[?？]|"
            r"^\s*(?:em|mình|tôi)\s+có thể (?:làm|tạo|vẽ) lại theo hướng khác\b",
            text, re.I
        ):
            return "MUSE_CONFIRMATION_REQUIRED"
        return None

    @classmethod
    def _media_text_error(cls, text: str, expect: str | None = None) -> MuseModelRefusalError:
        code = cls._media_reply_code(text, expect)
        reasons = {
            "MUSE_VIDEO_UNAVAILABLE": "Muse báo tính năng tạo video không khả dụng cho tài khoản ở khu vực hiện tại.",
            "MUSE_REFERENCES_NOT_SEEN": "Muse báo không thấy tệp tham chiếu trong lượt tạo này.",
            "MUSE_REFERENCE_INCOMPLETE": "Muse báo thiếu ảnh tham chiếu thứ hai trong lượt tạo này.",
            "MUSE_CONFIRMATION_REQUIRED": "Muse đã gửi phương án chờ duyệt và chưa trả tệp kết quả.",
        }
        reason = reasons.get(code, "Muse chỉ trả văn bản và chưa gửi tệp kết quả.")
        return MuseModelRefusalError(f"{reason} Phản hồi của Muse: {cls._clean_model_text(text)}", code=code)

    @staticmethod
    def _media_status_pending(text: str) -> bool:
        """A success claim can precede an attachment; it is never delivery proof."""
        if re.search(
                r"(?:未|没(?:有)?|无法|不能|未能)[^。！？!?\n]{0,16}(?:生成|制作|提供|完成)|"
                r"(?:生成|制作|渲染|处理)[^。！？!?\n]{0,12}(?:失败|未成功)|"
                r"\b(?:không\s+thể|chưa\s+thể|không\s+được)\b[^.!?\n]{0,60}\b(?:tạo|dựng|kết\s+xuất)\b"
                r"[^.!?\n]{0,32}\b(?:video|clip)\b|"
                r"\b(?:video|clip)\b[^.!?\n]{0,60}\b(?:thất\s+bại|không\s+thành\s+công)\b|"
                r"\b(?:not|never|hasn['’]t|wasn['’]t|isn['’]t)\s+(?:(?:be|been|successfully)\s+){0,3}"
                r"(?:generated|created|completed|ready)|"
                r"\b(?:no|without)\s+(?:video|clip|image|picture|animation)\b"
                r"[^.\n]{0,60}\b(?:generated|created|ready)|"
                r"\b(?:failed|cannot|can['’]t|could not|couldn['’]t|unable to)\b"
                r"[^.\n]{0,60}\b(?:generat(?:e|ed|ing)|creat(?:e|ed|ing)|render|provide|video|image)\b|"
                r"\b(?:video|image|render|upload)\b[^.\n]{0,32}\bfailed\b",
                text, re.I):
            return False
        # Muse may post a progress message long before a video attachment appears.
        # Do not classify those completed text bubbles as a text-only refusal.
        if re.search(
                r"(?:video|clip)\s+(?:đang\s+được|đang)\s+(?:tạo|dựng|xử lý|kết xuất)|"
                r"\bđang\s+(?:tạo|dựng|xử lý|kết xuất)\s+(?:video|clip)\b|"
                r"\b(?:video|clip)\s+(?:is\s+)?(?:being\s+)?(?:generated|rendered|processed)\b|"
                r"\b(?:generating|rendering|processing)\s+(?:your\s+|the\s+)?(?:video|clip)\b|"
                r"(?:正在生成视频|视频生成中|视频正在渲染|正在渲染视频)",
                text, re.I):
            return True
        return bool(re.search(
            r"\.(?:webp|png|jpe?g|mp4|webm)|imagine_media|deliverable|"
            r"generated\s+.*image|verified\s+generated|artifact|"
            r"^(?:已(?:经)?(?:成功)?生成|生成好了|生成完毕|已完成|做好了)(?:[，。！\s]|$)|"
            r"(?:视频|影片|短片|图片|图像)[^。！？!?\n]{0,40}"
            r"(?:已(?:经)?(?:成功)?生成|生成(?:成功|好了|完毕|完成)|已(?:经)?完成|做好了)|"
            r"(?:已(?:经)?(?:成功)?生成|生成好了|生成完毕|已完成|做好了)"
            r"[^。！？!?\n]{0,32}(?:视频|影片|短片|图片|图像)|"
            r"\b(?:video|clip|image|picture|animation)\b[^.\n]{0,60}"
            r"\b(?:generated|created|rendered|completed|ready)\b|"
            r"\b(?:generated|created|rendered|completed)\b[^.\n]{0,32}"
            r"\b(?:video|clip|image|picture|animation)\b|"
            r"^\s*(?:(?:em|mình|tôi)\s+)?đã\s+tạo\b[^.!?\n]{0,48}\b(?:ảnh|video)\b|"
            r"^\s*(?:ảnh|video)\b[^.!?\n]{0,32}\bđã (?:được tạo|tạo xong|sẵn sàng)\b", text, re.I))

    @classmethod
    def _media_refusal_text(cls, text: str, expect: str) -> str:
        """Return only an explicit media refusal line, never an arbitrary page tail."""
        if not text:
            return ""
        patterns = [
            r"^(?:没生成成|视频没生成成功|视频未生成成功|视频生成失败)[^\n]{0,240}"
            r"(?:国家|地区|country|region)[^\n]{0,160}(?:不支持|不可用|无法|not available|unavailable|not supported)",
            r"^(?:could not|couldn't|cannot|can't|unable to)[^\n]{0,120}video[^\n]{0,160}"
            r"(?:country|region|not available|unavailable|not supported)",
        ] if expect == "video" else [
            r"^(?:图片没生成成功|图片未生成成功|图片生成失败|无法生成图片)",
            r"^(?:could not|couldn't|cannot|can't|unable to)[^\n]{0,120}image",
        ]
        for line in reversed((text or "").splitlines()):
            clean = cls._clean_model_text(line)
            if clean and (cls._media_reply_code(clean, expect) == "MUSE_VIDEO_UNAVAILABLE"
                          or any(re.search(pattern, clean, re.I) for pattern in patterns)):
                return clean
        return ""

    # ---------------- 取字节 ----------------
    _EXTRACT_JS = r"""
    (async function(src, expect){
      try{
        var u = src;
        if(!u) return JSON.stringify({ok:false,err:'no-media-src'});
        var r = await fetch(u);
        if(!r.ok) return JSON.stringify({ok:false,err:'media-http-'+r.status});
        var b = await r.blob();
        var ab = await b.arrayBuffer();
        var bytes = new Uint8Array(ab);
        var s = '';
        for(var i=0; i<bytes.length; i+=65536){
          s += String.fromCharCode.apply(null, bytes.subarray(i, i+65536));
        }
        return JSON.stringify({ok:true, mime:b.type||'', size:b.size, url:u, b64:btoa(s)});
      }catch(e){
        return JSON.stringify({ok:false, err:String(e)});
      }
    })(%s, %s)
    """

    # ---------------- 文本 / 代码对话 ----------------
    _AGENT_TEXT_JS = (
        "(function(){"
        "var bs=[].slice.call(document.querySelectorAll("
        "'div[class*=\"hatch-chat-groupable-bubble\"]'));"
        "for(var i=bs.length-1;i>=0;i--){"
        "var cs=bs[i].className||'';"
        "if(/hatch-agent-bubble-bg/.test(cs))return bs[i].innerText||'';}"
        "return '';})()"
    )
    _USER_COUNT_JS = (
        "(function(){"
        "var bs=[].slice.call(document.querySelectorAll("
        "'div[class*=\"hatch-chat-groupable-bubble\"]'));"
        "var n=0;for(var i=0;i<bs.length;i++){"
        "if(/chat-user-bubble/.test(bs[i].className||''))n++;}"
        "return String(n);})()"
    )
    _AGENT_COUNT_JS = (
        "(function(){"
        "var bs=[].slice.call(document.querySelectorAll("
        "'div[class*=\"hatch-chat-groupable-bubble\"]'));"
        "var n=0;for(var i=0;i<bs.length;i++){"
        "if(/hatch-agent-bubble-bg/.test(bs[i].className||''))n++;}"
        "return String(n);})()"
    )
    _POLL_CHAT_JS = (
        "(function(){"
        "var els=[...document.querySelectorAll('*')].filter(function(e){"
        "var s=getComputedStyle(e);"
        "return (s.overflowY==='auto'||s.overflowY==='scroll')&&e.scrollHeight>e.clientHeight+100;});"
        "els.sort(function(a,b){return b.scrollHeight-a.scrollHeight;});"
        "if(els[0])els[0].scrollTop=els[0].scrollHeight;"
        "var scope=document.querySelector('main,[class*=\"chat-scroll\"],[class*=\"hatch-chat-scroll\"]')||document.body;"
        "var bs=[].slice.call(scope.querySelectorAll('div[class*=\"hatch-chat-groupable-bubble\"]'))"
        ".filter(function(b){return /hatch-agent-bubble-bg/.test(b.className||'');});"
        "var nonEmpty=bs.filter(function(b){return ((b.innerText||'').trim().length)>0;});"
        "var txt=nonEmpty.length?(nonEmpty[nonEmpty.length-1].innerText||'').trim():'';"
        "var stop=!!(document.querySelector('[data-testid=\"hatch-composer-stop-button\"]')"
        "||document.querySelector('button[aria-label*=\"Stop\" i]')"
        "||document.querySelector('button[aria-label*=\"停止\"]'));"
        "return JSON.stringify({cnt:nonEmpty.length,total:bs.length,txt:txt,stop:stop});})()"
    )

    def _agent_text(self) -> str:
        """最后一个助手气泡的文本（取不到就返回空串）。"""
        try:
            return (self.page.js(self._AGENT_TEXT_JS) or "").strip()
        except Exception:  # noqa: BLE001
            return ""

    def _agent_count(self) -> int:
        try:
            return int(self.page.js(self._AGENT_COUNT_JS) or 0)
        except Exception:  # noqa: BLE001
            return 0

    def _user_count(self) -> int:
        try:
            return int(self.page.js(self._USER_COUNT_JS) or 0)
        except Exception:  # noqa: BLE001
            return 0

    def _poll_chat(self) -> tuple[int, str, bool]:
        try:
            raw = self.page.js(self._POLL_CHAT_JS)
            if raw:
                d = json.loads(raw)
                return int(d.get("cnt") or 0), (d.get("txt") or "").strip(), bool(d.get("stop"))
        except Exception:
            pass
        return 0, "", False

    def chat_stream(self, cookies: dict, prompt: str, expires: dict | None = None,
                    timeout: int | None = None, account_id: str | None = None,
                    stop_event=None, before_submit=None):
        """发一条消息，流式 yield 增量文本。"""
        timeout = int(timeout or getattr(self.cfg, "chat_timeout", 300))
        self.ensure_page(cookies, expires, account_id=account_id)
        self.reset_thread(for_chat=True)
        self._ensure_clean_composer(cookies, expires, account_id)
        base_agent, base_text, _ = self._poll_chat()
        try:
            delivery = self._send(prompt, **({"before_submit": before_submit} if before_submit else {}))
        except HTTPException:
            raise
        except Exception as exc:
            raise MusePostSendError("Mất kết nối khi gửi tin nhắn Muse. Yêu cầu không được gửi lại tự động.") from exc
        if delivery not in ("clicked", "enter-sent"):
            raise MusePostSendError("Không xác minh được Muse đã gửi tin nhắn. Yêu cầu không được gửi lại tự động.")

        t_sent = time.time()
        deadline = t_sent + timeout
        first_token_deadline = min(deadline, t_sent + 40.0)
        sent, last, stable = "", None, 0
        got_first = False

        # 1. 等待助手生成并开始吐字（高频 60ms 采样，捕获到首批增量文字瞬间 yield 出去）
        while time.time() < first_token_deadline:
            if stop_event is not None and stop_event.is_set():
                return
            time.sleep(0.06)
            cnt, cur, has_stop = self._poll_chat()
            if not cur or (cnt <= base_agent and cur == base_text):
                if time.time() - t_sent > 14.0:
                    try:
                        tail = self.page.js("document.body.innerText.slice(-500)") or ""
                    except Exception:
                        tail = ""
                    if "Still sending" in tail or "Connecting..." in tail:
                        raise MusePostSendError("云端 VM 连接超时 (Still sending)")
                continue

            delta = cur[len(sent):] if cur.startswith(sent) else cur
            if delta:
                sent = cur
                yield delta
                last = cur
                got_first = True
                break

        if not got_first:
            raise MusePostSendError("等待助手首字响应超时")

        # 2. 持续捕获增量文本
        while time.time() < deadline:
            if stop_event is not None and stop_event.is_set():
                return
            time.sleep(0.06)
            cnt, cur, has_stop = self._poll_chat()
            if not cur:
                continue

            if cur != last:
                delta = cur[len(sent):] if cur.startswith(sent) else cur
                if delta:
                    sent = cur
                    yield delta
                last, stable = cur, 0
            else:
                stable += 1
                # Stop 按钮消失说明前端生成彻底结束，连续 3 次（约 0.18s）无新文本即正常退出
                if not has_stop and stable >= 3:
                    return

        raise MusePostSendError("等待助手回复超时")

    def chat(self, cookies: dict, prompt: str, expires: dict | None = None,
             timeout: int | None = None, account_id: str | None = None) -> str:
        """发一条消息，返回完整回复文本（非流式）。"""
        out = ""
        for chunk in self.chat_stream(cookies, prompt, expires, timeout, account_id=account_id):
            out += chunk
        return out

    def extract_bytes(self, src: str, expect: str = "image", retries: int = 4):
        last = "未知"
        for _ in range(retries):
            raw = self.page.js(self._EXTRACT_JS % (json.dumps(src), json.dumps(expect)),
                               await_promise=True, timeout=600)
            try:
                info = json.loads(raw) if isinstance(raw, str) else raw
            except Exception:  # noqa: BLE001
                info = {"ok": False, "err": f"解析失败 {str(raw)[:150]}"}
            if info.get("ok"):
                return base64.b64decode(info["b64"]), info.get("mime", ""), info.get("url", "")
            last = info.get("err", "未知")
            time.sleep(2)
        raise MuseGenerationError(f"未能取回生成结果: {last}")

    # ---------------- 下载兜底 ----------------
    def _download_fallback(self, src: str, timeout: int = 180) -> str | None:
        directory = self.download_dir
        before = set(os.listdir(directory))
        # ponytail: fail closed when the selected result has no local download;
        # never click an unrelated/global button that can return the upload.
        clicked = self.page.js("""(function(src){
            var media=[...document.querySelectorAll('img,video')]
                .find(m=>(m.currentSrc||m.src||'')===src);
            var node=media && media.closest('[data-testid^="hatch-chat-attachment-presentation-"]');
            if(!node) return 'none';
            node=node.closest('[class*="group/widget-presentation"]')||node;
            var b=[...node.querySelectorAll('button,[role=button]')]
                .find(x=>/下载|保存|download/i.test(x.getAttribute('aria-label')||''));
            if(!b) return 'none';
            b.click();return 'ok';
        })(%s)""" % json.dumps(src))
        if clicked == "none":
            return None
        deadline = time.time() + timeout
        while time.time() < deadline:
            time.sleep(1.5)
            new = [f for f in (set(os.listdir(directory)) - before)
                   if not f.endswith(".crdownload")]
            if new:
                p = os.path.join(directory, max(
                    new, key=lambda f: os.path.getmtime(os.path.join(directory, f))))
                if os.path.getsize(p) > 0:
                    return p
        return None

    def _normalize_image(self, img: str, *, public_only: bool = False) -> tuple[str, str]:
        """Normalize one reference file (image/video/audio/document) and enforce
        source, MIME, size and video-duration policy."""
        if not img:
            return "", "image/png"
        img = str(img).strip()

        def checked(data: bytes, mime: str, fallback: str = "image/png",
                    name: str = "") -> tuple[str, str]:
            mime = (mime or "").split(";", 1)[0].strip().lower()
            mime = _MIME_ALIASES.get(mime, mime)
            if mime in _GENERIC_MIMES:
                mime = (_sniff_mime(data)
                        or _MIME_ALIASES.get(mimetypes.guess_type(name)[0] or "",
                                             mimetypes.guess_type(name)[0] or "")
                        or "")
            if mime not in REFERENCE_MIME_EXT:
                raise MuseGenerationError(
                    f"参考文件类型不受支持（{mime or 'unknown'}）；"
                    "支持图片、视频(mp4/mov/webm/3gp)、音频(mp3/wav/m4a/ogg/flac/aac/opus)与 PDF/Word")
            if len(data) > MAX_REFERENCE_IMAGE_BYTES:
                raise MuseGenerationError(
                    f"单个参考素材超过 {MAX_REFERENCE_IMAGE_BYTES // _MIB} MiB 限制")
            if mime.startswith("video/"):
                seconds = _webm_duration(data) if mime == "video/webm" else _mp4_duration(data)
                if seconds is None or not math.isfinite(seconds) or seconds <= 0:
                    raise MuseGenerationError("无法确认参考视频时长，请提供带有效时长信息的 MP4/MOV/WebM/3GP 文件")
                if seconds > MAX_REFERENCE_VIDEO_SECONDS:
                    raise MuseGenerationError(
                        f"参考视频时长 {seconds:.0f} 秒，超过 {MAX_REFERENCE_VIDEO_SECONDS} 秒限制")
            return base64.b64encode(data).decode("ascii"), mime

        if img.startswith("data:"):
            head, sep, payload = img.partition(",")
            if not sep:
                raise MuseGenerationError("参考图 Data URL 格式无效")
            mime = head[5:].split(";", 1)[0]
            try:
                data = (base64.b64decode(payload.strip(), validate=True)
                        if ";base64" in head.lower()
                        else urllib.parse.unquote_to_bytes(payload))
            except (binascii.Error, ValueError) as exc:
                raise MuseGenerationError("参考图 Data URL 编码无效") from exc
            return checked(data, mime)

        if img.startswith(("http://", "https://")):
            try:
                req = urllib.request.Request(img, headers={"User-Agent": "Mozilla/5.0"})
                response = (urllib.request.urlopen(req, timeout=20)
                            if not public_only and self.cfg.ref_image_private_fetch
                            else _open_public_ref_image(img))
                with response as resp:
                    declared = resp.headers.get("Content-Type")
                    mime = resp.headers.get_content_type() if declared else ""
                    data = resp.read(MAX_REFERENCE_IMAGE_BYTES + 1)
                return checked(data, mime, name=urllib.parse.urlsplit(img).path)
            except (RefImageSafetyError, MuseGenerationError):
                raise
            except Exception as exc:
                raise MuseGenerationError(
                    f"下载远程参考图失败: {type(exc).__name__}") from exc

        # Raw Base64 contains no server-side path and remains safe in restricted mode.
        try:
            return checked(base64.b64decode(img, validate=True), "")
        except (binascii.Error, ValueError):
            pass

        if public_only or not self.cfg.ref_image_local_files:
            raise RefImageSafetyError(
                "参考图本地路径被拒绝；如确需读取服务器文件，请显式设置 "
                "MUSE2API_REF_IMAGE_LOCAL_FILES=1")
        if os.path.isfile(img):
            try:
                if os.path.getsize(img) > MAX_REFERENCE_IMAGE_BYTES:
                    raise MuseGenerationError(
                        f"单个参考素材超过 {MAX_REFERENCE_IMAGE_BYTES // _MIB} MiB 限制")
                with open(img, "rb") as f:
                    return checked(f.read(MAX_REFERENCE_IMAGE_BYTES + 1),
                                   mimetypes.guess_type(img)[0] or "", name=img)
            except MuseGenerationError:
                raise
            except Exception as exc:
                raise MuseGenerationError(
                    f"读取本地参考图失败: {type(exc).__name__}") from exc
        raise MuseGenerationError("参考图必须是 URL、Data URL、本地图片或有效 Base64")

    _REMOVE_ATTACHMENT_LABEL = (
        r"remove\s+(?:(?:an?|the)\s+)?(?:attachment|file|image|video|audio)|移除附件|删除附件|"
        r"(?:xóa|xoá|gỡ|bỏ|loại bỏ)\s+(?:tệp(?:\s+đính kèm)?|tập tin|ảnh|video|âm thanh|đính kèm)"
    )

    def _ensure_clean_composer(self, cookies, expires, account_id):
        try:
            self._clear_attachments()
        except MuseGenerationError:
            log.info("Ô nhập Muse chưa sạch. Đang mở phiên trình duyệt mới trước khi gửi.")
            self._close_page()
            self.ensure_page(cookies, expires, account_id=account_id)
            self._clear_attachments()

    def _clear_attachments(self):
        """Clear and verify the current composer before preparing new media."""
        try:
            self.page.js(self._CLEAR_COMPOSER_JS)
            deadline = time.monotonic() + 3
            empty_before = False
            while time.monotonic() < deadline:
                empty = self.page.js(self._COMPOSER_EMPTY_JS) is True
                if empty and empty_before:
                    return
                empty_before = empty
                time.sleep(0.15)
        except Exception as exc:
            raise MuseGenerationError(
                "Không kiểm tra được ô nhập Muse. Đã dừng trước khi gửi yêu cầu.") from exc
        raise MuseGenerationError(
            "Ô nhập Muse vẫn còn văn bản hoặc tệp đính kèm cũ, hoặc chưa sẵn sàng. "
            "Đã dừng trước khi gửi yêu cầu mới.")

    # 新版 muse 页面已没有 hatch-composer-placeholder-overlay，也不包 <form>：
    # 输入框所在容器是 textarea 往上第二层，附件的「Remove attachment」按钮在那里。
    # 旧结构（overlay / form）优先，新结构从 textarea 逐级向上找最近的一层。
    _COMPOSER_ROOTS_JS = """
        const bubble = '[class*=chat-user-bubble], [class*="group/msg"], [class*=hatch-chat-groupable-bubble]';
        function __composerRoots(){
            var ta = """ + _COMPOSER_FIELD_JS + """;
            if (!ta) return [];
            var ov = document.querySelector('[data-testid="hatch-composer-placeholder-overlay"]');
            var legacy = ov ? (ov.closest('form') || ov.parentElement?.parentElement?.parentElement) : null;
            if (legacy?.contains(ta)) return [legacy];
            var form = ta.closest('form');
            if (form) return [form];
            var out = [], el = ta.parentElement;
            for (var i = 0; i < 4 && el && el !== document.body; i++) { out.push(el); el = el.parentElement; }
            return out;
        }
    """

    _FILE_INPUT_JS = "(function(){" + _COMPOSER_ROOTS_JS + """
        var inputs = Array.from(document.querySelectorAll('input[type="file"]'));
        var roots = __composerRoots();
        for (var r of roots) {
            var hit = inputs.find(function(x){ return r.contains(x) && !x.disabled && !x.closest(bubble); });
            if (hit) return hit;
        }
        return null;
    })()"""

    _COMPOSER_ATTACHMENTS_JS = _COMPOSER_ROOTS_JS + rf"""
        const removeLabel = /{_REMOVE_ATTACHMENT_LABEL}/iu;
        const attachmentCard = '[data-testid="hatch-composer-attachment"],'
            + '[data-testid^="hatch-composer-attachment-"],[data-testid*="attachment-preview"]';
        function currentAttachments() {{
            for (const root of __composerRoots()) {{
                const buttons = [...root.querySelectorAll('button[aria-label],button[title]')].filter(button =>
                    !button.closest(bubble) && [button.getAttribute('aria-label'), button.title]
                        .some(label => removeLabel.test(label || '')));
                if (buttons.length) return buttons;
            }}
            return [];
        }}

        function attachmentPreviews(requireReady = true) {{
            for (const root of __composerRoots()) {{
                const previews = [...root.querySelectorAll('img,video')].filter(node => {{
                    if (node.closest(bubble) || !node.getClientRects().length) return false;
                    if (requireReady && node.closest('[aria-busy="true"],[data-uploading="true"]')) return false;
                    const src = node.currentSrc || node.getAttribute('src') || '';
                    const inAttachment = node.closest(attachmentCard);
                    if (!inAttachment && !/^(blob:|data:image\/)/i.test(src)) return false;
                    return !requireReady || (node.tagName === 'IMG' ? node.complete && node.naturalWidth > 0 : node.readyState >= 1);
                }});
                if (previews.length) return new Set(previews.map(node =>
                    node.closest(attachmentCard) || node
                )).size;
            }}
            return 0;
        }}
    """

    _ATTACHED_COUNT_JS = ("(() => {" + _COMPOSER_ATTACHMENTS_JS
                          + """const settled = currentAttachments().filter(button =>
                               !button.closest('[aria-busy="true"],[data-uploading="true"]'));
                               return Math.max(settled.length, attachmentPreviews());})()""")

    _CLEAR_COMPOSER_JS = "(() => {" + _COMPOSER_ATTACHMENTS_JS + """
        const textarea = """ + _COMPOSER_FIELD_JS + """;
        if (!textarea) return;
        if (textarea.value) {
            const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
            setter.call(textarea, '');
            textarea.dispatchEvent(new Event('input', {bubbles: true}));
            textarea.dispatchEvent(new Event('change', {bubbles: true}));
        }
        currentAttachments().forEach(button => button.click());
        for (const root of __composerRoots()) {
            for (const input of root.querySelectorAll('input[type=file]')) {
                if (!input.closest(bubble) && input.files?.length) input.value = '';
            }
        }
    })()"""

    _COMPOSER_EMPTY_JS = "(() => {" + _COMPOSER_ATTACHMENTS_JS + """
        const textarea = """ + _COMPOSER_FIELD_JS + """;
        const roots = __composerRoots();
        return Boolean(textarea && !textarea.value && !currentAttachments().length && !attachmentPreviews(false)
            && !roots.some(root => [...root.querySelectorAll(
                'input[type=file], ' + attachmentCard
            )].some(node => !node.closest(bubble) && (node.matches('input') ? node.files?.length
                : node.getClientRects().length))));
    })()"""

    def _set_input_files(self, paths: list[str]):
        """用 CDP 直接把磁盘文件交给上传控件（大视频不再经 base64 注入页面）。"""
        res = self.page.send("Runtime.evaluate", {
            "expression": self._FILE_INPUT_JS, "returnByValue": False})
        object_id = (res.get("result", {}).get("result", {}) or {}).get("objectId")
        if not object_id:
            raise MuseGenerationError("Không tìm thấy ô tải tệp của Muse. Đã dừng trước khi gửi yêu cầu tạo nội dung.")
        self.page.send("DOM.setFileInputFiles",
                       {"files": paths, "objectId": object_id}, timeout=60)

    def _attach_images(self, image_data: list[str], *, task_deadline: float = float("inf")) -> dict | None:
        """逐个附加参考素材（图片/视频/音频/文档），并确认全部进入输入框。

        返回 {"dir": 临时目录, "hashes": 素材 sha256 集合}；调用方在生成结束后
        删除临时目录（Chromium 在发送时才读取文件内容），并用 hashes 防止把
        刚上传的素材当成生成结果交付。
        """
        if len(image_data) > MAX_REFERENCE_IMAGES:
            raise MuseGenerationError(f"参考素材最多 {MAX_REFERENCE_IMAGES} 个")
        files = []
        total_bytes = 0
        for index, value in enumerate(image_data):
            if not value:
                continue
            b64, mime = self._normalize_image(value)
            if not b64:
                raise MuseGenerationError(f"第 {index + 1} 个参考素材读取失败，已停止生成")
            try:
                data = base64.b64decode(b64, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise MuseGenerationError(f"第 {index + 1} 个参考素材编码无效") from exc
            total_bytes += len(data)
            if total_bytes > MAX_REFERENCE_TOTAL_BYTES:
                raise MuseGenerationError(
                    f"参考素材总大小超过 {MAX_REFERENCE_TOTAL_BYTES // _MIB} MiB 限制")
            files.append((index + 1, data, mime))
        if not files:
            return None

        self._clear_attachments()
        # Snap Chromium cannot read the host's /tmp; profile_dir is shared with it.
        os.makedirs(self.cfg.profile_dir, exist_ok=True)
        upload_dir = tempfile.mkdtemp(prefix="muse2api-refs-", dir=self.cfg.profile_dir)
        hashes = set()
        try:
            upload_budget = 30 + 5 * max(0, len(files) - MAX_VIDEO_REFERENCES)
            deadline = min(task_deadline, time.monotonic() + upload_budget)
            for expected, (index, data, mime) in enumerate(files, 1):
                if time.monotonic() >= deadline:
                    raise MuseReferenceUploadError(len(files), expected - 1)
                path = os.path.join(
                    upload_dir, f"reference_{index}{REFERENCE_MIME_EXT.get(mime, '.bin')}")
                with open(path, "wb") as f:
                    f.write(data)
                hashes.add(hashlib.sha256(data).hexdigest())
                try:
                    self._set_input_files([path])
                except MuseGenerationError:
                    raise
                except Exception as exc:
                    raise MuseGenerationError(
                        f"Không đưa được tệp tham chiếu số {expected} vào ô tải lên của Muse. "
                        "Đã dừng trước khi gửi yêu cầu tạo nội dung.") from exc

                # Allow the composer to confirm this file before reusing the input.
                confirmed = 0
                while time.monotonic() < deadline:
                    confirmed = int(self.page.js(self._ATTACHED_COUNT_JS) or 0)
                    if confirmed == expected:
                        break
                    time.sleep(0.3)
                else:
                    log.warning(
                        "Muse chưa xác nhận tệp tham chiếu: %s/%s; lần tải tệp số %s.",
                        confirmed, len(files), expected)
                    raise MuseReferenceUploadError(len(files), confirmed)
            time.sleep(0.5)
            return {"dir": upload_dir, "hashes": hashes}
        except Exception:
            shutil.rmtree(upload_dir, ignore_errors=True)
            raise

    def _attach_image(self, image_data: str):
        """Backward-compatible single-reference wrapper."""
        self._attach_images([image_data])
    # ---------------- 主流程 ----------------
    def generate(self, cookies: dict, prompt: str, expect: str = "image",
                 timeout: int = 240, expires: dict | None = None, account_id: str | None = None,
                 on_progress=None, reference_image: str | None = None,
                 reference_images: list[str] | None = None,
                 stop_event=None, before_submit=None) -> dict:
        deadline = time.monotonic() + timeout
        self.ensure_page(cookies, expires, account_id=account_id)
        self.reset_thread(for_chat=False)
        self._ensure_clean_composer(cookies, expires, account_id)
        remaining = deadline - time.monotonic()
        try:
            composer_ready = remaining > 0 and self._wait_ws_ready(self.page, timeout=min(8, remaining))
        except (CDPError, OSError, WebSocketException) as exc:
            raise MusePageUnavailable("Chrome mất kết nối trước khi gửi yêu cầu trên Muse.") from exc
        if not composer_ready:
            self._muse_page_not_ready(self.page, getattr(self._ensure_local(), "proxy_config", None))
        self._scroll_bottom()
        refs = list(reference_images or ([] if not reference_image else [reference_image]))
        if before_submit:
            before_submit()
        upload = self._attach_images(refs, task_deadline=deadline) if refs else None
        try:
            return self._generate_attached(prompt, expect, deadline, on_progress,
                                           stop_event, (upload or {}).get("hashes") or set(),
                                           expected_references=len(refs),
                                           **({"before_submit": before_submit} if before_submit else {}))
        finally:
            if upload:
                shutil.rmtree(upload["dir"], ignore_errors=True)

    def _generate_attached(self, prompt: str, expect: str, deadline: float,
                           on_progress, stop_event, upload_hashes: set, *, expected_references=None,
                           before_submit=None) -> dict:
        atts_before = self.attachments()
        baseline_sources = {a.get(k) for a in atts_before for k in ("src", "vSrc", "iSrc") if a.get(k)}
        base = atts_before[-1] if atts_before else {}
        baseline_src = base.get("src") or ""
        base_agent_cnt = self._agent_count()
        if time.monotonic() >= deadline:
            raise MuseGenerationError("任务准备超时，已停止发送")
        try:
            send_options = ({"expected_references": expected_references, "deadline": deadline}
                            if expected_references is not None else {})
            if before_submit:
                send_options["before_submit"] = before_submit
            if self._send(prompt, **send_options) not in ("clicked", "enter-sent"):
                raise MusePostSendError("Chưa xác nhận gửi prompt. Yêu cầu không được gửi lại tự động.")
            return self._collect_generated_media(expect, deadline, on_progress, stop_event,
                                                 upload_hashes, baseline_sources, baseline_src,
                                                 base_agent_cnt, len(atts_before))
        except (HTTPException, MuseModelRefusalError, MusePostSendError, MusePageUnavailable, MuseReferenceUploadError):
            raise
        except Exception as exc:
            raise MusePostSendError(str(exc)) from exc

    def _collect_generated_media(self, expect, deadline, on_progress, stop_event, upload_hashes,
                                 baseline_sources, baseline_src, base_agent_cnt, baseline_count):
        os.makedirs(self.cfg.media_dir, exist_ok=True)
        # 页面若把刚上传的素材渲染成"结果"，按哈希识别出来并继续等待真正的成品
        while time.monotonic() < deadline:
            if stop_event is not None and stop_event.is_set():
                raise MuseGenerationError("任务已取消")
            att = self._wait_attachment(
                baseline_src, max(0, deadline - time.monotonic()), expect, on_progress=on_progress,
                base_agent_cnt=base_agent_cnt, base_att_cnt=baseline_count,
                stop_event=stop_event, baseline_sources=baseline_sources
            )
            if not att:
                self._debug_dump("no-attachment")
                raise MuseGenerationError("等待生成超时，未出现新的生成结果")

            data = mime = url = None
            selected_src = (att.get("vSrc") if expect == "video" else None) or att.get("src") or ""
            try:
                data, mime, url = self.extract_bytes(selected_src, expect=expect)
            except Exception:  # noqa: BLE001
                self._debug_dump("extract-fail")

            if data and hashlib.sha256(data).hexdigest() in upload_hashes:
                log.warning("Bỏ qua tệp tham chiếu trong kết quả, tiếp tục đợi tệp mới.")
                baseline_sources |= {att.get(k) for k in ("src", "vSrc", "iSrc") if att.get(k)}
                time.sleep(0.1)
                continue

            if data:
                ext = self._pick_ext(mime, url, expect)
                name = new_media_name(ext)
                kind = "video" if ext in (".mp4", ".webm", ".mov") else "image"
                if expect == "video" and kind != "video":
                    raise MuseGenerationError(f"期望生成视频，但提取成品类型为图片 ({ext})，拒绝以图片冒充视频交付")
                try:
                    dst, size = save_media(self.cfg.media_dir, name, data=data)
                except (OSError, ValueError) as exc:
                    raise MuseGenerationError(f"Không lưu được tệp vào kho media: {exc}") from exc
                return {"path": dst, "filename": name, "size": size, "ext": ext, "mime": mime,
                        "kind": kind,
                        "via": "blob", "attachment": att.get("tid"),
                        "w": att.get("w"), "h": att.get("h")}

            path = self._download_fallback(selected_src)
            if not path:
                raise MuseGenerationError("已生成但未能取回文件")
            with open(path, "rb") as f:
                digest = hashlib.sha256(f.read()).hexdigest()
            if digest in upload_hashes:
                os.remove(path)
                log.warning("下载到的文件是本次上传的参考素材，忽略并继续等待")
                baseline_sources |= {att.get(k) for k in ("src", "vSrc", "iSrc") if att.get(k)}
                time.sleep(0.1)
                continue
            ext = os.path.splitext(path)[1].lower() or ".bin"
            name = new_media_name(ext)
            kind = "video" if ext in (".mp4", ".webm", ".mov") else "image"
            if expect == "video" and kind != "video":
                raise MuseGenerationError(f"期望生成视频，但下载成品类型为图片 ({ext})，拒绝以图片冒充视频交付")
            try:
                dst, size = save_media(self.cfg.media_dir, name, source=path)
            except (OSError, ValueError) as exc:
                raise MuseGenerationError(f"Không lưu được tệp vào kho media: {exc}") from exc
            return {"path": dst, "filename": name, "size": size, "ext": ext, "mime": "",
                    "kind": kind,
                    "via": "download", "attachment": att.get("tid"),
                    "w": att.get("w"), "h": att.get("h")}
        raise MuseGenerationError("页面只返回了本次上传的参考素材，未出现新的生成结果")

    @staticmethod
    def _pick_ext(mime: str, url: str, expect: str) -> str:
        m = (mime or "").lower()
        for key, ext in (("mp4", ".mp4"), ("webm", ".webm"), ("png", ".png"),
                         ("jpeg", ".jpg"), ("jpg", ".jpg"), ("webp", ".webp"),
                         ("gif", ".gif")):
            if key in m:
                return ext
        for e in (".mp4", ".webm", ".png", ".jpg", ".webp"):
            if e in (url or "").lower():
                return e
        return ".mp4" if expect == "video" else ".png"

    def _debug_dump(self, tag: str):
        try:
            info = self.page.js(
                "JSON.stringify({atts:[...document.querySelectorAll('" + ATT_SEL + "')]"
                ".map(function(a){var m=a.querySelector('img,video');return {"
                "tid:a.getAttribute('data-testid'),"
                "src:m?(m.currentSrc||m.src||'').slice(0,60):''};}),"
                "buttons:[...document.querySelectorAll('button,[role=button]')]"
                ".filter(b=>b.offsetParent!==null)"
                ".map(b=>b.getAttribute('aria-label')||b.innerText.trim().slice(0,20))"
                ".filter(Boolean).slice(-40),"
                "tail:document.body.innerText.slice(-500)})")
            with open(os.path.join(self.cfg.data_dir, f"debug-{tag}.json"), "w",
                      encoding="utf-8") as f:
                f.write(str(info))
        except Exception:  # noqa: BLE001
            pass
