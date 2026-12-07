"""
Zgodność bramki z OpenAI Chat Completions API — błędy, parametry żądania,
atrybucja wywołań i odpowiedź "oczekuje na nadzór".

Błędy bramki mają format OpenAI:
    {"error": {"message": "...", "type": "...", "code": "...", "param": null, ...},
     "detail": <dotychczasowa treść>}
Pole "detail" zostaje dla zgodności wstecznej z klientami czytającymi format FastAPI.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import time
from typing import Any, Optional

from fastapi.responses import JSONResponse

from i18n import t

# Prefiks kluczy API GovAI (api/services/auth_service.py) — rozpoznawany także
# w nagłówku Authorization: Bearer (tak klucz wysyłają SDK OpenAI).
API_KEY_PREFIX = "gai_"

_TYPE_BY_STATUS = {
    400: "invalid_request_error",
    401: "authentication_error",
    403: "permission_error",
    404: "not_found_error",
    429: "rate_limit_error",
}


def error_type_for(status: int) -> str:
    return _TYPE_BY_STATUS.get(status, "api_error")


class GatewayError(Exception):
    """Błąd bramki zwracany klientowi w formacie OpenAI (main.py: exception handler)."""

    def __init__(
        self,
        status: int,
        message: str,
        *,
        code: Optional[str] = None,
        type: Optional[str] = None,
        param: Optional[str] = None,
        extra: Optional[dict[str, Any]] = None,
        legacy_detail: Any = None,
        headers: Optional[dict[str, str]] = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code
        self.type = type or error_type_for(status)
        self.param = param
        self.extra = extra or {}
        self.legacy_detail = message if legacy_detail is None else legacy_detail
        self.headers = headers

    def to_response(self) -> JSONResponse:
        return error_response(
            self.status, self.message, code=self.code, type=self.type, param=self.param,
            extra=self.extra, legacy_detail=self.legacy_detail, headers=self.headers,
        )


def error_body(
    message: str,
    *,
    type: str,
    code: Optional[str] = None,
    param: Optional[str] = None,
    extra: Optional[dict[str, Any]] = None,
    legacy_detail: Any = None,
) -> dict[str, Any]:
    error: dict[str, Any] = {"message": message, "type": type, "param": param, "code": code}
    for k, v in (extra or {}).items():
        error.setdefault(k, v)
    body: dict[str, Any] = {"error": error}
    if legacy_detail is not None:
        body["detail"] = legacy_detail
    return body


def error_response(
    status: int,
    message: str,
    *,
    code: Optional[str] = None,
    type: Optional[str] = None,
    param: Optional[str] = None,
    extra: Optional[dict[str, Any]] = None,
    legacy_detail: Any = None,
    headers: Optional[dict[str, str]] = None,
) -> JSONResponse:
    # Dialekt klienta (E8.4: /v1/messages, /v1/responses) — błąd w kształcie tego dostawcy.
    import dialects as _dialects
    dialect = _dialects.current()
    if dialect is not None:
        return JSONResponse(status_code=status,
                            content=dialect.error_body(status, message, code, param, extra), headers=headers)
    return JSONResponse(
        status_code=status,
        content=error_body(
            message, type=type or error_type_for(status), code=code, param=param,
            extra=extra, legacy_detail=legacy_detail,
        ),
        headers=headers,
    )


def from_http_exception(status: int, detail: Any, headers: Optional[dict[str, str]] = None) -> JSONResponse:
    """HTTPException (np. z FastAPI) → błąd w formacie OpenAI. Słownik detail:
    error/code → code, message/reason → message, pozostałe pola → dodatkowe pola błędu."""
    if isinstance(detail, dict):
        message = str(detail.get("message") or detail.get("reason") or detail.get("error") or "")
        code = detail.get("code") or detail.get("error")
        extra = {k: v for k, v in detail.items() if k not in ("message", "code", "error")}
        return error_response(status, message, code=code if isinstance(code, str) else None,
                              extra=extra, legacy_detail=detail, headers=headers)
    return error_response(status, str(detail), legacy_detail=detail, headers=headers)


# ── Parametry żądania przekazywane do modelu (LiteLLM) ────────────────────────

# Przekazywane bez zmian (po walidacji kształtu). "Miękkie" parametry są pomijane,
# gdy LiteLLM zgłasza, że dostawca ich nie obsługuje — nie zmieniają treści odpowiedzi.
PASSTHROUGH_PARAMS = ("response_format", "tools", "tool_choice", "top_p", "stop", "seed", "user",
                      "parallel_tool_calls")
SOFT_PARAMS = frozenset({"seed", "user", "parallel_tool_calls"})

_RESPONSE_FORMAT_TYPES = {"text", "json_object", "json_schema"}
_TOOL_CHOICE_MODES = {"none", "auto", "required"}


def _invalid(param: str) -> GatewayError:
    return GatewayError(400, t("errors.invalidParam", param=param), code="invalid_value", param=param)


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def extract_llm_params(body: dict[str, Any]) -> dict[str, Any]:
    """Waliduje i zwraca parametry do przekazania modelowi. Rzuca GatewayError 400."""
    if body.get("stream"):
        raise GatewayError(400, t("errors.streamNotSupported"), code="stream_not_supported", param="stream")
    n = body.get("n")
    if n is not None and n != 1:
        raise GatewayError(400, t("errors.unsupportedN"), code="unsupported_value", param="n")

    params: dict[str, Any] = {}
    for name in PASSTHROUGH_PARAMS:
        if name in body and body[name] is not None:
            params[name] = body[name]

    rf = params.get("response_format")
    if rf is not None:
        if not isinstance(rf, dict) or rf.get("type") not in _RESPONSE_FORMAT_TYPES:
            raise _invalid("response_format")
        if rf["type"] == "json_schema":
            schema = rf.get("json_schema")
            if not isinstance(schema, dict) or not isinstance(schema.get("name"), str):
                raise _invalid("response_format")
    tools = params.get("tools")
    if tools is not None and (not isinstance(tools, list) or not all(isinstance(x, dict) for x in tools)):
        raise _invalid("tools")
    tc = params.get("tool_choice")
    if tc is not None and not (isinstance(tc, dict) or tc in _TOOL_CHOICE_MODES):
        raise _invalid("tool_choice")
    if "top_p" in params and not _is_number(params["top_p"]):
        raise _invalid("top_p")
    stop = params.get("stop")
    if stop is not None and not (
        isinstance(stop, str) or (isinstance(stop, list) and len(stop) <= 4 and all(isinstance(s, str) for s in stop))
    ):
        raise _invalid("stop")
    if "seed" in params and (not isinstance(params["seed"], int) or isinstance(params["seed"], bool)):
        raise _invalid("seed")
    if "user" in params and not isinstance(params["user"], str):
        raise _invalid("user")
    if "parallel_tool_calls" in params and not isinstance(params["parallel_tool_calls"], bool):
        raise _invalid("parallel_tool_calls")

    for name in ("temperature", "max_tokens", "max_completion_tokens"):
        if body.get(name) is not None and not _is_number(body[name]):
            raise _invalid(name)
    return params


def wants_json(params: dict[str, Any]) -> bool:
    rf = params.get("response_format")
    return isinstance(rf, dict) and rf.get("type") in ("json_object", "json_schema")


# ── Atrybucja wywołania (audit_log.metadata.attribution) ──────────────────────

ATTRIBUTION_HEADERS = {
    "feature":  "X-GovAI-Feature",
    "end_user": "X-GovAI-End-User",
    "client":   "X-GovAI-Client",
}
ATTRIBUTION_MAX_LEN = 128
# Litery/cyfry (Unicode), podkreślenie i kilka znaków spotykanych w identyfikatorach.
# Reszta (znaki sterujące, cudzysłowy, nawiasy, HTML) jest usuwana.
_ATTR_DISALLOWED = re.compile(r"[^\w.\-:@/+=# ]", re.UNICODE)


def sanitize_attribution(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    cleaned = _ATTR_DISALLOWED.sub("", value.strip())[:ATTRIBUTION_MAX_LEN].strip()
    return cleaned or None


# Identyfikatory użytkowników aplikacji (end_user, user), które wyglądają na dane osobowe — e-mail,
# imię i nazwisko (spacja), numer telefonu — trafiają do audytu jako pseudonim HMAC kluczem bramki
# i organizacji (stały w obrębie organizacji). Nieprzejrzyste identyfikatory (UUID, user-17) bez zmian.
_PHONE_LIKE = re.compile(r"(?:\d[\s\-]?){7,}")
_ATTR_PSEUDONYM_KEY = (
    hmac.new(os.environ["PROVIDER_KEYS_SECRET"].encode(), b"govai-attribution-v1", hashlib.sha256).digest()
    if os.environ.get("PROVIDER_KEYS_SECRET") else b""
)


def _looks_personal(value: str) -> bool:
    return "@" in value or " " in value.strip() or bool(_PHONE_LIKE.search(value))


def pseudonymize_attribution(value: str, tenant_id: str) -> str:
    if not _looks_personal(value):
        return value
    data = f"{tenant_id}\x00{value.strip().lower()}".encode()
    digest = (hmac.new(_ATTR_PSEUDONYM_KEY, data, hashlib.sha256) if _ATTR_PSEUDONYM_KEY
              else hashlib.sha256(data)).hexdigest()
    return "p:" + digest[:20]


def build_attribution(headers: Any, body: dict[str, Any], state: Any) -> dict[str, str]:
    """Atrybucja z nagłówków X-GovAI-*, pola OpenAI "user" i uwierzytelnienia."""
    result: dict[str, str] = {}
    tenant_id = str(getattr(state, "tenant_id", "") or "")
    for key, header in ATTRIBUTION_HEADERS.items():
        value = sanitize_attribution(headers.get(header))
        if value:
            result[key] = pseudonymize_attribution(value, tenant_id) if key == "end_user" else value
    user = sanitize_attribution(body.get("user"))
    if user:
        result["user"] = pseudonymize_attribution(user, tenant_id)
    for key, attr in (("api_key_id", "auth_api_key_id"), ("auth_via", "auth_via"), ("user_id", "auth_user_id")):
        value = getattr(state, attr, None)
        if value:
            result[key] = str(value)
    return result


def pseudonymize_user(value: str) -> str:
    """Stabilny pseudonim pola "user" (gdy zawiera dane osobowe) — dostawca dostaje
    identyfikator do wykrywania nadużyć, ale nie dane osobowe."""
    return "govai-" + hashlib.sha256(value.encode()).hexdigest()[:24]


# ── Odpowiedź "oczekuje na nadzór człowieka" (HTTP 202) ───────────────────────

def oversight_pending_body(
    *, oversight_id: str, call_id: str, task_id: str, model: str, message: str,
) -> dict[str, Any]:
    """Treść HTTP 202: kształt chat.completion (SDK OpenAI ją sparsują) z pustą
    odpowiedzią i finish_reason "oversight_pending" + dotychczasowe pola
    (status, oversight_id, message, call_id, task_id)."""
    return {
        "id": f"govai-oversight-{oversight_id}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": None},
            "finish_reason": "oversight_pending",
        }],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        "status": "awaiting_oversight",
        "oversight_id": oversight_id,
        "message": message,
        "call_id": call_id,
        "task_id": task_id,
    }
