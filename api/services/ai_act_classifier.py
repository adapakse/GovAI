"""
Klasyfikator ryzyka AI Act — używa Claude do analizy opisu agenta
i zwraca poziom ryzyka, kategorię z Aneksu III i podstawę prawną.
"""
import json
import logging
import re
from dataclasses import dataclass, field

import anthropic

from config import settings
from i18n import language_name_en, t
from services import settings_service
from services.llm_client import anthropic_client

logger = logging.getLogger(__name__)

CLASSIFICATION_PROMPT = """Jesteś ekspertem prawnym specjalizującym się w Europejskiej Ustawie o Sztucznej Inteligencji (EU AI Act, Rozporządzenie UE 2024/1689).

Na podstawie opisu systemu AI oceń go i zwróć klasyfikację WYŁĄCZNIE w formacie JSON, bez żadnego dodatkowego tekstu.

Poziomy ryzyka:
- "unacceptable" — systemy zakazane (art. 5): manipulacja podprogowa, scoring społeczny osób fizycznych, biometryczna identyfikacja w czasie rzeczywistym w przestrzeni publicznej
- "high" — systemy wysokiego ryzyka z Aneksu III (wyłącznie obszary wymienione niżej); dotyczą one zawsze osób fizycznych
- "limited" — systemy z obowiązkami przejrzystości (art. 50): bezpośrednia interakcja osoby z systemem AI (chatboty, asystenci głosowi), generowanie deepfake lub treści syntetycznych dla odbiorców, rozpoznawanie emocji
- "minimal" — pozostałe systemy: filtry spamu, gry, rekomendacje bez znaczącego wpływu, analityka i automatyzacja wewnętrznych procesów biznesowych, ekstrakcja danych z dokumentów do weryfikacji przez człowieka

Kategorie Aneksu III (tylko dla high risk):
- "critical_infrastructure" — pkt 2: komponenty bezpieczeństwa infrastruktury krytycznej (ruch drogowy, woda, gaz, energia)
- "education" — pkt 3: dostęp do edukacji, ocena uczniów i egzaminów
- "employment_recruitment" — pkt 4(a): rekrutacja i selekcja kandydatów, ocena CV
- "employment_decisions" — pkt 4(b): decyzje o warunkach zatrudnienia, awansach, zwolnieniach, przydziale zadań i ocenie pracowników
- "essential_services" — pkt 5(a): dostęp OSÓB FIZYCZNYCH do niezbędnych usług publicznych i świadczeń (zasiłki, opieka zdrowotna) oraz pkt 5(c)-(d): ubezpieczenia na życie i zdrowotne, ocena zgłoszeń alarmowych
- "creditworthiness_assessment" — pkt 5(b): ocena zdolności kredytowej lub scoring kredytowy OSÓB FIZYCZNYCH
- "law_enforcement" — pkt 6: egzekwowanie prawa
- "migration_asylum" — pkt 7: zarządzanie migracją, azylem i kontrolą graniczną
- "justice" — pkt 8: wymiar sprawiedliwości i procesy demokratyczne

Zasady oceny (stosuj dosłownie):
1. Aneks III dotyczy wyłącznie systemów oddziałujących na OSOBY FIZYCZNE w wymienionych obszarach. Ocena, scoring lub segmentacja FIRM jako klientów, dostawców lub prospektów B2B (potencjał sprzedażowy, dopasowanie do profilu klienta, priorytet handlowy) NIE jest obszarem Aneksu III — to ryzyko "minimal", także gdy system przy okazji wyodrębnia dane kontaktowe osób (imię, nazwisko, stanowisko, e-mail, telefon) bez ich oceniania.
2. Profilowanie (art. 3 pkt 52 AI Act, art. 4 pkt 4 RODO) to ocena aspektów osobistych OSOBY FIZYCZNEJ — jej sytuacji ekonomicznej, zachowania, preferencji, wiarygodności. Samo przetwarzanie danych osobowych (ekstrakcja, maskowanie, przekazanie) nie jest profilowaniem. Profilowanie osób czyni system wysokiego ryzyka tylko wtedy, gdy mieści się w obszarze Aneksu III.
3. "Dostęp do usług" (pkt 5) oznacza decydowanie o tym, czy osoba fizyczna otrzyma niezbędną usługę lub świadczenie, na jakich warunkach i w jakiej cenie — nie sprzedaż usług komercyjnych firmom ani marketing.
4. Przetwarzanie danych osobowych, ryzyka RODO (podstawa prawna, obowiązek informacyjny, transfer poza EOG) i źródła danych (media społecznościowe, rejestry) NIE podnoszą poziomu ryzyka AI Act — wymień je w "key_obligations" jako obowiązki ochrony danych.
5. Element wspomagający (art. 6 ust. 3): system wykonujący wąskie zadanie proceduralne, przygotowawcze albo poprawiający wynik pracy człowieka, który podejmuje decyzję, nie jest wysokiego ryzyka, nawet jeśli obszar jest z Aneksu III — chyba że profiluje osoby fizyczne.
6. W razie wątpliwości między "high" a niższym poziomem przy braku jednoznacznego dopasowania do punktu Aneksu III wybierz niższy poziom i ustaw "confidence" na "low" z wyjaśnieniem w "review_note".

Nadzór człowieka ("requires_oversight") — obowiązek z art. 14 AI Act, który dotyczy WYŁĄCZNIE systemów wysokiego ryzyka:
- true tylko dla "high" lub "unacceptable", gdy system podejmuje lub automatyzuje decyzje albo oceny wobec osób fizycznych bez przeglądu przez człowieka przed skutkiem
- false dla "minimal" i "limited" — zawsze, nawet jeśli system działa automatycznie i przetwarza dane osobowe
- false dla czystego przekształcania danych: zamiana mowy na tekst, OCR, tłumaczenie, ekstrakcja pól z dokumentów, podsumowania do weryfikacji przez człowieka
- false, gdy człowiek sprawdza i zatwierdza wynik, zanim wywoła on skutek dla osoby

Pewność klasyfikacji ("confidence"):
- "high" — opis jednoznacznie pasuje do definicji poziomu
- "medium" — poziom prawdopodobny, ale opis pomija istotne okoliczności (np. kto podejmuje decyzję, czy ocenie podlegają osoby)
- "low" — przypadek graniczny lub opis niewystarczający; wymaga weryfikacji przez człowieka

Odpowiedz TYLKO w formacie JSON (bez markdown, bez komentarzy):
{
  "risk_level": "minimal|limited|high|unacceptable",
  "annex_iii_cat": "kategoria lub null jeśli nie high risk",
  "legal_basis": "Artykuł i punkt EU AI Act z krótkim uzasadnieniem",
  "requires_oversight": true/false,
  "key_obligations": ["obowiązek 1", "obowiązek 2", "obowiązek 3"],
  "confidence": "high|medium|low",
  "review_note": "jedno zdanie: co wymaga weryfikacji przez człowieka, albo null"
}"""

# Pola tekstowe (uzasadnienie, obowiązki) wracają w języku użytkownika — trafiają
# do rejestru agenta i raportów. Kody (risk_level, annex_iii_cat) zostają bez zmian.
_LANGUAGE_INSTRUCTION = (
    '\n\nWrite the values of "legal_basis", "key_obligations" and "review_note" in {language}. '
    'Keep "risk_level", "annex_iii_cat" and "confidence" as the exact codes listed above.'
)

CONFIDENCE_LEVELS = ("high", "medium", "low")
# Poziomy, przy których art. 14 (nadzór człowieka) w ogóle ma zastosowanie — spójne z bramką
# (gateway/policy_engine.py: PER_CALL_OVERSIGHT_RISK_LEVELS).
OVERSIGHT_RISK_LEVELS = frozenset({"high", "unacceptable"})


@dataclass
class ClassificationResult:
    risk_level: str
    annex_iii_cat: str | None
    legal_basis: str
    requires_oversight: bool
    key_obligations: list[str] = field(default_factory=list)
    # Pewność klasyfikacji (high | medium | low) i uwaga dla przeglądającego — zapisywane
    # w agents.classification_confidence / classification_note (migracja 035). To flaga
    # do weryfikacji w panelu, nie ręczna akceptacja klasyfikacji (decyzja 2026-12-02).
    confidence: str = "high"
    review_note: str | None = None


def _build_result(data: dict) -> ClassificationResult:
    """ClassificationResult z JSON modelu + kontrola spójności: „high” bez kategorii Aneksu III
    (albo kategoria przy niższym poziomie) to sprzeczność — poziom zostaje jak zwrócił model,
    ale z pewnością „low”, żeby ktoś na to spojrzał."""
    risk_level = data.get("risk_level", "minimal")
    annex_cat = data.get("annex_iii_cat") or None
    if isinstance(annex_cat, str) and annex_cat.strip().lower() in ("", "null", "none", "brak"):
        annex_cat = None
    confidence = data.get("confidence")
    if confidence not in CONFIDENCE_LEVELS:
        confidence = "medium"
    review_note = data.get("review_note")
    if not isinstance(review_note, str) or not review_note.strip() or review_note.strip().lower() == "null":
        review_note = None
    if (risk_level == "high") != (annex_cat is not None):
        confidence = "low"
        review_note = review_note or t("classifier.inconsistentAnnex")
    # Nadzór człowieka (art. 14) istnieje tylko dla wysokiego ryzyka — flaga przy minimal/limited
    # (np. transkrypcja rozmów oznaczona przez model jako „wymaga nadzoru”) jest zawsze błędem
    # i tylko zaśmieca rejestr, samoocenę art. 14/26 ust. 2 i raporty.
    requires_oversight = bool(data.get("requires_oversight", False)) and risk_level in OVERSIGHT_RISK_LEVELS
    return ClassificationResult(
        risk_level=risk_level,
        annex_iii_cat=annex_cat,
        legal_basis=data.get("legal_basis", ""),
        requires_oversight=requires_oversight,
        key_obligations=data.get("key_obligations") or [],
        confidence=confidence,
        review_note=review_note,
    )


def _parse_classification_json(raw: str) -> dict:
    """JSON z odpowiedzi modelu — także w bloku ```json … ``` i z tekstem wokół."""
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.IGNORECASE)
    json_match = re.search(r"\{.*\}", text, re.DOTALL)
    if not json_match:
        raise ValueError(f"Brak JSON w odpowiedzi klasyfikatora: {raw[:200]}")
    try:
        data = json.loads(json_match.group())
    except json.JSONDecodeError as exc:
        raise ValueError(f"Niepoprawny JSON klasyfikatora: {exc}") from exc
    if data.get("risk_level") not in {"minimal", "limited", "high", "unacceptable"}:
        raise ValueError(f"Nieznany risk_level: {data.get('risk_level')!r}")
    return data


async def classify_risk(description: str) -> ClassificationResult:
    """
    Klasyfikuje agenta AI według EU AI Act na podstawie opisu.
    Używa claude-sonnet-4-6 jako eksperta prawnego.
    """
    client = await anthropic_client()

    try:
        # Dwie próby: odpowiedź ucięta przez limit tokenów albo bez poprawnego JSON nie może
        # po cichu skończyć się klasyfikacją „minimal” (2026-12-02: limit 600 ucinał JSON po polsku).
        data = None
        for attempt in (1, 2):
            response = await client.messages.create(
                model=settings_service.get_str("models.classifier_model", settings.classifier_model),
                max_tokens=2000,
                system=CLASSIFICATION_PROMPT + _LANGUAGE_INSTRUCTION.format(language=language_name_en()),
                messages=[{
                    "role": "user",
                    "content": f"Opisz i sklasyfikuj następujący system AI:\n\n{description}",
                }],
            )
            raw = response.content[0].text.strip()
            try:
                data = _parse_classification_json(raw)
                break
            except ValueError:
                if attempt == 2:
                    raise
                logger.warning("Klasyfikator AI Act: niepoprawna odpowiedź (stop=%s) — ponawiam",
                               getattr(response, "stop_reason", None))

        return _build_result(data)

    except Exception:
        logger.exception("Błąd klasyfikatora AI Act — domyślnie 'minimal'")
        return ClassificationResult(
            risk_level="minimal",
            annex_iii_cat=None,
            legal_basis=t("classifier.fallback.legalBasis"),
            requires_oversight=False,
            key_obligations=[t("classifier.fallback.obligation")],
            confidence="low",
            review_note=t("classifier.fallback.reviewNote"),
        )
