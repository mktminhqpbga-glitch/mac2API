"""Regression for the Chat On Steroids 400 on tool-bearing ChatGPT chat.

All OpenAI Responses requests are mocked, including non-streaming, SSE, and
tool-result follow-up. No AI call, no tab, no browser, no external network.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class MockAccount:
    def ready(self):
        return True

    def list_accounts(self):
        return [{"verified": True, "model": "gpt-6.1-sol"}]

    @contextmanager
    def acquire(self):
        yield {"model": "gpt-6.1-sol", "access_token": "offline-token"}


def sse(*events):
    return "".join("data: " + json.dumps(e, ensure_ascii=False) + "\n\n" for e in events)


async def run():
    with tempfile.TemporaryDirectory(prefix="mac2api-chatgpt-tools-") as directory:
        os.environ["MUSE2API_HOME"] = directory
        os.environ["MUSE2API_KEY"] = "test-admin-tools"
        os.environ["CODEX_HOME"] = str(Path(directory) / "no-codex")
        import app
        from chatgpt_native_backend import NativeChatGPTBackend
        from chatgpt_tool_bridge import ToolBridge

        accounts = MockAccount()
        backend = NativeChatGPTBackend(accounts)
        app.native_chatgpt_accounts = accounts
        app.native_chatgpt = backend
        app.OFFICIAL_WEB_CONNECTIONS["chatgpt"].save(app.WebConnectionSettings(
            mode="native", image_model="gpt-image-1.5"))
        admin = {"Authorization": "Bearer test-admin-tools"}
        name = "functions.exec"
        tools = [{"type": "function", "function": {
            "name": name, "description": "Offline fixture tool; run local helper only.",
            "parameters": {"type": "object", "properties": {"command": {"type": "string"}},
                           "required": ["command"]}}}]
        requests = []
        real_client = httpx.AsyncClient

        def upstream(request):
            assert request.method == "POST"
            assert request.url == "https://api.openai.com/v1/responses"
            assert request.headers["authorization"] == "Bearer offline-token"
            body = json.loads(request.content)
            requests.append(body)
            assert body["stream"] is True and body["store"] is False
            assert body["model"] == "gpt-6.1-sol"
            assert "temperature" not in body and "tool_search" not in json.dumps(body)
            namespace = body["tools"][0]
            assert namespace["type"] == "namespace" and namespace["name"] == "client_tools"
            function = namespace["tools"][0]
            assert function["type"] == "function"
            assert function["name"] == "functions_exec"
            assert function["parameters"]["required"] == ["command"]
            if any(m.get("type") == "function_call_output" for m in body["input"]):
                assert any(m.get("type") == "function_call" and m.get("call_id") == "call_1"
                           for m in body["input"])
                assert any(m.get("type") == "function_call_output" and m.get("output") == "done"
                           for m in body["input"])
                events = (
                    {"type": "response.output_text.delta", "delta": "Đã nhận kết quả."},
                    {"type": "response.completed", "response": {"output": [
                        {"type": "message", "content": [
                            {"type": "output_text", "text": "Đã nhận kết quả."}]}]}},
                )
            else:
                item = {"id": "fc_1", "type": "function_call", "call_id": "call_1",
                        "name": "functions_exec", "namespace": "client_tools",
                        "arguments": '{"command":"date"}'}
                events = (
                    {"type": "response.output_item.added", "item": {
                        "id": "fc_1", "type": "function_call", "call_id": "call_1",
                        "name": "functions_exec", "namespace": "client_tools", "arguments": ""}},
                    {"type": "response.function_call_arguments.delta", "item_id": "fc_1",
                     "delta": '{"command":"date"}'},
                    {"type": "response.output_item.done", "item": item},
                    {"type": "response.completed", "response": {"output": [item]}},
                )
            return httpx.Response(200, text=sse(*events),
                                  headers={"content-type": "text/event-stream"})

        mock_transport = httpx.MockTransport(upstream)

        def mocked_httpx(**kwargs):
            return real_client(transport=mock_transport, **kwargs)

        chat = {"model": "chatgpt/text", "messages": [{"role": "user", "content": "hi"}],
                "tools": tools, "tool_choice": "auto"}
        async with real_client(transport=httpx.ASGITransport(app=app.app),
                               base_url="http://127.0.0.1:18610") as client:
            with patch("chatgpt_native_backend.httpx.AsyncClient", mocked_httpx):
                reply = await client.post("/v1/chat/completions", headers=admin, json=chat)
                assert reply.status_code == 200, reply.text
                output = reply.json()["choices"][0]
                assert output["finish_reason"] == "tool_calls"
                assert output["message"]["tool_calls"] == [{
                    "id": "call_1", "type": "function",
                    "function": {"name": name, "arguments": '{"command":"date"}'}}]
                assert len(requests) == 1
                assert requests[0]["tools"][0]["name"] == "client_tools"

                streamed = await client.post("/chatgpt/v1/chat/completions",
                                              headers=admin, json={**chat, "stream": True})
                assert streamed.status_code == 200, streamed.text
                packets = [json.loads(line[6:]) for line in streamed.text.splitlines()
                           if line.startswith("data: ") and line != "data: [DONE]"]
                assert any(p["choices"][0]["delta"].get("tool_calls", [{}])[0].get("function", {}).get("name") == name
                           for p in packets)
                assert packets[-1]["choices"][0]["finish_reason"] == "tool_calls"
                assert len(requests) == 2

                history = {**chat, "messages": chat["messages"] + [
                    {"role": "assistant", "content": None, "tool_calls": output["message"]["tool_calls"]},
                    {"role": "tool", "tool_call_id": "call_1", "content": "done"},
                ]}
                done = await client.post("/chatgpt/v1/chat/completions", headers=admin, json=history)
                assert done.status_code == 200, done.text
                assert done.json()["choices"][0]["message"]["content"] == "Đã nhận kết quả."
                assert done.json()["choices"][0]["finish_reason"] == "stop"
                assert len(requests) == 3

                # Chat clients sometimes encode plain text as content parts
                # even when no image, audio or file is attached.
                multipart = await client.post("/chatgpt/v1/chat/completions", headers=admin,
                                              json={**chat, "messages": [{"role": "user",
                                                  "content": [{"type": "text", "text": "hi"}]}]})
                assert multipart.status_code == 200, multipart.text
                assert requests[-1]["input"] == [{"role": "user", "content": "hi"}]
                assert len(requests) == 4

        # Fail before sending unknown capabilities, rather than silently
        # dropping agent tools and returning a misleading plain-text answer.
        for invalid in ([{"type": "web_search"}], [{"type": "function", "function": {
            "name": "!bad!", "parameters": {"type": "object"}}}]):
            try:
                ToolBridge(invalid)
            except Exception as exc:
                assert getattr(exc, "status_code", None) == 400
            else:
                raise AssertionError("Unsupported tool must be rejected")


if __name__ == "__main__":
    asyncio.run(run())
    print("Native ChatGPT function tools / SSE / history offline tests passed")
