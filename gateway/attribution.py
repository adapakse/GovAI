"""
Atrybucja wywołania bez nagłówków X-GovAI-* (E8.2, docs/local-gateway-zero-change.md §4):
- etykiety klucza API (`api_keys.attribution`: client, feature) — używane, gdy aplikacja nie wysyła nagłówków;
  nagłówki z kodu mają pierwszeństwo,
- reguły funkcji agenta (`agents.feature_rules`): dopasowanie komunikatu systemowego → etykieta funkcji, gdy jedna
  aplikacja woła kilka funkcji jednym kluczem. Treść jest tylko czytana (jak przy PII), nie zapisywana.
Ta sama logika w bramce hostowanej i Local Gateway.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Optional

from message_content import message_text
from openai_compat import sanitize_attribution

logger = logging.getLogger(__name__)

KEY_ATTRIBUTION_FIELDS = ("client", "feature")
RULE_MATCHES = ("prefix", "contains", "regex")
MAX_RULES = 20
MAX_PATTERN_LEN = 200
_REGEX_CACHE: dict[str, Optional[re.Pattern]] = {}


def apply_key_attribution(attribution: dict[str, str], key_attribution: Any) -> dict[str, str]:
    """Uzupełnia brakujące pola atrybucji etykietami klucza (nagłówki wygrywają)."""
    if not isinstance(key_attribution, dict):
        return attribution
    for field_name in KEY_ATTRIBUTION_FIELDS:
        if attribution.get(field_name):
            continue
        value = sanitize_attribution(key_attribution.get(field_name))
        if value:
            attribution[field_name] = value
    return attribution


def _compiled(pattern: str) -> Optional[re.Pattern]:
    if pattern not in _REGEX_CACHE:
        try:
            _REGEX_CACHE[pattern] = re.compile(pattern, re.IGNORECASE | re.DOTALL)
        except re.error:
            _REGEX_CACHE[pattern] = None
    return _REGEX_CACHE[pattern]


def match_feature(rules: Any, messages: list[dict]) -> Optional[str]:
    """Pierwsza pasująca reguła → etykieta funkcji. Dopasowanie do komunikatu systemowego (pierwszego); gdy go
    nie ma — do pierwszej wiadomości użytkownika. Ograniczone do 4000 znaków tekstu."""
    if not isinstance(rules, list) or not rules:
        return None
    text = ""
    for role in ("system", "developer", "user"):
        for m in messages:
            if isinstance(m, dict) and m.get("role") == role:
                text = message_text(m)[:4000]
                break
        if text:
            break
    if not text:
        return None
    lowered = text.lower()
    for rule in rules[:MAX_RULES]:
        if not isinstance(rule, dict):
            continue
        pattern, feature = str(rule.get("pattern") or "")[:MAX_PATTERN_LEN], sanitize_attribution(rule.get("feature"))
        match = str(rule.get("match") or "contains")
        if not pattern or not feature:
            continue
        hit = False
        if match == "prefix":
            hit = lowered.lstrip().startswith(pattern.lower())
        elif match == "contains":
            hit = pattern.lower() in lowered
        elif match == "regex":
            rx = _compiled(pattern)
            hit = bool(rx and rx.search(text))
        if hit:
            return feature
    return None


def validate_feature_rules(rules: Any) -> list[dict[str, str]]:
    """Walidacja reguł (API i bramka): lista ≤ MAX_RULES słowników {match, pattern, feature}. Rzuca ValueError."""
    if rules is None:
        return []
    if not isinstance(rules, list) or len(rules) > MAX_RULES:
        raise ValueError("feature_rules")
    out = []
    for rule in rules:
        if not isinstance(rule, dict):
            raise ValueError("feature_rules")
        match = str(rule.get("match") or "contains")
        pattern = str(rule.get("pattern") or "").strip()
        feature = sanitize_attribution(rule.get("feature"))
        if match not in RULE_MATCHES or not pattern or len(pattern) > MAX_PATTERN_LEN or not feature:
            raise ValueError("feature_rules")
        if match == "regex" and _compiled(pattern) is None:
            raise ValueError("feature_rules")
        out.append({"match": match, "pattern": pattern, "feature": feature})
    return out
