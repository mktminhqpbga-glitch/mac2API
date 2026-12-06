"""Direct OAuth account management for the open-source mac2API localhost app.

Follows OpenAI's Sign in with ChatGPT OSS dynamic-client flow.  The authorization
code, PKCE verifier, and nonce live only in process memory; passwords and Chrome
cookies are never requested.  No generation call is performed here.
"""
from __future__ import annotations

import base64
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import secrets
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit
import uuid

from fastapi import HTTPException
import httpx
import jwt


RESOURCE = "https://api.openai.com/v1"
PERMISSION = "chatgpt.tokens.use.direct"
OAUTH_SCOPE = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"


def _expiry(token: str) -> int:
    """Only for scheduling renewal, never for granting authentication rights."""
    try:
        encoded = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
        return int(claims.get("exp") or 0)
    except (ValueError, TypeError, IndexError):
        return 0


class NativeChatGPTAccounts:
    AUTH_URL = "https://auth.openai.com/api/accounts/authorize"
    TOKEN_URL = "https://auth.openai.com/api/accounts/oauth/token"
    JWKS_URL = "https://auth.openai.com/.well-known/jwks.json"
    MODELS_URL = "https://api.openai.com/v1/models"
    REDIRECT_URI = "http://127.0.0.1:18610/auth/callback"
    TTL_SECONDS = 600

    def __init__(self, data_dir):
        self.path = Path(data_dir) / "chatgpt-native-accounts.json"
        self.lock = threading.RLock()
        self._sessions = {}
        self._busy = False
        # An explicitly registered public client can be used as an alternative,
        # but it is not required for the supported OSS dynamic registration.
        self.registered_client_id = os.getenv("MAC2API_CHATGPT_OAUTH_CLIENT_ID", "").strip()

    def _read(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not isinstance(data.get("accounts"), list):
                raise ValueError
            return data
        except FileNotFoundError:
            return {"accounts": []}
        except (OSError, ValueError):
            raise HTTPException(503, "Không đọc được kho tài khoản ChatGPT trực tiếp.") from None

    def _write(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        descriptor, tmp = tempfile.mkstemp(prefix=".chatgpt-auth-", dir=self.path.parent)
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as out:
                json.dump(data, out, ensure_ascii=False, indent=2)
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    @staticmethod
    def _public(item):
        return {key: item.get(key) for key in (
            "id", "email", "source", "enabled", "verified", "expires_at",
            "last_check", "status", "model", "plan_enabled", "client_id",
            "image_eligible", "image_quota", "image_quota_unknown",
        )}

    def list_accounts(self):
        with self.lock:
            return [self._public(a) for a in self._read()["accounts"]]

    def _valid(self, item):
        expiry = int(item.get("expires_at") or 0)
        renewable = bool(item.get("refresh_token") and item.get("client_id"))
        plan_allowed = item.get("source") != "oauth" or item.get("plan_enabled") is True
        return bool(item.get("enabled", True) and item.get("verified") is True
                    and plan_allowed and item.get("model") and item.get("access_token")
                    and (not expiry or expiry > time.time() + 60 or renewable))

    def ready(self, source=None):
        with self.lock:
            return any((source is None or a.get("source") == source) and self._valid(a)
                       for a in self._read()["accounts"])

    def status(self):
        accounts = self.list_accounts()
        return {"configured": bool(accounts), "ready": self.ready(),
                "accounts": accounts, "oauth_available": True,
                "mode": "direct-http", "requires_chrome_for_requests": False,
                "image_supported": False}

    def import_token(self, access_token, *, refresh_token="", email="", source="codex"):
        # Legacy/manual import remains optional; one-click OAuth needs neither.
        if not isinstance(access_token, str) or not 32 <= len(access_token.strip()) <= 8192:
            raise HTTPException(400, "Access token ChatGPT không hợp lệ.")
        if source not in {"codex", "web"}:
            raise HTTPException(400, "Nguồn tài khoản phải là codex hoặc web.")
        if refresh_token and (not isinstance(refresh_token, str) or len(refresh_token) > 8192):
            raise HTTPException(400, "Refresh token không hợp lệ.")
        with self.lock:
            data = self._read()
            fingerprint = hashlib.sha256(access_token.encode()).hexdigest()
            if any(a.get("fingerprint") == fingerprint for a in data["accounts"]):
                raise HTTPException(409, "Phiên ChatGPT này đã được thêm.")
            item = {"id": "native-" + secrets.token_hex(8),
                    "email": str(email or "")[:254], "source": source, "enabled": True,
                    "verified": False, "access_token": access_token.strip(),
                    "refresh_token": refresh_token.strip(), "fingerprint": fingerprint,
                    "expires_at": _expiry(access_token), "model": "", "status": "chưa kiểm tra",
                    "last_check": None, "plan_enabled": False}
            data["accounts"].append(item)
            self._write(data)
            return self._public(item)

    async def verify(self, account_id):
        with self.lock:
            record = next((a for a in self._read()["accounts"] if a["id"] == account_id), None)
            if not record:
                raise HTTPException(404, "Không có tài khoản ChatGPT này.")
            token = record["access_token"]
            entitled = record.get("source") != "oauth" or record.get("plan_enabled") is True
        models = []
        if entitled:
            try:
                async with httpx.AsyncClient(timeout=12, trust_env=False, follow_redirects=False) as client:
                    response = await client.get(self.MODELS_URL, headers={
                        "Authorization": "Bearer " + token, "Accept": "application/json",
                    })
                    if response.status_code == 200:
                        data = response.json()
                        catalog = data.get("models") if isinstance(data, dict) else None
                        if not isinstance(catalog, list):
                            catalog = data.get("data") if isinstance(data, dict) else None
                        models = [str(m.get("slug") or m.get("id") or "")
                                  for m in catalog or [] if isinstance(m, dict)
                                  and m.get("visibility", "list") == "list"]
                        models = [model for model in models if model]
            except (httpx.RequestError, ValueError):
                models = []
        with self.lock:
            data = self._read()
            current = next((a for a in data["accounts"] if a["id"] == account_id), None)
            if not current or current["access_token"] != token:
                raise HTTPException(409, "Phiên đã thay đổi trong lúc kiểm tra.")
            current["verified"] = bool(models) and entitled
            current["model"] = (current.get("model") if current.get("model") in models else models[0]) if models else ""
            current["last_check"] = int(time.time())
            current["status"] = ("đã xác minh" if current["verified"] else
                                 "đã đăng nhập, chưa cấp quyền dùng gói ChatGPT" if not entitled else
                                 "chưa kiểm tra được danh sách mô hình")
            self._write(data)
            return self._public(current)

    def action(self, account_id, action):
        if action not in {"enable", "disable", "delete"}:
            raise HTTPException(400, "Thao tác không hợp lệ.")
        with self.lock:
            data = self._read()
            account = next((a for a in data["accounts"] if a["id"] == account_id), None)
            if not account:
                raise HTTPException(404, "Không tìm thấy tài khoản.")
            if action == "delete":
                data["accounts"] = [a for a in data["accounts"] if a["id"] != account_id]
            else:
                account["enabled"] = action == "enable"
            self._write(data)
            return {"ok": True, "action": action}

    def _refresh_expiring(self, current, data):
        expiry = int(current.get("expires_at") or 0)
        if not expiry or expiry > time.time() + 60:
            return
        cid, refresh = current.get("client_id"), current.get("refresh_token")
        if current.get("source") == "web":
            # Upstream's platform OAuth client uses a different token endpoint
            # and scope than the official OSS dynamic-client OAuth grant.
            from chatgpt_web_embedded import _load_upstream
            _load_upstream(self.path.parent)
            from services.openai_oauth import platform_oauth_client_id
            cid = platform_oauth_client_id
        if not cid or not refresh:
            raise HTTPException(503, "Phiên ChatGPT đã hết hạn; hãy đăng nhập lại.")
        try:
            with httpx.Client(timeout=15, trust_env=False) as client:
                if current.get("source") == "web":
                    response = client.post("https://auth.openai.com/oauth/token", data={
                        "grant_type": "refresh_token", "client_id": cid, "refresh_token": refresh,
                    })
                else:
                    response = client.post(self.TOKEN_URL, data={
                        "grant_type": "refresh_token", "client_id": cid,
                        "refresh_token": refresh, "resource": RESOURCE,
                    })
            if response.status_code != 200:
                raise ValueError("Refresh rejected")
            payload = response.json()
            token = payload.get("access_token")
            replacement = payload.get("refresh_token")
            if not isinstance(token, str) or len(token) < 32:
                raise ValueError("Refresh missing token")
            replacement = replacement or refresh
            scopes = set(str(payload.get("scope") or current.get("scope") or "").split())
            current.update(access_token=token, refresh_token=replacement,
                           fingerprint=hashlib.sha256(token.encode()).hexdigest(),
                           expires_at=int(time.time()) + int(payload.get("expires_in") or 3600),
                           scope=" ".join(scopes),
                           plan_enabled=PERMISSION in scopes if current.get("source") != "web" else True)
            self._write(data)
        except (httpx.RequestError, ValueError, TypeError):
            raise HTTPException(503, "Không làm mới được phiên ChatGPT; hãy đăng nhập lại.") from None

    @contextmanager
    def acquire(self, source=None):
        with self.lock:
            if self._busy:
                raise HTTPException(429, "ChatGPT HTTP đang xử lý tác vụ khác; không gửi trùng.")
            data = self._read()
            current = next((a for a in data["accounts"]
                            if (source is None or a.get("source") == source) and self._valid(a)), None)
            if current is None:
                raise HTTPException(503, "Chưa có phiên ChatGPT HTTP được cấp quyền và xác minh.")
            self._refresh_expiring(current, data)
            if not self._valid(current):
                raise HTTPException(503, "Phiên ChatGPT không có quyền dùng gói; hãy đăng nhập lại.")
            self._busy = True
            credentials = dict(current)
        try:
            yield credentials
        finally:
            with self.lock:
                self._busy = False

    def _prune_sessions(self):
        now = time.time()
        self._sessions = {k: s for k, s in self._sessions.items()
                          if s["created"] + self.TTL_SECONDS > now}

    def oauth_status(self, session_id):
        with self.lock:
            self._prune_sessions()
            s = self._sessions.get(session_id)
            if not s:
                raise HTTPException(404, "Phiên đăng nhập đã hết hạn hoặc không tồn tại.")
            return {"status": s["status"], "message": s.get("message") or "",
                    "account_id": s.get("account_id")}

    async def start(self, email="", account_id=None):
        with self.lock:
            data = self._read()
            host_id = data.get("ext_agent_host_id")
            if not host_id:
                host_id = "urn:uuid:" + str(uuid.uuid4())
                data["ext_agent_host_id"] = host_id
                self._write(data)
            existing = next((a for a in data["accounts"] if a.get("id") == account_id), None) if account_id else None
            if account_id and not existing:
                raise HTTPException(404, "Tài khoản để đăng nhập lại không tồn tại.")
            client_id = existing["client_id"] if existing else self.registered_client_id or "dynamic_agent_client"
            state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
            verifier, sid = secrets.token_urlsafe(64), secrets.token_urlsafe(24)
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
            self._prune_sessions()
            self._sessions[sid] = {"state": state, "nonce": nonce, "verifier": verifier,
                                   "created": time.time(), "client_id": client_id,
                                   "account_id": account_id, "status": "pending"}
        params = {"response_type": "code", "client_id": client_id,
                  "redirect_uri": self.REDIRECT_URI, "scope": OAUTH_SCOPE,
                  "resource": RESOURCE, "ext_agent_host_id": host_id,
                  "code_challenge": challenge, "code_challenge_method": "S256",
                  "state": state, "nonce": nonce}
        if client_id == "dynamic_agent_client":
            params["agent_name_hint"] = "mac2API"
        if existing:
            if existing.get("id_token"):
                params["id_token_hint"] = existing["id_token"]
            if existing.get("email"):
                params["login_hint"] = existing["email"]
            if existing.get("plan_enabled") is False:
                # The user can explicitly grant previously declined plan use.
                params["prompt"] = "consent"
        elif email:
            params["login_hint"] = str(email)[:254]
        return {"session_id": sid, "authorize_url": self.AUTH_URL + "?" + urlencode(params),
                "expires_in": self.TTL_SECONDS}

    def session_for_state(self, state):
        with self.lock:
            self._prune_sessions()
            for sid, session in self._sessions.items():
                if session["status"] == "pending" and secrets.compare_digest(session["state"], state):
                    return sid
        raise HTTPException(400, "Phiên OAuth không hợp lệ hoặc đã hết hạn.")

    async def finish(self, session_id, callback):
        callback_url = urlsplit(callback)
        expected = urlsplit(self.REDIRECT_URI)
        if (callback_url.scheme, callback_url.netloc, callback_url.path) != (expected.scheme, expected.netloc, expected.path):
            raise HTTPException(400, "Địa chỉ callback OAuth không khớp với mac2API.")
        values = parse_qs(callback_url.query)
        state = (values.get("state") or [""])[0]
        code = (values.get("code") or [""])[0]
        returned_id = (values.get("client_id") or [""])[0]
        with self.lock:
            self._prune_sessions()
            session = self._sessions.get(session_id)
            if not session or session["status"] != "pending":
                raise HTTPException(400, "Phiên OAuth không tồn tại hoặc đã được sử dụng.")
            if not state or not secrets.compare_digest(state, session["state"]):
                raise HTTPException(400, "OAuth state không khớp.")
            if values.get("error"):
                session.update(status="error", message="Đăng nhập bị từ chối hoặc bạn chưa cấp quyền.")
                raise HTTPException(400, session["message"])
            if not code or len(code) > 8192:
                raise HTTPException(400, "Callback không chứa mã xác thực hợp lệ.")
            cid = session["client_id"]
            if cid == "dynamic_agent_client":
                if not returned_id.startswith("oaiapp_") or len(returned_id) > 128:
                    raise HTTPException(400, "Chưa nhận được client ID được cấp cho mac2API.")
                cid = returned_id
            elif returned_id and returned_id != cid:
                raise HTTPException(400, "Client ID OAuth không khớp với lần đăng nhập.")
            session["status"] = "processing"  # consume exactly once, before HTTP exchange
        try:
            async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
                token_response = await client.post(self.TOKEN_URL, data={
                    "grant_type": "authorization_code", "client_id": cid,
                    "code": code, "code_verifier": session["verifier"],
                    "redirect_uri": self.REDIRECT_URI, "resource": RESOURCE,
                })
                if token_response.status_code != 200:
                    raise ValueError("Token exchange rejected")
                issued = token_response.json()
                access = issued.get("access_token")
                id_token = issued.get("id_token")
                refresh = issued.get("refresh_token")
                if (not isinstance(access, str) or len(access) < 32
                        or not isinstance(id_token, str) or not id_token):
                    raise ValueError("Missing OAuth credentials")
                keys = await client.get(self.JWKS_URL)
                keys.raise_for_status()
                jwks = jwt.PyJWKSet.from_dict(keys.json())
                header = jwt.get_unverified_header(id_token)
                key = next((candidate for candidate in jwks.keys if candidate.key_id == header.get("kid")), None)
                if key is None:
                    raise ValueError("Unknown identity signing key")
                identity = jwt.decode(id_token, key.key, algorithms=["RS256"],
                                      audience=cid, issuer="https://auth.openai.com",
                                      options={"require": ["sub", "iss", "aud", "exp", "nonce"]})
                if not secrets.compare_digest(str(identity["nonce"]), session["nonce"]):
                    raise ValueError("Invalid OAuth nonce")
                scopes = set(str(issued.get("scope") or "").split())
                plan_enabled = PERMISSION in scopes
                with self.lock:
                    data = self._read()
                    before = next((a for a in data["accounts"] if a.get("id") == session.get("account_id")), None)
                    if before and (before.get("subject") != identity["sub"] or before.get("client_id") != cid):
                        raise ValueError("Account changed during reauthorization")
                    record = before or {"id": "native-" + secrets.token_hex(8)}
                    record.update(email=str(identity.get("email") or "")[:254],
                                  subject=str(identity["sub"]), issuer="https://auth.openai.com",
                                  client_id=cid, id_token=id_token, source="oauth", enabled=True,
                                  verified=False, plan_enabled=plan_enabled,
                                  scope=" ".join(sorted(scopes)), access_token=access,
                                  refresh_token=refresh or record.get("refresh_token", ""),
                                  fingerprint=hashlib.sha256(access.encode()).hexdigest(),
                                  expires_at=int(time.time()) + int(issued.get("expires_in") or 3600),
                                  model="", last_check=None,
                                  status=("Đã đăng nhập; đang kiểm tra mô hình" if plan_enabled else
                                          "Đã đăng nhập; chưa cấp quyền dùng gói ChatGPT"))
                    if not before:
                        data["accounts"].append(record)
                    self._write(data)
                if plan_enabled:
                    # Read-only model catalog, not a billable inference call.
                    try:
                        await self.verify(record["id"])
                    except HTTPException:
                        pass
                with self.lock:
                    session.update(status="completed", message="Đã liên kết tài khoản ChatGPT.",
                                   account_id=record["id"])
                    saved = next(a for a in self._read()["accounts"] if a["id"] == record["id"])
                    return self._public(saved)
        except (httpx.HTTPError, ValueError, TypeError, jwt.PyJWTError, HTTPException):
            with self.lock:
                session.update(status="error", message="Xác thực ChatGPT chưa hoàn tất; vui lòng thử lại.")
            raise HTTPException(502, session["message"]) from None
