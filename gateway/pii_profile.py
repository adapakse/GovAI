"""
Profil PII agenta — ochrona danych osobowych według celu przetwarzania
(docs/local-gateway-design.md §8, plan E1.4).

Zamiast jednego przełącznika mask/audit/block na całą treść: macierz
    kategoria danych × źródło treści → akcja.

Kategorie (grupują encje detektora):
    business_id   — identyfikatory firm: NIP, REGON, KRS                      (domyślnie NIE dane osobowe)
    person_contact— dane kontaktowe osób: imię i nazwisko, e-mail, telefon
    person_id     — identyfikatory osób: PESEL, dowód/paszport
    financial     — numer karty, IBAN
    location      — adres / miejscowość (NER; bez rozróżnienia firma/osoba do czasu lepszego detektora)
    datetime      — daty (NER)

Źródła (rola wiadomości): system (instrukcje dewelopera — nigdy nie transformowane), user, tool,
assistant. Akcje: allow | audit | pseudonymize | mask | block.

Zgodność wsteczna: agents.pii_mode ∈ {mask, audit, block} mapuje się na profil (from_legacy_mode),
który zachowuje dotychczasowe zachowanie dla wszystkich kategorii poza business_id — NIP/REGON/KRS
od E1.4 są kategorią danych firm i w trybie mask są tylko audytowane (zgłoszenie: wyszukiwanie firm
po NIP było niemożliwe). Pełny profil per agent (szablony, panel) — E1.6.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Literal, Optional

Action = Literal["allow", "audit", "pseudonymize", "mask", "block"]
ACTIONS: tuple[Action, ...] = ("allow", "audit", "pseudonymize", "mask", "block")
# Porządek „siły” akcji — przy konflikcie (np. domyślna vs. per źródło) nie ma znaczenia,
# ale przydaje się do raportów i walidacji.
ACTION_RANK = {a: i for i, a in enumerate(ACTIONS)}

CATEGORIES: tuple[str, ...] = ("business_id", "person_contact", "person_id", "financial", "location", "datetime")
SOURCES: tuple[str, ...] = ("system", "user", "tool", "assistant")

# Encja detektora → kategoria profilu
ENTITY_CATEGORY: dict[str, str] = {
    "PL_NIP": "business_id",
    "PERSON": "person_contact",
    "EMAIL_ADDRESS": "person_contact",
    "PHONE_NUMBER": "person_contact",
    "PL_PESEL": "person_id",
    "PL_ID_CARD": "person_id",
    "CREDIT_CARD": "financial",
    "IBAN_CODE": "financial",
    "LOCATION": "location",
    "DATE_TIME": "datetime",
}

# Krótkie etykiety pseudonimów — czytelne dla modelu i stabilne w obrębie żądania.
PSEUDONYM_LABEL: dict[str, str] = {
    "PERSON": "OSOBA", "EMAIL_ADDRESS": "EMAIL", "PHONE_NUMBER": "TEL", "PL_PESEL": "PESEL",
    "PL_ID_CARD": "DOKUMENT", "CREDIT_CARD": "KARTA", "IBAN_CODE": "KONTO", "LOCATION": "MIEJSCE",
    "DATE_TIME": "DATA", "PL_NIP": "NIP",
}


@dataclass(frozen=True)
class PIIProfile:
    """Akcja per kategoria, opcjonalnie nadpisana per źródło. Źródło `system` zawsze = allow
    (instrukcje dewelopera nie są ani transformowane, ani liczone)."""
    name: str
    default: Action = "mask"
    by_category: dict[str, Action] = field(default_factory=dict)
    by_source: dict[str, dict[str, Action]] = field(default_factory=dict)   # źródło → kategoria → akcja
    # Wartości, których nie wolno oznaczyć (nazwy produktów, kody wewnętrzne) — wyjątki organizacji.
    allowlist: frozenset[str] = frozenset()

    def action(self, entity_type: str, source: str) -> Action:
        if source == "system":
            return "allow"
        category = ENTITY_CATEGORY.get(entity_type, "person_contact")
        per_source = self.by_source.get(source, {})
        if category in per_source:
            return per_source[category]
        return self.by_category.get(category, self.default)

    @property
    def transforms(self) -> bool:
        """Czy profil kiedykolwiek zmienia treść (pseudonymize/mask) — pozwala pominąć kopiowanie."""
        acts = {self.default, *self.by_category.values(), *(a for m in self.by_source.values() for a in m.values())}
        return bool(acts & {"pseudonymize", "mask"})


def from_legacy_mode(mode: str) -> PIIProfile:
    """Profil odwzorowujący agents.pii_mode. business_id w trybie mask → audit (dane firm)."""
    if mode == "audit":
        return PIIProfile(name="legacy:audit", default="audit")
    if mode == "block":
        return PIIProfile(name="legacy:block", default="block", by_category={"business_id": "audit"})
    return PIIProfile(name="legacy:mask", default="mask", by_category={"business_id": "audit"})


# ── Szablony (§8.2) — używane od E1.6 w panelu; tu jako gotowe profile ───────────────────────

TEMPLATES: dict[str, PIIProfile] = {
    "b2b_enrichment": PIIProfile(
        name="b2b_enrichment", default="audit",
        by_category={"business_id": "allow", "person_contact": "audit", "person_id": "mask", "financial": "block"},
    ),
    "conversation_analysis": PIIProfile(
        name="conversation_analysis", default="pseudonymize",
        by_category={"business_id": "allow", "person_id": "mask", "financial": "mask", "location": "allow",
                     "datetime": "allow"},
    ),
    "travel_documents": PIIProfile(
        name="travel_documents", default="audit",
        by_category={"business_id": "allow", "person_id": "pseudonymize", "financial": "block",
                     "location": "allow", "datetime": "allow"},
    ),
    "employee_assistant": PIIProfile(
        name="employee_assistant", default="pseudonymize",
        by_category={"business_id": "allow", "person_id": "mask", "financial": "block", "location": "allow",
                     "datetime": "allow"},
    ),
    "strict": PIIProfile(
        name="strict", default="pseudonymize",
        by_category={"business_id": "audit", "person_id": "block", "financial": "block"},
    ),
}


# ── Pseudonimizacja odwracalna (w obrębie jednego żądania) ──────────────────────────────────

@dataclass
class Pseudonymizer:
    """Spójne znaczniki [OSOBA_1], [TEL_1] … dla tych samych wartości w całym żądaniu;
    mapa tylko w pamięci procesu, żyje tyle, co żądanie — nigdzie nie jest zapisywana."""
    _by_value: dict[tuple[str, str], str] = field(default_factory=dict)
    _counters: dict[str, int] = field(default_factory=dict)

    def token(self, entity_type: str, value: str) -> str:
        key = (entity_type, _normalize(value))
        tok = self._by_value.get(key)
        if tok is None:
            label = PSEUDONYM_LABEL.get(entity_type, entity_type)
            self._counters[label] = self._counters.get(label, 0) + 1
            tok = f"[{label}_{self._counters[label]}]"
            self._by_value[key] = tok
        return tok

    def mapping(self) -> dict[str, str]:
        """token → oryginalna wartość (pierwsza napotkana forma)."""
        return {tok: val for (_, val), tok in self._by_value.items()}

    @property
    def used(self) -> bool:
        return bool(self._by_value)

    def restore(self, text: str) -> str:
        """Przywraca wartości w odpowiedzi modelu. Uwaga: wraca forma z oryginału (np. dopełniacz),
        więc przypadek gramatyczny w zdaniu modelu może się nie zgadzać (§8.4)."""
        if not text or not self._by_value:
            return text
        mapping = self.mapping()
        pattern = re.compile("|".join(re.escape(t) for t in sorted(mapping, key=len, reverse=True)))
        return pattern.sub(lambda m: mapping[m.group(0)], text)


def _normalize(value: str) -> str:
    return " ".join(value.split())


def mask_token(entity_type: str) -> str:
    return f"[{entity_type}]"


def stable_pseudonym(entity_type: str, value: str, key: bytes) -> str:
    """Pseudonim stały między żądaniami (do korelacji w audycie, nie do treści) — HMAC-like."""
    digest = hashlib.sha256(key + b"\x00" + entity_type.encode() + b"\x00" + _normalize(value).lower().encode()).hexdigest()
    return f"{PSEUDONYM_LABEL.get(entity_type, entity_type)}:{digest[:12]}"


# ── Profil z JSONB agenta (E1.6) ────────────────────────────────────────────────────────────

def from_agent_config(config: Optional[dict], legacy_mode: str) -> tuple[PIIProfile, bool]:
    """Profil z agents.pii_profile (JSONB) albo — gdy brak — z pii_mode. Zwraca (profil, tryb cienia).
    Nieznane kategorie/źródła/akcje są pomijane (API je waliduje; bramka nie może paść na danych)."""
    if not isinstance(config, dict) or not config:
        return from_legacy_mode(legacy_mode), False

    def act(value: object, fallback: Action) -> Action:
        return value if value in ACTIONS else fallback  # type: ignore[return-value]

    default = act(config.get("default"), "mask")
    by_category = {c: act(a, default) for c, a in (config.get("by_category") or {}).items() if c in CATEGORIES}
    by_source: dict[str, dict[str, Action]] = {}
    for src, cats in (config.get("by_source") or {}).items():
        if src in SOURCES and src != "system" and isinstance(cats, dict):
            by_source[src] = {c: act(a, default) for c, a in cats.items() if c in CATEGORIES}
    allowlist = frozenset(str(v) for v in (config.get("allowlist") or []) if isinstance(v, str) and v.strip())
    name = str(config.get("template") or "custom")
    profile = PIIProfile(name=name, default=default, by_category=by_category, by_source=by_source, allowlist=allowlist)
    return profile, bool(config.get("shadow"))


def validate_config(config: dict) -> list[str]:
    """Błędy walidacji JSON profilu (puste = OK) — używane przez API."""
    errors: list[str] = []
    if not isinstance(config, dict):
        return ["profile must be an object"]
    if config.get("default") not in ACTIONS:
        errors.append("default")
    for c, a in (config.get("by_category") or {}).items():
        if c not in CATEGORIES or a not in ACTIONS:
            errors.append(f"by_category.{c}")
    for src, cats in (config.get("by_source") or {}).items():
        if src not in SOURCES or src == "system" or not isinstance(cats, dict):
            errors.append(f"by_source.{src}")
            continue
        for c, a in cats.items():
            if c not in CATEGORIES or a not in ACTIONS:
                errors.append(f"by_source.{src}.{c}")
    if not isinstance(config.get("allowlist", []), list):
        errors.append("allowlist")
    if "template" in config and config["template"] not in (*TEMPLATES, "custom"):
        errors.append("template")
    return errors


def template_config(name: str, shadow: bool = True) -> dict:
    """JSON profilu dla szablonu — do zapisania w agents.pii_profile (panel: wybór szablonu)."""
    p = TEMPLATES[name]
    return {"template": name, "default": p.default, "by_category": dict(p.by_category),
            "by_source": {s: dict(m) for s, m in p.by_source.items()}, "allowlist": [], "shadow": shadow}
