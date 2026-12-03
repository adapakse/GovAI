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

logger = logging.getLogger(__name__)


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
    return (v.lower() in _TECH_TERMS or bool(_ACRONYM.match(v))
            or any(ch.isdigit() for ch in v) or "_" in v)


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
        return [r for r in results if not _is_ner_false_positive(r.entity_type, text[r.start:r.end])]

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
