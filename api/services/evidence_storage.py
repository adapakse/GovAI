"""
Magazyn plików dowodów (037, Blob w 1g). Dwa backendy za jednym interfejsem:

  EVIDENCE_STORAGE=db    (domyślnie) treść w kolumnie evidence.content — lokalny dev, małe instalacje;
  EVIDENCE_STORAGE=blob  Azure Blob Storage (decyzja 18.12: Polska Środkowa, szyfrowanie po stronie Azure,
                         soft delete + wersjonowanie w koncie) — EVIDENCE_BLOB_ACCOUNT_URL + EVIDENCE_BLOB_CONTAINER;
                         uwierzytelnienie: tożsamość zarządzana aplikacji (DefaultAzureCredential, rola
                         „Storage Blob Data Contributor” na koncie) albo EVIDENCE_BLOB_CONNECTION_STRING (dev/Azurite).

Nazwa blobu: {tenant_id}/{evidence_id}/{sha256} — prefiks organizacji ułatwia retencję i eksport per klient;
tenant_id pochodzi z tokenu (CurrentUser), nie z danych od klienta. Wiersz evidence trzyma storage + storage_ref,
więc instalacja może mieć równocześnie stare dowody w bazie i nowe w Blobie. Limit evidence.max_file_mb i biała
lista typów są wspólne dla obu backendów. Fail closed: blob bez konfiguracji → błąd przy starcie (validate_config).
"""
from __future__ import annotations

import hashlib
import os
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

BACKEND = os.environ.get("EVIDENCE_STORAGE", "db").strip().lower() or "db"
BLOB_ACCOUNT_URL = os.environ.get("EVIDENCE_BLOB_ACCOUNT_URL", "").strip().rstrip("/")
BLOB_CONTAINER = os.environ.get("EVIDENCE_BLOB_CONTAINER", "evidence").strip() or "evidence"
BLOB_CONNECTION_STRING = os.environ.get("EVIDENCE_BLOB_CONNECTION_STRING", "").strip()


class EvidenceTooLarge(ValueError):
    def __init__(self, limit_mb: int):
        super().__init__(f"limit {limit_mb} MB")
        self.limit_mb = limit_mb


class EvidenceTypeNotAllowed(ValueError):
    pass


class EvidenceStorageMisconfigured(RuntimeError):
    pass


@dataclass
class Stored:
    storage: str
    storage_ref: Optional[str]
    content: Optional[bytes]
    sha256: str
    size_bytes: int


def validate_config() -> str:
    """Wołane przy starcie API: nazwa backendu albo wyjątek, gdy blob nie ma konfiguracji (fail closed)."""
    if BACKEND not in ("db", "blob"):
        raise EvidenceStorageMisconfigured(f"EVIDENCE_STORAGE={BACKEND!r} — dozwolone: db | blob")
    if BACKEND == "blob" and not (BLOB_ACCOUNT_URL or BLOB_CONNECTION_STRING):
        raise EvidenceStorageMisconfigured("EVIDENCE_STORAGE=blob wymaga EVIDENCE_BLOB_ACCOUNT_URL (tożsamość zarządzana) "
                                           "albo EVIDENCE_BLOB_CONNECTION_STRING")
    return BACKEND


def max_file_bytes() -> int:
    return settings_service.get_int("evidence.max_file_mb", 20) * 1024 * 1024


def check_mime(mime: str) -> str:
    mime = (mime or "application/octet-stream").split(";")[0].strip().lower()
    if mime in ALLOWED_MIME or mime.startswith(ALLOWED_MIME_PREFIXES):
        return mime
    raise EvidenceTypeNotAllowed(mime)


def _check_size(data: bytes) -> None:
    limit = max_file_bytes()
    if len(data) > limit:
        raise EvidenceTooLarge(limit // (1024 * 1024))


# ── Azure Blob ────────────────────────────────────────────────────────────────

_blob_service = None
_container_ready = False


async def _container():
    """Klient kontenera (aio); import leniwy — pakiety azure-* potrzebne tylko w backendzie blob.
    Kontener tworzony przy pierwszym użyciu (idempotentnie), gdy skrypt infra go nie założył (dev/Azurite)."""
    global _blob_service, _container_ready
    if _blob_service is None:
        from azure.storage.blob.aio import BlobServiceClient
        if BLOB_CONNECTION_STRING:
            _blob_service = BlobServiceClient.from_connection_string(BLOB_CONNECTION_STRING)
        else:
            from azure.identity.aio import DefaultAzureCredential
            _blob_service = BlobServiceClient(account_url=BLOB_ACCOUNT_URL, credential=DefaultAzureCredential())
    client = _blob_service.get_container_client(BLOB_CONTAINER)
    if not _container_ready:
        from azure.core.exceptions import HttpResponseError, ResourceExistsError
        try:
            await client.create_container()
        except ResourceExistsError:
            pass
        except HttpResponseError:
            # brak prawa do tworzenia kontenerów (rola tylko na danych) — kontener istnieje z infra; sprawdzamy odczytem
            await client.get_container_properties()
        _container_ready = True
    return client


def blob_name(tenant_id: str, evidence_id: str, sha256: str) -> str:
    return f"{tenant_id}/{evidence_id}/{sha256}"


async def store(data: bytes, *, tenant_id: str, evidence_id: str) -> Stored:
    """Zapis treści: limit sprawdzany tu, żeby każdy backend egzekwował ten sam próg."""
    _check_size(data)
    digest = hashlib.sha256(data).hexdigest()
    if BACKEND == "blob":
        from azure.core.exceptions import ResourceExistsError
        name = blob_name(tenant_id, evidence_id, digest)
        container = await _container()
        # overwrite=False: ten sam dowód (ten sam id i skrót) nie jest nadpisywany — treść niezmienna jak audyt
        try:
            await container.upload_blob(name=name, data=data, overwrite=False, length=len(data))
        except ResourceExistsError:
            pass
        return Stored(storage="blob", storage_ref=name, content=None, sha256=digest, size_bytes=len(data))
    return Stored(storage="db", storage_ref=None, content=data, sha256=digest, size_bytes=len(data))


async def load(row) -> bytes:
    """Treść dowodu z wiersza evidence (storage, storage_ref, content)."""
    if row["storage"] == "db":
        return bytes(row["content"] or b"")
    if row["storage"] == "blob":
        if BACKEND != "blob":
            raise EvidenceStorageMisconfigured("dowód jest w Azure Blob, a EVIDENCE_STORAGE nie jest ustawione na blob")
        container = await _container()
        downloader = await container.download_blob(row["storage_ref"])
        return await downloader.readall()
    raise EvidenceStorageMisconfigured(f"nieznany magazyn {row['storage']!r}")
