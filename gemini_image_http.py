"""Browser-tab-free Gemini Web image transport using operator-consented cookies.

Uses maintained gemini-webapi (Google's *unofficial* Web RPC). No API key,
second browser profile, daemon or automatic replay. Every request requires
existing owner-only Gemini session cookies; the admin must opt in to importing
them. Google can change or block server-side image downloads at any time.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
from pathlib import Path
import stat
import tempfile
import threading
import time
from typing import Callable, Optional

from fastapi import HTTPException

from web_providers import MAX_IMAGE_BYTES


class GeminiImageHTTPError(HTTPException):
    def __init__(self, message: str, status: int = 503, code: str = "GEMINI_WEB_IMAGE_UNAVAILABLE"):
        super().__init__(status_code=status, detail={"code": code, "message": message})


def _sniff(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


class GeminiImageHTTP:
    provider = "gemini-web"
    account_id = "gemini-web:http-image"
    label = "Gemini Web HTTP — Ảnh không mở tab"
    image_model = "gemini-web-image"

    def __init__(self, data_dir, *, transport: Optional[Callable] = None):
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / "gemini-image-http.json"
        self._transport = transport
        self._lock = threading.Lock()

    def _credentials(self):
        try:
            info = self.path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077 or info.st_size > 24 * 1024):
                return None
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            psid = raw.get("psid")
            psidts = raw.get("psidts") or ""
            if isinstance(psid, str) and len(psid) >= 8 and isinstance(psidts, str):
                return {"psid": psid, "psidts": psidts}
        except (OSError, ValueError, AttributeError, TypeError):
            pass
        return None

    @staticmethod
    def _valid_cookie(value, *, required):
        return (isinstance(value, str) and (8 <= len(value) <= 8192 if required else len(value) <= 8192)
                and not any(ord(char) < 33 or ord(char) == 127 for char in value)
                and ";" not in value)

    def configure(self, psid, psidts=""):
        if not self._valid_cookie(psid, required=True) or not self._valid_cookie(psidts, required=False):
            raise GeminiImageHTTPError("Cookie Gemini không hợp lệ.", 400, "GEMINI_WEB_INVALID_COOKIE")
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path.parent.chmod(0o700)
        descriptor, path = tempfile.mkstemp(prefix=".gemini-image-", dir=self.path.parent)
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as writer:
                json.dump({"psid": psid, "psidts": psidts, "updated_at": int(time.time())},
                          writer, ensure_ascii=False)
                writer.flush()
                os.fsync(writer.fileno())
            os.replace(path, self.path)
        finally:
            if os.path.exists(path):
                os.unlink(path)
        return self.status()

    def disconnect(self):
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            raise GeminiImageHTTPError("Không thể xóa phiên Gemini đã lưu.") from None
        return self.status()

    def status(self):
        configured = self._credentials() is not None
        package = importlib.util.find_spec("gemini_webapi") is not None
        ready = self._transport is not None or (configured and package)
        return {"provider": self.provider, "mode": "http", "account_id": self.account_id,
                "label": self.label, "configured": configured, "ready": ready,
                "image_ready": ready, "browser_required": False, "requires_chrome": False,
                "requires_api_key": False, "model": self.image_model,
                "verified_live_image": False, "dependency_available": package,
                "reason": None if ready else ("session_not_configured" if not configured
                                               else "gemini_webapi_not_installed")}

    @staticmethod
    async def _request_image(psid, psidts, prompt, timeout):
        # Python-only RPC client; neither initializes Chrome nor creates tabs.
        from gemini_webapi import GeminiClient
        from gemini_webapi.types.image import GeneratedImage
        client = GeminiClient(psid, psidts or None,
                              proxy=os.getenv("MAC2API_GEMINI_IMAGE_PROXY") or None)
        try:
            await client.init(timeout=min(30, max(3, float(timeout))),
                              auto_close=False, auto_refresh=False, verbose=False)
            # This asks Gemini to GENERATE an image, not retrieve stock images.
            output = await client.generate_content("Hãy TẠO MỘT ẢNH MỚI theo mô tả sau. "
                                                   "Chỉ tạo ảnh, không trả lời bằng văn bản: " + prompt)
            images = [item for item in (getattr(output, "images", None) or [])
                      if isinstance(item, GeneratedImage)]
            if not images:
                raise GeminiImageHTTPError(
                    "Gemini đã trả lời nhưng không có ảnh được sinh mới; "
                    "có thể tài khoản hết hạn mức hoặc từ chối tạo ảnh.",
                    502, "GEMINI_WEB_IMAGE_MISSING")
            with tempfile.TemporaryDirectory(prefix="mac2api-gemini-image-") as folder:
                try:
                    saved = await images[0].save(path=folder, filename="gemini_result.png", verbose=False)
                except Exception:
                    # Google may return HTTP 403 on server-side media download
                    # even with valid cookies. Never open Chrome or resubmit.
                    raise GeminiImageHTTPError(
                        "Gemini đã tạo ảnh nhưng máy chủ không tải được tệp (có thể Google chặn HTTP). "
                        "Không gửi lại lệnh tự động.", 502, "GEMINI_WEB_IMAGE_DOWNLOAD_DENIED") from None
                path = Path(saved or "").resolve()
                if not path.is_relative_to(Path(folder).resolve()) or not path.is_file():
                    raise GeminiImageHTTPError("Không đọc được ảnh Gemini hợp lệ.", 502)
                if path.stat().st_size > MAX_IMAGE_BYTES:
                    raise GeminiImageHTTPError("Ảnh Gemini vượt giới hạn 20 MiB.", 502)
                return path.read_bytes(), ".png"
        finally:
            try:
                await client.close()
            except Exception:
                pass

    def image(self, prompt, timeout=120, before_send=None):
        if not isinstance(prompt, str) or not prompt.strip():
            raise GeminiImageHTTPError("Hãy nhập mô tả ảnh.", 400, "GEMINI_WEB_INVALID_PROMPT")
        if not isinstance(timeout, (int, float)) or not 0 < timeout <= 3600:
            raise GeminiImageHTTPError("Thời gian chờ không hợp lệ.", 400)
        credentials = None if self._transport else self._credentials()
        if self._transport is None and credentials is None:
            raise GeminiImageHTTPError("Chưa đồng bộ phiên Gemini Web HTTP. Không gửi yêu cầu.")
        if self._transport is None and importlib.util.find_spec("gemini_webapi") is None:
            raise GeminiImageHTTPError("Chưa cài thư viện Gemini Web HTTP.")
        if not self._lock.acquire(blocking=False):
            raise GeminiImageHTTPError("Một tác vụ ảnh Gemini đang xử lý; không gửi trùng.",
                                       429, "GEMINI_WEB_IMAGE_BUSY")
        try:
            if before_send is not None:
                before_send()
            try:
                if self._transport is not None:
                    data, ext = self._transport(prompt, timeout)
                else:
                    data, ext = asyncio.run(self._request_image(
                        credentials["psid"], credentials["psidts"], prompt, timeout))
            except HTTPException:
                raise
            except Exception:
                raise GeminiImageHTTPError(
                    "Không xác định được kết quả tác vụ Gemini; không tự gửi lại.",
                    502, "DELIVERY_UNKNOWN") from None
            if not isinstance(data, bytes) or len(data) > MAX_IMAGE_BYTES or not data:
                raise GeminiImageHTTPError("Gemini không trả ảnh hợp lệ.", 502)
            ext_detected = _sniff(data)
            if ext_detected is None:
                raise GeminiImageHTTPError("Gemini không trả ảnh PNG, JPEG hoặc WebP hợp lệ.", 502)
            return data, ext_detected
        finally:
            self._lock.release()
