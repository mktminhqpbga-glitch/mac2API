"""Offline tests for in-process AGPL ChatGPT2API Web HTTP transport.

No real Chrome, service at 3180, OAuth token exchange or billable content call.
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import zipfile
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScL/nwAAAABJRU5ErkJggg=="
)


async def run():
    with tempfile.TemporaryDirectory(prefix="mac2api-web-embedded-") as temp:
        os.environ["MUSE2API_HOME"] = temp
        os.environ["MUSE2API_KEY"] = "fixture-admin"
        import app
        from chatgpt_native_auth import NativeChatGPTAccounts
        from chatgpt_web_embedded import EmbeddedChatGPTWebBackend, _load_upstream

        auth = NativeChatGPTAccounts(Path(temp) / "data")
        web = EmbeddedChatGPTWebBackend(auth, Path(temp) / "data")
        app.native_chatgpt_accounts = auth
        app.embedded_chatgpt_web = web
        admin = {"Authorization": "Bearer fixture-admin"}
        upstream_cls, conv, login = _load_upstream(Path(temp) / "data")
        assert (Path(temp) / "data" / "chatgpt-web-embedded").is_dir()
        assert upstream_cls.__module__.startswith("services.")
        assert not web.status()["ready"]

        class FakeWeb:
            posts = []
            quota = 2
            def __init__(self, access_token, **kwargs):
                self.access_token = access_token
                assert access_token.startswith("test-token-")
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def close(self): pass
            def list_models(self): return {"data": [{"id": "auto"}]}
            def get_user_info(self):
                return {"status": "正常" if self.quota else "限流",
                        "quota": self.quota, "image_quota_unknown": False}

        text_calls = []
        image_calls = []

        def fake_events(_backend, messages=None, model="auto", prompt="", **kwargs):
            text_calls.append((messages, model, prompt))
            yield {"type": "conversation.delta", "delta": "xin "}
            yield {"type": "conversation.delta", "delta": "chào"}
            yield {"type": "conversation.done"}

        def fake_images(_backend, task):
            image_calls.append((task.model, task.prompt, task.n))
            yield conv.ImageOutput(kind="result", model=task.model, index=1,
                                   total=1, data=[{"b64_json": base64.b64encode(PNG).decode()}])

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app),
                                     base_url="http://127.0.0.1:18610") as client:
            assert (await client.get("/admin/chatgpt-web")).status_code == 401
            initial = (await client.get("/admin/chatgpt-web", headers=admin)).json()
            assert initial["sidecar_required"] is False
            assert initial["license"] == "AGPL-3.0-only"
            assert initial["requires_web_session"] is True
            assert initial["oss_oauth_interchangeable"] is False
            assert initial["image_ready"] is False
            assert initial["image_model"] == "gpt-image-2"
            license_reply = await client.get("/legal/chatgpt-web/license")
            assert license_reply.status_code == 200
            assert b"GNU AFFERO GENERAL PUBLIC LICENSE" in license_reply.content
            sources = await client.get("/legal/chatgpt-web/source")
            assert sources.status_code == 200
            with zipfile.ZipFile(io.BytesIO(sources.content)) as source_archive:
                members = set(source_archive.namelist())
                assert {"app.py", "admin.html", "chatgpt_web_embedded.py",
                        "LICENSE.AGPL-3.0", "NOTICE_CHATGPT_WEB.md",
                        "third_party/chatgpt2api/LICENSE",
                        "third_party/chatgpt2api/NOTICE",
                        "third_party/chatgpt2api/services/openai_backend_api.py",
                        "third_party/chatgpt2api/api/ai.py",
                        "third_party/chatgpt2api/web-vue/src/App.vue",
                        "third_party/chatgpt2api/.env.example",
                        "third_party/chatgpt2api/UPSTREAM_FILES.txt"} <= members
                upstream_files = (ROOT / "third_party/chatgpt2api/UPSTREAM_FILES.txt").read_text().splitlines()
                assert len(upstream_files) == 427
                assert {f"third_party/chatgpt2api/{name}" for name in upstream_files} <= members
                assert all(not name.startswith("venv/") and "/data/" not in name
                           and not name.endswith("/.env") and name != ".env"
                           and "chatgpt-native-accounts" not in name
                           for name in members)
            assert (await client.post("/admin/chatgpt-web/activate", headers=admin)).status_code == 409
            start = await client.post("/admin/chatgpt-web/oauth/start", headers=admin,
                                      json={"email": "fixture@example.com"})
            assert start.status_code == 200, start.text
            oauth = start.json()
            assert "platform.openai.com/auth/callback" in oauth["redirect_uri_prefix"]
            assert "auth.openai.com/api/accounts/authorize" in oauth["authorize_url"]
            # Retrying must invalidate the previous flow. The old browser tab
            # must never be able to exchange a code for the new active session.
            retry = await client.post("/admin/chatgpt-web/oauth/start", headers=admin,
                                      json={"email": "fixture@example.com"})
            assert retry.status_code == 200
            retried = retry.json()
            assert retried["session_id"] != oauth["session_id"]
            assert oauth["session_id"] not in login._sessions
            previous_params = parse_qs(urlsplit(oauth["authorize_url"]).query)
            previous_callback = ("https://platform.openai.com/auth/callback?code=old-code&state="
                                 + previous_params["state"][0])
            old_finish = await client.post("/admin/chatgpt-web/oauth/finish", headers=admin,
                                           json={"session_id": oauth["session_id"],
                                                 "callback": previous_callback})
            assert old_finish.status_code == 400
            oauth = retried
            # Never accept a random external callback or a mismatched state.
            with patch.object(login, "finish", side_effect=AssertionError("Do not exchange codes!")):
                assert (await client.post("/admin/chatgpt-web/oauth/finish", headers=admin,
                    json={"session_id": oauth["session_id"], "callback":
                          "https://attacker.example/auth/callback?code=bad&state=bad"})).status_code == 400
                assert (await client.post("/admin/chatgpt-web/oauth/finish", headers=admin,
                    json={"session_id": oauth["session_id"], "callback":
                          "https://platform.openai.com/auth/callback?code=bad&state=bad"})).status_code == 400
            params = parse_qs(urlsplit(oauth["authorize_url"]).query)
            callback = ("https://platform.openai.com/auth/callback?code=mock-code&state="
                        + params["state"][0])
            with patch.object(login, "finish", return_value={
                    "access_token": "test-token-" + "x" * 90,
                    "refresh_token": "test-refresh-credential", "id_token": "mock-id-token"}):
                done = await client.post("/admin/chatgpt-web/oauth/finish", headers=admin,
                                          json={"session_id": oauth["session_id"], "callback": callback})
            assert done.status_code == 200, done.text
            assert "access_token" not in done.text
            account_id = done.json()["id"]
            assert not auth.ready(source="web")
            assert auth.path.stat().st_mode & 0o777 == 0o600
            assert "test-token-" in auth.path.read_text()
            assert (await client.post("/admin/chatgpt-web/oauth/finish", headers=admin,
                json={"session_id": oauth["session_id"], "callback": callback})).status_code == 400

            with patch("chatgpt_web_embedded._load_upstream", return_value=(FakeWeb, conv, login)):
                # A valid Web text session with no remotely confirmed image
                # quota must remain unable to submit an image HTTP request.
                FakeWeb.quota = 0
                limited = await client.post(f"/admin/chatgpt-web/accounts/{account_id}/verify",
                                            headers=admin)
                assert limited.status_code == 200, limited.text
                assert limited.json()["verified"] is True
                assert limited.json()["image_eligible"] is False
                assert web.status()["text_ready"] is True
                assert web.status()["image_ready"] is False
                assert (await client.post("/admin/chatgpt-web/activate", headers=admin)).status_code == 409
                from fastapi import HTTPException
                try:
                    web.image("must not submit", 10, before_send=lambda: (_ for _ in ()).throw(
                        AssertionError("image send must not be attempted")))
                except HTTPException as exc:
                    assert exc.status_code == 503
                else:
                    raise AssertionError("Quota-limited account must not send image")
                FakeWeb.quota = 2
                verified = await client.post(f"/admin/chatgpt-web/accounts/{account_id}/verify",
                                             headers=admin)
                assert verified.status_code == 200, verified.text
                assert verified.json()["verified"] is True
                assert web.status()["ready"] is True
                assert web.status()["image_ready"] is True
                assert verified.json()["image_quota"] == 2
                assert auth.ready(source="web")
                clients = {"chatgpt/text": {"accounts": ["ext-chatgpt-old"]},
                           "chatgpt/image": {"accounts": ["ext-chatgpt-old"]},
                           "gemini-web/text": {"accounts": ["unrelated"]}}
                key = app.store.create_client("fixture", ["chatgpt", "gemini-web"], rules=clients)
                activated = await client.post("/admin/chatgpt-web/activate", headers=admin)
                assert activated.status_code == 200, activated.text
                assert activated.json()["mode"] == "web"
                result = app.store.get_client(key["id"])["rules"]
                assert result["chatgpt/text"]["accounts"] == [web.account_id]
                assert result["chatgpt/image"]["accounts"] == [web.account_id]
                assert result["gemini-web/text"]["accounts"] == ["unrelated"]
                assert app._select_web_gateway("chatgpt", kind="text") is web
                assert app._select_web_gateway("chatgpt", kind="image") is web
                assert app._default_web_connection("gemini-web") == "browser"

                with patch.object(conv, "conversation_events", side_effect=fake_events), \
                     patch.object(conv, "stream_image_outputs", side_effect=fake_images):
                    sent = []
                    resp = await web.chat([{"role": "user", "content": "hi"}], "hi", False, 10,
                                          before_send=lambda: sent.append("chat"))
                    assert resp.status_code == 200 and "xin chào" in resp.body.decode()
                    stream = await web.chat([], "hi", True, 10,
                                            before_send=lambda: sent.append("stream"))
                    output = b"".join([str(part).encode() if isinstance(part, str) else part
                                       async for part in stream.body_iterator])
                    assert b"[DONE]" in output and b"xin " in output
                    image, extension = web.image("cat", 10,
                                                  before_send=lambda: sent.append("image"))
                    assert image.startswith(b"\x89PNG") and extension == ".png"
                    assert image_calls[-1][0] == "gpt-image-2"
                    assert sent == ["chat", "stream", "image"]
                    assert text_calls and image_calls
                    # Exercise the actual mac2API compatibility route, not
                    # only the adapter method. Upstream remains fully mocked.
                    made = await client.post(
                        "/chatgpt/v1/images/generations",
                        headers={"Authorization": "Bearer " + key["api_key"]},
                        json={"model": "chatgpt/image", "prompt": "test fake image",
                              "response_format": "b64_json"},
                    )
                    assert made.status_code == 200, made.text
                    payload = made.json()
                    assert base64.b64decode(payload["data"][0]["b64_json"]) == PNG
                    assert image_calls[-1][1] == "test fake image"

            # All external network and billable paths above are mocked.
            assert not (Path(temp) / "data" / "chatgpt2api.json").exists()


if __name__ == "__main__":
    asyncio.run(run())
    print("Embedded ChatGPT Web AGPL integration offline tests passed")
