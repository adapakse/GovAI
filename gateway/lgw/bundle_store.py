"""
Magazyn pakietu konfiguracji (projekt §5–§6, §10): podpisany pakiet z platformy na dysku, poprzedni
jako kopia zapasowa, klucz publiczny platformy przypięty przy rejestracji.

Pakiet jest przyjmowany tylko gdy: podpis zgadza się z przypiętym kluczem platformy (ten sam
algorytm co api/services/bundle.py), skrót zgadza się z treścią, dotyczy tej organizacji i tej bramki
(gateway_id w pakiecie — pakiet awaryjny .govai z panelu ma gateway_id = null i jest przyjmowany dla
każdej bramki organizacji), schemat jest obsługiwany. Odrzucony pakiet nie zmienia stanu.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

logger = logging.getLogger(__name__)

SUPPORTED_SCHEMAS = {1}
BUNDLE_DOMAIN = b"govai-bundle-v1\x00"


class BundleRejected(ValueError):
    """Pakiet odrzucony — powód w komunikacie (bez treści pakietu)."""


def canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def verify_bundle(bundle: dict, platform_pubkey_b64: str) -> None:
    try:
        payload, digest, signature = bundle["payload"], bundle["digest"], bundle["signature"]
    except (KeyError, TypeError) as exc:
        raise BundleRejected("niekompletny pakiet") from exc
    if hashlib.sha256(canonical(payload)).hexdigest() != digest:
        raise BundleRejected("skrót nie zgadza się z treścią")
    try:
        Ed25519PublicKey.from_public_bytes(base64.b64decode(platform_pubkey_b64)).verify(
            base64.b64decode(signature), BUNDLE_DOMAIN + digest.encode())
    except Exception as exc:
        raise BundleRejected("zły podpis platformy") from exc
    if payload.get("schema") not in SUPPORTED_SCHEMAS:
        raise BundleRejected(f"nieobsługiwany schemat {payload.get('schema')}")


@dataclass
class LoadedBundle:
    bundle: dict
    received_at: float          # unix time zapisu na dysku

    @property
    def payload(self) -> dict:
        return self.bundle["payload"]

    @property
    def digest(self) -> str:
        return self.bundle["digest"]

    @property
    def tenant_id(self) -> str:
        return self.payload["tenant"]["id"]

    @property
    def max_stale_days(self) -> int:
        return int(self.payload.get("max_stale_days", 7))

    def age_days(self, now: Optional[float] = None) -> float:
        return ((now or time.time()) - self.received_at) / 86400

    def is_stale(self, now: Optional[float] = None) -> bool:
        return self.age_days(now) > self.max_stale_days


class BundleStore:
    def __init__(self, path: Path, prev_path: Path, platform_key_path: Path):
        self.path, self.prev_path, self.platform_key_path = path, prev_path, platform_key_path
        self._current: Optional[LoadedBundle] = None
        self._mtime: Optional[float] = None

    # ── klucz platformy ────────────────────────────────────────────────────────

    def platform_pubkey(self) -> Optional[str]:
        if not self.platform_key_path.exists():
            return None
        with open(self.platform_key_path, encoding="utf-8") as f:
            return json.load(f).get("public_key")

    def pin_platform_key(self, key_id: str, public_key_b64: str) -> None:
        """Przypięcie przy rejestracji. Zmiana klucza później = tylko przez pakiet podpisany
        STARYM kluczem, który niesie nowy (rotacja, E3.3) — nigdy przez samo pobranie."""
        if self.platform_key_path.exists():
            raise RuntimeError("Klucz platformy już przypięty — rotacja wymaga podpisanego pakietu")
        self.platform_key_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.platform_key_path, "w", encoding="utf-8") as f:
            json.dump({"key_id": key_id, "public_key": public_key_b64, "pinned_at": time.time()}, f)
        os.chmod(self.platform_key_path, 0o600)

    # ── pakiet ────────────────────────────────────────────────────────────────

    def current(self) -> Optional[LoadedBundle]:
        # Plik może podmienić inny proces (`govai-lgw apply` z pakietem awaryjnym) — odświeżenie po mtime.
        try:
            mtime = self.path.stat().st_mtime
        except FileNotFoundError:
            return self._current
        if self._current is None or mtime != self._mtime:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            self._current = LoadedBundle(bundle=data["bundle"], received_at=data["received_at"])
            self._mtime = mtime
        return self._current

    def accept(self, bundle: dict, expected_tenant_id: Optional[str], gateway_id: Optional[str]) -> LoadedBundle:
        """Weryfikuje i zapisuje nowy pakiet (poprzedni → bundle.prev.json). Rzuca BundleRejected."""
        key = self.platform_pubkey()
        if not key:
            raise BundleRejected("brak przypiętego klucza platformy — najpierw enroll")
        verify_bundle(bundle, key)
        payload = bundle["payload"]
        if expected_tenant_id and payload["tenant"]["id"] != expected_tenant_id:
            raise BundleRejected("pakiet innej organizacji")
        if payload.get("gateway_id") not in (None, gateway_id):
            raise BundleRejected("pakiet innej bramki")
        cur = self.current()
        if cur and cur.digest == bundle["digest"]:
            return cur
        data = {"bundle": bundle, "received_at": time.time()}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        if self.path.exists():
            os.replace(self.path, self.prev_path)
        os.replace(tmp, self.path)
        self._current = LoadedBundle(bundle=bundle, received_at=data["received_at"])
        self._mtime = self.path.stat().st_mtime
        logger.info("Nowy pakiet konfiguracji %s… (agentów: %d, polityk: %d)",
                    bundle["digest"][:12], len(payload.get("agents", [])), len(payload.get("policies", [])))
        return self._current
