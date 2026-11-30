"""Testy odczytu treści wiadomości (lista części, tool_calls) i skanu PII na niej."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest

from message_content import has_images, messages_text, replace_segment, response_texts
from openai_compat import extract_llm_params, sanitize_attribution, GatewayError
from pii_scanner import PIIScanner
from services.data_sensitivity import DataSensitivityClassifier

# base64 zawiera ciąg, który jako tekst trafiłby we wzorce (NDA, PESEL-like)
IMG = {"type": "image_url", "image_url": {"url": "data:image/png;base64,NDA 90010112345 AAAA"}}


def test_messages_text_skips_images_and_reads_tool_calls():
    msgs = [
        {"role": "user", "content": [{"type": "text", "text": "Opisz"}, IMG]},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "1", "type": "function", "function": {"name": "f", "arguments": "{\"a\": 1}"}}]},
    ]
    text = messages_text(msgs)
    assert "Opisz" in text and "{\"a\": 1}" in text
    assert "base64" not in text and "NDA" not in text
    assert has_images(msgs)
    assert not has_images([{"role": "user", "content": "x"}])


def test_replace_segment_does_not_mutate():
    msg = {"role": "user", "content": [{"type": "text", "text": "a"}, IMG]}
    new = replace_segment(msg, ("content", 0), "b")
    assert new["content"][0]["text"] == "b" and msg["content"][0]["text"] == "a"
    assert new["content"][1] is IMG


def test_response_texts_null_content():
    assert response_texts({"role": "assistant", "content": None}) == []
    assert response_texts(None) == []


def test_sensitivity_ignores_base64():
    msgs = [{"role": "user", "content": [{"type": "text", "text": "Opisz obrazek"}, IMG]}]
    assert DataSensitivityClassifier().classify(msgs).level == "public"


@pytest.fixture(scope="module")
def scanner():
    return PIIScanner()


def test_scan_list_content_and_tool_args(scanner):
    msgs = [
        {"role": "user", "content": [{"type": "text", "text": "PESEL klienta: 90010112345"}, IMG]},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "1", "type": "function",
         "function": {"name": "mail", "arguments": "{\"to\": \"jan.kowalski@bank.pl\"}"}}]},
    ]
    result = scanner.scan(msgs)
    assert {"PL_PESEL", "EMAIL_ADDRESS"} <= set(result.pii_categories)
    red = result.redacted_messages
    assert "90010112345" not in red[0]["content"][0]["text"]
    assert red[0]["content"][1] == IMG
    assert "jan.kowalski@bank.pl" not in red[1]["tool_calls"][0]["function"]["arguments"]
    assert red[1]["content"] is None


def test_scan_without_mask_keeps_messages(scanner):
    msgs = [{"role": "user", "content": "PESEL 90010112345"}]
    result = scanner.scan(msgs, mask=False)
    assert result.has_pii and result.redacted_messages == msgs


def test_scan_text_none(scanner):
    assert scanner.scan_text(None) == []


def test_sanitize_attribution():
    assert sanitize_attribution("  crm/1.2 ") == "crm/1.2"
    assert sanitize_attribution("a\x00b\"c'<d>") == "abcd"
    assert len(sanitize_attribution("x" * 500)) == 128
    assert sanitize_attribution(123) is None and sanitize_attribution("<>") is None


def test_extract_params_ignores_unknown_and_none():
    params = extract_llm_params({"messages": [], "logit_bias": {"1": 2}, "top_p": None, "seed": 3})
    assert params == {"seed": 3}
    with pytest.raises(GatewayError):
        extract_llm_params({"seed": True})
