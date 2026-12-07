"""Kontrakt dialektu: translacja żądania do formatu wewnętrznego (OpenAI Chat Completions) i odpowiedzi/błędów
z powrotem. Translatory są czystymi funkcjami na słownikach — testowane bez bramki."""
from __future__ import annotations

import json
import time
import uuid
from typing import Any, Optional


class DialectError(ValueError):
    """Żądanie nie do przełożenia (np. funkcja dostawcy bez odpowiednika). Bramka zwraca 400 w kształcie dialektu."""

    def __init__(self, message: str, param: Optional[str] = None, code: str = "unsupported_value"):
        super().__init__(message)
        self.param, self.code = param, code


class Dialect:
    """Bazowa klasa; dialekt nadpisuje metody. Kształt wewnętrzny = treść żądania OpenAI Chat Completions
    (messages, model, max_tokens, temperature, tools, response_format, user, …)."""
    name = "openai"
    api_dialect = "openai"          # wartość do audytu (metadata.api_dialect)
    auth_header = "Authorization"   # jak klient przekazuje klucz GovAI

    def to_internal(self, body: dict[str, Any]) -> dict[str, Any]:
        return body

    def from_completion(self, completion: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
        return completion

    def oversight_pending(self, completion: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
        """Odpowiedź 202 (nadzór człowieka): pusta treść + pola status/oversight_id w kształcie dialektu."""
        return self.from_completion(completion, request) | {k: completion[k] for k in
                                                           ("status", "oversight_id", "message", "call_id", "task_id")
                                                           if k in completion}

    def stream_renderer(self, state: Any, request: dict[str, Any]) -> Any:
        """Renderer zdarzeń SSE strumienia (E8.3); domyślnie chat.completion.chunk (streaming.StreamRenderer)."""
        from streaming import StreamRenderer
        return StreamRenderer(state, request)

    def error_body(self, status: int, message: str, code: Optional[str], param: Optional[str],
                   extra: Optional[dict[str, Any]]) -> dict[str, Any]:
        """Kształt błędu dialektu; domyślnie OpenAI (jak openai_compat.error_body)."""
        error: dict[str, Any] = {"message": message, "type": _OPENAI_TYPE.get(status, "api_error"), "param": param, "code": code}
        for k, v in (extra or {}).items():
            error.setdefault(k, v)
        return {"error": error}


_OPENAI_TYPE = {400: "invalid_request_error", 401: "authentication_error", 403: "permission_error",
                404: "not_found_error", 429: "rate_limit_error", 503: "service_unavailable"}


# ── pomocnicze wspólne dla dialektów ───────────────────────────────────────────

def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:24]}"


def now_ts() -> int:
    return int(time.time())


def text_of(content: Any) -> str:
    """Tekst z treści wiadomości OpenAI (str albo lista części)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return ""


def json_arguments(value: Any) -> str:
    """Argumenty wywołania narzędzia jako łańcuch JSON (OpenAI) — z dict/None/str."""
    if value is None:
        return "{}"
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def parse_arguments(value: Any) -> Any:
    """Argumenty wywołania narzędzia jako obiekt (Anthropic input / Responses) — z łańcucha JSON."""
    if isinstance(value, (dict, list)):
        return value
    if not value:
        return {}
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return {"_raw": str(value)}


def openai_usage(completion: dict[str, Any]) -> tuple[int, int]:
    usage = completion.get("usage") or {}
    return int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)


def first_choice(completion: dict[str, Any]) -> dict[str, Any]:
    choices = completion.get("choices") or []
    return choices[0] if choices else {"message": {"role": "assistant", "content": None}, "finish_reason": "stop"}
