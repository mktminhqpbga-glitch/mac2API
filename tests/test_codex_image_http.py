"""No-network Codex OAuth Images HTTP integration checks.

All image POSTs are intercepted by HTTPX MockTransport; no Chrome, token
refresh, paid media call or interactive sign-in occurs.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

import httpx
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScL/nwAAAABJRU5ErkJggg=="
)


def jwt_token(exp):
    def enc(obj):
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")
    return enc({"alg": "RS256"}) + "." + enc({
        "client_id": "app_test_codex_cli", "exp": exp, "iss": "https://auth.openai.com",
        "https://api.openai.com/auth": {"chatgpt_account_id": "acc-fixture",
                                        "chatgpt_plan_type": "plus"},
    }) + ".fixture-not-a-real-signature"


def write_codex_auth(path, *, expires_in=3600, mode="chatgpt"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"auth_mode": mode, "tokens": {
        "account_id": "acc-fixture", "access_token": jwt_token(int(time.time()) + expires_in),
        "refresh_token": "fake-do-not-use"}}))
    path.chmod(0o600)


async def run():
    with tempfile.TemporaryDirectory(prefix="mac2api-codex-image-") as tmp:
        os.environ["MUSE2API_HOME"] = tmp
        os.environ["MUSE2API_KEY"] = "test-admin"
        os.environ["CODEX_HOME"] = str(Path(tmp) / ".codex")
        from codex_image_http import CodexImageHTTP
        from chat_providers import WebConnectionSettings
        import app

        auth_file = Path(tmp) / ".codex" / "auth.json"
        backend = CodexImageHTTP(auth_file=auth_file)
        app.codex_image_http = backend
        assert backend.status()["ready"] is False
        with patch("codex_image_http.httpx.Client", side_effect=AssertionError("No POST")):
            try:
                backend.image("must not send", 10, before_send=lambda: None)
            except HTTPException as exc:
                assert exc.status_code == 503
            else:
                raise AssertionError("No auth must reject generation")

        write_codex_auth(auth_file)
        assert backend.status()["ready"] is True
        assert backend.status()["plan_type"] == "plus"
        assert not backend.status()["verified_live_image"]
        app.OFFICIAL_WEB_CONNECTIONS["chatgpt"].save(WebConnectionSettings(
            mode="native", image_model="gpt-image-1.5"))
        admin = {"Authorization": "Bearer test-admin"}
        # One pre-existing Chrome-scoped image key; text scope must stay intact.
        user = app.store.create_client("fixture", ["chatgpt"], rules={
            "chatgpt/text": {"accounts": [app.native_chatgpt.account_id]},
            "chatgpt/image": {"accounts": ["ext-chatgpt-fixture"]},
        })
        images_sent = []
        real_client = httpx.Client

        def response_for(request: httpx.Request):
            images_sent.append(request)
            assert request.url == "https://chatgpt.com/backend-api/codex/images/generations"
            assert request.method == "POST"
            assert request.headers["chatgpt-account-id"] == "acc-fixture"
            assert request.headers["authorization"].startswith("Bearer eyJ")
            body = json.loads(request.content)
            assert body == {"model": "gpt-image-2", "prompt": "Ảnh thử offline", "n": 1}
            return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(PNG).decode()}]})

        def fake_httpx_client(**kwargs):
            return real_client(transport=httpx.MockTransport(response_for), **kwargs)

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app),
                                      base_url="http://127.0.0.1:18610") as client:
            assert (await client.get("/admin/chatgpt-codex")).status_code == 401
            status = await client.get("/admin/chatgpt-codex", headers=admin)
            assert status.status_code == 200
            assert status.json()["ready"] is True
            assert status.json()["requires_chrome"] is False
            # The original image key must not silently bypass account grants.
            assert app._select_web_gateway(
                "chatgpt", {"ext-chatgpt-fixture"}, kind="image") is None
            activated = await client.post("/admin/chatgpt-codex/activate", headers=admin)
            assert activated.status_code == 200, activated.text
            assert activated.json()["client_grants_updated"] == 1
            assert app.store.get_client(user["id"])["rules"]["chatgpt/text"]["accounts"] == [
                app.native_chatgpt.account_id]
            assert app.store.get_client(user["id"])["rules"]["chatgpt/image"]["accounts"] == [
                backend.account_id]
            assert list((Path(tmp) / "data" / "backups" / "chatgpt-codex-image").glob("*.json"))
            # This is the exact unscoped endpoint used by Thử API. It must
            # record chatgpt as the provider, never fall back to Muse even
            # when Muse is the first catalog entry. Do not launch a worker.
            with patch.object(app, "_dispatch_media_task", side_effect=lambda task, payload, job=None: task) as dispatched:
                queued = await client.post("/v1/images/tasks", headers=admin,
                                           json={"model": "chatgpt/image", "prompt": "test queue only"})
            assert queued.status_code == 202, queued.text
            pending = app.store.get_task(queued.json()["id"])
            assert pending["provider"] == "chatgpt", pending
            assert dispatched.call_count == 1
            assert dispatched.call_args.args[1].model == "chatgpt/image"
            with patch("codex_image_http.httpx.Client", side_effect=fake_httpx_client):
                image_reply = await client.post("/chatgpt/v1/images/generations",
                                                 headers={"Authorization": "Bearer " + user["api_key"]},
                                                 json={"model": "chatgpt/image",
                                                       "prompt": "Ảnh thử offline", "response_format": "b64_json"})
            assert image_reply.status_code == 200, image_reply.text
            assert base64.b64decode(image_reply.json()["data"][0]["b64_json"]) == PNG
            assert len(images_sent) == 1
            info = await client.get("/chatgpt/v1/capabilities",
                                    headers={"Authorization": "Bearer " + user["api_key"]})
            assert info.status_code == 200, info.text
            listed = [m for m in info.json()["models"] if m["id"] == "chatgpt/image"]
            assert listed and listed[0]["ready"] is True

        # Invalid owner-only file, non-ChatGPT auth and expiry all fail closed.
        auth_file.chmod(0o644)
        assert not backend.status()["ready"]
        write_codex_auth(auth_file, mode="apikey")
        assert not backend.status()["ready"]
        write_codex_auth(auth_file, expires_in=-1)
        assert not backend.status()["ready"]
        assert app._select_web_gateway("chatgpt", kind="image") is backend
        with patch("codex_image_http.httpx.Client", side_effect=AssertionError("No POST")):
            try:
                backend.image("stale", 10, before_send=lambda: None)
            except HTTPException as exc:
                assert exc.status_code == 503
            else:
                raise AssertionError("Expired Codex credentials must fail closed")


if __name__ == "__main__":
    asyncio.run(run())
    print("Codex Images HTTP integration offline checks passed")
