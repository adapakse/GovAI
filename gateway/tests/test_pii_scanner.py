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
    messages = [{"role": "user", "content": "PESEL klienta: 80031307910"}]
    result = scanner.scan(messages)
    assert result.has_pii is True
    assert "PL_PESEL" in result.pii_categories
    assert "80031307910" not in result.redacted_messages[0]["content"]


def test_detects_email(scanner):
    messages = [{"role": "user", "content": "Wyślij odpowiedź na adres jan.kowalski@bank.pl"}]
    result = scanner.scan(messages)
    assert result.has_pii is True
    assert "EMAIL_ADDRESS" in result.pii_categories
    assert "jan.kowalski@bank.pl" not in result.redacted_messages[0]["content"]


def test_redacts_multiple_entities(scanner):
    messages = [{
        "role": "user",
        "content": "Klient Jan Kowalski, PESEL 80031307910, email jan@test.pl pyta o kredyt.",
    }]
    result = scanner.scan(messages)
    assert result.has_pii is True
    assert result.pii_count >= 2
    content = result.redacted_messages[0]["content"]
    assert "80031307910" not in content
    assert "jan@test.pl" not in content


def test_preserves_message_role(scanner):
    messages = [
        {"role": "system", "content": "Jesteś asystentem."},
        {"role": "user", "content": "Moje PESEL to 80031307910"},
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


# ── E1.4: profil PII (kategoria × źródło → akcja), sumy kontrolne, role ──────────

from pii_profile import TEMPLATES, PIIProfile, from_legacy_mode
from pii_scanner import nip_valid, pesel_valid


def test_checksums():
    assert pesel_valid("80031307910") and not pesel_valid("90010112345")
    assert nip_valid("5252248481") and not nip_valid("5252248480")


def test_invalid_checksum_numbers_not_detected(scanner):
    text = "Numer zamówienia 90010112345 i kod 5252248480 do odbioru."
    result = scanner.scan([{"role": "user", "content": text}])
    assert result.redacted_messages[0]["content"] == text, result.pii_categories


def test_role_word_not_a_person(scanner):
    result = scanner.scan([{"role": "user", "content": "Handlowiec: proszę o ofertę. Klient: dziękuję."}])
    assert "PERSON" not in result.pii_categories


def test_legacy_mask_profile_audits_nip_but_masks_person(scanner):
    text = "Firma o NIP 5252248481, prezes Jan Kowalski, tel. 600 700 800."
    res = scanner.scan_with_profile([{"role": "user", "content": text}], from_legacy_mode("mask"))
    out = res.messages[0]["content"]
    assert "5252248481" in out                       # NIP = dane firmy → tylko audyt
    assert "Kowalski" not in out and "600 700 800" not in out
    assert res.actions["PL_NIP"] == "audit" and res.actions["PERSON"] == "mask"
    assert "business_id" in res.groups and "person_contact" in res.groups
    assert not res.blocking


def test_legacy_block_profile_blocks_person_not_nip(scanner):
    res = scanner.scan_with_profile([{"role": "user", "content": "NIP 5252248481"}], from_legacy_mode("block"))
    assert res.has_pii and not res.blocking
    res = scanner.scan_with_profile([{"role": "user", "content": "Jan Kowalski, 600 700 800"}], from_legacy_mode("block"))
    assert set(res.blocking) >= {"PERSON", "PHONE_NUMBER"}


def test_pseudonymize_is_consistent_and_reversible(scanner):
    text = ("Proszę oddzwonić do Jana Kowalskiego pod 600 700 800, potem do Anny Nowak pod 601 234 567. "
            "Jan Kowalski pytał też o fakturę.")
    res = scanner.scan_with_profile([{"role": "user", "content": text}], TEMPLATES["conversation_analysis"])
    out = res.messages[0]["content"]
    assert "Kowalsk" not in out and "Nowak" not in out and "600 700 800" not in out
    tokens = sorted(set(__import__("re").findall(r"\[[A-Z]+_\d+\]", out)))
    assert any(t.startswith("[OSOBA_") for t in tokens) and any(t.startswith("[TEL_") for t in tokens)
    # odpowiedź modelu z pseudonimami → aplikacja dostaje wartości z powrotem
    answer = f"Oddzwoń do {tokens[0]} i {tokens[1]}."
    restored = res.pseudonymizer.restore(answer)
    assert "[" not in restored and ("Kowalsk" in restored or "Nowak" in restored or "600 700 800" in restored)


def test_system_role_never_transformed_by_profile(scanner):
    system = {"role": "system", "content": "Odpowiadaj po polsku. Kontakt: Jan Kowalski, 600 700 800."}
    res = scanner.scan_with_profile([system, {"role": "user", "content": "Cześć"}], TEMPLATES["strict"])
    assert res.messages[0] == system and res.count == 0


def test_source_override_tool_vs_user(scanner):
    profile = PIIProfile(name="t", default="mask", by_source={"tool": {"person_contact": "allow"}})
    msgs = [{"role": "user", "content": "Klientka Anna Nowak dzwoni."},
            {"role": "tool", "content": "Prezes: Piotr Wiśniewski, biuro@firma.pl"}]
    res = scanner.scan_with_profile(msgs, profile)
    assert "Nowak" not in res.messages[0]["content"]
    assert res.messages[1]["content"] == msgs[1]["content"]


# ── E1.6: profil z JSONB agenta i tryb cienia ──────────────────────────────────

from pii_profile import from_agent_config, template_config, validate_config


def test_from_agent_config_defaults_and_shadow():
    profile, shadow = from_agent_config(None, "block")
    assert profile.name == "legacy:block" and not shadow
    profile, shadow = from_agent_config({"template": "b2b_enrichment", "default": "audit",
                                         "by_category": {"business_id": "allow", "bogus": "mask"},
                                         "by_source": {"system": {"person_contact": "block"}, "tool": {"financial": "allow"}},
                                         "shadow": True}, "mask")
    assert shadow and profile.name == "b2b_enrichment"
    assert profile.action("PL_NIP", "user") == "allow" and profile.action("PERSON", "user") == "audit"
    assert "system" not in profile.by_source and profile.action("IBAN_CODE", "tool") == "allow"


def test_validate_config_reports_fields():
    assert validate_config(template_config("strict")) == []
    errors = validate_config({"default": "x", "by_category": {"nope": "mask", "financial": "y"},
                              "by_source": {"system": {}}, "template": "ghost"})
    assert {"default", "by_category.nope", "by_category.financial", "by_source.system", "template"} <= set(errors)
