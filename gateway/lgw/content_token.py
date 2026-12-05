"""Weryfikacja tokenu podglądu treści z platformy (api/services/content_token.py): JWT alg EdDSA podpisany
kluczem platformy przypiętym przy rejestracji; aud = ta bramka, sub = sprawa, exp ≤ 5 min."""
from __future__ import annotations

import base64
import json
import time
from typing import Any, Optional

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


class ContentTokenInvalid(ValueError):
    pass


def _b64url_decode(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def verify(token: str, platform_pubkeys: list[str], gateway_id: str, oversight_id: str,
           now: Optional[float] = None) -> dict[str, Any]:
    """Zwraca treść tokenu po pełnej weryfikacji. Dopuszcza bieżący i następny klucz platformy (rotacja)."""
    try:
        h, p, s = token.split(".")
        header = json.loads(_b64url_decode(h))
        payload = json.loads(_b64url_decode(p))
        signature = _b64url_decode(s)
    except Exception as exc:
        raise ContentTokenInvalid("zły format") from exc
    if header.get("alg") != "EdDSA" or payload.get("purpose") != "oversight-content":
        raise ContentTokenInvalid("zły typ tokenu")
    signing_input = f"{h}.{p}".encode()
    for pub in platform_pubkeys:
        try:
            Ed25519PublicKey.from_public_bytes(base64.b64decode(pub)).verify(signature, signing_input)
            break
        except Exception:
            continue
    else:
        raise ContentTokenInvalid("zły podpis platformy")
    now = now or time.time()
    if not isinstance(payload.get("exp"), int) or payload["exp"] < now:
        raise ContentTokenInvalid("token wygasł")
    if payload["exp"] - payload.get("iat", 0) > 3600:
        raise ContentTokenInvalid("token zbyt długi")
    if payload.get("aud") != gateway_id:
        raise ContentTokenInvalid("token dla innej bramki")
    if payload.get("sub") != oversight_id:
        raise ContentTokenInvalid("token dla innej sprawy")
    return payload
