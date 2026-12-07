"""
Dialekt OpenAI Responses API (POST /v1/responses, Authorization: Bearer). Odwzorowanie: docs/gateway-api.md §3c.
Bramka jest bezstanowa i nie przechowuje treści w platformie, więc stan po stronie serwera nie istnieje:
`previous_response_id` → 400 (aplikacja przesyła pełną historię w `input`); narzędzia wbudowane OpenAI
(web_search, file_search, code_interpreter, computer_use…) → 400; `stream` → do E8.3.
"""
from __future__ import annotations

from typing import Any, Optional

from dialects.base import (Dialect, DialectError, first_choice, json_arguments, new_id, now_ts, openai_usage,
                           parse_arguments, text_of)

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
        if body.get("stream"):
            raise DialectError("stream is not supported yet", param="stream", code="stream_not_supported")
        if body.get("previous_response_id"):
            raise DialectError("previous_response_id is not supported: the gateway keeps no server-side state — send the full history in input",
                               param="previous_response_id")
        out: dict[str, Any] = {"model": body.get("model")}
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

    def oversight_pending(self, completion: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
        base = self.from_completion(completion, request)
        base["output"], base["status"] = [], "incomplete"
        base["incomplete_details"] = {"reason": "oversight_pending"}
        base.update({k: completion[k] for k in ("oversight_id", "message", "call_id", "task_id") if k in completion})
        base["oversight_status"] = completion.get("status")
        return base
