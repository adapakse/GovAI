"""
Tożsamość bramki (projekt §5): para kluczy Ed25519 (podpis żądań) i X25519 (odbiór sekretów),
generowana przy rejestracji, trzymana wyłącznie na wolumenie danych. Klucz prywatny nigdy nie
opuszcza infrastruktury klienta; platforma zna tylko klucze publiczne.

Podpis żądania — identyczny z api/services/edge_auth.signing_payload:
    "govai-edge-v1\n" + METODA + "\n" + ŚCIEŻKA + "\n" + timestamp + "\n" + nonce + "\n" + sha256(ciało)
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

DOMAIN = b"govai-edge-v1\n"
ROTATION_DOMAIN = b"govai-edge-rotate-v1\n"


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


@dataclass
class Identity:
    gateway_id: Optional[str]
    tenant_id: Optional[str]
    signing_key: Ed25519PrivateKey
    encryption_key: X25519PrivateKey
    enrolled_at: Optional[str] = None

    @property
    def signing_pubkey_b64(self) -> str:
        return _b64(self.signing_key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))

    @property
    def encryption_pubkey_b64(self) -> str:
        return _b64(self.encryption_key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))

    @property
    def enrolled(self) -> bool:
        return bool(self.gateway_id and self.tenant_id)

    def sign_headers(self, method: str, path: str, body: bytes = b"") -> dict[str, str]:
        if not self.gateway_id:
            raise RuntimeError("Bramka nie jest zarejestrowana (brak gateway_id)")
        ts, nonce = int(time.time()), secrets.token_hex(16)
        payload = DOMAIN + f"{method.upper()}\n{path}\n{ts}\n{nonce}\n{hashlib.sha256(body or b'').hexdigest()}".encode()
        return {
            "X-GovAI-Gateway": self.gateway_id,
            "X-GovAI-Timestamp": str(ts),
            "X-GovAI-Nonce": nonce,
            "X-GovAI-Signature": _b64(self.signing_key.sign(payload)),
        }

    # ── Trwałość (plik tylko dla właściciela procesu) ──────────────────────────

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "gateway_id": self.gateway_id,
            "tenant_id": self.tenant_id,
            "enrolled_at": self.enrolled_at,
            "signing_key": _b64(self.signing_key.private_bytes(
                serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())),
            "encryption_key": _b64(self.encryption_key.private_bytes(
                serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())),
        }
        tmp = path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)

    @classmethod
    def load(cls, path: Path) -> Optional["Identity"]:
        if not path.exists():
            return None
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return cls(
            gateway_id=data.get("gateway_id"),
            tenant_id=data.get("tenant_id"),
            enrolled_at=data.get("enrolled_at"),
            signing_key=Ed25519PrivateKey.from_private_bytes(base64.b64decode(data["signing_key"])),
            encryption_key=X25519PrivateKey.from_private_bytes(base64.b64decode(data["encryption_key"])),
        )

    def reload(self, path: Path) -> bool:
        """Podmienia stan w miejscu z pliku (po `govai-lgw enroll` / `rotate-identity` z osobnego procesu).
        Zwraca True, gdy coś się zmieniło."""
        fresh = Identity.load(path)
        if not fresh:
            return False
        changed = (fresh.gateway_id, fresh.tenant_id, fresh.signing_pubkey_b64) != \
                  (self.gateway_id, self.tenant_id, self.signing_pubkey_b64)
        self.gateway_id, self.tenant_id, self.enrolled_at = fresh.gateway_id, fresh.tenant_id, fresh.enrolled_at
        self.signing_key, self.encryption_key = fresh.signing_key, fresh.encryption_key
        return changed

    def sign_rotation_proof(self, old_signing_pubkey_b64: str) -> str:
        """Dowód posiadania NOWEGO klucza przy rotacji: podpis nowym kluczem nad domeną + id bramki
        + starym kluczem publicznym (platforma weryfikuje: api/routers/edge.py rotate-key)."""
        payload = ROTATION_DOMAIN + f"{self.gateway_id}\n{old_signing_pubkey_b64}".encode()
        return _b64(self.signing_key.sign(payload))

    @classmethod
    def generate(cls) -> "Identity":
        return cls(gateway_id=None, tenant_id=None,
                   signing_key=Ed25519PrivateKey.generate(), encryption_key=X25519PrivateKey.generate())
