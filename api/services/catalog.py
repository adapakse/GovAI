"""
Katalog wymagań jako obiekt wersjonowany (krok 1h, część 1).

Słowniki i reguły wspólne dla routera platformy (wydania) i panelu organizacji (co widać):
  - organizacja widzi tylko wymagania z wydań published/superseded (albo własne, bez wydania) — filtr w SQL
    (compliance_repository.list_requirements), tu tylko stałe i ocena reguł zastosowania poza poziomem ryzyka;
  - applies_when: dziś oceniane `risk_levels` (w SQL, przez kolumnę risk_level) i `high_risk_basis` (tu, gdy paszport
    systemu ma tę wartość). Pozostałe pola z planu (rola AI Act, sektor, interakcja z osobami) dojdą z paszportem.
Zapis wydań i publikację (przeniesienie deklaracji między organizacjami) robi funkcja SQL publish_catalog_release.
"""
from __future__ import annotations

import re
from typing import Any, Optional

CHANGE_KINDS = ("unchanged", "new", "changed", "relaxed", "withdrawn", "date_shift", "editorial")
RELATION_KINDS = ("refines", "adds", "excludes")
ADDRESSEES = ("provider", "deployer", "both")
RISK_LEVELS = ("unacceptable", "high", "limited", "minimal")
EDITABLE_STATUSES = ("draft", "in_review")
SOURCE_KINDS = ("regulation", "amending_regulation", "consolidated_text", "national_act", "implementing_act",
                "authority_notice", "commentary")
FETCH_METHODS = ("manual", "rss", "api")
# Profil prawny organizacji (055) — klucze applies_when: entity_types, financial_institution, org_sizes
ENTITY_TYPES = ("public_authority", "body_governed_by_public_law", "union_body", "private_public_service", "private")
ORG_SIZES = ("sme", "small_mid_cap", "large")
_JURISDICTION = re.compile(r"^[A-Z]{2}$")
_KEY = re.compile(r"^[a-z]{2}\.[a-z0-9_]{1,80}$")

# Rodzaje zmian, przy których deklaracje przechodzą na nowy wiersz (1:1 albo do ponownej walidacji)
CARRY_OVER = ("unchanged", "editorial", "date_shift", "changed", "relaxed")
REVALIDATE = ("changed", "relaxed")


def valid_jurisdiction(code: str) -> bool:
    return bool(_JURISDICTION.match(code or ""))


def valid_key(key: str) -> bool:
    return bool(_KEY.match(key or ""))


def key_from_ref(jurisdiction: str, article_ref: str) -> str:
    """Ten sam algorytm co requirement_key_from_ref w bazie (040) — stały klucz między wydaniami."""
    table = str.maketrans("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ", "acelnoszzACELNOSZZ")
    slug = re.sub(r"[^a-z0-9]+", "_", article_ref.translate(table).lower()).strip("_")
    return f"{jurisdiction.lower()}.{slug}"


def valid_org_rule(rule: Any) -> bool:
    """Klucze profilu organizacji w applies_when (055): literówka w wartości ukryłaby wymaganie po cichu."""
    if rule is None:
        return True
    if not isinstance(rule, dict):
        return False
    types = rule.get("entity_types")
    if types is not None and not (isinstance(types, list) and all(x in ENTITY_TYPES for x in types)):
        return False
    sizes = rule.get("org_sizes")
    if sizes is not None and not (isinstance(sizes, list) and all(x in ORG_SIZES for x in sizes)):
        return False
    fin = rule.get("financial_institution")
    return fin is None or isinstance(fin, bool)


def applies_to_org(requirement: dict[str, Any], org: Optional[dict[str, Any]]) -> Optional[bool]:
    """Reguły zastosowania zależne od organizacji (055): applies_when.entity_types (lista typów podmiotu),
    financial_institution (bool), org_sizes (lista wielkości). True = dotyczy, False = nie dotyczy,
    None = może dotyczyć (organizacja nie ustaliła typu/wielkości) — fail open na widoczność, jak dla paszportu.
    org None (np. tryb platformy) = bez oceny (True)."""
    rule = requirement.get("applies_when") or {}
    if not isinstance(rule, dict) or org is None:
        return True
    unknown = False
    types = rule.get("entity_types")
    if isinstance(types, list) and types:
        if org.get("entity_type") is None:
            unknown = True
        elif org["entity_type"] not in types:
            return False
    fin = rule.get("financial_institution")
    if isinstance(fin, bool) and bool(org.get("financial_institution")) != fin:
        return False
    sizes = rule.get("org_sizes")
    if isinstance(sizes, list) and sizes:
        if org.get("org_size") is None:
            unknown = True
        elif org["org_size"] not in sizes:
            return False
    return None if unknown else True


def applies_to_system(requirement: dict[str, Any], system: Optional[dict[str, Any]]) -> bool:
    """Reguły zastosowania poza poziomem ryzyka. Brak danych w paszporcie = wymaganie pokazujemy (fail open na widoczność,
    bo lepiej pokazać obowiązek do rozstrzygnięcia niż go ukryć)."""
    rule = requirement.get("applies_when") or {}
    if not isinstance(rule, dict) or system is None:
        return True
    basis = rule.get("high_risk_basis")
    if isinstance(basis, list) and basis and system.get("high_risk_basis") and system["high_risk_basis"] not in basis:
        return False
    role = rule.get("ai_act_role")
    if isinstance(role, list) and role and system.get("ai_act_role") and system["ai_act_role"] not in role:
        return False
    return True
