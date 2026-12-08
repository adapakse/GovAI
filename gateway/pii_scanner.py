import hashlib
import logging
import re
from typing import Optional

from presidio_analyzer import AnalyzerEngine, Pattern, PatternRecognizer, RecognizerResult
from presidio_analyzer.nlp_engine import NlpEngineProvider
from presidio_anonymizer import AnonymizerEngine
from presidio_anonymizer.entities import OperatorConfig

import app_settings
from config import settings
from message_content import iter_text_segments, replace_segment
from models import PIIScanResult
from pii_profile import ENTITY_CATEGORY, PIIProfile, Pseudonymizer, mask_token

logger = logging.getLogger(__name__)


# ── Walidacja sum kontrolnych (E1.4): ciąg cyfr pasujący do wzoru, ale z błędną sumą, nie jest
# numerem — eliminuje większość fałszywych trafień „ciągów cyfr” (numery zamówień, kody).

def pesel_valid(digits: str) -> bool:
    d = [int(c) for c in digits if c.isdigit()]
    if len(d) != 11:
        return False
    weights = (1, 3, 7, 9, 1, 3, 7, 9, 1, 3)
    return (10 - sum(a * b for a, b in zip(d, weights)) % 10) % 10 == d[10]


def nip_valid(digits: str) -> bool:
    d = [int(c) for c in digits if c.isdigit()]
    if len(d) != 10:
        return False
    ctrl = sum(a * b for a, b in zip(d, (6, 5, 7, 2, 3, 4, 5, 6, 7))) % 11
    return ctrl != 10 and ctrl == d[9]


_CHECKSUM_VALIDATORS = {"PL_PESEL": pesel_valid, "PL_NIP": nip_valid}

# Słowa-role i nagłówki transkrypcji na początku wypowiedzi („Handlowiec:”, „Klient:”) — polski NER
# bierze je za nazwiska. Porównanie bez wielkości liter; dopuszczamy końcówkę fleksyjną.
_ROLE_WORDS = frozenset({
    "handlowiec", "klient", "klientka", "konsultant", "konsultantka", "agent", "agentka", "doradca",
    "operator", "pracownik", "pracownica", "kierownik", "dyrektor", "prezes", "użytkownik", "asystent",
    "asystentka", "rozmówca", "sprzedawca", "kupujący", "pasażer", "pasażerka", "wnioskodawca", "odbiorca",
    "nadawca", "system", "model", "bot", "ai", "user", "assistant", "customer", "sales", "support",
})


def _make_pl_pesel_recognizer() -> PatternRecognizer:
    """PESEL — 11-cyfrowy numer identyfikacyjny obywatela polskiego."""
    pattern = Pattern(
        name="PESEL",
        regex=r"\b[0-9]{2}(?:0[1-9]|1[0-2]|2[1-9]|3[0-2])(?:0[1-9]|[12][0-9]|3[01])[0-9]{5}\b",
        score=0.85,
    )
    return PatternRecognizer(
        supported_entity="PL_PESEL",
        patterns=[pattern],
        supported_language="pl",
    )


def _make_pl_nip_recognizer() -> PatternRecognizer:
    """NIP — 10-cyfrowy numer identyfikacji podatkowej."""
    pattern = Pattern(
        name="NIP",
        regex=r"\b\d{3}[-\s]?\d{3}[-\s]?\d{2}[-\s]?\d{2}\b",
        score=0.75,
    )
    return PatternRecognizer(
        supported_entity="PL_NIP",
        patterns=[pattern],
        supported_language="pl",
    )


def _make_pl_id_card_recognizer() -> PatternRecognizer:
    """Numer dowodu osobistego — seria (3 litery) + 6 cyfr, np. ABC123456.

    Format obowiązuje od 2001 r. (wcześniej też 3 litery + 6 cyfr). Regex sam
    w sobie jest niespecyficzny (dowolne 3 wielkie litery + 6 cyfr), więc score
    startowe jest umiarkowane — podbijane przez `context`, gdy w pobliżu padnie
    słowo „dowód/dowodu/seria”.
    """
    pattern = Pattern(
        name="PL_ID_CARD",
        regex=r"\b[A-Z]{3}\d{6}\b",
        score=0.55,
    )
    return PatternRecognizer(
        supported_entity="PL_ID_CARD",
        patterns=[pattern],
        supported_language="pl",
        context=["dowód", "dowodu", "dowodem", "seria", "id card"],
    )


def _make_pl_phone_recognizer() -> PatternRecognizer:
    """Polskie numery telefonów."""
    # Score = próg wykrywania (security.pii_confidence_threshold, domyślnie 0.7): przy 0.65 numer bez
    # słowa kontekstu nigdy nie był wykrywany; kontekst („tel.”, „zadzwoń”) dodatkowo podbija wynik.
    pattern = Pattern(
        name="PL_PHONE",
        regex=r"(?<![\w+])(?:\+48[\s-]?)?(?:\d{3}[\s-]?\d{3}[\s-]?\d{3}|\d{2}[\s-]?\d{3}[\s-]?\d{2}[\s-]?\d{2})\b",
        score=0.7,
    )
    return PatternRecognizer(
        supported_entity="PHONE_NUMBER",
        patterns=[pattern],
        supported_language="pl",
        context=["tel", "telefon", "telefonu", "komórka", "komórkowy", "numer", "zadzwoń", "dzwonić",
                 "oddzwonić", "oddzwoń", "sms", "phone", "mobile"],
    )


# Polski model spaCy (pl_core_news_sm, NKJP) oznacza encje persName/placeName/geogName/orgName —
# domyślne mapowanie Presidio zna tylko etykiety angielskie (PER, LOC, GPE…), więc bez tej mapy
# nazwiska i miejsca w polskim tekście były odrzucane (wykryto 2026-12-02 na PROD: pii_count=0
# dla „Jan Kowalski”). Daty z NER polskiego modelu celowo pominięte (labels_to_ignore) — nie
# zmieniamy zachowania maskowania dat.
_NER_MODEL_CONFIGURATION = {
    "model_to_presidio_entity_mapping": {
        "PER": "PERSON", "PERSON": "PERSON", "persName": "PERSON",
        "LOC": "LOCATION", "GPE": "LOCATION", "LOCATION": "LOCATION", "FAC": "LOCATION",
        "placeName": "LOCATION", "geogName": "LOCATION",
        "DATE": "DATE_TIME", "TIME": "DATE_TIME",
        "NORP": "NRP", "ORG": "ORGANIZATION", "orgName": "ORGANIZATION",
    },
    "labels_to_ignore": ["orgName", "ORG", "ORGANIZATION", "date", "time", "CARDINAL", "ORDINAL",
                         "QUANTITY", "MONEY", "PERCENT", "PRODUCT", "EVENT", "WORK_OF_ART", "LAW",
                         "LANGUAGE", "NORP"],
    "low_confidence_score_multiplier": 0.4,
    "low_score_entity_names": [],
}


# Fałszywe alarmy NER (2026-12-03): „JSON” w instrukcji systemowej maskowany jako [LOCATION] psuł
# response_format json_object (Azure wymaga słowa „json” w wiadomościach). Osoby/miejsca z NER, które są
# terminem technicznym, skrótowcem pisanym wielkimi literami albo zawierają cyfry/podkreślenie — odrzucane.
# Docelowo: profile PII według celu (docs/local-gateway-design.md §8).
_NER_ENTITY_TYPES = frozenset({"PERSON", "LOCATION"})
_TECH_TERMS = frozenset({
    "json", "jsonl", "xml", "yaml", "csv", "html", "pdf", "api", "url", "uri", "http", "https", "sql",
    "id", "uuid", "utf", "ascii", "markdown", "schema", "crm", "erp", "ai", "llm", "gpt", "pii", "rodo",
    "gdpr", "nip", "regon", "krs", "vat", "pesel", "iban", "swift", "pnr", "gds", "sms", "mpk", "b2b", "b2c",
})
_ACRONYM = re.compile(r"^[A-ZĄĆĘŁŃÓŚŹŻ0-9_./-]{2,6}$")


def _is_ner_false_positive(entity_type: str, value: str) -> bool:
    if entity_type not in _NER_ENTITY_TYPES:
        return False
    v = value.strip()
    if entity_type == "PERSON" and len(v.split()) == 1 and v.lower().rstrip(":") in _ROLE_WORDS:
        return True
    return (v.lower() in _TECH_TERMS or bool(_ACRONYM.match(v))
            or any(ch.isdigit() for ch in v) or "_" in v)


def _is_checksum_false_positive(entity_type: str, value: str) -> bool:
    validator = _CHECKSUM_VALIDATORS.get(entity_type)
    return bool(validator) and not validator(value)


class ProfileScanResult:
    """Wynik scan_with_profile. `categories`/`count` — encje, na które profil zareagował (audit lub
    mocniej) w CAŁYM żądaniu (z historią rozmowy); `new_categories`/`new_count` — tylko w bieżącej turze
    (wiadomości po ostatniej odpowiedzi asystenta), żeby audyt nie liczył wielokrotnie tych samych danych
    z historii; `actions` — encja → zastosowana akcja; `blocking` — encje z akcją block."""

    def __init__(self, messages, categories, count, actions, blocking, pseudonymizer,
                 new_categories=None, new_count=0):
        self.messages = messages
        self.categories = categories
        self.count = count
        self.new_categories = new_categories or []
        self.new_count = new_count
        self.actions = actions
        self.blocking = blocking
        self.pseudonymizer = pseudonymizer

    @property
    def has_pii(self) -> bool:
        return self.count > 0

    @property
    def groups(self) -> list[str]:
        """Kategorie profilu (business_id, person_contact…) dla wykrytych encji."""
        return sorted({ENTITY_CATEGORY.get(e, "person_contact") for e in self.categories})

    def as_scan_result(self) -> PIIScanResult:
        return PIIScanResult(has_pii=self.has_pii, pii_categories=self.categories,
                             pii_count=self.count, redacted_messages=self.messages)


class PIIScanner:
    """Wykrywanie i anonimizacja danych osobowych z obsługą języka polskiego."""

    SUPPORTED_ENTITIES = [
        "PERSON", "EMAIL_ADDRESS", "PHONE_NUMBER", "LOCATION",
        "CREDIT_CARD", "IBAN_CODE", "DATE_TIME",
        "PL_PESEL", "PL_NIP", "PL_ID_CARD",
    ]

    def __init__(self) -> None:
        config = {
            "nlp_engine_name": "spacy",
            "models": [
                {"lang_code": "pl", "model_name": "pl_core_news_sm"},
                {"lang_code": "en", "model_name": "en_core_web_sm"},
            ],
            "ner_model_configuration": _NER_MODEL_CONFIGURATION,
        }
        provider = NlpEngineProvider(nlp_configuration=config)
        nlp_engine = provider.create_engine()

        self._analyzer = AnalyzerEngine(
            nlp_engine=nlp_engine,
            supported_languages=["pl", "en"],
        )
        self._analyzer.registry.add_recognizer(_make_pl_pesel_recognizer())
        self._analyzer.registry.add_recognizer(_make_pl_nip_recognizer())
        self._analyzer.registry.add_recognizer(_make_pl_id_card_recognizer())
        self._analyzer.registry.add_recognizer(_make_pl_phone_recognizer())

        self._anonymizer = AnonymizerEngine()
        logger.info("PIIScanner zainicjalizowany (pl + en)")

    def _analyze(self, text: str, lang: str) -> list[RecognizerResult]:
        results = self._analyzer.analyze(
            text=text,
            language=lang,
            entities=self.SUPPORTED_ENTITIES,
            score_threshold=app_settings.get_number("security.pii_confidence_threshold", settings.pii_confidence_threshold),
        )
        return [r for r in results
                if not _is_ner_false_positive(r.entity_type, text[r.start:r.end])
                and not _is_checksum_false_positive(r.entity_type, text[r.start:r.end])]

    # ── Skan według profilu (E1.4) ──────────────────────────────────────────────

    def scan_with_profile(self, messages: list[dict], profile: PIIProfile, lang: str = "pl") -> "ProfileScanResult":
        """Skan z macierzą profilu: kategoria × źródło (rola wiadomości) → akcja.
        Zwraca wiadomości po transformacji (pseudonymize/mask), kategorie do audytu,
        kategorie blokujące i pseudonimizator do przywrócenia wartości w odpowiedzi."""
        pseudo = Pseudonymizer()
        counts: dict[str, int] = {}
        new_counts: dict[str, int] = {}
        actions_taken: dict[str, str] = {}
        blocking: set[str] = set()
        out: list[dict] = []
        # Bieżąca tura = wiadomości po ostatniej odpowiedzi asystenta (cała historia jest skanowana i
        # przetwarzana jak dotąd — rozróżnienie służy tylko liczeniu w audycie).
        last_assistant = max((i for i, m in enumerate(messages) if isinstance(m, dict) and m.get("role") == "assistant"),
                             default=-1)

        for index, msg in enumerate(messages):
            source = msg.get("role") if isinstance(msg, dict) else None
            source = source if source in ("system", "user", "tool", "assistant") else "user"
            new_msg = msg
            if source == "system":
                out.append(msg)
                continue
            for path, text in iter_text_segments(msg):
                if not text.strip():
                    continue
                findings = self._analyze(text, lang)
                if not findings:
                    continue
                # Transformacja od końca — pozycje wcześniejszych fragmentów się nie przesuwają.
                pieces = text
                for r in sorted(findings, key=lambda f: f.start, reverse=True):
                    value = text[r.start:r.end]
                    if value in profile.allowlist:
                        continue
                    act = profile.action(r.entity_type, source)
                    if act == "allow":
                        continue
                    counts[r.entity_type] = counts.get(r.entity_type, 0) + 1
                    if index > last_assistant:
                        new_counts[r.entity_type] = new_counts.get(r.entity_type, 0) + 1
                    actions_taken[r.entity_type] = act
                    if act == "block":
                        blocking.add(r.entity_type)
                    elif act == "pseudonymize":
                        pieces = pieces[:r.start] + pseudo.token(r.entity_type, value) + pieces[r.end:]
                    elif act == "mask":
                        pieces = pieces[:r.start] + mask_token(r.entity_type) + pieces[r.end:]
                if pieces != text:
                    new_msg = replace_segment(new_msg, path, pieces)
            out.append(new_msg)

        return ProfileScanResult(
            messages=out,
            categories=sorted(counts),
            count=sum(counts.values()),
            actions=actions_taken,
            blocking=sorted(blocking),
            pseudonymizer=pseudo,
            new_categories=sorted(new_counts),
            new_count=sum(new_counts.values()),
        )

    def scan(self, messages: list[dict], lang: str = "pl", mask: bool = True) -> PIIScanResult:
        """Skanuje wiadomości (tekst, części tekstowe listy content, argumenty
        tool_calls — bez obrazów). mask=True: redacted_messages z zamaskowanym PII;
        mask=False (pii_mode audit/block): tylko wykrycie, wiadomości bez zmian.
        Wiadomości roli system (instrukcje dewelopera aplikacji) są pomijane — ich maskowanie
        psuło polecenia (np. format odpowiedzi JSON), a liczenie blokowałoby tryb block."""
        categories: set[str] = set()
        count = 0
        redacted_messages: list[dict] = []

        for msg in messages:
            new_msg = msg
            if msg.get("role") == "system":
                redacted_messages.append(msg)
                continue
            for path, text in iter_text_segments(msg):
                if not text.strip():
                    continue
                findings = self._analyze(text, lang)
                if not findings:
                    continue
                categories.update(f.entity_type for f in findings)
                count += len(findings)
                if mask:
                    anonymized = self._anonymizer.anonymize(
                        text=text,
                        analyzer_results=findings,
                        operators={
                            entity: OperatorConfig("replace", {"new_value": f"[{entity}]"})
                            for entity in self.SUPPORTED_ENTITIES
                        },
                    )
                    new_msg = replace_segment(new_msg, path, anonymized.text)
            redacted_messages.append(new_msg)

        if not count:
            return PIIScanResult(has_pii=False, redacted_messages=messages)
        return PIIScanResult(
            has_pii=True,
            pii_categories=sorted(categories),
            pii_count=count,
            redacted_messages=redacted_messages if mask else messages,
        )

    def scan_text(self, text: Optional[str], lang: str = "pl") -> list[str]:
        """Skanuje pojedynczy tekst — zwraca listę wykrytych kategorii (None/pusty → [])."""
        if not text or not text.strip():
            return []
        return sorted({f.entity_type for f in self._analyze(text, lang)})

    def scan_texts(self, texts: list[str], lang: str = "pl") -> list[str]:
        """Kategorie PII w kilku tekstach (np. content + argumenty tool_calls odpowiedzi)."""
        categories: set[str] = set()
        for text in texts:
            categories.update(self.scan_text(text, lang))
        return sorted(categories)
