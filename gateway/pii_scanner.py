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
    pattern = Pattern(
        name="PL_PHONE",
        regex=r"\b(?:\+48[\s-]?)?(?:\d{3}[\s-]?\d{3}[\s-]?\d{3}|\d{2}[\s-]?\d{3}[\s-]?\d{2}[\s-]?\d{2})\b",
        score=0.65,
    )
    return PatternRecognizer(
        supported_entity="PHONE_NUMBER",
        patterns=[pattern],
        supported_language="pl",
    )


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
        return self._analyzer.analyze(
            text=text,
            language=lang,
            entities=self.SUPPORTED_ENTITIES,
            score_threshold=app_settings.get_number("security.pii_confidence_threshold", settings.pii_confidence_threshold),
        )

    def scan(self, messages: list[dict], lang: str = "pl", mask: bool = True) -> PIIScanResult:
        """Skanuje wiadomości (tekst, części tekstowe listy content, argumenty
        tool_calls — bez obrazów). mask=True: redacted_messages z zamaskowanym PII;
        mask=False (pii_mode audit/block): tylko wykrycie, wiadomości bez zmian."""
        categories: set[str] = set()
        count = 0
        redacted_messages: list[dict] = []

        for msg in messages:
            new_msg = msg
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
