"""
Dialekt OpenAI Responses API (POST /v1/responses, Authorization: Bearer). Odwzorowanie: docs/gateway-api.md §3c.
Bramka jest bezstanowa i nie przechowuje treści w platformie, więc stan po stronie serwera nie istnieje:
`previous_response_id` → 400 (aplikacja przesyła pełną historię w `input`); narzędzia wbudowane OpenAI
(web_search, file_search, code_interpreter, computer_use…) → 400. `stream: true` → zdarzenia SSE Responses (E8.3).
"""
from __future__ import annotations

from typing import Any, Optional

from dialects.base import (Dialect, DialectError, first_choice, json_arguments, new_id, now_ts, openai_usage,
                           parse_arguments, text_of)
from streaming import StreamRenderer, sse

_INCOMPLETE = {"length": "max_output_tokens", "content_filter": "content_filter"}


def _input_item_to_openai(item: dict[str, Any]) -> list[dict[str, Any]]:
    kind = item.get("type")
    if kind in (None, "message"):
        role = item.get("role") or "user"
        content = item.get("content")
        if isinstance(content, str):
            return [{"role": role, "content": content}]
        parts: list[dict[str, Any]] = []
        for p in content or []:
            if not isinstance(p, dict):
                raise DialectError("input content parts must be objects", param="input")
            pt = p.get("type")
            if pt in ("input_text", "output_text", "text"):
                parts.append({"type": "text", "text": p.get("text", "")})
            elif pt == "input_image":
                url = p.get("image_url") if isinstance(p.get("image_url"), str) else (p.get("image_url") or {}).get("url")
                parts.append({"type": "image_url", "image_url": {"url": url or "", "detail": p.get("detail", "auto")}})
            elif pt == "refusal":
                parts.append({"type": "text", "text": p.get("refusal", "")})
            else:
                raise DialectError(f"input part '{pt}' is not supported", param="input")
        if len(parts) == 1 and parts[0]["type"] == "text":
            return [{"role": role, "content": parts[0]["text"]}]
        return [{"role": role, "content": parts}]
    if kind == "function_call":
        return [{"role": "assistant", "content": None,
                 "tool_calls": [{"id": item.get("call_id") or new_id("call"), "type": "function",
                                 "function": {"name": item.get("name"), "arguments": json_arguments(item.get("arguments"))}}]}]
    if kind == "function_call_output":
        output = item.get("output")
        return [{"role": "tool", "tool_call_id": item.get("call_id"),
                 "content": output if isinstance(output, str) else json_arguments(output)}]
    if kind == "item_reference":
        raise DialectError("item_reference requires server-side state, which the gateway does not keep", param="input")
    raise DialectError(f"input item '{kind}' is not supported", param="input")


class ResponsesDialect(Dialect):
    name = "responses"
    api_dialect = "openai-responses"
    auth_header = "Authorization"

    def to_internal(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise DialectError("body must be an object")
        if body.get("previous_response_id"):
            raise DialectError("previous_response_id is not supported: the gateway keeps no server-side state — send the full history in input",
                               param="previous_response_id")
        out: dict[str, Any] = {"model": body.get("model")}
        if body.get("stream"):
            out["stream"] = True
        messages: list[dict[str, Any]] = []
        instructions = body.get("instructions")
        if instructions:
            messages.append({"role": "system", "content": str(instructions)})
        inp = body.get("input")
        if isinstance(inp, str):
            messages.append({"role": "user", "content": inp})
        elif isinstance(inp, list):
            for item in inp:
                if not isinstance(item, dict):
                    raise DialectError("input[] must be objects", param="input")
                messages.extend(_input_item_to_openai(item))
        elif inp is not None:
            raise DialectError("input must be a string or a list", param="input")
        out["messages"] = messages
        if body.get("max_output_tokens") is not None:
            out["max_tokens"] = body["max_output_tokens"]
        for k in ("temperature", "top_p", "user", "metadata"):
            if body.get(k) is not None:
                out[k] = body[k]
        fmt = ((body.get("text") or {}).get("format") or {}) if isinstance(body.get("text"), dict) else {}
        if fmt.get("type") == "json_schema":
            out["response_format"] = {"type": "json_schema", "json_schema": {
                "name": fmt.get("name") or "response", "schema": fmt.get("schema") or {}, "strict": bool(fmt.get("strict", False))}}
        elif fmt.get("type") == "json_object":
            out["response_format"] = {"type": "json_object"}
        tools = []
        for t in body.get("tools") or []:
            if not isinstance(t, dict):
                raise DialectError("tools[] must be objects", param="tools")
            if t.get("type") != "function":
                raise DialectError(f"built-in tool '{t.get('type')}' is not supported by the gateway", param="tools")
            fn = {"name": t.get("name"), "description": t.get("description", ""),
                  "parameters": t.get("parameters") or {"type": "object", "properties": {}}}
            if t.get("strict") is not None:
                fn["strict"] = bool(t["strict"])
            tools.append({"type": "function", "function": fn})
        if tools:
            out["tools"] = tools
        tc = body.get("tool_choice")
        if isinstance(tc, str):
            out["tool_choice"] = tc
        elif isinstance(tc, dict) and tc.get("type") == "function":
            out["tool_choice"] = {"type": "function", "function": {"name": tc.get("name")}}
        return out

    def from_completion(self, completion: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
        choice = first_choice(completion)
        message = choice.get("message") or {}
        output: list[dict[str, Any]] = []
        text = text_of(message.get("content"))
        if text or not message.get("tool_calls"):
            output.append({"id": new_id("msg"), "type": "message", "status": "completed", "role": "assistant",
                           "content": [{"type": "output_text", "text": text, "annotations": []}]})
        for call in message.get("tool_calls") or []:
            fn = call.get("function") or {}
            output.append({"id": new_id("fc"), "type": "function_call", "status": "completed",
                           "call_id": call.get("id") or new_id("call"), "name": fn.get("name"),
                           "arguments": json_arguments(parse_arguments(fn.get("arguments")))})
        prompt_tokens, completion_tokens = openai_usage(completion)
        finish = choice.get("finish_reason") or "stop"
        return {
            "id": "resp_" + str(completion.get("id") or new_id("x"))[-24:].replace("-", ""),
            "object": "response",
            "created_at": completion.get("created") or now_ts(),
            "status": "incomplete" if finish in _INCOMPLETE else "completed",
            "incomplete_details": {"reason": _INCOMPLETE[finish]} if finish in _INCOMPLETE else None,
            "error": None,
            "model": completion.get("model") or request.get("model"),
            "output": output,
            "usage": {"input_tokens": prompt_tokens, "output_tokens": completion_tokens,
                      "total_tokens": prompt_tokens + completion_tokens},
            "metadata": request.get("metadata") or {},
            "store": False,
        }

    def stream_renderer(self, state: Any, request: dict[str, Any]) -> Any:
        return ResponsesStreamRenderer(self, state, request)

    def oversight_pending(self, completion: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
        base = self.from_completion(completion, request)
        base["output"], base["status"] = [], "incomplete"
        base["incomplete_details"] = {"reason": "oversight_pending"}
        base.update({k: completion[k] for k in ("oversight_id", "message", "call_id", "task_id") if k in completion})
        base["oversight_status"] = completion.get("status")
        return base


class ResponsesStreamRenderer(StreamRenderer):
    """Zdarzenia Responses API: response.created/in_progress → output_item.added → content_part.added →
    output_text.delta… → output_text.done → content_part.done → output_item.done → response.completed.
    Wywołania funkcji: output_item.added (function_call) → function_call_arguments.delta → …done → output_item.done."""

    def __init__(self, dialect: ResponsesDialect, state: Any, request: dict[str, Any]):
        super().__init__(state, request)
        self._dialect = dialect
        self._seq = 0
        self._items: list[dict[str, Any]] = []        # kolejność output[]
        self._msg: Optional[dict[str, Any]] = None    # element message (jeden)
        self._fc: dict[int, dict[str, Any]] = {}      # indeks narzędzia → element function_call

    def _ev(self, kind: str, **fields: Any) -> str:
        frame = sse({"type": kind, "sequence_number": self._seq, **fields}, kind)
        self._seq += 1
        return frame

    def _response(self, status: str) -> dict[str, Any]:
        base = self._dialect.from_completion(self.state.completion(), self.request)
        base["id"] = "resp_" + self.state.response_id[-24:].replace("-", "")
        base["status"] = status
        if status != "completed":
            base["output"], base["incomplete_details"] = [], None
        return base

    def start(self) -> list[str]:
        return [self._ev("response.created", response=self._response("in_progress")),
                self._ev("response.in_progress", response=self._response("in_progress"))]

    def text(self, delta: str) -> list[str]:
        frames: list[str] = []
        if self._msg is None:
            self._msg = {"id": "msg_" + self.state.response_id[-20:].replace("-", ""), "type": "message",
                         "status": "in_progress", "role": "assistant", "content": []}
            self._items.append(self._msg)
            idx = len(self._items) - 1
            frames.append(self._ev("response.output_item.added", output_index=idx, item=self._msg))
            frames.append(self._ev("response.content_part.added", item_id=self._msg["id"], output_index=idx, content_index=0,
                                   part={"type": "output_text", "text": "", "annotations": []}))
        idx = self._items.index(self._msg)
        frames.append(self._ev("response.output_text.delta", item_id=self._msg["id"], output_index=idx, content_index=0, delta=delta))
        return frames

    def tool_call(self, index: int, call_id: Optional[str], name: Optional[str], arguments: str, first: bool) -> list[str]:
        frames: list[str] = []
        if index not in self._fc:
            item = {"id": f"fc_{self.state.response_id[-16:]}_{index}", "type": "function_call", "status": "in_progress",
                    "call_id": call_id or f"call_{index}", "name": name, "arguments": ""}
            self._fc[index] = item
            self._items.append(item)
            frames.append(self._ev("response.output_item.added", output_index=len(self._items) - 1, item=item))
        item = self._fc[index]
        if arguments:
            frames.append(self._ev("response.function_call_arguments.delta", item_id=item["id"],
                                   output_index=self._items.index(item), delta=arguments))
        return frames

    def end(self, finish_reason: str, usage: Optional[dict[str, int]]) -> list[str]:
        frames: list[str] = []
        if self._msg is not None:
            idx = self._items.index(self._msg)
            part = {"type": "output_text", "text": self.state.text, "annotations": []}
            frames.append(self._ev("response.output_text.done", item_id=self._msg["id"], output_index=idx, content_index=0,
                                   text=self.state.text))
            frames.append(self._ev("response.content_part.done", item_id=self._msg["id"], output_index=idx, content_index=0, part=part))
            done = {**self._msg, "status": "completed", "content": [part]}
            frames.append(self._ev("response.output_item.done", output_index=idx, item=done))
        for index, item in sorted(self._fc.items()):
            args = self.state.tool_calls.get(index, {}).get("arguments", "")
            idx = self._items.index(item)
            frames.append(self._ev("response.function_call_arguments.done", item_id=item["id"], output_index=idx, arguments=args))
            frames.append(self._ev("response.output_item.done", output_index=idx, item={**item, "status": "completed", "arguments": args}))
        response = self._response("completed")
        if finish_reason in _INCOMPLETE:
            response["status"], response["incomplete_details"] = "incomplete", {"reason": _INCOMPLETE[finish_reason]}
        frames.append(self._ev("response.completed" if response["status"] == "completed" else "response.incomplete", response=response))
        return frames

    def error(self, body: dict[str, Any]) -> list[str]:
        err = body.get("error") or {}
        return [self._ev("error", code=err.get("code"), message=err.get("message"), param=err.get("param"))]
