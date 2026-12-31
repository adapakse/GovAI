"""
Router /gateways — rejestr bramek Local Gateway organizacji (plan local-gateway, E2.1;
projekt docs/local-gateway-design.md §5).
Dostęp: partner, it_admin (odczyt: każdy zalogowany).

Rejestracja bramki: administrator tworzy bramkę → jednorazowy token (24 h, pokazywany raz) →
na VM/klastrze klienta `govai-lgw enroll <token>` → bramka woła POST /edge/v1/enroll z kluczami
publicznymi. Klucze prywatne nie opuszczają infrastruktury klienta.

/edge/v1/enroll działa bez JWT, w trybie platformy (organizacja wynika z tokenu). Pozostałe
endpointy /edge/v1 (pakiet konfiguracji, polecenia, zdarzenia, heartbeat) — E2.2–E2.3.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import urlparse
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator

from database import platform_db, tenant_db
from dependencies.auth import CurrentUser, get_current_user, require_permission
from services import permissions
from i18n import t
from repositories import gateways_repository as gateways_repo
from repositories import settings_repository as settings_repo
from services import bundle as bundle_service

logger = logging.getLogger(__name__)
router = APIRouter(tags=["gateways"])
_WRITE_ROLES = require_permission(permissions.GATEWAYS_MANAGE)

ENROLLMENT_TOKEN_HOURS = 24
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")
DEPLOYMENT_KINDS = {"k8s-helm", "vm-compose", "aca"}


def _hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def _valid_pubkey(value: str, field_name: str) -> str:
    """Klucz publiczny Ed25519/X25519: 32 bajty w base64 (standardowym lub URL-safe)."""
    try:
        padded = value.strip() + "=" * (-len(value.strip()) % 4)
        raw = base64.b64decode(padded.replace("-", "+").replace("_", "/"), validate=True)
    except Exception:
        raise ValueError(t("gateways.errors.invalid_pubkey", field=field_name))
    if len(raw) != 32:
        raise ValueError(t("gateways.errors.invalid_pubkey", field=field_name))
    return base64.b64encode(raw).decode()


def _row_to_dict(row) -> dict:
    d = dict(row)
    for k, v in d.items():
        if hasattr(v, "isoformat"):
            d[k] = v.isoformat()
        elif v is not None and (k == "id" or k.endswith("_id") or k == "created_by"):
            d[k] = str(v)
    return d


# ── Schematy ───────────────────────────────────────────────────────────────────

class GatewayCreate(BaseModel):
    name: str = Field(min_length=2, max_length=63)
    environment: str = Field("prod", min_length=1, max_length=32)

    @field_validator("name", "environment")
    @classmethod
    def valid_slug(cls, v: str) -> str:
        if not _NAME_RE.match(v):
            raise ValueError(t("gateways.errors.invalid_name"))
        return v


class EnrollRequest(BaseModel):
    token: str = Field(min_length=20, max_length=200)
    signing_pubkey: str = Field(min_length=40, max_length=100)
    encryption_pubkey: str = Field(min_length=40, max_length=100)
    deployment_kind: Optional[str] = None
    gateway_version: Optional[str] = Field(None, max_length=64)

    @field_validator("signing_pubkey")
    @classmethod
    def v_sign(cls, v: str) -> str:
        return _valid_pubkey(v, "signing_pubkey")

    @field_validator("encryption_pubkey")
    @classmethod
    def v_enc(cls, v: str) -> str:
        return _valid_pubkey(v, "encryption_pubkey")

    @field_validator("deployment_kind")
    @classmethod
    def v_kind(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in DEPLOYMENT_KINDS:
            raise ValueError(t("gateways.errors.invalid_deployment_kind", allowed=", ".join(sorted(DEPLOYMENT_KINDS))))
        return v


# ── Panel organizacji ──────────────────────────────────────────────────────────

@router.get("/gateways")
async def list_gateways(user: CurrentUser = Depends(get_current_user)):
    rows = await gateways_repo.list_gateways()
    return [_row_to_dict(r) for r in rows]


@router.post("/gateways", status_code=201)
async def create_gateway(body: GatewayCreate, user: CurrentUser = Depends(_WRITE_ROLES)):
    """Nowa bramka + jednorazowy token rejestracyjny. Token widoczny TYLKO w tej odpowiedzi."""
    gateway_id = str(uuid4())
    try:
        row = await gateways_repo.insert_gateway(gateway_id, body.name, body.environment, user.id)
    except Exception as exc:  # UNIQUE (tenant_id, name)
        if "gateways_tenant_id_name_key" in str(exc):
            raise HTTPException(409, t("gateways.errors.name_taken", name=body.name))
        raise
    token = await _issue_token(gateway_id, user)
    logger.info("Bramka %s/%s utworzona przez %s", body.environment, body.name, user.email)
    result = _row_to_dict(row)
    result["enrollment_token"] = token
    result["enrollment_expires_at"] = (datetime.now(timezone.utc) + timedelta(hours=ENROLLMENT_TOKEN_HOURS)).isoformat()
    return result


@router.post("/gateways/{gateway_id}/enrollment-token", status_code=201)
async def renew_enrollment_token(gateway_id: str, user: CurrentUser = Depends(_WRITE_ROLES)):
    """Nowy token (poprzednie nieużyte unieważnione) — tylko dla bramki jeszcze niezarejestrowanej."""
    row = await gateways_repo.get_gateway(gateway_id)
    if not row:
        raise HTTPException(404, t("gateways.errors.not_found"))
    if row["status"] != "pending":
        raise HTTPException(409, t("gateways.errors.already_enrolled"))
    token = await _issue_token(gateway_id, user)
    return {"gateway_id": gateway_id, "enrollment_token": token,
            "enrollment_expires_at": (datetime.now(timezone.utc) + timedelta(hours=ENROLLMENT_TOKEN_HOURS)).isoformat()}


class GatewayUpdate(BaseModel):
    # Adres strony podglądu treści w sieci klienta (E4.1). HTTPS; http tylko dla hostów lokalnych/bez kropki
    # (środowiska testowe, nazwy usług w klastrze/compose).
    content_url: Optional[str] = Field(None, max_length=300)

    @field_validator("content_url")
    @classmethod
    def v_url(cls, v: Optional[str]) -> Optional[str]:
        if v is None or not v.strip():
            return None
        v = v.strip().rstrip("/")
        u = urlparse(v)
        local = u.hostname in ("localhost", "127.0.0.1") or (u.hostname and "." not in u.hostname)
        if u.scheme not in ("https", "http") or not u.hostname or u.query or u.fragment or u.username \
                or (u.scheme == "http" and not local):
            raise ValueError(t("gateways.errors.invalid_content_url"))
        return v


@router.patch("/gateways/{gateway_id}")
async def update_gateway(gateway_id: str, body: GatewayUpdate, user: CurrentUser = Depends(_WRITE_ROLES)):
    """Ustawienia bramki edytowalne w panelu: adres podglądu treści (platforma go nie woła — tylko buduje
    link dla przeglądarki recenzenta)."""
    row = await gateways_repo.get_gateway(gateway_id)
    if not row:
        raise HTTPException(404, t("gateways.errors.not_found"))
    updated = await gateways_repo.set_content_url(gateway_id, body.content_url)
    logger.info("Bramka %s: content_url=%s (%s)", row["name"], body.content_url, user.email)
    return _row_to_dict(updated)


@router.post("/gateways/{gateway_id}/revoke")
async def revoke_gateway(gateway_id: str, user: CurrentUser = Depends(_WRITE_ROLES)):
    """Unieważnienie bramki: żądania podpisane jej kluczem przestają być akceptowane (E2.3)."""
    row = await gateways_repo.get_gateway(gateway_id)
    if not row:
        raise HTTPException(404, t("gateways.errors.not_found"))
    updated = await gateways_repo.revoke_gateway(gateway_id)
    if not updated:
        raise HTTPException(409, t("gateways.errors.already_revoked"))
    logger.info("Bramka %s unieważniona przez %s", row["name"], user.email)
    return _row_to_dict(updated)


async def _issue_token(gateway_id: str, user: CurrentUser) -> str:
    raw = "glt_" + secrets.token_urlsafe(32)
    await gateways_repo.insert_enrollment_token(
        str(uuid4()), gateway_id, _hash_token(raw),
        datetime.now(timezone.utc) + timedelta(hours=ENROLLMENT_TOKEN_HOURS), user.id,
    )
    return raw


# ── Pakiet konfiguracji (E2.2) ─────────────────────────────────────────────────

async def build_signed_bundle(gateway_id: Optional[str] = None) -> dict:
    """Pakiet organizacji bieżącego kontekstu (RLS) — wspólny dla podglądu w panelu i pobrania
    przez bramkę (E2.3). Rzuca BundleSigningUnavailable bez klucza podpisu."""
    tenant = await gateways_repo.bundle_tenant()
    settings_rows = await settings_repo.fetch_all()
    settings = {r["key"]: _jsonb_value(r["value"]) for r in settings_rows}
    payload = bundle_service.build_payload(
        tenant=tenant,
        agents=await gateways_repo.bundle_agents(),
        policies=await gateways_repo.bundle_policies(),
        api_keys=await gateways_repo.bundle_api_keys(),
        providers=await gateways_repo.bundle_providers(),
        settings=settings,
        gateway_id=gateway_id,
        platform_key_next=bundle_service.next_platform_key(),
    )
    return bundle_service.sign(payload)


def _jsonb_value(v):
    if isinstance(v, str):
        try:
            import json as _json
            return _json.loads(v)
        except ValueError:
            return v
    return v


@router.get("/gateways/bundle/preview")
async def preview_bundle(user: CurrentUser = Depends(_WRITE_ROLES)):
    """Podgląd pakietu, który dostałyby bramki organizacji: treść, skrót (wersja) i podpis.
    Do panelu „Bramki” (E2.5) i do diagnostyki „dlaczego bramka widzi X”."""
    try:
        return await build_signed_bundle()
    except bundle_service.BundleSigningUnavailable:
        raise HTTPException(503, t("gateways.errors.signing_unavailable"))


@router.get("/edge/v1/bundle-key")
async def bundle_public_key():
    """Klucz publiczny podpisu pakietów (bez uwierzytelnienia — bramka przypina go przy rejestracji
    i weryfikuje nim każdy pakiet; zmiana klucza = rotacja z okresem przejściowym, E2.3)."""
    try:
        return {"key_id": bundle_service.key_id(), "algorithm": "Ed25519",
                "public_key": bundle_service.public_key_b64(), "schema": bundle_service.SCHEMA_VERSION}
    except bundle_service.BundleSigningUnavailable:
        raise HTTPException(503, t("gateways.errors.signing_unavailable"))


# ── Rejestracja z bramki (bez JWT) ─────────────────────────────────────────────

# ── Polecenia dla bramki (E2.3) ────────────────────────────────────────────────

COMMANDS = {"reload", "restart", "flush", "set_log_level", "diagnostics", "discovery_scan"}
LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR"}


class CommandCreate(BaseModel):
    command: str
    params: dict = Field(default_factory=dict)

    @field_validator("command")
    @classmethod
    def v_command(cls, v: str) -> str:
        if v not in COMMANDS:
            raise ValueError(t("gateways.errors.invalid_command", allowed=", ".join(sorted(COMMANDS))))
        return v


@router.post("/gateways/{gateway_id}/commands", status_code=201)
async def create_command(gateway_id: str, body: CommandCreate, user: CurrentUser = Depends(_WRITE_ROLES)):
    """Polecenie dla bramki — pobierane przez nią kanałem wychodzącym (GET /edge/v1/commands).
    Stały zestaw poleceń o znanym działaniu; żadnych zdalnych skryptów (projekt §6)."""
    row = await gateways_repo.get_gateway(gateway_id)
    if not row:
        raise HTTPException(404, t("gateways.errors.not_found"))
    if row["status"] != "active":
        raise HTTPException(409, t("gateways.errors.not_active"))
    params = dict(body.params)
    if body.command == "set_log_level":
        level = str(params.get("level", "")).upper()
        if level not in LOG_LEVELS:
            raise HTTPException(422, t("gateways.errors.invalid_log_level", allowed=", ".join(sorted(LOG_LEVELS))))
        params = {"level": level}
    elif params:
        params = {}   # pozostałe polecenia nie przyjmują parametrów
    created = await gateways_repo.insert_command(str(uuid4()), gateway_id, body.command, params, user.id)
    logger.info("Polecenie %s dla bramki %s od %s", body.command, row["name"], user.email)
    return _row_to_dict(created)


@router.get("/gateways/{gateway_id}/commands")
async def list_commands(gateway_id: str, user: CurrentUser = Depends(get_current_user)):
    row = await gateways_repo.get_gateway(gateway_id)
    if not row:
        raise HTTPException(404, t("gateways.errors.not_found"))
    return [_row_to_dict(r) for r in await gateways_repo.list_commands(gateway_id)]


@router.get("/gateways/{gateway_id}/journal-anchors")
async def list_journal_anchors(gateway_id: str, after_seq: int = 0, user: CurrentUser = Depends(get_current_user)):
    """Kotwice lokalnego dziennika treści bramki (E3.4): platforma zna tylko numer i skrót głowy łańcucha —
    administrator widzi, że dziennik rośnie i kiedy ostatnio zakotwiczono; weryfikacja treści tylko w sieci klienta."""
    row = await gateways_repo.get_gateway(gateway_id)
    if not row:
        raise HTTPException(404, t("gateways.errors.not_found"))
    rows = await gateways_repo.list_journal_anchors(gateway_id, max(0, after_seq))
    return [{"seq": r["seq"], "head": r["head"], "received_at": r["received_at"].isoformat()} for r in rows]


@router.post("/edge/v1/enroll")
async def enroll_gateway(body: EnrollRequest):
    """Bramka przedstawia jednorazowy token i swoje klucze publiczne. Organizacja wynika z tokenu —
    wyszukanie w trybie platformy, zapis w kontekście organizacji (RLS). Odpowiedzi bez
    rozróżniania przyczyn odmowy (brak/wygasły/użyty token) — jedno 401."""
    token_hash = _hash_token(body.token)
    async with platform_db():
        found = await gateways_repo.find_enrollment_token(token_hash)
    if not found or found["gateway_status"] != "pending":
        logger.warning("Odrzucona rejestracja bramki (token nieważny lub bramka nie czeka na rejestrację)")
        raise HTTPException(401, t("gateways.errors.enrollment_rejected"))

    async with tenant_db(str(found["tenant_id"])):
        row = await gateways_repo.complete_enrollment(
            str(found["id"]), str(found["gateway_id"]), body.signing_pubkey, body.encryption_pubkey,
            body.deployment_kind, body.gateway_version,
        )
    if not row:
        raise HTTPException(401, t("gateways.errors.enrollment_rejected"))
    logger.info("Bramka %s (%s) zarejestrowana", row["name"], row["id"])
    return {
        "gateway_id": str(row["id"]),
        "tenant_id": str(row["tenant_id"]),
        "name": row["name"],
        "environment": row["environment"],
        "enrolled_at": row["enrolled_at"].isoformat(),
    }
