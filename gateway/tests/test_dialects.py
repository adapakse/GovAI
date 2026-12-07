"""E8.4 — dialekty Anthropic Messages i OpenAI Responses: translacja żądań i odpowiedzi (czyste funkcje)."""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest

from dialects import DIALECTS
from dialects.base import DialectError

A = DIALECTS["anthropic"]
R = DIALECTS["responses"]

COMPLETION = {"id": "chatcmpl-abc123", "model": "claude-haiku-4-5-20251001", "created": 1700000000,
              "choices": [{"index": 0, "finish_reason": "stop",
                           "message": {"role": "assistant", "content": "Cześć! W czym pomóc?"}}],
              "usage": {"prompt_tokens": 12, "completion_tokens": 7, "total_tokens": 19}}
TOOL_COMPLETION = {"id": "chatcmpl-tool", "model": "gpt-4.1-mini",
                   "choices": [{"index": 0, "finish_reason": "tool_calls",
                                "message": {"role": "assistant", "content": None,
                                            "tool_calls": [{"id": "call_1", "type": "function",
                                                            "function": {"name": "get_weather", "arguments": "{\"city\": \"Kraków\"}"}}]}}],
                   "usage": {"prompt_tokens": 30, "completion_tokens": 9}}


# ── Anthropic Messages ─────────────────────────────────────────────────────────

def test_anthropic_request_system_blocks_images_tools():
    body = {"model": "claude-haiku-4-5-20251001", "max_tokens": 256, "temperature": 0.2, "stop_sequences": ["END"],
            "system": [{"type": "text", "text": "Jesteś asystentem."}],
            "metadata": {"user_id": "u-42"},
            "messages": [
                {"role": "user", "content": [{"type": "text", "text": "Co jest na obrazku?"},
                                             {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}}]},
                {"role": "assistant", "content": [{"type": "text", "text": "Sprawdzę."},
                                                  {"type": "tool_use", "id": "toolu_1", "name": "lookup", "input": {"q": "x"}}]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "wynik"}]},
                {"role": "user", "content": "Dzięki"}],
            "tools": [{"name": "lookup", "description": "Szukaj", "input_schema": {"type": "object", "properties": {"q": {"type": "string"}}}}],
            "tool_choice": {"type": "any"}}
    out = A.to_internal(body)
    assert out["model"] == "claude-haiku-4-5-20251001" and out["max_tokens"] == 256 and out["stop"] == ["END"] and out["user"] == "u-42"
    msgs = out["messages"]
    assert msgs[0] == {"role": "system", "content": "Jesteś asystentem."}
    assert msgs[1]["role"] == "user" and msgs[1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,AAAA")
    assert msgs[2]["role"] == "assistant" and msgs[2]["content"] == "Sprawdzę." and msgs[2]["tool_calls"][0]["function"] == {"name": "lookup", "arguments": "{\"q\": \"x\"}"}
    assert msgs[3] == {"role": "tool", "tool_call_id": "toolu_1", "content": "wynik"}
    assert msgs[4] == {"role": "user", "content": "Dzięki"}
    assert out["tools"][0]["function"]["parameters"]["properties"]["q"]["type"] == "string" and out["tool_choice"] == "required"


def test_anthropic_unsupported_and_errors():
    assert A.to_internal({"model": "m", "messages": [], "stream": True})["stream"] is True
    with pytest.raises(DialectError, match="document"):
        A.to_internal({"model": "m", "messages": [{"role": "user", "content": [{"type": "document", "source": {}}]}]})
    with pytest.raises(DialectError, match="built-in"):
        A.to_internal({"model": "m", "messages": [], "tools": [{"type": "web_search_20250305", "name": "web_search"}]})
    err = A.error_body(401, "zły klucz", "invalid_api_key", None, None)
    assert err == {"type": "error", "error": {"type": "authentication_error", "message": "zły klucz", "code": "invalid_api_key"}}
    assert A.error_body(503, "x", None, None, None)["error"]["type"] == "overloaded_error"
    assert A.error_body(400, "x", "model_not_found", "model", {"allowed_models": ["a"]})["error"]["allowed_models"] == ["a"]


def test_anthropic_response_text_tools_and_oversight():
    out = A.from_completion(COMPLETION, {"model": "claude-haiku-4-5-20251001"})
    assert out["type"] == "message" and out["role"] == "assistant" and out["id"].startswith("msg_")
    assert out["content"] == [{"type": "text", "text": "Cześć! W czym pomóc?"}] and out["stop_reason"] == "end_turn"
    assert out["usage"] == {"input_tokens": 12, "output_tokens": 7}
    tool = A.from_completion(TOOL_COMPLETION, {"model": "gpt-4.1-mini"})
    assert tool["stop_reason"] == "tool_use" and tool["content"][0] == {"type": "tool_use", "id": "call_1", "name": "get_weather", "input": {"city": "Kraków"}}
    length = A.from_completion({**COMPLETION, "choices": [{**COMPLETION["choices"][0], "finish_reason": "length"}]}, {})
    assert length["stop_reason"] == "max_tokens"
    ov = A.oversight_pending({**COMPLETION, "choices": [{"index": 0, "finish_reason": "oversight_pending", "message": {"role": "assistant", "content": None}}],
                              "status": "awaiting_oversight", "oversight_id": "ov-1", "message": "czeka", "call_id": "c", "task_id": "t"}, {})
    assert ov["content"] == [] and ov["status"] == "awaiting_oversight" and ov["oversight_id"] == "ov-1"


# ── OpenAI Responses ───────────────────────────────────────────────────────────

def test_responses_request_input_forms_tools_format():
    body = {"model": "gpt-4.1-mini", "instructions": "Odpowiadaj krótko.", "max_output_tokens": 100, "user": "u-1",
            "input": [
                {"role": "user", "content": [{"type": "input_text", "text": "Co widać?"},
                                             {"type": "input_image", "image_url": "https://x/y.png"}]},
                {"type": "function_call", "call_id": "call_9", "name": "get_weather", "arguments": "{\"city\":\"Kraków\"}"},
                {"type": "function_call_output", "call_id": "call_9", "output": "15°C"},
                {"role": "user", "content": "Dzięki"}],
            "text": {"format": {"type": "json_schema", "name": "ans", "schema": {"type": "object"}, "strict": True}},
            "tools": [{"type": "function", "name": "get_weather", "description": "Pogoda", "parameters": {"type": "object"}, "strict": True}],
            "tool_choice": "auto"}
    out = R.to_internal(body)
    assert out["max_tokens"] == 100 and out["user"] == "u-1"
    msgs = out["messages"]
    assert msgs[0] == {"role": "system", "content": "Odpowiadaj krótko."}
    assert msgs[1]["content"][0] == {"type": "text", "text": "Co widać?"} and msgs[1]["content"][1]["image_url"]["url"] == "https://x/y.png"
    assert msgs[2]["role"] == "assistant" and msgs[2]["tool_calls"][0]["id"] == "call_9"
    assert msgs[3] == {"role": "tool", "tool_call_id": "call_9", "content": "15°C"}
    assert msgs[4] == {"role": "user", "content": "Dzięki"}
    assert out["response_format"]["json_schema"] == {"name": "ans", "schema": {"type": "object"}, "strict": True}
    assert out["tools"][0]["function"]["name"] == "get_weather" and out["tools"][0]["function"]["strict"] is True
    assert R.to_internal({"model": "m", "input": "cześć"})["messages"] == [{"role": "user", "content": "cześć"}]


def test_responses_unsupported():
    with pytest.raises(DialectError, match="previous_response_id"):
        R.to_internal({"model": "m", "input": "x", "previous_response_id": "resp_1"})
    with pytest.raises(DialectError, match="built-in"):
        R.to_internal({"model": "m", "input": "x", "tools": [{"type": "web_search_preview"}]})
    assert R.to_internal({"model": "m", "input": "x", "stream": True})["stream"] is True
    assert R.error_body(400, "x", "unsupported_value", "previous_response_id", None)["error"]["type"] == "invalid_request_error"


def test_responses_response_text_tools_oversight():
    out = R.from_completion(COMPLETION, {"model": "claude-haiku-4-5-20251001", "metadata": {"k": "v"}})
    assert out["object"] == "response" and out["status"] == "completed" and out["id"].startswith("resp_")
    assert out["output"][0]["type"] == "message" and out["output"][0]["content"][0] == {"type": "output_text", "text": "Cześć! W czym pomóc?", "annotations": []}
    assert out["usage"] == {"input_tokens": 12, "output_tokens": 7, "total_tokens": 19} and out["metadata"] == {"k": "v"}
    tool = R.from_completion(TOOL_COMPLETION, {})
    assert tool["output"][0]["type"] == "function_call" and tool["output"][0]["call_id"] == "call_1"
    assert json.loads(tool["output"][0]["arguments"]) == {"city": "Kraków"}
    length = R.from_completion({**COMPLETION, "choices": [{**COMPLETION["choices"][0], "finish_reason": "length"}]}, {})
    assert length["status"] == "incomplete" and length["incomplete_details"] == {"reason": "max_output_tokens"}
    ov = R.oversight_pending({**COMPLETION, "status": "awaiting_oversight", "oversight_id": "ov-1"}, {})
    assert ov["output"] == [] and ov["incomplete_details"] == {"reason": "oversight_pending"} and ov["oversight_id"] == "ov-1"


# ── Gemini (natywny generateContent) ───────────────────────────────────────────

G = DIALECTS["gemini"]


def test_gemini_request_contents_config_tools():
    body = {"systemInstruction": {"parts": [{"text": "Jesteś asystentem."}]},
            "contents": [
                {"role": "user", "parts": [{"text": "Co widać?"}, {"inlineData": {"mimeType": "image/jpeg", "data": "QUJD"}}]},
                {"role": "model", "parts": [{"functionCall": {"name": "lookup", "args": {"q": "x"}}}]},
                {"role": "user", "parts": [{"functionResponse": {"name": "lookup", "response": {"r": 1}}}]},
                {"role": "user", "parts": [{"text": "Dzięki"}]}],
            "generationConfig": {"temperature": 0.1, "topP": 0.9, "maxOutputTokens": 128, "stopSequences": ["END"],
                                 "responseMimeType": "application/json", "responseSchema": {"type": "object"}},
            "tools": [{"functionDeclarations": [{"name": "lookup", "description": "d", "parameters": {"type": "object"}}]}],
            "toolConfig": {"functionCallingConfig": {"mode": "ANY", "allowedFunctionNames": ["lookup"]}}}
    out = G.to_internal(body)
    msgs = out["messages"]
    assert msgs[0] == {"role": "system", "content": "Jesteś asystentem."}
    assert msgs[1]["content"][1]["image_url"]["url"] == "data:image/jpeg;base64,QUJD"
    assert msgs[2]["role"] == "assistant" and msgs[2]["tool_calls"][0] == {"id": "call_lookup", "type": "function",
                                                                             "function": {"name": "lookup", "arguments": "{\"q\": \"x\"}"}}
    assert msgs[3] == {"role": "tool", "tool_call_id": "call_lookup", "content": "{\"r\": 1}"}
    assert msgs[4] == {"role": "user", "content": "Dzięki"}
    assert out["max_tokens"] == 128 and out["top_p"] == 0.9 and out["stop"] == ["END"]
    assert out["response_format"]["type"] == "json_schema" and out["tools"][0]["function"]["name"] == "lookup"
    assert out["tool_choice"] == {"type": "function", "function": {"name": "lookup"}}
    assert G.to_internal({"contents": {"parts": [{"text": "hej"}]}})["messages"] == [{"role": "user", "content": "hej"}]


def test_gemini_unsupported_and_errors():
    with pytest.raises(DialectError, match="fileData"):
        G.to_internal({"contents": [{"parts": [{"fileData": {"fileUri": "x"}}]}]})
    with pytest.raises(DialectError, match="built-in"):
        G.to_internal({"contents": [{"parts": [{"text": "x"}]}], "tools": [{"googleSearch": {}}]})
    with pytest.raises(DialectError, match="cachedContent"):
        G.to_internal({"contents": [], "cachedContent": "cachedContents/abc"})
    err = G.error_body(401, "zły klucz", "invalid_api_key", None, None)
    assert err["error"]["code"] == 401 and err["error"]["status"] == "UNAUTHENTICATED"
    assert err["error"]["details"][0]["reason"] == "invalid_api_key"
    assert G.error_body(400, "x", None, "model", {"allowed_models": ["a"]})["error"]["details"][0]["allowed_models"] == ["a"]


def test_gemini_response_and_oversight():
    out = G.from_completion(COMPLETION, {})
    cand = out["candidates"][0]
    assert cand["content"] == {"role": "model", "parts": [{"text": "Cześć! W czym pomóc?"}]} and cand["finishReason"] == "STOP"
    assert out["usageMetadata"] == {"promptTokenCount": 12, "candidatesTokenCount": 7, "totalTokenCount": 19}
    tool = G.from_completion(TOOL_COMPLETION, {})
    assert tool["candidates"][0]["content"]["parts"][0] == {"functionCall": {"name": "get_weather", "args": {"city": "Kraków"}}}
    length = G.from_completion({**COMPLETION, "choices": [{**COMPLETION["choices"][0], "finish_reason": "length"}]}, {})
    assert length["candidates"][0]["finishReason"] == "MAX_TOKENS"
    ov = G.oversight_pending({**COMPLETION, "status": "awaiting_oversight", "oversight_id": "ov-1"}, {})
    assert ov["candidates"][0]["content"]["parts"] == [] and ov["oversight_id"] == "ov-1"


# ── E8.3 — renderery strumienia i przywracanie pseudonimów (czyste funkcje) ────

import json as _json
from streaming import PseudonymRestorer, StreamState, sse


def _events(frames):
    out = []
    for raw in "".join(frames).split("\n\n"):
        if not raw.strip():
            continue
        ev, data = None, None
        for line in raw.split("\n"):
            if line.startswith("event: "):
                ev = line[7:]
            elif line.startswith("data: "):
                data = line[6:]
        out.append((ev, data if data == "[DONE]" else _json.loads(data)))
    return out


def _run(renderer, state):
    frames = list(renderer.start())
    for piece in ("Cześć", ", świecie"):
        state.add_text(piece)
        frames += renderer.text(piece)
    first = state.add_tool_call(0, "call_1", "notify", "{\"n\"")
    frames += renderer.tool_call(0, "call_1", "notify", "{\"n\"", first)
    state.add_tool_call(0, None, None, ": 1}")
    frames += renderer.tool_call(0, None, None, ": 1}", False)
    state.usage = {"prompt_tokens": 10, "completion_tokens": 5}
    frames += renderer.end("tool_calls", state.usage)
    return _events(frames)


def test_stream_state_completion_and_openai_renderer():
    state = StreamState("chatcmpl-x", 1700000000, "gpt-4o")
    ev = _run(DIALECTS["anthropic"].__class__.__mro__[1]().stream_renderer(state, {}), state)   # Dialect() = OpenAI
    data = [d for _, d in ev]
    assert data[0]["object"] == "chat.completion.chunk" and data[0]["choices"][0]["delta"] == {"role": "assistant", "content": "Cześć"}
    assert data[2]["choices"][0]["delta"]["tool_calls"][0] == {"index": 0, "id": "call_1", "type": "function",
                                                               "function": {"arguments": "{\"n\"", "name": "notify"}}
    assert data[3]["choices"][0]["delta"]["tool_calls"][0]["function"] == {"arguments": ": 1}"}
    assert data[4]["choices"][0]["finish_reason"] == "tool_calls" and data[5]["usage"]["total_tokens"] == 15 and data[6] == "[DONE]"
    comp = state.completion()
    assert comp["choices"][0]["message"]["content"] == "Cześć, świecie"
    assert comp["choices"][0]["message"]["tool_calls"][0]["function"] == {"name": "notify", "arguments": "{\"n\": 1}"}
    assert state.texts() == ["Cześć, świecie", "{\"n\": 1}"]


def test_anthropic_stream_renderer_events():
    state = StreamState("chatcmpl-x", 1, "m")
    ev = _run(DIALECTS["anthropic"].stream_renderer(state, {}), state)
    kinds = [e for e, _ in ev]
    assert kinds == ["message_start", "content_block_start", "content_block_delta", "content_block_delta", "content_block_stop",
                     "content_block_start", "content_block_delta", "content_block_delta", "content_block_stop", "message_delta", "message_stop"]
    assert ev[0][1]["message"]["type"] == "message" and ev[2][1]["delta"] == {"type": "text_delta", "text": "Cześć"}
    assert ev[5][1]["content_block"] == {"type": "tool_use", "id": "call_1", "name": "notify", "input": {}} and ev[5][1]["index"] == 1
    assert ev[6][1]["delta"] == {"type": "input_json_delta", "partial_json": "{\"n\""}
    assert ev[9][1]["delta"]["stop_reason"] == "tool_use" and ev[9][1]["usage"] == {"input_tokens": 10, "output_tokens": 5}
    err = _events(DIALECTS["anthropic"].stream_renderer(state, {}).error({"type": "error", "error": {"type": "api_error", "message": "x"}}))
    assert err == [("error", {"type": "error", "error": {"type": "api_error", "message": "x"}})]


def test_responses_stream_renderer_events():
    state = StreamState("chatcmpl-x", 1, "m")
    ev = _run(DIALECTS["responses"].stream_renderer(state, {"metadata": {"k": "v"}}), state)
    kinds = [e for e, _ in ev]
    assert kinds[:5] == ["response.created", "response.in_progress", "response.output_item.added", "response.content_part.added",
                         "response.output_text.delta"]
    assert "response.function_call_arguments.delta" in kinds and kinds[-1] == "response.completed"
    assert [d["sequence_number"] for _, d in ev] == list(range(len(ev)))
    done = ev[-1][1]["response"]
    assert done["status"] == "completed" and done["output"][0]["content"][0]["text"] == "Cześć, świecie"
    assert done["output"][1] == {k: v for k, v in done["output"][1].items()} and done["output"][1]["type"] == "function_call"
    assert done["output"][1]["arguments"] == "{\"n\": 1}" and done["usage"]["total_tokens"] == 15 and done["metadata"] == {"k": "v"}


def test_gemini_stream_renderer_events():
    state = StreamState("chatcmpl-x", 1, "m")
    ev = _run(DIALECTS["gemini"].stream_renderer(state, {}), state)
    data = [d for _, d in ev]
    assert data[0]["candidates"][0]["content"]["parts"] == [{"text": "Cześć"}] and "finishReason" not in data[0]["candidates"][0]
    last = data[-1]
    assert last["candidates"][0]["finishReason"] == "STOP"
    assert last["candidates"][0]["content"]["parts"] == [{"functionCall": {"name": "notify", "args": {"n": 1}}}]
    assert last["usageMetadata"]["totalTokenCount"] == 15


def test_pseudonym_restorer_holds_back_split_tokens():
    class P:
        def restore(self, text):
            return text.replace("[PERSON_1]", "Jan Kowalski")
    r = PseudonymRestorer(P())
    out = r.feed("Klient [PER")
    assert out == "Klient "
    out += r.feed("SON_1] dzwonił")
    assert out == "Klient Jan Kowalski dzwonił"
    assert r.feed(" [x") == " " and r.flush() == "[x"
    r2 = PseudonymRestorer(P())
    assert r2.feed("[" + "a" * 60) == "[" + "a" * 60   # za długie na znacznik — wypuszczone
    assert sse("[DONE]") == "data: [DONE]\n\n" and sse({"a": 1}, "x") == "event: x\ndata: {\"a\":1}\n\n"
