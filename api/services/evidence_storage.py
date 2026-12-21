"""
Magazyn plików dowodów (037). Dziś jeden backend: treść w bazie (kolumna evidence.content, storage = 'db'),
z limitem evidence.max_file_mb. Interfejs jest celowo wąski, żeby magazyn obiektowy (Azure Blob, Polska Środkowa —
decyzja z 18.12) wszedł jako drugi backend bez zmian w routerze: zapis zwraca (storage, storage_ref, content_for_db),
odczyt dostaje wiersz z kolumnami storage/storage_ref/content.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Optional

from services import settings_service

# Dozwolone typy: dokumenty, arkusze, obrazy, archiwa, tekst — bez wykonywalnych.
ALLOWED_MIME_PREFIXES = ("image/", "text/")
ALLOWED_MIME = {
    "application/pdf", "application/json", "application/zip", "application/x-zip-compressed",
    "application/msword", "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.ms-excel", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.ms-powerpoint", "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "application/vnd.oasis.opendocument.text", "application/vnd.oasis.opendocument.spreadsheet",
    "application/octet-stream",
}


class EvidenceTooLarge(ValueError):
    def __init__(self, limit_mb: int):
        super().__init__(f"limit {limit_mb} MB")
        self.limit_mb = limit_mb


class EvidenceTypeNotAllowed(ValueError):
    pass


@dataclass
class Stored:
    storage: str
    storage_ref: Optional[str]
    content: Optional[bytes]
    sha256: str
    size_bytes: int


def max_file_bytes() -> int:
    return settings_service.get_int("evidence.max_file_mb", 20) * 1024 * 1024


def check_mime(mime: str) -> str:
    mime = (mime or "application/octet-stream").split(";")[0].strip().lower()
    if mime in ALLOWED_MIME or mime.startswith(ALLOWED_MIME_PREFIXES):
        return mime
    raise EvidenceTypeNotAllowed(mime)


def store(data: bytes) -> Stored:
    """Zapis treści: dziś do bazy. Limit sprawdzany tu, żeby każdy backend egzekwował ten sam próg."""
    limit = max_file_bytes()
    if len(data) > limit:
        raise EvidenceTooLarge(limit // (1024 * 1024))
    return Stored(storage="db", storage_ref=None, content=data, sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data))


def load(row) -> bytes:
    """Treść dowodu z wiersza evidence (storage, storage_ref, content)."""
    if row["storage"] == "db":
        return bytes(row["content"] or b"")
    raise NotImplementedError(f"magazyn {row['storage']} nie jest jeszcze obsługiwany")
