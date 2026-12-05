"""
Lokalny sekret bramki do skrótów treści i pseudonimizacji atrybucji (proxy._content_hash_key,
openai_compat — HMAC z PROVIDER_KEYS_SECRET). W bramce hostowanej to sekret platformy; w Local Gateway
klient nie musi nic konfigurować: brak zmiennej → losowy sekret na wolumenie danych (hash-salt, 0600),
stały między restartami, więc input_hash tego samego tekstu pozostaje porównywalny w audycie.
Wołane z main.py PRZED importem proxy (klucz liczony przy imporcie).
"""
from __future__ import annotations

import os
import secrets
from pathlib import Path


def ensure_hash_secret(data_dir: Path) -> str:
    if os.environ.get("PROVIDER_KEYS_SECRET"):
        return "env"
    path = data_dir / "hash-salt"
    if not path.exists():
        data_dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(secrets.token_hex(32), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    os.environ["PROVIDER_KEYS_SECRET"] = path.read_text(encoding="utf-8").strip()
    return "file"
