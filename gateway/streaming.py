"""
Strumieniowanie odpowiedzi (E8.3, docs/gateway-api.md §4a): bramka przekazuje fragmenty odpowiedzi modelu do klienta
jako SSE w kształcie dialektu, a skan PII wyjścia, hash, dziennik audytowy i dziennik treści robi po ostatnim fragmencie
(na pełnej treści). Polityki, PII wejścia i nadzór człowieka działają PRZED startem strumienia — jak bez strumienia.

Ten moduł: ramki SSE, akumulator stanu strumienia (tekst, wywołania narzędzi, usage), przywracanie pseudonimów
w locie i renderer dialektu OpenAI (chat.completion.chunk). Renderery innych dialektów: gateway/dialects/*.py.
"""
from __future__ import annotations

import json
from typing import Any, Optional


def sse(data: Any, event: Optional[str] = None) -> str:
    """Jedna ramka SSE. `data` str → bez kodowania (np. "[DONE]"); inaczej JSON."""
    payload = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    head = f"event: {event}\n" if event else ""
    return f"{head}data: {payload}\n\n"


class StreamState:
    """Akumulator strumienia: pełny tekst, wywołania narzędzi (po indeksie), finish_reason, usage.
    Po zakończeniu `completion()` daje kształt chat.completion — do audytu i do końcowych zdarzeń dialektów."""

    def __init__(self, response_id: str, created: int, model: str):
        self.response_id, self.created, self.model = response_id, created, model
        self.text = ""
        self.tool_calls: dict[int, dict[str, Any]] = {}
        self.finish_reason: Optional[str] = None
        self.usage: Optional[dict[str, int]] = None

    def add_text(self, delta: str) -> None:
        self.text += delta

    def add_tool_call(self, index: int, call_id: Optional[str], name: Optional[str], arguments: Optional[str]) -> bool:
        """Zwraca True, gdy to pierwszy fragment wywołania o tym indeksie (renderer otwiera nowy blok)."""
        first = index not in self.tool_calls
        tc = self.tool_calls.setdefault(index, {"id": None, "name": None, "arguments": ""})
        if call_id:
            tc["id"] = call_id
        if name:
            tc["name"] = name
        if arguments:
            tc["arguments"] += arguments
        return first

    def set_usage(self, usage: Any) -> None:
        if usage is None:
            return
        prompt = getattr(usage, "prompt_tokens", None) if not isinstance(usage, dict) else usage.get("prompt_tokens")
        completion = getattr(usage, "completion_tokens", None) if not isinstance(usage, dict) else usage.get("completion_tokens")
        if prompt is not None or completion is not None:
            self.usage = {"prompt_tokens": int(prompt or 0), "completion_tokens": int(completion or 0)}

    def ordered_tool_calls(self) -> list[tuple[int, dict[str, Any]]]:
        return sorted(self.tool_calls.items())

    def texts(self) -> list[str]:
        """Teksty do skanu PII wyjścia i hasha: treść + argumenty narzędzi (jak response_texts bez strumienia)."""
        return [t for t in [self.text, *(tc["arguments"] for _, tc in self.ordered_tool_calls())] if t]

    def completion(self) -> dict[str, Any]:
        message: dict[str, Any] = {"role": "assistant", "content": self.text or None}
        if self.tool_calls:
            message["tool_calls"] = [
                {"id": tc["id"] or f"call_{i}", "type": "function",
                 "function": {"name": tc["name"], "arguments": tc["arguments"]}}
                for i, tc in self.ordered_tool_calls()
            ]
        finish = self.finish_reason or ("tool_calls" if self.tool_calls else "stop")
        out: dict[str, Any] = {
            "id": self.response_id, "object": "chat.completion", "created": self.created, "model": self.model,
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        }
        if self.usage:
            out["usage"] = {**self.usage, "total_tokens": self.usage["prompt_tokens"] + self.usage["completion_tokens"]}
        return out


class PseudonymRestorer:
    """Przywracanie pseudonimów `[ETYKIETA_n]` w strumieniu: fragment może przecinać znacznik, więc tekst od ostatniego
    niezamkniętego `[` jest wstrzymywany do czasu `]` (albo przekroczenia długości znacznika) — opóźnienie rzędu
    jednego znacznika, bez utraty treści."""

    MAX_TOKEN = 48

    def __init__(self, pseudonymizer: Any):
        self._p = pseudonymizer
        self._buf = ""

    def feed(self, delta: str) -> str:
        self._buf += delta
        i = self._buf.rfind("[")
        if i == -1 or "]" in self._buf[i:] or len(self._buf) - i > self.MAX_TOKEN:
            out, self._buf = self._buf, ""
        else:
            out, self._buf = self._buf[:i], self._buf[i:]
        return self._p.restore(out) if out else ""

    def flush(self) -> str:
        out, self._buf = self._buf, ""
        return self._p.restore(out) if out else ""

    def restore(self, text: str) -> str:
        return self._p.restore(text)


class StreamRenderer:
    """Zdarzenia SSE dialektu OpenAI (chat.completion.chunk). Każda metoda zwraca listę gotowych ramek.
    Dialekty nadpisują (gateway/dialects/*.py)."""

    def __init__(self, state: StreamState, request: dict[str, Any]):
        self.state, self.request = state, request
        self._role_sent = False

    def _chunk(self, delta: dict[str, Any], finish_reason: Optional[str] = None) -> dict[str, Any]:
        if not self._role_sent:
            delta = {"role": "assistant", **delta}
            self._role_sent = True
        return {"id": self.state.response_id, "object": "chat.completion.chunk", "created": self.state.created,
                "model": self.state.model,
                "choices": [{"index": 0, "delta": delta, "logprobs": None, "finish_reason": finish_reason}]}

    def start(self) -> list[str]:
        return []

    def text(self, delta: str) -> list[str]:
        return [sse(self._chunk({"content": delta}))]

    def tool_call(self, index: int, call_id: Optional[str], name: Optional[str], arguments: str, first: bool) -> list[str]:
        tc: dict[str, Any] = {"index": index, "function": {"arguments": arguments or ""}}
        if first:
            tc["id"], tc["type"] = call_id or f"call_{index}", "function"
            tc["function"]["name"] = name
        return [sse(self._chunk({"tool_calls": [tc]}))]

    def end(self, finish_reason: str, usage: Optional[dict[str, int]]) -> list[str]:
        frames = [sse(self._chunk({}, finish_reason))]
        if usage:
            frames.append(sse({"id": self.state.response_id, "object": "chat.completion.chunk", "created": self.state.created,
                               "model": self.state.model, "choices": [],
                               "usage": {**usage, "total_tokens": usage["prompt_tokens"] + usage["completion_tokens"]}}))
        frames.append(sse("[DONE]"))
        return frames

    def error(self, body: dict[str, Any]) -> list[str]:
        """Błąd po wysłaniu nagłówków (200): zdarzenie z treścią błędu w kształcie dialektu, potem koniec strumienia."""
        return [sse(body)]


def split_for_demo(text: str, size: int = 24) -> list[str]:
    """Tryb demo: dzieli odpowiedź na fragmenty, żeby klient zobaczył strumień."""
    return [text[i:i + size] for i in range(0, len(text), size)] or [""]
