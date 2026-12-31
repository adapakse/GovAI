"""
Pakiet konfiguracji Local Gateway (plan local-gateway, E2.2; projekt docs/local-gateway-design.md §6).

Pakiet to pełny stan organizacji potrzebny bramce do pracy bez platformy: agenci (z profilem PII),
polityki, skróty aktywnych kluczy API, dostawcy (bez sekretów), parametry, limit pracy offline,
status organizacji. Treść jest kanonicznym JSON-em (posortowane klucze, bez białych znaków), więc
ten sam stan daje ten sam skrót — skrót jest wersją pakietu, a bramka porównuje go z ETag.

Podpis: Ed25519 kluczem platformy (BUNDLE_SIGNING_KEY — seed 32 bajty hex, sekret Key Vault
bundle-signing-key[-int], D21: klucz programowy). Klucz publiczny publikuje GET /edge/v1/bundle-key;
bramka przypina go przy rejestracji i odrzuca pakiety z innym podpisem, starsze lub cudze.
Bez skonfigurowanego klucza pakiety nie są wydawane (fail closed).

Czego pakiet NIE zawiera: kluczy dostawców (zostają u klienta — D14), surowych kluczy API
(tylko SHA-256), treści z audytu, sekretów platformy.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
from datetime import datetime, timezone
from typing import Any, Optional

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
# Pola app_settings przekazywane bramce (reszta to parametry panelu/API).
BUNDLE_SETTINGS_PREFIXES = ("security.", "oversight.", "models.", "pricing.", "intervals.", "gateway.", "i18n.default_locale")


class BundleSigningUnavailable(RuntimeError):
    """Brak klucza podpisu — pakiety nie mogą być wydane."""


# ── Klucz podpisu ──────────────────────────────────────────────────────────────

_private: Optional[Ed25519PrivateKey] = None


def _load_private() -> Ed25519PrivateKey:
    global _private
    if _private is not None:
        return _private
    seed_hex = os.environ.get("BUNDLE_SIGNING_KEY", "").strip()
    if not seed_hex:
        raise BundleSigningUnavailable("BUNDLE_SIGNING_KEY nie jest ustawiony")
    try:
        seed = bytes.fromhex(seed_hex)
    except ValueError as exc:
        raise BundleSigningUnavailable("BUNDLE_SIGNING_KEY nie jest poprawnym hex") from exc
    if len(seed) != 32:
        raise BundleSigningUnavailable("BUNDLE_SIGNING_KEY musi mieć 32 bajty")
    _private = Ed25519PrivateKey.from_private_bytes(seed)
    return _private


def signing_available() -> bool:
    try:
        _load_private()
        return True
    except BundleSigningUnavailable:
        return False


def public_key_b64() -> str:
    raw = _load_private().public_key().public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode()


def key_id() -> str:
    """Identyfikator klucza (do rotacji): pierwsze 16 znaków SHA-256 klucza publicznego."""
    return _key_id(public_key_b64())


def _key_id(public_b64: str) -> str:
    return hashlib.sha256(base64.b64decode(public_b64)).hexdigest()[:16]


def next_platform_key() -> Optional[dict]:
    """Rotacja klucza platformy (E3.3) z okresem przejściowym: BUNDLE_SIGNING_KEY_NEXT = seed NOWEGO klucza.
    Dopóki jest ustawiony, pakiety (podpisane starym kluczem) niosą nowy klucz publiczny, a bramki go
    zapamiętują jako następny. Potem: BUNDLE_SIGNING_KEY := nowy seed, NEXT usunięty — bramki przyjmują
    pakiet podpisany następnym kluczem i awansują go na bieżący. Bramka, która nie pobrała żadnego pakietu
    w okresie przejściowym, wymaga ponownej rejestracji."""
    seed_hex = os.environ.get("BUNDLE_SIGNING_KEY_NEXT", "").strip()
    if not seed_hex:
        return None
    try:
        seed = bytes.fromhex(seed_hex)
        if len(seed) != 32:
            raise ValueError
    except ValueError:
        logger.error("BUNDLE_SIGNING_KEY_NEXT nie jest 32-bajtowym hex — ignoruję")
        return None
    raw = Ed25519PrivateKey.from_private_bytes(seed).public_key().public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)
    pub = base64.b64encode(raw).decode()
    if pub == public_key_b64():
        return None
    return {"key_id": _key_id(pub), "public_key": pub}


def verify(payload: bytes, signature_b64: str, public_b64: str) -> bool:
    """Weryfikacja po stronie odbiorcy (ta sama funkcja trafi do LGW i testów)."""
    try:
        pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_b64))
        pub.verify(base64.b64decode(signature_b64), payload)
        return True
    except Exception:
        return False


# ── Budowa pakietu ─────────────────────────────────────────────────────────────

def canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _iso(v: Any) -> Any:
    return v.isoformat() if hasattr(v, "isoformat") else v


def _jsonb(v: Any, fallback: Any) -> Any:
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return fallback
    return v if v is not None else fallback


def _lifecycle_status(a: Any, enforced: bool) -> dict:
    """Pola statusu agenta w pakiecie z uwzględnieniem cyklu życia (034). Etap pilot zostaje active:
    starsza bramka przepuści go każdym kluczem (znana luka do czasu aktualizacji), nowa wymaga klucza pilotażowego."""
    stage = a.get("lifecycle_stage") or "production"
    out: dict = {"status": a["status"], "lifecycle_stage": stage}
    if enforced and a["status"] == "active" and stage not in ("pilot", "production"):
        out.update({"status": "suspended", "status_source": "lifecycle", "real_status": a["status"]})
    return out


def build_payload(*, tenant: dict, agents: list, policies: list, api_keys: list, providers: list,
                  settings: dict[str, Any], gateway_id: Optional[str] = None,
                  platform_key_next: Optional[dict] = None) -> dict:
    """Czysta funkcja: wiersze z repozytorium → treść pakietu (bez podpisu). Kolejność list jest
    narzucona (sortowanie po id), żeby pakiet był deterministyczny niezależnie od planu zapytania."""
    return {
        "schema": SCHEMA_VERSION,
        "tenant": {
            "id": str(tenant["id"]), "slug": tenant["slug"], "status": tenant["status"],
            "is_demo": bool(tenant.get("is_demo")),
            # cykl życia (034): czy bramka ma egzekwować etapy systemów AI
            "lifecycle_enforced": bool(tenant.get("lifecycle_enforced")),
        },
        "gateway_id": gateway_id,
        # następny klucz platformy w okresie przejściowym rotacji (next_platform_key) albo null
        "platform_key_next": platform_key_next,
        "max_stale_days": int(settings.get("gateway.max_stale_days", 7)),
        "agents": sorted(({
            "id": str(a["id"]), "name": a["name"], "risk_level": a["risk_level"],
            # Cykl życia (034): agent systemu niezatwierdzonego idzie do starszych bramek jako suspended
            # (one znają tylko status); nowe bramki czytają lifecycle_stage i status_source.
            **_lifecycle_status(a, bool(tenant.get("lifecycle_enforced"))),
            "requires_oversight": bool(a["requires_oversight"]), "model_id": a["model_id"],
            "allowed_models": sorted(a["allowed_models"] or []), "pii_mode": a["pii_mode"] or "mask",
            "pii_profile": _jsonb(a.get("pii_profile"), None),
            # reguły funkcji po komunikacie systemowym (E8.2) — lista albo []
            "feature_rules": _jsonb(a.get("feature_rules"), []) or [],
            "allowed_data_cats": sorted(a["allowed_data_cats"] or []),
            "monthly_budget_eur": float(a["monthly_budget_eur"] or 0), "budget_enforcement": a.get("budget_enforcement") or "alert",
            "annex_iii_cat": a.get("annex_iii_cat"),
            "owner_email": a.get("owner_email"), "team": a.get("team"),
            # odporność (2b): przełączenie na kolejnego dostawcę przy awarii
            "failover_allowed": bool(a.get("failover_allowed", True)),
            # uprawnienia narzędzi (050) — bramka ≥ 0.4.0 egzekwuje; starsze ignorują pola
            "tool_policy_mode": a.get("tool_policy_mode") or "monitor",
            "tool_default": a.get("tool_default") or "allow",
            "tool_rules": _jsonb(a.get("tool_rules"), {}) or {},
        } for a in agents), key=lambda x: x["id"]),
        "policies": sorted(({
            "policy_code": p["policy_code"], "name": p["name"], "rule_type": p["rule_type"],
            "priority": p["priority"], "condition": _jsonb(p["condition_json"], {}),
            "action": _jsonb(p["action_json"], {}),
        } for p in policies), key=lambda x: (x["priority"], x["policy_code"])),
        # Tylko skróty: bramka weryfikuje klucz SHA-256(raw) lokalnie; surowy klucz zna aplikacja klienta.
        "api_keys": sorted(({
            "id": str(k["id"]), "key_hash": k["key_hash"], "agent_id": str(k["agent_id"]) if k["agent_id"] else None,
            "expires_at": _iso(k["expires_at"]),
            # etykiety klucza do audytu bez nagłówków (E8.2)
            "attribution": _jsonb(k.get("attribution"), {}) or {},
            # klucz pilotażowy (034)
            "pilot": bool(k.get("pilot")),
        } for k in api_keys), key=lambda x: x["id"]),
        # Dostawcy bez sekretów: klucze do modeli są u klienta (D14) — bramka łączy je po id/nazwie.
        "providers": sorted(({
            "id": str(p["id"]), "name": p["name"], "provider_type": p["provider_type"],
            "model_ids": sorted(p["model_ids"] or []), "base_url": p["base_url"],
            "max_data_sensitivity": p["max_data_sensitivity"], "priority": p["priority"],
            "api_version": p.get("api_version"), "requires_local_credential": True,
        } for p in providers), key=lambda x: x["id"]),
        "settings": {k: v for k, v in sorted(settings.items())
                     if k.startswith(BUNDLE_SETTINGS_PREFIXES) or k in BUNDLE_SETTINGS_PREFIXES},
    }


def signed_message(digest: str, issued_at: str) -> bytes:
    """Co podpisuje platforma: domena + skrót treści + czas wydania. Skrót jest deterministyczny (wersja,
    ETag); czas wydania jest podpisany, żeby bramka mogła odrzucić podstawiony STARSZY pakiet (E3.3),
    a nie wchodzi do skrótu, żeby ten sam stan nadal dawał tę samą wersję."""
    return b"govai-bundle-v1\x00" + digest.encode() + b"\n" + issued_at.encode()


def sign(payload: dict) -> dict:
    """Pakiet = treść + skrót + czas wydania + podpis (signed_message)."""
    body = canonical(payload)
    digest = hashlib.sha256(body).hexdigest()
    issued_at = datetime.now(timezone.utc).isoformat()
    signature = _load_private().sign(signed_message(digest, issued_at))
    return {
        "payload": payload,
        "digest": digest,
        "signature": base64.b64encode(signature).decode(),
        "key_id": key_id(),
        "issued_at": issued_at,
    }


def verify_bundle(bundle: dict, public_b64: str) -> bool:
    """Pełna weryfikacja odbiorcy: skrót zgadza się z treścią i podpis zgadza się ze skrótem + czasem wydania."""
    try:
        if hashlib.sha256(canonical(bundle["payload"])).hexdigest() != bundle["digest"]:
            return False
        return verify(signed_message(bundle["digest"], bundle["issued_at"]), bundle["signature"], public_b64)
    except Exception:
        return False
