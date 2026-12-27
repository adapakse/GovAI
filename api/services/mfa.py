"""
MFA TOTP dla kont z hasłem (048).

Wymaganie: super-admin zawsze; pozostałe konta, gdy organizacja włączy security.require_mfa. Sesja SSO (amr = sso)
nie podlega wymaganiu — drugi składnik egzekwuje dostawca tożsamości.
Konto z wymaganiem i bez skonfigurowanego MFA po zalogowaniu hasłem dostaje sesję ograniczoną do konfiguracji MFA
(jak wymuszona zmiana hasła); po potwierdzeniu pierwszego kodu ograniczenie znika bez ponownego logowania.

Logowanie z MFA jest dwuetapowe: /auth/login zwraca mfa_required + token pośredni (5 min, typ mfa_pending,
ważny tylko dla /auth/login/mfa), dopiero kod TOTP albo kod zapasowy daje sesję. Limit prób: 5 na 15 min na konto.
"""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

import bcrypt as _bcrypt
from jose import JWTError, jwt

from config import settings
from repositories import sso_repository as repo
from services import kv, settings_service, totp
from services.secret_box import decrypt, encrypt

PENDING_MINUTES = 5
MAX_FAILURES = 5
FAILURE_WINDOW_S = 900
RECOVERY_CODES = 10
_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"


def required(is_super_admin: bool) -> bool:
    """Czy konto musi mieć MFA. Wołać w kontekście organizacji konta (ustawienie organizacji)."""
    return bool(is_super_admin) or settings_service.get_bool("security.require_mfa", False)


def pending_token(user_id: str, tenant_id: str) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode({"sub": user_id, "tenant_id": tenant_id, "type": "mfa_pending",
                       "iat": now, "exp": now + timedelta(minutes=PENDING_MINUTES)},
                      settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_pending(token: str) -> dict:
    payload = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
    if payload.get("type") != "mfa_pending":
        raise JWTError("type")
    return payload


async def too_many_failures(user_id: str) -> bool:
    n = await kv.client().get(f"mfa:fail:{user_id}")
    return int(n or 0) >= MAX_FAILURES


async def record_failure(user_id: str) -> None:
    key = f"mfa:fail:{user_id}"
    r = kv.client()
    n = await r.incr(key)
    if n == 1:
        await r.expire(key, FAILURE_WINDOW_S)


async def clear_failures(user_id: str) -> None:
    await kv.client().delete(f"mfa:fail:{user_id}")


async def check_totp(user_id: str, code: str) -> bool:
    """Kod TOTP konta z włączonym MFA; zapisuje użyty krok (ten sam kod nie zadziała drugi raz)."""
    st = await repo.mfa_state(user_id)
    if not st or not st["mfa_enabled"] or not st["mfa_totp_secret_encrypted"]:
        return False
    step = totp.verify(decrypt(st["mfa_totp_secret_encrypted"]), code, st["mfa_last_step"])
    return step is not None and await repo.consume_step(user_id, step)


async def check_recovery(user_id: str, code: str) -> bool:
    code = (code or "").strip().lower().replace(" ", "").replace("-", "")
    if not code:
        return False
    for row in await repo.unused_recovery_codes(user_id):
        if _bcrypt.checkpw(code.encode(), row["code_hash"].encode()):
            return await repo.use_recovery_code(str(row["id"]))
    return False


async def start_enrollment(user_id: str, email: str) -> dict:
    secret = totp.new_secret()
    await repo.set_pending_secret(user_id, encrypt(secret))
    return {"secret": secret, "otpauth_uri": totp.otpauth_uri(secret, email)}


async def confirm_enrollment(user_id: str, tenant_id: str, code: str) -> Optional[list[str]]:
    """Pierwszy kod z aplikacji → MFA włączone; zwraca kody zapasowe (pokazywane raz) albo None (zły kod)."""
    st = await repo.mfa_state(user_id)
    if not st or not st["mfa_totp_secret_encrypted"]:
        return None
    step = totp.verify(decrypt(st["mfa_totp_secret_encrypted"]), code, None)
    if step is None:
        return None
    await repo.enable_mfa(user_id, step)
    return await new_recovery_codes(user_id, tenant_id)


async def new_recovery_codes(user_id: str, tenant_id: str) -> list[str]:
    codes = ["".join(secrets.choice(_ALPHABET) for _ in range(5)) + "-" +
             "".join(secrets.choice(_ALPHABET) for _ in range(5)) for _ in range(RECOVERY_CODES)]
    # bcrypt z kosztem 10: kody są losowe (≈ 50 bitów), więc wyższy koszt nie dodaje bezpieczeństwa, a wydłuża logowanie
    hashes = [_bcrypt.hashpw(c.replace("-", "").encode(), _bcrypt.gensalt(10)).decode() for c in codes]
    await repo.replace_recovery_codes(user_id, tenant_id, hashes)
    return codes
