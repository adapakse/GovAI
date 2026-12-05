"""
Token podglądu treści sprawy nadzoru w Local Gateway (plan E4.1, projekt §9 wariant A, D15).

Recenzent w panelu klika „Pokaż treść”; platforma wystawia krótki token (5 min) podpisany kluczem platformy
i buduje link do strony serwowanej przez bramkę w sieci klienta. Bramka weryfikuje token przypiętym kluczem
publicznym platformy (tym samym, którym weryfikuje pakiety) — żadnego nowego materiału kluczowego.
Odbiorcą (aud) jest konkretna bramka, tematem (sub) konkretna sprawa: token innej bramki/sprawy nie działa.

Format: JWT z alg "EdDSA" (Ed25519) składany ręcznie — python-jose nie obsługuje EdDSA, a potrzebne są
tylko podpis i base64url. Ten sam format czyta gateway/lgw/content_token.py.
"""
from __future__ import annotations

import base64
import json
import secrets
import time

from services import bundle as bundle_service

CONTENT_TOKEN_TTL_SECONDS = 300
ISSUER = "govai"


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def mint(gateway_id: str, oversight_id: str, tenant_id: str, reviewer: str, ttl: int = CONTENT_TOKEN_TTL_SECONDS) -> dict:
    """Zwraca {token, expires_at}. Rzuca bundle_service.BundleSigningUnavailable bez klucza platformy."""
    now = int(time.time())
    header = {"alg": "EdDSA", "typ": "JWT", "kid": bundle_service.key_id()}
    payload = {"iss": ISSUER, "aud": gateway_id, "sub": oversight_id, "tenant": tenant_id, "reviewer": reviewer,
               "iat": now, "exp": now + ttl, "jti": secrets.token_hex(8), "purpose": "oversight-content"}
    signing_input = _b64url(json.dumps(header, separators=(",", ":")).encode()) + "." + \
        _b64url(json.dumps(payload, separators=(",", ":")).encode())
    signature = bundle_service._load_private().sign(signing_input.encode())
    return {"token": signing_input + "." + _b64url(signature), "expires_at": now + ttl}


def content_url(base_url: str, oversight_id: str, token: str) -> str:
    """Link dla przeglądarki recenzenta: token we fragmencie (#) — nie trafia do logów serwera bramki ani
    do historii proxy; strona bramki czyta go skryptem i wysyła nagłówkiem Authorization."""
    return f"{base_url.rstrip('/')}/oversight/{oversight_id}#token={token}"
