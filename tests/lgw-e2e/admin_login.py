"""
Logowanie super-admina w teście E2E bramki lokalnej (od 048 super-admin musi mieć MFA TOTP).

Uruchamiane w kontenerze python:3.12-slim w sieci stosu (skrypt podany na stdin — bez montowania katalogów,
co na Windows bywa zawodne); tylko biblioteka standardowa. Wypisuje JSON {"token", "secret"} na stdout.
Gdy konto nie ma jeszcze MFA (świeży stos w CI) — konfiguruje je; run.sh zapisuje sekret w tests/lgw-e2e/.tmp/
(w .gitignore), żeby kolejne uruchomienia lokalne mogły się zalogować. Sekret wejściowy: GOVAI_ADMIN_TOTP_SECRET.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import struct
import sys
import time
import urllib.error
import urllib.request

API = os.environ.get("GOVAI_API", "http://api:8000")
EMAIL = os.environ["GOVAI_ADMIN_EMAIL"]
PASSWORD = os.environ["GOVAI_ADMIN_PASSWORD"]


def call(path: str, body: dict | None = None, token: str | None = None) -> dict:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(f"{API}{path}", data=json.dumps(body or {}).encode(), headers=headers,
                                 method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        sys.exit(f"{path}: HTTP {e.code} {e.read()[:300]!r}")


def totp(secret: str, offset: int = 0) -> str:
    key = base64.b32decode(secret.upper() + "=" * (-len(secret) % 8))
    counter = int(time.time() // 30) + offset
    h = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    return f"{(struct.unpack('>I', h[o:o + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def read_secret() -> str | None:
    s = os.environ.get("GOVAI_ADMIN_TOTP_SECRET", "").strip()
    return s or None


def login_with_mfa(secret: str, offset: int = 0) -> str:
    r = call("/auth/login", {"email": EMAIL, "password": PASSWORD})
    if not r.get("mfa_required"):
        sys.exit(f"oczekiwano mfa_required po konfiguracji MFA: {r}")
    return call("/auth/login/mfa", {"mfa_token": r["mfa_token"], "code": totp(secret, offset)})["access_token"]


r = call("/auth/login", {"email": EMAIL, "password": PASSWORD})
if r.get("mfa_required"):
    secret = read_secret()
    if not secret:
        sys.exit("Konto ma MFA, a brak sekretu: ustaw GOVAI_ADMIN_TOTP_SECRET albo zresetuj MFA konta testowego")
    token = call("/auth/login/mfa", {"mfa_token": r["mfa_token"], "code": totp(secret)})["access_token"]
    print(json.dumps({"token": token, "secret": secret}))
    sys.exit(0)

# Hasło bez MFA: super-admin dostaje token tylko do konfiguracji MFA → enroll, verify, ponowne logowanie z kodem.
tok = r["access_token"]
enroll = call("/auth/mfa/enroll", {}, tok)
secret = enroll["secret"]
call("/auth/mfa/verify", {"code": totp(secret, -1)}, tok)
print(json.dumps({"token": login_with_mfa(secret), "secret": secret}))
