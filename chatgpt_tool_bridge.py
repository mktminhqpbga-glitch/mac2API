"""OpenAI Chat Completions function tools <-> OAuth Responses tool bridge.

Only translates declarations, call requests, and results. mac2API never
executes a caller's tools; the calling application must execute returned calls
and supply their results in a subsequent chat request.
"""
from __future__ import annotations

import hashlib
import json
import re

from fastapi import HTTPException


NAMESPACE = "client_tools"
MAX_TOOLS = 128


def _bad_request(message):
    raise HTTPException(400, {"code": "CHATGPT_FUNCTION_TOOLS_INVALID", "message": message})


def _alias(name: str):
    sanitized = re.sub(r"[^A-Za-z0-9_-]", "_", name)
    if len(sanitized) > 64:
        sanitized = sanitized[:52] + "_" + hashlib.sha256(name.encode()).hexdigest()[:11]
    return sanitized


class ToolBridge:
    def __init__(self, tools=None, choice=None):
        self.by_name = {}
        self.by_alias = {}
        self.definitions = []
        tools = tools or []
        if not isinstance(tools, list) or len(tools) > MAX_TOOLS:
            _bad_request("Danh sách công cụ không hợp lệ hoặc vượt 128 công cụ.")
        for item in tools:
            definition = item.get("function") if isinstance(item, dict) and item.get("type") == "function" else None
            if not isinstance(definition, dict):
                _bad_request("OAuth ChatGPT hiện chỉ nhận công cụ kiểu function, không nhận công cụ tích hợp khác.")
            original = definition.get("name")
            if not isinstance(original, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", original):
                _bad_request("Tên công cụ phải có 1–128 ký tự chữ/số hoặc _ . -.")
            if original in self.by_name:
                _bad_request("Tên công cụ bị trùng.")
            alias = _alias(original)
            if alias in self.by_alias and self.by_alias[alias] != original:
                _bad_request("Các công cụ tạo thành tên trùng sau khi chuẩn hóa.")
            self.by_name[original] = alias
            self.by_alias[alias] = original
            parameters = definition.get("parameters")
            if parameters is None:
                parameters = {"type": "object", "properties": {}}
            if not isinstance(parameters, dict):
                _bad_request("Schema tham số công cụ phải là JSON Schema object.")
            spec = {"type": "function", "name": alias, "parameters": parameters}
            if isinstance(definition.get("description"), str):
                spec["description"] = definition["description"]
            if isinstance(definition.get("strict"), bool):
                spec["strict"] = definition["strict"]
            self.definitions.append(spec)
        if choice is None:
            choice = "auto"
        if not isinstance(choice, str) or choice not in ("none", "auto", "required"):
            if not isinstance(choice, dict) or choice.get("type") != "function":
                _bad_request("tool_choice chưa hỗ trợ kiểu này; dùng auto, none, required hoặc chọn function cụ thể.")
            named = choice.get("function")
            if not isinstance(named, dict) or named.get("name") not in self.by_name:
                _bad_request("Công cụ được yêu cầu không nằm trong danh sách.")
            choice = {"type": "function", "name": self.by_name[named["name"]], "namespace": NAMESPACE}
        if not tools and choice not in ("auto", "none"):
            _bad_request("Không có công cụ để đáp ứng tool_choice.")
        self.choice = choice

    def tool_config(self):
        if not self.definitions:
            return {}
        return {
            "tools": [{"type": "namespace", "name": NAMESPACE,
                       "description": "Các công cụ của ứng dụng khách; chỉ yêu cầu gọi, ứng dụng khách tự thực thi.",
                       "tools": self.definitions}],
            "tool_choice": self.choice,
        }

    def input_messages(self, messages, prompt):
        content, instructions = [], []
        for message in messages or []:
            role = message.get("role") if isinstance(message, dict) else None
            text = message.get("content") if isinstance(message, dict) else None
            if isinstance(text, list):
                parts = []
                for part in text:
                    if isinstance(part, str):
                        parts.append(part)
                    elif isinstance(part, dict) and part.get("type") in (None, "text", "input_text", "output_text"):
                        value = part.get("text")
                        if isinstance(value, str):
                            parts.append(value)
                        elif value is not None:
                            _bad_request("Phần văn bản trong tin nhắn không hợp lệ.")
                    else:
                        _bad_request("Tin nhắn chứa ảnh hoặc tệp cần được xử lý qua kết nối đa phương tiện.")
                text = "\n".join(parts)
            if role in ("system", "developer") and isinstance(text, str):
                instructions.append(text)
            elif role in ("user", "assistant"):
                if isinstance(text, str) and text:
                    content.append({"role": role, "content": text})
                if role == "assistant":
                    for call in message.get("tool_calls") or []:
                        function = call.get("function") if isinstance(call, dict) else None
                        if not isinstance(function, dict) or not isinstance(call.get("id"), str):
                            _bad_request("Lịch sử tool_calls không hợp lệ.")
                        name = function.get("name")
                        if not isinstance(name, str) or not name:
                            _bad_request("Lịch sử công cụ thiếu tên function.")
                        args = function.get("arguments") or "{}"
                        if not isinstance(args, str):
                            _bad_request("arguments của function phải là chuỗi JSON.")
                        content.append({"type": "function_call", "call_id": call["id"],
                                        "name": self.by_name.get(name, _alias(name)),
                                        "namespace": NAMESPACE, "arguments": args})
            elif role == "tool":
                call_id = message.get("tool_call_id")
                if not isinstance(call_id, str) or not call_id:
                    _bad_request("Kết quả công cụ thiếu tool_call_id.")
                if not isinstance(text, str):
                    text = json.dumps(text, ensure_ascii=False) if text is not None else ""
                content.append({"type": "function_call_output", "call_id": call_id, "output": text})
            elif role is not None:
                _bad_request("Vai trò tin nhắn chưa được hỗ trợ trong phiên ChatGPT OAuth.")
        if not content:
            content = [{"role": "user", "content": prompt}]
        return content, instructions

    def output_name(self, name, namespace=None):
        if not isinstance(name, str):
            _bad_request("Phản hồi công cụ thiếu tên.")
        if namespace not in (None, NAMESPACE):
            raise HTTPException(502, {"code": "CHATGPT_FUNCTION_NAMESPACE_UNEXPECTED",
                                      "message": "ChatGPT trả công cụ ngoài danh sách đã cho; không thực thi."})
        if name.startswith(NAMESPACE + "."):
            name = name[len(NAMESPACE) + 1:]
        original = self.by_alias.get(name)
        if original is None:
            raise HTTPException(502, {"code": "CHATGPT_FUNCTION_UNKNOWN",
                                      "message": "ChatGPT yêu cầu công cụ không nằm trong danh sách; không thực thi."})
        return original


class ResponseCollector:
    def __init__(self, bridge):
        self.bridge = bridge
        self.text = ""
        self.calls = {}
        self.order = []
        self.completed = False

    def _merge_call(self, item):
        if not isinstance(item, dict) or item.get("type") != "function_call":
            return
        key = item.get("id") or item.get("call_id")
        if not isinstance(key, str) or not key:
            raise HTTPException(502, {"code": "CHATGPT_FUNCTION_INVALID",
                                      "message": "ChatGPT trả công cụ thiếu mã định danh."})
        if key not in self.calls:
            self.order.append(key)
            self.calls[key] = {}
        self.calls[key].update({k: item[k] for k in ("call_id", "name", "namespace", "arguments")
                                 if k in item})

    def feed(self, event):
        kind = event.get("type")
        if kind in ("response.failed", "response.incomplete"):
            raise HTTPException(502, {"code": "DELIVERY_UNKNOWN",
                                      "message": "ChatGPT chưa xác nhận hoàn tất. Không gửi lại tự động."})
        if kind == "response.output_text.delta":
            delta = event.get("delta")
            if isinstance(delta, str):
                self.text += delta
                return delta, False
        elif kind in ("response.output_item.added", "response.output_item.done"):
            self._merge_call(event.get("item"))
        elif kind in ("response.function_call_arguments.delta", "response.function_call_arguments.done"):
            key = event.get("item_id")
            if isinstance(key, str) and key in self.calls:
                if kind.endswith(".delta") and isinstance(event.get("delta"), str):
                    prev = self.calls[key].get("arguments", "")
                    self.calls[key]["arguments"] = prev + event["delta"]
                elif isinstance(event.get("arguments"), str):
                    self.calls[key]["arguments"] = event["arguments"]
        elif kind == "response.completed":
            output = (event.get("response") or {}).get("output") or []
            complete_text = []
            for item in output:
                self._merge_call(item)
                if isinstance(item, dict):
                    for part in item.get("content") or []:
                        if isinstance(part, dict) and part.get("type") in ("output_text", "text"):
                            complete_text.append(str(part.get("text") or ""))
            if not self.text and complete_text:
                final = "".join(complete_text)
                self.text = final
                self.completed = True
                return final, True
            self.completed = True
            return "", True
        return "", kind == "response.completed"

    def tool_calls(self):
        calls = []
        for key in self.order:
            call = self.calls[key]
            name = self.bridge.output_name(call.get("name"), call.get("namespace"))
            call_id = call.get("call_id") or key
            args = call.get("arguments") or "{}"
            if not isinstance(args, str):
                raise HTTPException(502, {"code": "CHATGPT_FUNCTION_INVALID",
                                          "message": "ChatGPT trả arguments không hợp lệ."})
            calls.append({"id": call_id, "type": "function",
                          "function": {"name": name, "arguments": args}})
        return calls
