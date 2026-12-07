"""
Dialekt Anthropic Messages API (POST /v1/messages, nagłówki x-api-key i anthropic-version).
Dokumentacja odwzorowania: docs/gateway-api.md §3b. Nieobsługiwane (DialectError → 400 invalid_request_error):
bloki `document` (PDF), `thinking` w żądaniu przy routingu poza Anthropic. `stream: true` → zdarzenia SSE Anthropic (E8.3).
"""
from __future__ import annotations

from typing import Any, Optional

from dialects.base import (Dialect, DialectError, first_choice, json_arguments, new_id, openai_usage,
                           parse_arguments, text_of)
from streaming import StreamRenderer, sse

_STOP_REASON = {"stop": "end_turn", "length": "max_tokens", "tool_calls": "tool_use", "content_filter": "end_turn",
                "function_call": "tool_use"}
_ERROR_TYPE = {400: "invalid_request_error", 401: "authentication_error", 403: "permission_error",
               404: "not_found_error", 413: "request_too_large", 429: "rate_limit_error", 500: "api_error",
               502: "api_error", 503: "overloaded_error", 504: "api_error"}


def _text_blocks(value: Any) -> str:
    """system/treść: łańcuch albo lista bloków {type: text}."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(b.get("text", "") for b in value if isinstance(b, dict) and b.get("type") == "text")
    return ""


def _content_block_to_openai(block: dict[str, Any]) -> dict[str, Any]:
    kind = block.get("type")
    if kind == "text":
        return {"type": "text", "text": block.get("text", "")}
    if kind == "image":
        src = block.get("source") or {}
        if src.get("type") == "base64":
            return {"type": "image_url", "image_url": {"url": f"data:{src.get('media_type', 'image/png')};base64,{src.get('data', '')}"}}
        if src.get("type") == "url":
            return {"type": "image_url", "image_url": {"url": src.get("url", "")}}
        raise DialectError("image.source.type", param="messages")
    if kind == "document":
        raise DialectError("document blocks are not supported", param="messages")
    raise DialectError(f"content block '{kind}' is not supported", param="messages")


class AnthropicMessagesDialect(Dialect):
    name = "anthropic"
    api_dialect = "anthropic-messages"
    auth_header = "x-api-key"

    # ── żądanie ────────────────────────────────────────────────────────────────

    def to_internal(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise DialectError("body must be an object")
        out: dict[str, Any] = {"model": body.get("model")}
        if body.get("stream"):
            out["stream"] = True
        messages: list[dict[str, Any]] = []
        system = _text_blocks(body.get("system"))
        if system:
            messages.append({"role": "system", "content": system})
        for m in body.get("messages") or []:
            if not isinstance(m, dict):
                raise DialectError("messages[] must be objects", param="messages")
            messages.extend(self._message_to_openai(m))
        out["messages"] = messages
        if "max_tokens" in body:
            out["max_tokens"] = body["max_tokens"]
        for src, dst in (("temperature", "temperature"), ("top_p", "top_p"), ("stop_sequences", "stop")):
            if body.get(src) is not None:
                out[dst] = body[src]
        meta = body.get("metadata") or {}
        if isinstance(meta, dict) and meta.get("user_id"):
            out["user"] = str(meta["user_id"])
        if body.get("tools"):
            out["tools"] = [self._tool_to_openai(t) for t in body["tools"]]
        tc = body.get("tool_choice")
        if isinstance(tc, dict):
            kind = tc.get("type")
            if kind == "auto":
                out["tool_choice"] = "auto"
            elif kind == "any":
                out["tool_choice"] = "required"
            elif kind == "tool":
                out["tool_choice"] = {"type": "function", "function": {"name": tc.get("name")}}
            elif kind == "none":
                out["tool_choice"] = "none"
        return out

    @staticmethod
    def _message_to_openai(m: dict[str, Any]) -> list[dict[str, Any]]:
        role, content = m.get("role"), m.get("content")
        if role not in ("user", "assistant"):
            raise DialectError(f"role '{role}' is not supported", param="messages")
        if isinstance(content, str):
            return [{"role": role, "content": content}]
        if not isinstance(content, list):
            raise DialectError("content must be a string or a list of blocks", param="messages")
        result: list[dict[str, Any]] = []
        parts: list[dict[str, Any]] = []
        tool_calls: list[dict[str, Any]] = []
        for block in content:
            if not isinstance(block, dict):
                raise DialectError("content blocks must be objects", param="messages")
            kind = block.get("type")
            if kind == "tool_use":
                tool_calls.append({"id": block.get("id") or new_id("call"), "type": "function",
                                   "function": {"name": block.get("name"), "arguments": json_arguments(block.get("input"))}})
            elif kind == "tool_result":
                # wynik narzędzia = osobna wiadomość tool (OpenAI); treść tekstowa
                result.append({"role": "tool", "tool_call_id": block.get("tool_use_id"),
                               "content": _text_blocks(block.get("content")) if not isinstance(block.get("content"), str)
                               else block.get("content")})
            elif kind == "thinking":
                continue   # ślad rozumowania w historii — pomijany (dostawca inny niż Anthropic go nie przyjmie)
            else:
                parts.append(_content_block_to_openai(block))
        if parts or tool_calls:
            msg: dict[str, Any] = {"role": role}
            if len(parts) == 1 and parts[0]["type"] == "text":
                msg["content"] = parts[0]["text"]
            else:
                msg["content"] = parts or None
            if tool_calls:
                msg["tool_calls"] = tool_calls
            # wiadomość z treścią przed wynikami narzędzi (kolejność jak u Anthropic: assistant → user z tool_result)
            result.insert(0, msg) if role == "assistant" else result.append(msg)
        return result

    @staticmethod
    def _tool_to_openai(tool: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(tool, dict) or not tool.get("name"):
            raise DialectError("tools[] require name", param="tools")
        if tool.get("type") and tool["type"] not in ("custom",) and not str(tool["type"]).startswith("custom"):
            # narzędzia wbudowane Anthropic (computer, bash, text_editor, web_search…) nie mają odpowiednika
            raise DialectError(f"built-in tool '{tool['type']}' is not supported", param="tools")
        return {"type": "function", "function": {"name": tool["name"], "description": tool.get("description", ""),
                                                 "parameters": tool.get("input_schema") or {"type": "object", "properties": {}}}}

    # ── odpowiedź ──────────────────────────────────────────────────────────────

    def from_completion(self, completion: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
        choice = first_choice(completion)
        message = choice.get("message") or {}
        content: list[dict[str, Any]] = []
        text = text_of(message.get("content"))
        if text:
            content.append({"type": "text", "text": text})
        for call in message.get("tool_calls") or []:
            fn = call.get("function") or {}
            content.append({"type": "tool_use", "id": call.get("id") or new_id("toolu"), "name": fn.get("name"),
                            "input": parse_arguments(fn.get("arguments"))})
        prompt_tokens, completion_tokens = openai_usage(completion)
        return {
            "id": "msg_" + str(completion.get("id") or new_id("x"))[-24:].replace("-", ""),
            "type": "message",
            "role": "assistant",
            "model": completion.get("model") or request.get("model"),
            "content": content,
            "stop_reason": _STOP_REASON.get(choice.get("finish_reason") or "stop", "end_turn"),
            "stop_sequence": None,
            "usage": {"input_tokens": prompt_tokens, "output_tokens": completion_tokens},
        }

    def oversight_pending(self, completion: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
        base = self.from_completion(completion, request)
        base["content"], base["stop_reason"] = [], "end_turn"
        base.update({k: completion[k] for k in ("status", "oversight_id", "message", "call_id", "task_id") if k in completion})
        return base

    def stream_renderer(self, state: Any, request: dict[str, Any]) -> Any:
        return AnthropicStreamRenderer(state, request)

    def error_body(self, status: int, message: str, code: Optional[str], param: Optional[str],
                   extra: Optional[dict[str, Any]]) -> dict[str, Any]:
        err: dict[str, Any] = {"type": _ERROR_TYPE.get(status, "api_error"), "message": message}
        if code:
            err["code"] = code
        if param:
            err["param"] = param
        for k, v in (extra or {}).items():
            err.setdefault(k, v)
        return {"type": "error", "error": err}


class AnthropicStreamRenderer(StreamRenderer):
    """Zdarzenia Messages API: message_start → content_block_start/delta/stop (text_delta, input_json_delta)
    → message_delta (stop_reason, usage) → message_stop. Jeden otwarty blok naraz; indeksy bloków rosną."""

    def __init__(self, state: Any, request: dict[str, Any]):
        super().__init__(state, request)
        self._block = -1            # indeks ostatniego otwartego bloku
        self._open: Optional[str] = None   # "text" | "tool:<index>"
        self._tool_blocks: dict[int, int] = {}

    def _close(self) -> list[str]:
        if self._open is None:
            return []
        self._open = None
        return [sse({"type": "content_block_stop", "index": self._block}, "content_block_stop")]

    def start(self) -> list[str]:
        message = {"id": "msg_" + self.state.response_id[-24:].replace("-", ""), "type": "message", "role": "assistant",
                   "model": self.state.model, "content": [], "stop_reason": None, "stop_sequence": None,
                   "usage": {"input_tokens": 0, "output_tokens": 0}}
        return [sse({"type": "message_start", "message": message}, "message_start")]

    def text(self, delta: str) -> list[str]:
        frames: list[str] = []
        if self._open != "text":
            frames += self._close()
            self._block += 1
            self._open = "text"
            frames.append(sse({"type": "content_block_start", "index": self._block,
                               "content_block": {"type": "text", "text": ""}}, "content_block_start"))
        frames.append(sse({"type": "content_block_delta", "index": self._block,
                           "delta": {"type": "text_delta", "text": delta}}, "content_block_delta"))
        return frames

    def tool_call(self, index: int, call_id: Optional[str], name: Optional[str], arguments: str, first: bool) -> list[str]:
        frames: list[str] = []
        key = f"tool:{index}"
        if self._open != key:
            frames += self._close()
            self._block += 1
            self._open = key
            frames.append(sse({"type": "content_block_start", "index": self._block,
                               "content_block": {"type": "tool_use", "id": call_id or f"toolu_{index}", "name": name, "input": {}}},
                              "content_block_start"))
        if arguments:
            frames.append(sse({"type": "content_block_delta", "index": self._block,
                               "delta": {"type": "input_json_delta", "partial_json": arguments}}, "content_block_delta"))
        return frames

    def end(self, finish_reason: str, usage: Optional[dict[str, int]]) -> list[str]:
        frames = self._close()
        u = {"input_tokens": (usage or {}).get("prompt_tokens", 0), "output_tokens": (usage or {}).get("completion_tokens", 0)}
        frames.append(sse({"type": "message_delta", "delta": {"stop_reason": _STOP_REASON.get(finish_reason, "end_turn"),
                                                              "stop_sequence": None}, "usage": u}, "message_delta"))
        frames.append(sse({"type": "message_stop"}, "message_stop"))
        return frames

    def error(self, body: dict[str, Any]) -> list[str]:
        return [sse(body, "error")]
