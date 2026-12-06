"""End-to-end Gemini Web image routing, fully offline and with fixture cookies.

No live Google request, Chrome tab, paid generation or real credentials.
"""
from __future__ import annotations

import asyncio
import base64
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import Mock

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScL/nwAAAABJRU5ErkJggg=="
)


async def run():
    with tempfile.TemporaryDirectory(prefix="mac2api-gemini-http-test-") as root:
        os.environ["MUSE2API_HOME"] = root
        os.environ["MUSE2API_KEY"] = "fixture-admin-key"
        import app
        from gemini_image_http import GeminiImageHTTP

        stub = Mock(return_value=(PNG, ".png"))
        backend = GeminiImageHTTP(app.CFG.data_dir, transport=stub)
        app.gemini_image_http = backend
        admin = {"Authorization": "Bearer fixture-admin-key"}
        client_key = app.store.create_client("Gemini Fixture", ["gemini-web"], rules={
            "gemini-web/image": {"accounts": ["ext-gemini-web-example"]},
            "gemini-web/text": {"accounts": ["ext-gemini-web-example"]},
        })
        client_headers = {"Authorization": "Bearer " + client_key["api_key"]}

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app),
                                     base_url="http://127.0.0.1:18610") as c:
            assert (await c.get("/admin/gemini-image-http")).status_code == 401
            assert (await c.post("/admin/gemini-image-http/credentials", json={
                "psid": "fixture_secret_cookie_12345"})).status_code == 401
            status = await c.get("/admin/gemini-image-http", headers=admin)
            assert status.status_code == 200, status.text
            assert not status.json()["configured"]
            assert (await c.post("/admin/gemini-image-http/activate", headers=admin)).status_code == 409

            saved = await c.post("/admin/gemini-image-http/credentials",
                                 headers=admin,
                                 json={"psid": "fixture_secret_cookie_12345",
                                       "psidts": "fixture_second_secret_cookie_5678"})
            assert saved.status_code == 200, saved.text
            assert saved.json()["configured"] is True
            assert "fixture_secret_cookie" not in saved.text
            path = Path(app.CFG.data_dir) / "gemini-image-http.json"
            assert path.exists() and path.stat().st_mode & 0o777 == 0o600
            assert "fixture_secret_cookie" in path.read_text()

            app.OFFICIAL_WEB_CONNECTIONS["gemini-web"].save(
                app.WebConnectionSettings(mode="browser", image_model="gemini-2.5-flash-image"))
            assert app._select_web_gateway("gemini-web", kind="image") is backend
            assert (app._select_web_gateway("gemini-web",
                                           {"ext-gemini-web-example"}, kind="image") is None)
            enabled = await c.post("/admin/gemini-image-http/activate", headers=admin)
            assert enabled.status_code == 200, enabled.text
            assert enabled.json()["client_grants_updated"] == 1
            assert enabled.json()["verified_live_image"] is False
            rules = app.store.get_client(client_key["id"])["rules"]
            assert rules["gemini-web/image"]["accounts"] == [backend.account_id]
            assert rules["gemini-web/text"]["accounts"] == ["ext-gemini-web-example"]
            backup = Path(app.CFG.data_dir) / "backups/gemini-image-http"
            assert list(backup.glob("api-clients-*.json"))

            result = await c.post("/gemini/v1/images/generations",
                                  headers=client_headers, json={
                                      "model": "gemini-web/image",
                                      "prompt": "Mèo thử offline", "response_format": "b64_json"})
            assert result.status_code == 200, result.text
            assert base64.b64decode(result.json()["data"][0]["b64_json"]) == PNG
            stub.assert_called_once_with("Mèo thử offline", app.CFG.image_timeout)
            capabilities = await c.get("/gemini/v1/capabilities", headers=client_headers)
            assert capabilities.status_code == 200, capabilities.text
            image_model = [m for m in capabilities.json()["models"] if m["id"] == "gemini-web/image"]
            assert image_model and image_model[0]["ready"]

            removed = await c.delete("/admin/gemini-image-http/credentials", headers=admin)
            assert removed.status_code == 200 and removed.json()["configured"] is False
            assert not path.exists()
            assert app._select_web_gateway("gemini-web", kind="image") is None


if __name__ == "__main__":
    asyncio.run(run())
    print("Gemini Web HTTP image route offline tests passed")
