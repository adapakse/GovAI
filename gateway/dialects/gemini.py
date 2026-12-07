"""
Dialekt Google Gemini API (natywny): POST /v1beta/models/{model}:generateContent (też /v1/...), nagłówek
`x-goog-api-key` (tak klucz wysyła SDK google-genai). Klucz w `?key=` nie jest obsługiwany — trafia do logów
serwerów pośrednich. Odwzorowanie: docs/gateway-api.md §3d. Nieobsługiwane (400): `fileData` (Files API),
narzędzia wbudowane (googleSearch, codeExecution), `cachedContent`. `streamGenerateContent?alt=sse` → SSE (E8.3).
"""
from __future__ import annotations

from typing import Any, Optional

from dialects.base import (Dialect, DialectError, first_choice, json_arguments, new_id, openai_usage,
                           parse_arguments, text_of)
from streaming import StreamRenderer, sse

_FINISH = {"stop": "STOP", "length": "MAX_TOKENS", "tool_calls": "STOP", "function_call": "STOP",
           "content_filter": "SAFETY"}
_STATUS = {400: "INVALID_ARGUMENT", 401: "UNAUTHENTICATED", 403: "PERMISSION_DENIED", 404: "NOT_FOUND",
           413: "INVALID_ARGUMENT", 429: "RESOURCE_EXHAUSTED", 500: "INTERNAL", 502: "UNAVAILABLE",
           503: "UNAVAILABLE", 504: "DEADLINE_EXCEEDED"}
_BUILTIN_TOOLS = ("googleSearch", "googleSearchRetrieval", "codeExecution", "urlContext", "computerUse")


def _parts_text(value: Any) -> str:
    if isinstance(value, dict):
        value = value.get("parts")
    if isinstance(value, list):
        return "\n".join(p.get("text", "") for p in value if isinstance(p, dict) and "text" in p)
    return str(value) if isinstance(value, str) else ""


def _content_to_openai(content: dict[str, Any]) -> list[dict[str, Any]]:
    role = content.get("role") or "user"
    if role == "model":
        role = "assistant"
    if role not in ("user", "assistant"):
        raise DialectError(f"role '{role}' is not supported", param="contents")
    result: list[dict[str, Any]] = []
    parts: list[dict[str, Any]] = []
    tool_calls: list[dict[str, Any]] = []
    for part in content.get("parts") or []:
        if not isinstance(part, dict):
            raise DialectError("parts[] must be objects", param="contents")
        if "text" in part:
            parts.append({"type": "text", "text": part.get("text") or ""})
        elif "inlineData" in part:
            data = part["inlineData"] or {}
            parts.append({"type": "image_url", "image_url": {
                "url": f"data:{data.get('mimeType', 'image/png')};base64,{data.get('data', '')}"}})
        elif "functionCall" in part:
            fc = part["functionCall"] or {}
            tool_calls.append({"id": fc.get("id") or f"call_{fc.get('name')}", "type": "function",
                               "function": {"name": fc.get("name"), "arguments": json_arguments(fc.get("args"))}})
        elif "functionResponse" in part:
            fr = part["functionResponse"] or {}
            result.append({"role": "tool", "tool_call_id": fr.get("id") or f"call_{fr.get('name')}",
                           "content": json_arguments(fr.get("response"))})
        elif "fileData" in part:
            raise DialectError("fileData (Files API) is not supported by the gateway", param="contents")
        elif part.get("thought"):
            continue
        else:
            raise DialectError(f"part {sorted(part)} is not supported", param="contents")
    if parts or tool_calls:
        msg: dict[str, Any] = {"role": role}
        msg["content"] = parts[0]["text"] if len(parts) == 1 and parts[0]["type"] == "text" else (parts or None)
        if tool_calls:
            msg["tool_calls"] = tool_calls
        result.insert(0, msg)
    return result


class GeminiDialect(Dialect):
    name = "gemini"
    api_dialect = "gemini"
    auth_header = "x-goog-api-key"

    def to_internal(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise DialectError("body must be an object")
        if body.get("cachedContent"):
            raise DialectError("cachedContent is not supported by the gateway", param="cachedContent")
        out: dict[str, Any] = {}
        messages: list[dict[str, Any]] = []
        system = _parts_text(body.get("systemInstruction") or body.get("system_instruction"))
        if system:
            messages.append({"role": "system", "content": system})
        contents = body.get("contents")
        if isinstance(contents, dict):
            contents = [contents]
        for c in contents or []:
            if not isinstance(c, dict):
                raise DialectError("contents[] must be objects", param="contents")
            messages.extend(_content_to_openai(c))
        out["messages"] = messages
        cfg = body.get("generationConfig") or body.get("generation_config") or {}
        if isinstance(cfg, dict):
            for src, dst in (("temperature", "temperature"), ("topP", "top_p"), ("maxOutputTokens", "max_tokens"),
                             ("stopSequences", "stop"), ("seed", "seed")):
                if cfg.get(src) is not None:
                    out[dst] = cfg[src]
            if cfg.get("responseSchema") or cfg.get("responseJsonSchema"):
                out["response_format"] = {"type": "json_schema", "json_schema": {
                    "name": "response", "schema": cfg.get("responseJsonSchema") or cfg.get("responseSchema")}}
            elif cfg.get("responseMimeType") == "application/json":
                out["response_format"] = {"type": "json_object"}
        tools: list[dict[str, Any]] = []
        for t in body.get("tools") or []:
            if not isinstance(t, dict):
                raise DialectError("tools[] must be objects", param="tools")
            for builtin in _BUILTIN_TOOLS:
                if builtin in t:
                    raise DialectError(f"built-in tool '{builtin}' is not supported by the gateway", param="tools")
            for fn in t.get("functionDeclarations") or t.get("function_declarations") or []:
                tools.append({"type": "function", "function": {
                    "name": fn.get("name"), "description": fn.get("description", ""),
                    "parameters": fn.get("parameters") or fn.get("parametersJsonSchema") or {"type": "object", "properties": {}}}})
        if tools:
            out["tools"] = tools
        fcc = ((body.get("toolConfig") or body.get("tool_config") or {}).get("functionCallingConfig")
               or (body.get("toolConfig") or {}).get("function_calling_config") or {})
        mode = (fcc.get("mode") or "").upper() if isinstance(fcc, dict) else ""
        names = fcc.get("allowedFunctionNames") if isinstance(fcc, dict) else None
        if mode == "ANY" and names and len(names) == 1:
            out["tool_choice"] = {"type": "function", "function": {"name": names[0]}}
        elif mode == "ANY":
            out["tool_choice"] = "required"
        elif mode == "NONE":
            out["tool_choice"] = "none"
        elif mode == "AUTO":
            out["tool_choice"] = "auto"
        return out

    def from_completion(self, completion: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
        choice = first_choice(completion)
        message = choice.get("message") or {}
        parts: list[dict[str, Any]] = []
        text = text_of(message.get("content"))
        if text:
            parts.append({"text": text})
        for call in message.get("tool_calls") or []:
            fn = call.get("function") or {}
            parts.append({"functionCall": {"name": fn.get("name"), "args": parse_arguments(fn.get("arguments"))}})
        prompt_tokens, completion_tokens = openai_usage(completion)
        return {
            "candidates": [{"content": {"role": "model", "parts": parts},
                            "finishReason": _FINISH.get(choice.get("finish_reason") or "stop", "STOP"), "index": 0}],
            "usageMetadata": {"promptTokenCount": prompt_tokens, "candidatesTokenCount": completion_tokens,
                              "totalTokenCount": prompt_tokens + completion_tokens},
            "modelVersion": completion.get("model") or request.get("model"),
            "responseId": str(completion.get("id") or new_id("r")),
        }

    def stream_renderer(self, state: Any, request: dict[str, Any]) -> Any:
        return GeminiStreamRenderer(state, request)

    def oversight_pending(self, completion: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
        base = self.from_completion(completion, request)
        base["candidates"] = [{"content": {"role": "model", "parts": []}, "finishReason": "OTHER", "index": 0}]
        base.update({k: completion[k] for k in ("status", "oversight_id", "message", "call_id", "task_id") if k in completion})
        return base

    def error_body(self, status: int, message: str, code: Optional[str], param: Optional[str],
                   extra: Optional[dict[str, Any]]) -> dict[str, Any]:
        err: dict[str, Any] = {"code": status, "message": message, "status": _STATUS.get(status, "UNKNOWN")}
        details: dict[str, Any] = {"@type": "type.googleapis.com/google.rpc.ErrorInfo", "domain": "govai"}
        if code:
            details["reason"] = code
        if param:
            details["metadata"] = {"param": param}
        for k, v in (extra or {}).items():
            details.setdefault(k, v)
        err["details"] = [details]
        return {"error": err}


class GeminiStreamRenderer(StreamRenderer):
    """`streamGenerateContent?alt=sse`: każda ramka to GenerateContentResponse z fragmentem tekstu; wywołania funkcji
    Gemini wysyła w całości, więc trafiają do ostatniej ramki razem z finishReason i usageMetadata."""

    def _frame(self, parts: list[dict[str, Any]], finish: Optional[str] = None, usage: Optional[dict[str, int]] = None) -> str:
        cand: dict[str, Any] = {"content": {"role": "model", "parts": parts}, "index": 0}
        if finish:
            cand["finishReason"] = finish
        out: dict[str, Any] = {"candidates": [cand], "modelVersion": self.state.model, "responseId": self.state.response_id}
        if usage is not None:
            out["usageMetadata"] = {"promptTokenCount": usage.get("prompt_tokens", 0),
                                    "candidatesTokenCount": usage.get("completion_tokens", 0),
                                    "totalTokenCount": usage.get("prompt_tokens", 0) + usage.get("completion_tokens", 0)}
        return sse(out)

    def text(self, delta: str) -> list[str]:
        return [self._frame([{"text": delta}])]

    def tool_call(self, index: int, call_id: Optional[str], name: Optional[str], arguments: str, first: bool) -> list[str]:
        return []   # functionCall w całości w ramce końcowej

    def end(self, finish_reason: str, usage: Optional[dict[str, int]]) -> list[str]:
        parts = [{"functionCall": {"name": tc["name"], "args": parse_arguments(tc["arguments"])}}
                 for _, tc in self.state.ordered_tool_calls()] or [{"text": ""}]
        return [self._frame(parts, _FINISH.get(finish_reason, "STOP"), usage or {})]

    def error(self, body: dict[str, Any]) -> list[str]:
        return [sse(body)]
