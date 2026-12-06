"""In-process ChatGPT Web transport using vendored ChatGPT2API (AGPL-3.0-only).

Copyright (C) 2026 mac2API integration contributors.
Portions use yukkcat/chatgpt2api at caa25f4708c9d672e940d8b400a254fd0b01f0a3;
see third_party/chatgpt2api/LICENSE and NOTICE for required AGPL attribution.

No ChatGPT2API HTTP server, sidecar, new browser or automatic POST retry.
"""
from __future__ import annotations

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import sys
import threading
import time
from urllib.parse import parse_qs, urlsplit
import uuid

from fastapi import HTTPException
from fastapi.responses import JSONResponse, StreamingResponse

from web_providers import decode_web_image


VENDOR_ROOT = Path(__file__).resolve().parent / "third_party" / "chatgpt2api"
_EMBEDDED_LOCK = threading.Lock()
_EMBEDDED_API = None
_EMBEDDED_CONVERSATION = None
_WEB_LOGIN_SERVICE = None


def _load_upstream(data_dir):
    """Load the upstream transport only if the native Web mode is used.

    Upstream modules refer to services.* and utils.*; the vendored tree has its
    own isolated runtime storage and is never run as a second FastAPI service.
    """
    global _EMBEDDED_API, _EMBEDDED_CONVERSATION, _WEB_LOGIN_SERVICE
    with _EMBEDDED_LOCK:
        expected = str((Path(data_dir) / "chatgpt-web-embedded").resolve())
        active = os.environ.get("MAC2API_CHATGPT_WEB_VENDOR_DATA_DIR")
        if _EMBEDDED_API is not None:
            if active != expected:
                raise HTTPException(503, "Thư mục ChatGPT Web đã thay đổi sau khi khởi tạo.")
            return _EMBEDDED_API, _EMBEDDED_CONVERSATION, _WEB_LOGIN_SERVICE
        base = Path(expected)
        base.mkdir(parents=True, exist_ok=True, mode=0o700)
        base.chmod(0o700)
        os.environ["MAC2API_CHATGPT_WEB_VENDOR_DATA_DIR"] = expected
        if not (VENDOR_ROOT / "LICENSE").is_file():
            raise HTTPException(503, "Thiếu giấy phép hoặc mã nguồn ChatGPT2API tích hợp.")
        if str(VENDOR_ROOT) not in sys.path:
            sys.path.append(str(VENDOR_ROOT))
        try:
            from services.openai_backend_api import OpenAIBackendAPI
            from services.protocol import conversation
            from services.oauth_login_service import OAuthLoginService
        except Exception as exc:
            raise HTTPException(503, "Không nạp được bộ kết nối ChatGPT Web tích hợp.") from exc
        _EMBEDDED_API = OpenAIBackendAPI
        _EMBEDDED_CONVERSATION = conversation
        _WEB_LOGIN_SERVICE = OAuthLoginService()
        for sensitive in base.glob("*.db"):
            sensitive.chmod(0o600)
        return _EMBEDDED_API, _EMBEDDED_CONVERSATION, _WEB_LOGIN_SERVICE


def _error(*, submitted=False, status=502):
    if status == 429:
        return HTTPException(429, {"code": "CHATGPT_WEB_RATE_LIMIT",
                                   "message": "ChatGPT Web đang giới hạn yêu cầu."})
    if status in (401, 403):
        return HTTPException(503, {"code": "CHATGPT_WEB_LOGIN_REQUIRED",
                                   "message": "Phiên ChatGPT Web đã hết hạn hoặc cần xác minh lại."})
    return HTTPException(502, {"code": "DELIVERY_UNKNOWN" if submitted else "CHATGPT_WEB_UNAVAILABLE",
                               "message": "ChatGPT Web chưa xác nhận kết quả. Không tự gửi lại."})


def _upstream_error(exc, *, submitted=True):
    """Map upstream errors without showing token, cookie or response bodies."""
    try:
        status = int(getattr(exc, "status_code", 0) or 0)
    except (TypeError, ValueError):
        status = 0
    if status in (401, 403, 429):
        return _error(submitted=submitted, status=status)
    failure = getattr(exc, "failure", None)
    capability = str(getattr(failure, "capability", "") or "")
    if capability == "auth":
        return _error(submitted=submitted, status=401)
    if capability in {"quota", "rate_limit"}:
        return _error(submitted=submitted, status=429)
    return _error(submitted=submitted)


class ChatGPTWebOAuth:
    """PKCE OAuth from vendored ChatGPT2API. No token data in API responses."""

    def __init__(self, accounts, data_dir):
        self.accounts = accounts
        self.data_dir = data_dir
        self._lock = threading.RLock()
        self._pending = {}

    def start(self, email=""):
        _backend, _conversation, oauth = _load_upstream(self.data_dir)
        try:
            with self._lock:
                # There must be only one actionable authorization attempt per
                # mac2API service. Old tabs/links cannot complete a newer flow.
                # This only discards pending PKCE state, not saved accounts.
                for old_sid in self._pending:
                    oauth._sessions.pop(old_sid, None)
                self._pending.clear()
                flow = oauth.start(str(email or "")[:254])
                self._pending[flow["session_id"]] = time.time() + 600
        except Exception:
            raise HTTPException(503, "Không tạo được liên kết đăng nhập ChatGPT Web.") from None
        return {"session_id": flow["session_id"], "authorize_url": flow["authorize_url"],
                "redirect_uri_prefix": flow["redirect_uri_prefix"], "expires_in": 600}

    def finish(self, session_id, callback):
        _backend, _conversation, oauth = _load_upstream(self.data_dir)
        url = urlsplit(callback)
        if (url.scheme, url.netloc, url.path) != ("https", "platform.openai.com", "/auth/callback"):
            raise HTTPException(400, "Chỉ nhận callback chính thức từ OpenAI Platform.")
        params = parse_qs(url.query)
        code = (params.get("code") or [""])[0]
        state = (params.get("state") or [""])[0]
        with self._lock:
            if self._pending.get(session_id, 0) <= time.time():
                raise HTTPException(400, "Phiên đăng nhập đã hết hạn.")
            source = oauth._sessions.get(session_id)
            if not source or not state or not secrets.compare_digest(str(source.get("state") or ""), state):
                raise HTTPException(400, "OAuth state không hợp lệ.")
            if not code or len(code) > 8192:
                raise HTTPException(400, "Callback chưa có mã đăng nhập.")
            self._pending.pop(session_id, None)
        try:
            credentials = oauth.finish(session_id, callback)
            account = self.accounts.import_token(credentials["access_token"],
                                                 refresh_token=credentials.get("refresh_token") or "",
                                                 source="web")
            from services.openai_oauth import platform_oauth_client_id
            with self.accounts.lock:
                data = self.accounts._read()
                entry = next(row for row in data["accounts"] if row["id"] == account["id"])
                entry["client_id"] = platform_oauth_client_id
                self.accounts._write(data)
            return account
        except HTTPException:
            raise
        except Exception:
            # Never surface upstream diagnostics that may contain tokens/codes.
            raise HTTPException(502, "Không đổi được mã OAuth thành phiên ChatGPT Web.") from None


class EmbeddedChatGPTWebBackend:
    """mac2API adapter to the AGPL ChatGPT2API web protocol, in one process."""

    account_id = "chatgpt-web:pool"
    provider = "chatgpt"
    label = "ChatGPT Web HTTP (tích hợp AGPL)"

    def __init__(self, accounts, data_dir):
        self.accounts = accounts
        self.data_dir = data_dir
        self.oauth = ChatGPTWebOAuth(accounts, data_dir)

    def status(self):
        web_accounts = [a for a in self.accounts.list_accounts() if a.get("source") == "web"]
        configured = bool(web_accounts)
        ready = self.accounts.ready(source="web")
        image_ready = ready and any(
            a.get("enabled") and a.get("verified") and a.get("image_eligible") is True
            for a in web_accounts
        )
        return {"configured": configured, "ready": ready,
                "account_id": self.account_id, "source": "web", "text_model": "auto",
                # Match upstream /v1/images/generations default. gpt-image-2
                # maps to the upstream gpt-5-3 image pipeline; 2.6 maps to
                # the generic auto slug. These paths are not interchangeable.
                "image_model": "gpt-image-2",
                "text_ready": ready, "image_ready": image_ready,
                "requires_web_session": True,
                "oss_oauth_interchangeable": False}

    def verify(self, account_id):
        with self.accounts.lock:
            item = next((a for a in self.accounts._read()["accounts"] if a["id"] == account_id), None)
            if not item or item.get("source") != "web":
                raise HTTPException(404, "Không tìm thấy tài khoản ChatGPT Web.")
            token = str(item["access_token"])
        backend_cls, _, _ = _load_upstream(self.data_dir)
        valid = False
        image_eligible = False
        quota = None
        unknown_quota = None
        try:
            with backend_cls(access_token=token) as backend:
                models = backend.list_models()  # read-only upstream GET, no paid prompt
                valid = isinstance(models.get("data"), list) and bool(models["data"])
                if valid:
                    # Unlike model discovery, the upstream get_user_info()
                    # reads the account's image limits and plan via GETs.
                    # A readable text catalog alone is not proof of image
                    # entitlement, and must not mark image HTTP as ready.
                    try:
                        profile = backend.get_user_info()
                        quota = max(0, int(profile.get("quota") or 0))
                        unknown_quota = bool(profile.get("image_quota_unknown"))
                        image_eligible = (profile.get("status") == "正常"
                                          and (quota > 0 or unknown_quota))
                    except Exception:
                        image_eligible = False
        except Exception:
            valid = False
        with self.accounts.lock:
            data = self.accounts._read()
            fresh = next((a for a in data["accounts"] if a.get("id") == account_id), None)
            if not fresh or fresh.get("access_token") != token:
                raise HTTPException(409, "Tài khoản đã thay đổi trong lúc kiểm tra.")
            fresh["verified"] = valid
            fresh["image_eligible"] = image_eligible if valid else False
            fresh["image_quota"] = quota
            fresh["image_quota_unknown"] = unknown_quota
            fresh["model"] = "auto" if valid else ""
            fresh["last_check"] = int(time.time())
            fresh["status"] = ("đã xác minh Web HTTP và quyền ảnh"
                               if image_eligible else
                               "phiên Web hợp lệ nhưng chưa xác minh quyền ảnh"
                               if valid else "chưa xác minh được phiên Web")
            self.accounts._write(data)
            return self.accounts._public(fresh)

    def _text_parts(self, messages, prompt, account, *, timeout):
        backend_cls, conv, _ = _load_upstream(self.data_dir)
        model = account.get("model") or "auto"
        normalized = [{"role": m["role"], "content": m["content"]}
                      for m in (messages or []) if m.get("role") in ("system", "developer", "user", "assistant")
                      and isinstance(m.get("content"), str)]
        if not normalized:
            normalized = [{"role": "user", "content": prompt}]
        # Exactly one upstream conversation POST. Upstream may perform GETs for
        # challenge, status and signed image retrieval, but no auto-resubmission.
        with backend_cls(access_token=account["access_token"]) as backend:
            terminated = False
            for event in conv.conversation_events(backend, messages=normalized, model=model):
                kind = event.get("type")
                if kind == "conversation.delta":
                    delta = str(event.get("delta") or "")
                    if delta:
                        yield delta
                elif kind == "conversation.done":
                    terminated = True
            if not terminated:
                raise _error(submitted=True)

    def _text_sync(self, messages, prompt, timeout, before_send):
        with self.accounts.acquire(source="web") as account:
            before_send()
            return "".join(self._text_parts(messages, prompt, account, timeout=timeout))

    async def chat(self, messages, prompt, stream, timeout, *, before_send):
        cid, created = "chatcmpl-" + uuid.uuid4().hex, int(time.time())
        if not stream:
            try:
                text = await asyncio.to_thread(self._text_sync, messages, prompt, timeout, before_send)
            except HTTPException:
                raise
            except Exception as exc:
                raise _upstream_error(exc, submitted=True) from None
            return JSONResponse({"id": cid, "object": "chat.completion", "created": created,
                                 "model": "chatgpt/text", "choices": [{"index": 0,
                                 "finish_reason": "stop", "message": {"role": "assistant", "content": text}}]})

        # Streaming buffers only one delta at a time from the synchronous
        # curl_cffi generator; reserve the account for the whole stream.
        lease = self.accounts.acquire(source="web")
        account = lease.__enter__()
        try:
            before_send()
        except BaseException:
            lease.__exit__(None, None, None)
            raise

        def build_chunk(delta, finish=None):
            return "data: " + json.dumps({"id": cid, "object": "chat.completion.chunk",
                        "created": created, "model": "chatgpt/text", "choices": [{"index": 0,
                        "delta": {"content": delta} if delta else {}, "finish_reason": finish}]},
                        ensure_ascii=False) + "\n\n"

        async def iterate():
            iterator = self._text_parts(messages, prompt, account, timeout=timeout)
            # curl_cffi sessions must be created/consumed/closed on the same
            # worker thread; asyncio.to_thread() does not guarantee this.
            executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mac2api-chatgpt-web")
            loop = asyncio.get_running_loop()
            try:
                while True:
                    def next_or_none():
                        try:
                            return next(iterator)
                        except StopIteration:
                            return None
                    delta = await loop.run_in_executor(executor, next_or_none)
                    if delta is None:
                        yield build_chunk("", "stop")
                        yield "data: [DONE]\n\n"
                        return
                    yield build_chunk(delta)
            except Exception as exc:
                failure = _upstream_error(exc, submitted=True)
                yield "data: " + json.dumps({"error": {"code": "DELIVERY_UNKNOWN",
                      "message": "ChatGPT Web gián đoạn; không tự gửi lại.",
                      "upstream_status": failure.status_code}}) + "\n\n"
            finally:
                try:
                    await loop.run_in_executor(executor, iterator.close)
                finally:
                    executor.shutdown(wait=False, cancel_futures=True)
                    lease.__exit__(None, None, None)

        return StreamingResponse(iterate(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    def image(self, prompt, timeout, *, before_send):
        if not self.status()["image_ready"]:
            raise HTTPException(503, {"code": "CHATGPT_IMAGE_WEB_AUTH_UNAVAILABLE",
                                      "message": "Chưa có phiên Web được xác minh quyền tạo ảnh; không gửi lệnh."})
        backend_cls, conv, _ = _load_upstream(self.data_dir)
        with self.accounts.acquire(source="web") as account:
            before_send()
            try:
                with backend_cls(access_token=account["access_token"]) as backend:
                    task = conv.ConversationRequest(model="gpt-image-2", prompt=prompt,
                                                    size="1024x1024", response_format="b64_json",
                                                    deadline_monotonic=time.monotonic() + max(1, timeout))
                    # Reuse upstream's canonical single-image generator and
                    # result collector (same as image_generations.handle),
                    # without enabling the upstream account-pool auto-retries.
                    # One request attempt only: delivery status may be unknown.
                    result = conv.collect_image_outputs(conv.stream_image_outputs(backend, task))
                    for row in result.get("data", []):
                        encoded = row.get("b64_json") if isinstance(row, dict) else None
                        if not isinstance(encoded, str):
                            continue
                        if len(encoded) > 28 * 1024 * 1024:
                            raise _error(submitted=True)
                        data, extension = decode_web_image(encoded)
                        if not data or len(data) > 20 * 1024 * 1024:
                            raise _error(submitted=True)
                        return data, extension
                raise _error(submitted=True)
            except HTTPException:
                raise
            except Exception as exc:
                raise _upstream_error(exc, submitted=True) from None
