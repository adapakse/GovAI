"""Testy jednostkowe skanera PII."""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest
from pii_scanner import PIIScanner


@pytest.fixture(scope="module")
def scanner():
    return PIIScanner()


def test_no_pii_returns_original(scanner):
    messages = [{"role": "user", "content": "Kiedy zostanie przelana rata kredytu?"}]
    result = scanner.scan(messages)
    assert result.has_pii is False
    assert result.pii_count == 0
    assert result.redacted_messages[0]["content"] == messages[0]["content"]


def test_detects_pesel(scanner):
    messages = [{"role": "user", "content": "PESEL klienta: 90010112345"}]
    result = scanner.scan(messages)
    assert result.has_pii is True
    assert "PL_PESEL" in result.pii_categories
    assert "90010112345" not in result.redacted_messages[0]["content"]


def test_detects_email(scanner):
    messages = [{"role": "user", "content": "Wyślij odpowiedź na adres jan.kowalski@bank.pl"}]
    result = scanner.scan(messages)
    assert result.has_pii is True
    assert "EMAIL_ADDRESS" in result.pii_categories
    assert "jan.kowalski@bank.pl" not in result.redacted_messages[0]["content"]


def test_redacts_multiple_entities(scanner):
    messages = [{
        "role": "user",
        "content": "Klient Jan Kowalski, PESEL 90010112345, email jan@test.pl pyta o kredyt.",
    }]
    result = scanner.scan(messages)
    assert result.has_pii is True
    assert result.pii_count >= 2
    content = result.redacted_messages[0]["content"]
    assert "90010112345" not in content
    assert "jan@test.pl" not in content


def test_preserves_message_role(scanner):
    messages = [
        {"role": "system", "content": "Jesteś asystentem."},
        {"role": "user", "content": "Moje PESEL to 90010112345"},
    ]
    result = scanner.scan(messages)
    assert result.redacted_messages[0]["role"] == "system"
    assert result.redacted_messages[1]["role"] == "user"


# ── Polski NER i telefony (2026-12-02: na PROD nazwiska i telefony nie były wykrywane) ──

def test_detects_polish_person_name_inflected(scanner):
    messages = [{"role": "user", "content": "Czy rozmawiam z Janem Kowalskim w sprawie wyjazdów?"}]
    result = scanner.scan(messages)
    assert "PERSON" in result.pii_categories
    assert "Kowalskim" not in result.redacted_messages[0]["content"]


def test_detects_polish_location(scanner):
    messages = [{"role": "user", "content": "Anna Nowak przyjeżdża jutro z Krakowa."}]
    result = scanner.scan(messages)
    assert {"PERSON", "LOCATION"} <= set(result.pii_categories)


@pytest.mark.parametrize("phone", ["600 700 800", "+48 601 234 567", "601-234-567"])
def test_detects_polish_phone_without_context(scanner, phone):
    messages = [{"role": "user", "content": f"Klient prosi o kontakt pod {phone} po południu."}]
    result = scanner.scan(messages)
    assert "PHONE_NUMBER" in result.pii_categories
    assert phone not in result.redacted_messages[0]["content"]


def test_audit_mode_detects_without_masking(scanner):
    text = "Proszę oddzwonić do Jana Kowalskiego pod 600 700 800."
    result = scanner.scan([{"role": "user", "content": text}], mask=False)
    assert result.pii_count >= 2
    assert result.redacted_messages[0]["content"] == text


# ── E0 (2026-12-03): rola system bez transformacji, terminy techniczne nie są PII ──

def test_system_message_not_masked_nor_counted(scanner):
    system = {"role": "system", "content": "Zwróć wynik jako JSON. Kontakt do autora: Jan Kowalski, 600 700 800."}
    user = {"role": "user", "content": "Streść rozmowę z Anną Nowak."}
    result = scanner.scan([system, user])
    assert result.redacted_messages[0] == system
    assert "Nowak" not in result.redacted_messages[1]["content"]
    assert result.pii_count >= 1


@pytest.mark.parametrize("text", [
    "Zwróć odpowiedź w formacie JSON z polami summary i score.",
    "Wyślij raport PDF przez API do systemu ERP.",
    "Identyfikator zadania job_42_crm, kod ISO-A1, schemat XML.",
])
def test_technical_terms_not_detected(scanner, text):
    result = scanner.scan([{"role": "user", "content": text}])
    assert result.redacted_messages[0]["content"] == text, result.pii_categories
