"""
Uwierzytelnianie żądań Local Gateway do /edge/v1 (plan local-gateway, E2.3; projekt §5–6).

Bramka podpisuje każde żądanie swoim kluczem Ed25519 (klucz publiczny zarejestrowany przy enroll):

    X-GovAI-Gateway:   <gateway_id>
    X-GovAI-Timestamp: <unix seconds>
    X-GovAI-Nonce:     <losowe ≥16 znaków, unikalne per bramka>
    X-GovAI-Signature: base64(Ed25519(<treść do podpisu>))

    treść do podpisu = "govai-edge-v1\n" + METODA + "\n" + ŚCIEŻKA + "\n" + timestamp + "\n" + nonce
                       + "\n" + sha256(ciało żądania, hex)

Odrzucane: znacznik czasu poza oknem ±MAX_SKEW, nonce już widziany (powtórzenie), zły podpis,
bramka nie `active`. Każda odmowa to jedno 401 bez rozróżniania przyczyny (szczegół w logu).
Bez współdzielonych sekretów — platforma nigdy nie zna klucza prywatnego bramki.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import time
from dataclasses import dataclass
from typing import Optional

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

logger = logging.getLogger(__name__)

MAX_SKEW_SECONDS = 300
NONCE_MIN_LEN = 16
DOMAIN = b"govai-edge-v1\n"
ROTATION_DOMAIN = b"govai-edge-rotate-v1\n"

H_GATEWAY, H_TS, H_NONCE, H_SIG = "X-GovAI-Gateway", "X-GovAI-Timestamp", "X-GovAI-Nonce", "X-GovAI-Signature"


@dataclass(frozen=True)
class SignedRequest:
    gateway_id: str
    timestamp: int
    nonce: str
    signature_b64: str


def signing_payload(method: str, path: str, timestamp: int, nonce: str, body: bytes) -> bytes:
    """Ta sama funkcja po stronie bramki (LGW) i platformy."""
    body_hash = hashlib.sha256(body or b"").hexdigest()
    return DOMAIN + f"{method.upper()}\n{path}\n{timestamp}\n{nonce}\n{body_hash}".encode()


def parse_headers(headers) -> Optional[SignedRequest]:
    gw, ts, nonce, sig = (headers.get(H_GATEWAY), headers.get(H_TS), headers.get(H_NONCE), headers.get(H_SIG))
    if not (gw and ts and nonce and sig):
        return None
    try:
        timestamp = int(ts)
    except ValueError:
        return None
    if len(nonce) < NONCE_MIN_LEN or len(nonce) > 128:
        return None
    return SignedRequest(gateway_id=gw.strip(), timestamp=timestamp, nonce=nonce.strip(), signature_b64=sig.strip())


def within_window(timestamp: int, now: Optional[float] = None) -> bool:
    return abs((now or time.time()) - timestamp) <= MAX_SKEW_SECONDS


def rotation_proof_payload(gateway_id: str, old_signing_pubkey_b64: str) -> bytes:
    """Dowód posiadania nowego klucza przy rotacji (podpis NOWYM kluczem) — ta sama funkcja w LGW
    (gateway/lgw/identity.py sign_rotation_proof)."""
    return ROTATION_DOMAIN + f"{gateway_id}\n{old_signing_pubkey_b64}".encode()


def verify_signature(public_b64: str, payload: bytes, signature_b64: str) -> bool:
    try:
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public_b64)).verify(base64.b64decode(signature_b64), payload)
        return True
    except Exception:
        return False
