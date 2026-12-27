"""
Wspólny klient Redis API (ustawiany w main.lifespan). Używany do krótkożyjących danych logowania:
stan przepływu SSO (state, nonce, PKCE), jednorazowe kody wymiany sesji SSO, limit prób MFA.
"""
from __future__ import annotations

_client = None


def set_client(client) -> None:
    global _client
    _client = client


def client():
    if _client is None:
        raise RuntimeError("Redis nie jest zainicjalizowany")
    return _client
