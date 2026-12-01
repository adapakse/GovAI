"""
Odczyt treści wiadomości w formacie OpenAI Chat Completions.

`content` wiadomości może być:
  - tekstem (str),
  - None (np. asystent z samymi tool_calls),
  - listą części: [{"type": "text", "text": "..."}, {"type": "image_url", ...}, ...].
Asystent może mieć `tool_calls` z argumentami funkcji (tekst JSON).

Skan PII, polityki, klasyfikator wrażliwości i kolejka nadzoru czytają tekst
wyłącznie przez te funkcje — obrazy (często base64) nigdy nie są zamieniane na tekst.
"""
from __future__ import annotations

from typing import Any, Iterator

# Ścieżka segmentu tekstu w wiadomości:
#   ("content",)                               — content będący tekstem
#   ("content", i)                             — i-ta część listy content (type=text)
#   ("tool_calls", i)                          — argumenty i-tego wywołania narzędzia
Path = tuple


def iter_text_segments(message: dict) -> Iterator[tuple[Path, str]]:
    """Segmenty tekstu jednej wiadomości (ścieżka, tekst) — bez obrazów i innych mediów."""
    if not isinstance(message, dict):
        return
    content = message.get("content")
    if isinstance(content, str):
        yield ("content",), content
    elif isinstance(content, list):
        for i, part in enumerate(content):
            if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
                yield ("content", i), part["text"]
    tool_calls = message.get("tool_calls")
    if isinstance(tool_calls, list):
        for i, call in enumerate(tool_calls):
            fn = call.get("function") if isinstance(call, dict) else None
            args = fn.get("arguments") if isinstance(fn, dict) else None
            if isinstance(args, str):
                yield ("tool_calls", i), args


def message_text(message: dict) -> str:
    """Cały tekst wiadomości (części tekstowe + argumenty narzędzi), bez mediów."""
    return " ".join(text for _, text in iter_text_segments(message))


def messages_text(messages: list[dict]) -> str:
    return " ".join(message_text(m) for m in messages if isinstance(m, dict))


def has_images(messages: list[dict]) -> bool:
    """True, gdy którakolwiek wiadomość zawiera część nietekstową typu obraz."""
    for m in messages:
        content = m.get("content") if isinstance(m, dict) else None
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") in ("image_url", "image", "input_image"):
                    return True
    return False


def replace_segment(message: dict, path: Path, new_text: str) -> dict:
    """Kopia wiadomości z podmienionym segmentem tekstu (oryginał bez zmian)."""
    msg = dict(message)
    if path == ("content",):
        msg["content"] = new_text
    elif path[0] == "content":
        parts = list(msg["content"])
        parts[path[1]] = {**parts[path[1]], "text": new_text}
        msg["content"] = parts
    elif path[0] == "tool_calls":
        calls = list(msg["tool_calls"])
        call = dict(calls[path[1]])
        call["function"] = {**call["function"], "arguments": new_text}
        calls[path[1]] = call
        msg["tool_calls"] = calls
    return msg


def response_texts(message: Any) -> list[str]:
    """Teksty odpowiedzi modelu (content + argumenty tool_calls) — obiekt LiteLLM lub dict."""
    if message is None:
        return []
    if not isinstance(message, dict):
        message = message.model_dump() if hasattr(message, "model_dump") else dict(message)
    return [text for _, text in iter_text_segments(message) if text]
