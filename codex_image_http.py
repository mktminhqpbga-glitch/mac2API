"""Codex Images HTTP adapter using an *existing* local Codex CLI OAuth login.

No browser, API key, sidecar, token copying or automatic POST retry. The
Codex Images surface is a private, unversioned backend and may change.
"""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import stat
import threading
import time
import uuid

from fastapi import HTTPException
import httpx

from web_providers import WebProviderError, decode_web_image


IMAGE_URL = "https://chatgpt.com/backend-api/codex/images/generations"
MAX_BODY_BYTES = 29 * 1024 * 1024
MAX_AUTH_BYTES = 128 * 1024


def _claim(token: str) -> dict:
    """Decode an *unverified* JWT for shape/expiry checks, NOT identity proof.

    Authentication comes from Codex's owner-only local store and upstream.
    """
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return {}
        encoded = parts[1]
        return json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
    except (ValueError, UnicodeError, TypeError):
        return {}


def _failure(status: int, *, submitted: bool) -> HTTPException:
    if status in (401, 403):
        return HTTPException(503, {"code": "CODEX_IMAGE_AUTH_DENIED",
                                   "message": "Codex từ chối phiên hoặc chưa cấp quyền tạo ảnh. Không gửi lại."})
    if status == 429:
        return HTTPException(429, {"code": "CODEX_IMAGE_RATE_LIMIT",
                                   "message": "Codex giới hạn yêu cầu hoặc hạn mức tạo ảnh."})
    if status in (400, 404, 405, 422, 501):
        return HTTPException(503, {"code": "CODEX_IMAGE_PROTOCOL_UNSUPPORTED",
                                   "message": "Endpoint tạo ảnh Codex hiện không hỗ trợ yêu cầu. Không thử đường khác tự động."})
    return HTTPException(502, {"code": "DELIVERY_UNKNOWN" if submitted else "CODEX_IMAGE_UNAVAILABLE",
                               "message": "Chưa xác định kết quả Codex. Không tự gửi lại tác vụ tạo ảnh."})


class CodexImageHTTP:
    account_id = "chatgpt-codex:image"
    provider = "chatgpt"
    label = "ChatGPT Codex OAuth — Ảnh HTTP (không Chrome)"
    image_model = "gpt-image-2"

    def __init__(self, *, auth_file: Path | str | None = None):
        codex_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        self.auth_file = Path(auth_file) if auth_file else codex_home / "auth.json"
        self._generation_lock = threading.Lock()

    def _credentials(self):
        try:
            info = self.auth_file.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_size > MAX_AUTH_BYTES or
                    info.st_uid != os.geteuid() or info.st_mode & 0o077):
                return None
            # The Codex CLI is the owner of auth.json, and may atomically
            # replace it during refresh. Always reread, never overwrite it.
            data = json.loads(self.auth_file.read_text(encoding="utf-8"))
            if data.get("auth_mode") != "chatgpt":
                return None
            tokens = data.get("tokens") or {}
            bearer = tokens.get("access_token")
            account = tokens.get("account_id")
            if not isinstance(bearer, str) or not isinstance(account, str) or not account:
                return None
            claims = _claim(bearer)
            oauth = claims.get("https://api.openai.com/auth") or {}
            # Require Codex's existing OAuth client/token shape, not an OSS
            # token meant for the separate api.openai.com Responses grant.
            if (not isinstance(oauth, dict) or oauth.get("chatgpt_account_id") != account
                    or not str(claims.get("client_id") or "").startswith("app_")
                    or int(claims.get("exp") or 0) <= time.time() + 60):
                return None
            return {"access_token": bearer, "account_id": account,
                    "plan_type": str(oauth.get("chatgpt_plan_type") or ""),
                    "expires_at": int(claims["exp"])}
        except (OSError, ValueError, TypeError, AttributeError, UnicodeError):
            return None

    def status(self):
        credentials = self._credentials()
        return {"configured": credentials is not None,
                "ready": credentials is not None,
                "image_ready": credentials is not None,
                "account_id": self.account_id, "source": "codex_cli",
                "image_model": self.image_model,
                "plan_type": credentials["plan_type"] if credentials else "",
                "expires_at": credentials["expires_at"] if credentials else None,
                "verified_live_image": False,
                "requires_chrome": False,
                "requires_api_key": False,
                "message": ("Đã có phiên Codex CLI hợp lệ tại máy; chưa thử quyền tạo ảnh thực tế."
                            if credentials else "Chưa có phiên Codex CLI hợp lệ; cần đăng nhập hoặc gia hạn Codex.")}

    def image(self, prompt, timeout, *, before_send):
        credentials = self._credentials()
        if credentials is None:
            raise HTTPException(503, {"code": "CODEX_IMAGE_LOGIN_REQUIRED",
                                      "message": "Chưa có phiên ChatGPT Codex còn hạn; không gửi tạo ảnh."})
        if not isinstance(prompt, str) or not prompt.strip():
            raise HTTPException(400, "Hãy nhập mô tả ảnh.")
        if not self._generation_lock.acquire(blocking=False):
            raise HTTPException(429, {"code": "CODEX_IMAGE_BUSY",
                                      "message": "Một lệnh Codex tạo ảnh đang xử lý; không gửi trùng."})
        try:
            before_send()
            headers = {"Authorization": "Bearer " + credentials["access_token"],
                       "ChatGPT-Account-Id": credentials["account_id"],
                       "Content-Type": "application/json", "Accept": "application/json",
                       "User-Agent": "mac2API/1.0 (Codex Images)",
                       "originator": "mac2api",
                       "x-codex-image-turn-id": str(uuid.uuid4())}
            body = {"model": self.image_model, "prompt": prompt, "n": 1}
            try:
                duration = min(600.0, max(5.0, float(timeout)))
            except (ValueError, TypeError):
                duration = 240.0
            try:
                with httpx.Client(timeout=httpx.Timeout(duration, connect=min(15.0, duration)),
                                  trust_env=False, follow_redirects=False) as client:
                    with client.stream("POST", IMAGE_URL, headers=headers, json=body) as response:
                        if response.status_code != 200:
                            raise _failure(response.status_code, submitted=True)
                        length = 0
                        chunks = []
                        for chunk in response.iter_bytes():
                            length += len(chunk)
                            if length > MAX_BODY_BYTES:
                                raise _failure(502, submitted=True)
                            chunks.append(chunk)
            except HTTPException:
                raise
            except (httpx.HTTPError, OSError, TimeoutError):
                raise _failure(502, submitted=True) from None
            try:
                content = json.loads(b"".join(chunks))
                image_data = content.get("data")
                encoded = image_data[0].get("b64_json") if isinstance(image_data, list) and image_data and isinstance(image_data[0], dict) else None
                return decode_web_image(encoded)
            except (ValueError, UnicodeError, TypeError, KeyError, IndexError, AttributeError, WebProviderError):
                raise _failure(502, submitted=True) from None
        finally:
            self._generation_lock.release()
