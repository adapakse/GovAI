"""
Profil PII agenta — słowniki i walidacja po stronie API (plan local-gateway, E1.6).

Źródło prawdy semantyki jest w bramce (gateway/pii_profile.py); API ma osobny obraz, więc
słowniki i szablony są tu powtórzone 1:1 — zmiana w jednym miejscu wymaga zmiany w drugim
(pilnuje tego test tests/isolation/test_pii_profile.py przez endpoint szablonów vs. zachowanie
bramki). Wspólny pakiet — przy wyodrębnianiu Local Gateway (E3).
"""
from __future__ import annotations

from typing import Optional

ACTIONS = ("allow", "audit", "pseudonymize", "mask", "block")
CATEGORIES = ("business_id", "person_contact", "person_id", "financial", "location", "datetime")
SOURCES = ("system", "user", "tool", "assistant")

# Szablony §8.2 — identyczne z gateway/pii_profile.py TEMPLATES
_TEMPLATES: dict[str, dict] = {
    "b2b_enrichment": {"default": "audit", "by_category": {
        "business_id": "allow", "person_contact": "audit", "person_id": "mask", "financial": "block"}},
    "conversation_analysis": {"default": "pseudonymize", "by_category": {
        "business_id": "allow", "person_id": "mask", "financial": "mask", "location": "allow", "datetime": "allow"}},
    "travel_documents": {"default": "audit", "by_category": {
        "business_id": "allow", "person_id": "pseudonymize", "financial": "block", "location": "allow",
        "datetime": "allow"}},
    "employee_assistant": {"default": "pseudonymize", "by_category": {
        "business_id": "allow", "person_id": "mask", "financial": "block", "location": "allow", "datetime": "allow"}},
    "strict": {"default": "pseudonymize", "by_category": {
        "business_id": "audit", "person_id": "block", "financial": "block"}},
}
TEMPLATES = tuple(_TEMPLATES)


def template_config(name: str, shadow: bool = True) -> dict:
    t = _TEMPLATES[name]
    return {"template": name, "default": t["default"], "by_category": dict(t["by_category"]),
            "by_source": {}, "allowlist": [], "shadow": shadow}


def validate_config(config: dict) -> list[str]:
    """Nazwy niepoprawnych pól (puste = OK). Identyczna logika jak w bramce."""
    errors: list[str] = []
    if not isinstance(config, dict):
        return ["profile"]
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
    allowlist = config.get("allowlist", [])
    if not isinstance(allowlist, list) or any(not isinstance(v, str) or len(v) > 200 for v in allowlist) \
            or len(allowlist) > 200:
        errors.append("allowlist")
    if "template" in config and config["template"] not in (*TEMPLATES, "custom"):
        errors.append("template")
    if "shadow" in config and not isinstance(config["shadow"], bool):
        errors.append("shadow")
    return errors
