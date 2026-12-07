"""
Dialekty API po stronie klienta (E8.4, docs/local-gateway-zero-change.md §3): bramka udaje dostawcę, którego kod
klienta już używa. Rdzeń (klucz → agent, PII, polityki, nadzór, wybór dostawcy, audyt) pracuje na formacie OpenAI
Chat Completions; dialekt to para translatorów na brzegach — żądanie → format wewnętrzny, odpowiedź/błąd → kształt
dialektu. Nowy dialekt = jeden moduł z klasą Dialect, bez dotykania rdzenia.
"""
from __future__ import annotations

from dialects.base import Dialect, DialectError
from dialects.anthropic import AnthropicMessagesDialect
from dialects.responses import ResponsesDialect
from dialects.gemini import GeminiDialect

OPENAI = Dialect()   # dialekt domyślny (chat completions) — renderer strumienia, kształt błędów OpenAI

DIALECTS: dict[str, Dialect] = {
    AnthropicMessagesDialect.name: AnthropicMessagesDialect(),
    ResponsesDialect.name: ResponsesDialect(),
    GeminiDialect.name: GeminiDialect(),
}

__all__ = ["Dialect", "DialectError", "DIALECTS", "AnthropicMessagesDialect", "ResponsesDialect", "GeminiDialect"]

# Ścieżka → dialekt. AuthMiddleware ustawia bieżący dialekt na początku żądania (contextvar), żeby błędy
# zgłaszane przed trasą (401, 503) i przez handlery wyjątków miały kształt dialektu, nie OpenAI.
import contextvars as _contextvars
from typing import Optional as _Optional

ROUTES: dict[str, str] = {"/v1/messages": "anthropic", "/v1/responses": "responses"}
_current: _contextvars.ContextVar[_Optional[Dialect]] = _contextvars.ContextVar("govai_dialect", default=None)


def dialect_for_path(path: str) -> _Optional[Dialect]:
    name = ROUTES.get(path.rstrip("/") or "/")
    if name is None and (path.startswith("/v1beta/models/") or path.startswith("/v1/models/")):
        name = "gemini"   # /v1beta/models/{model}:generateContent
    return DIALECTS.get(name) if name else None


def set_current(dialect: _Optional[Dialect]) -> None:
    _current.set(dialect)


def current() -> _Optional[Dialect]:
    return _current.get()
