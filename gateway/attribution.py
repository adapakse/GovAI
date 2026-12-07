"""
Atrybucja wywołania bez nagłówków X-GovAI-* (E8.2, docs/local-gateway-zero-change.md §4):
- etykiety klucza API (`api_keys.attribution`: client, feature) — używane, gdy aplikacja nie wysyła nagłówków;
  nagłówki z kodu mają pierwszeństwo,
- reguły funkcji agenta (`agents.feature_rules`): dopasowanie komunikatu systemowego (`source: system`, domyślnie)
  albo nazwy schematu odpowiedzi `response_format.json_schema.name` (`source: schema_name` — gdy wszystkie funkcje
  aplikacji mają wspólny komunikat systemowy, a różnią się schematem) → etykieta funkcji, gdy jedna aplikacja woła
  kilka funkcji jednym kluczem. Treść jest tylko czytana (jak przy PII), nie zapisywana.
- reguła może wskazać agenta docelowego (`agent_id`, E8.7 „wariant A”): bramka stosuje wtedy jego tryb PII, polityki,
  nadzór, modele i budżet, a zdarzenia audytu lądują na nim — klucz zostaje kluczem aplikacji. Cel może być tylko
  agentem tej samej organizacji (konfiguracja administratora, nigdy z treści żądania); sprawdza to API przy zapisie,
  a bramka przy każdym wywołaniu (agent nieznany/nieaktywny → odmowa, nie ciche przejście na agenta klucza).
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
RULE_SOURCES = ("system", "schema_name")
_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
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


def schema_name(body: Any) -> str:
    """Nazwa schematu odpowiedzi: body.response_format.json_schema.name (OpenAI / Azure; dialekty mapują na to samo)."""
    if not isinstance(body, dict):
        return ""
    rf = body.get("response_format")
    if not isinstance(rf, dict) or rf.get("type") != "json_schema":
        return ""
    js = rf.get("json_schema")
    return str(js.get("name") or "")[:200] if isinstance(js, dict) else ""


def _system_text(messages: list[dict]) -> str:
    for role in ("system", "developer", "user"):
        for m in messages:
            if isinstance(m, dict) and m.get("role") == role:
                text = message_text(m)[:4000]
                if text:
                    return text
    return ""


def match_feature(rules: Any, messages: list[dict], body: Any = None) -> Optional[str]:
    """Etykieta funkcji z pierwszej pasującej reguły (zob. match_rule)."""
    rule = match_rule(rules, messages, body)
    return rule["feature"] if rule else None


def match_rule(rules: Any, messages: list[dict], body: Any = None) -> Optional[dict[str, Any]]:
    """Pierwsza pasująca reguła → {feature, agent_id?}. `source: system` (domyślnie): komunikat systemowy (pierwszy),
    a gdy go nie ma — pierwsza wiadomość użytkownika (do 4000 znaków). `source: schema_name`: nazwa schematu
    `response_format.json_schema.name` z treści żądania."""
    if not isinstance(rules, list) or not rules:
        return None
    texts = {"system": _system_text(messages), "schema_name": schema_name(body)}
    for rule in rules[:MAX_RULES]:
        if not isinstance(rule, dict):
            continue
        pattern, feature = str(rule.get("pattern") or "")[:MAX_PATTERN_LEN], sanitize_attribution(rule.get("feature"))
        match = str(rule.get("match") or "contains")
        text = texts.get(str(rule.get("source") or "system"), "")
        if not pattern or not feature or not text:
            continue
        lowered = text.lower()
        hit = False
        if match == "prefix":
            hit = lowered.lstrip().startswith(pattern.lower())
        elif match == "contains":
            hit = pattern.lower() in lowered
        elif match == "regex":
            rx = _compiled(pattern)
            hit = bool(rx and rx.search(text))
        if hit:
            target = str(rule.get("agent_id") or "")
            return {"feature": feature, "agent_id": target if _UUID.match(target) else None}
    return None


def validate_feature_rules(rules: Any) -> list[dict[str, str]]:
    """Walidacja reguł (API i bramka): lista ≤ MAX_RULES słowników {source?, match, pattern, feature, agent_id?}.
    Rzuca ValueError. Istnienie/aktywność agenta docelowego w tej samej organizacji sprawdza API (routers/agents.py)."""
    if rules is None:
        return []
    if not isinstance(rules, list) or len(rules) > MAX_RULES:
        raise ValueError("feature_rules")
    out = []
    for rule in rules:
        if not isinstance(rule, dict):
            raise ValueError("feature_rules")
        match = str(rule.get("match") or "contains")
        source = str(rule.get("source") or "system")
        pattern = str(rule.get("pattern") or "").strip()
        feature = sanitize_attribution(rule.get("feature"))
        if (match not in RULE_MATCHES or source not in RULE_SOURCES or not pattern or len(pattern) > MAX_PATTERN_LEN
                or not feature):
            raise ValueError("feature_rules")
        if match == "regex" and _compiled(pattern) is None:
            raise ValueError("feature_rules")
        normalized = {"source": source, "match": match, "pattern": pattern, "feature": feature}
        target = rule.get("agent_id")
        if target:
            if not isinstance(target, str) or not _UUID.match(target):
                raise ValueError("feature_rules")
            normalized["agent_id"] = target.lower()
        out.append(normalized)
    return out
