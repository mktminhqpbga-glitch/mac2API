"""Responses API transport using a ChatGPT-plan OAuth token (no sidecar)."""
from __future__ import annotations

import json
import time
import uuid

from fastapi import HTTPException
from fastapi.responses import JSONResponse, StreamingResponse
import httpx
from chatgpt_tool_bridge import ToolBridge, ResponseCollector


def _failure(status: int, *, submitted: bool):
    if status in (401, 403):
        raise HTTPException(503, {"code": "CHATGPT_SESSION_DENIED",
                                  "message": "ChatGPT từ chối token hoặc yêu cầu xác minh lại."})
    if status == 429:
        raise HTTPException(429, {"code": "CHATGPT_RATE_LIMIT",
                                  "message": "ChatGPT đang giới hạn tài khoản."})
    if status in (400, 404, 422):
        raise HTTPException(503, {"code": "CHATGPT_WEB_PROTOCOL_CHANGED",
                                  "message": f"Giao thức ChatGPT HTTP không tương thích (HTTP {status})."})
    raise HTTPException(502, {"code": "DELIVERY_UNKNOWN" if submitted else "CHATGPT_UNAVAILABLE",
                              "message": "ChatGPT từ chối yêu cầu; cần đối chiếu trước khi thử lại."})


def _event_payload(line):
    if not line.startswith("data:"):
        return None
    data = line[5:].strip()
    if not data or data == "[DONE]":
        return None
    try:
        item = json.loads(data)
        return item if isinstance(item, dict) else None
    except ValueError:
        raise HTTPException(502, {"code": "DELIVERY_UNKNOWN",
                                  "message": "Dữ liệu ChatGPT HTTP bị lỗi sau khi gửi yêu cầu."}) from None


def _text_from_completed(event):
    response = event.get("response") or {}
    content = []
    for item in response.get("output") or []:
        if not isinstance(item, dict):
            continue
        for part in item.get("content") or []:
            if isinstance(part, dict) and part.get("type") in ("output_text", "text"):
                content.append(str(part.get("text") or ""))
    return "".join(content)


def _output(event):
    kind = event.get("type")
    if kind == "response.output_text.delta":
        return str(event.get("delta") or ""), False
    if kind == "response.completed":
        return _text_from_completed(event), True
    if kind in ("response.failed", "response.incomplete"):
        raise HTTPException(502, {"code": "DELIVERY_UNKNOWN",
                                  "message": "ChatGPT chưa xác nhận hoàn tất. Không gửi lại tự động."})
    return "", False


class NativeChatGPTBackend:
    """OpenAI-compatible text route over the officially supported OSS grant."""

    account_id = "chatgpt-native:pool"
    provider = "chatgpt"
    label = "ChatGPT HTTP trực tiếp"
    URL = "https://api.openai.com/v1/responses"
    MAX_TEXT_BYTES = 4 * 1024 * 1024
    MAX_IMAGE_BYTES = 20 * 1024 * 1024

    def __init__(self, accounts):
        self.accounts = accounts

    def status(self):
        ready = self.accounts.ready()
        accounts = self.accounts.list_accounts()
        return {"configured": bool(self.accounts.list_accounts()), "ready": ready,
                "account_id": self.account_id, "source": "native",
                "model_text": next((a.get("model") for a in accounts if a.get("verified")), ""),
                "model_image": ""}

    @staticmethod
    def _headers(token):
        return {"Authorization": "Bearer " + token,
                "Content-Type": "application/json", "Accept": "text/event-stream"}

    def _payload(self, messages, prompt, model, *, bridge=None):
        if bridge is not None:
            content, instructions = bridge.input_messages(messages, prompt)
            payload = {"model": model, "input": content, "stream": True, "store": False}
            if instructions:
                payload["instructions"] = "\n\n".join(instructions)
            payload.update(bridge.tool_config())
            return payload
        content = []
        instructions = []
        for message in messages or []:
            role = message.get("role")
            text = message.get("content")
            if role not in ("system", "developer", "user", "assistant") or not isinstance(text, str):
                continue
            if role in ("system", "developer"):
                instructions.append(text)
            else:
                content.append({"role": role, "content": text})
        if not content:
            content = [{"role": "user", "content": prompt}]
        payload = {"model": model, "input": content, "stream": True, "store": False}
        if instructions:
            payload["instructions"] = "\n\n".join(instructions)
        return payload

    async def _events(self, body, token, timeout, *, before_send):
        before_send()
        total = 0
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=10), trust_env=False) as client:
                async with client.stream("POST", self.URL, headers=self._headers(token), json=body) as response:
                    if not response.is_success:
                        _failure(response.status_code, submitted=True)
                    async for line in response.aiter_lines():
                        total += len(line)
                        if total > self.MAX_TEXT_BYTES:
                            raise HTTPException(502, {"code": "DELIVERY_UNKNOWN",
                                                      "message": "Phản hồi văn bản ChatGPT quá lớn."})
                        event = _event_payload(line)
                        if event:
                            yield event
        except httpx.RequestError:
            raise HTTPException(502, {"code": "DELIVERY_UNKNOWN",
                                      "message": "Mất kết nối sau khi gửi ChatGPT HTTP; không tự gửi lại."}) from None

    async def chat(self, messages, prompt, stream, timeout, *, before_send,
                   tools=None, tool_choice=None):
        cid, created = "chatcmpl-" + uuid.uuid4().hex, int(time.time())
        has_tool_history = any(isinstance(message, dict) and
                               (message.get("role") == "tool" or message.get("tool_calls"))
                               for message in messages or [])
        bridge = ToolBridge(tools, tool_choice) if tools or has_tool_history else None
        if not stream:
            with self.accounts.acquire() as account:
                body = self._payload(messages, prompt, account["model"], bridge=bridge)
                content, completed = "", False
                collector = ResponseCollector(bridge) if bridge else None
                async for event in self._events(body, account["access_token"], timeout, before_send=before_send):
                    delta, done = collector.feed(event) if collector else _output(event)
                    if done:
                        content = content or delta
                        completed = True
                        break
                    content += delta
                if not completed:
                    raise HTTPException(502, {"code": "DELIVERY_UNKNOWN",
                                              "message": "Chưa nhận sự kiện kết thúc từ ChatGPT."})
                tool_calls = collector.tool_calls() if collector else []
                return JSONResponse({
                    "id": cid, "object": "chat.completion", "created": created,
                    "model": "chatgpt/text",
                    "choices": [{"index": 0, "finish_reason": "tool_calls" if tool_calls else "stop",
                                 "message": {"role": "assistant", "content": content if not tool_calls else content or None,
                                             **({"tool_calls": tool_calls} if tool_calls else {})}}],
                })

        # Reserve the account and authorize the request before handing the
        # stream to FastAPI. The request itself starts in the streaming loop.
        session = self.accounts.acquire()
        account = session.__enter__()
        body = self._payload(messages, prompt, account["model"], bridge=bridge)
        try:
            before_send()
        except BaseException:
            session.__exit__(None, None, None)
            raise

        async def chunks():
            ended = False
            collector = ResponseCollector(bridge) if bridge else None
            try:
                async for event in self._events(body, account["access_token"], timeout,
                                                before_send=lambda: None):
                    delta, done = collector.feed(event) if collector else _output(event)
                    if done:
                        ended = True
                        tool_calls = collector.tool_calls() if collector else []
                        if delta and collector:
                            yield "data: " + json.dumps({
                                "id": cid, "object": "chat.completion.chunk", "created": created,
                                "model": "chatgpt/text", "choices": [{
                                    "index": 0, "delta": {"content": delta}, "finish_reason": None}]},
                                ensure_ascii=False) + "\n\n"
                        if tool_calls:
                            # The calling application owns execution. Return
                            # full arguments in one chunk so aliases are
                            # translated back before any client action.
                            yield "data: " + json.dumps({
                                "id": cid, "object": "chat.completion.chunk", "created": created,
                                "model": "chatgpt/text", "choices": [{
                                    "index": 0, "delta": {"tool_calls": [
                                        {"index": i, **call} for i, call in enumerate(tool_calls)]},
                                    "finish_reason": None}]}, ensure_ascii=False) + "\n\n"
                        payload = {"id": cid, "object": "chat.completion.chunk", "created": created,
                                   "model": "chatgpt/text", "choices": [{
                                       "index": 0, "delta": {},
                                       "finish_reason": "tool_calls" if tool_calls else "stop"}]}
                        yield "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"
                        yield "data: [DONE]\n\n"
                        return
                    if delta:
                        payload = {"id": cid, "object": "chat.completion.chunk", "created": created,
                                   "model": "chatgpt/text", "choices": [{
                                       "index": 0, "delta": {"content": delta}, "finish_reason": None}]}
                        yield "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"
            except HTTPException:
                yield "data: " + json.dumps({"error": {"code": "DELIVERY_UNKNOWN",
                           "message": "Luồng ChatGPT đã gián đoạn; cần đối chiếu."}}) + "\n\n"
            finally:
                session.__exit__(None, None, None)
            if not ended:
                yield "data: " + json.dumps({"error": {"code": "DELIVERY_UNKNOWN",
                           "message": "Luồng ChatGPT kết thúc không xác định."}}) + "\n\n"

        return StreamingResponse(chunks(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    def image(self, prompt, timeout, *, before_send):
        # ChatGPT-plan OSS token sharing currently does not authorize the image
        # generation tool. Fail before calling before_send or upstream POST.
        raise HTTPException(501, {"code": "CHATGPT_OAUTH_IMAGE_UNSUPPORTED",
                                  "message": "Phiên ChatGPT OAuth này chỉ hỗ trợ văn bản; "
                                             "tạo ảnh không nằm trong quyền được cấp."})
