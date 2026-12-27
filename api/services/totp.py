"""
TOTP (RFC 6238, HMAC-SHA1, 6 cyfr, krok 30 s) na bibliotece standardowej — zgodne z Microsoft/Google
Authenticator, 1Password, Authy. Bez zewnętrznego pakietu: algorytm to kilkanaście linii, a każda zależność
w ścieżce logowania to dodatkowa powierzchnia ataku.

Weryfikacja akceptuje okno ±1 krok (rozjazd zegara telefonu) i odrzuca kroki nie późniejsze niż ostatnio
użyty (users.mfa_last_step) — ten sam kod nie zadziała drugi raz.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import struct
import time
from typing import Optional
from urllib.parse import quote

STEP_SECONDS = 30
DIGITS = 6
WINDOW = 1


def new_secret() -> str:
    """Sekret 160 bitów w base32 (bez dopełnienia) — format aplikacji uwierzytelniających."""
    return base64.b32encode(os.urandom(20)).decode("ascii").rstrip("=")


def _key(secret: str) -> bytes:
    s = secret.strip().replace(" ", "").upper()
    return base64.b32decode(s + "=" * (-len(s) % 8))


def current_step(now: Optional[float] = None) -> int:
    return int((time.time() if now is None else now) // STEP_SECONDS)


def code_at(secret: str, step: int) -> str:
    digest = hmac.new(_key(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % (10 ** DIGITS)
    return str(value).zfill(DIGITS)


def verify(secret: str, code: str, last_step: Optional[int] = None, now: Optional[float] = None) -> Optional[int]:
    """Krok, dla którego kod jest poprawny, albo None (zły kod, poza oknem, już użyty)."""
    code = (code or "").strip().replace(" ", "")
    if len(code) != DIGITS or not code.isdigit():
        return None
    cur = current_step(now)
    for step in range(cur - WINDOW, cur + WINDOW + 1):
        if last_step is not None and step <= last_step:
            continue
        if hmac.compare_digest(code_at(secret, step), code):
            return step
    return None


def otpauth_uri(secret: str, account: str, issuer: str = "GOVai") -> str:
    label = quote(f"{issuer}:{account}", safe="")
    return (f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer, safe='')}"
            f"&algorithm=SHA1&digits={DIGITS}&period={STEP_SECONDS}")
