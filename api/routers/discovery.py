"""
Odkrywanie systemów AI (052, etap 3c; CTO-01). Skan wykonuje Local Gateway u klienta (≥ 0.5.0) jego tożsamością;
tu przegląd wyniku i decyzje.

  GET   /discovery                               pokrycie, zasoby, przebiegi, bramki zdolne do skanu
  GET   /discovery/resources/{id}                szczegóły zasobu (wdrożenia modeli, sieć, auth, tagi)
  POST  /discovery/resources/{id}/link           powiązanie z istniejącym systemem AI          agents.registry_edit
  POST  /discovery/resources/{id}/create-system  nowy system AI w etapie proposed z zasobu      agents.register
  POST  /discovery/resources/{id}/create-provider dostawca organizacji z endpointem (bez klucza) providers.manage
  POST  /discovery/resources/{id}/ignore         zignorowanie z uzasadnieniem                  gateways.manage
  POST  /discovery/scan                          polecenie discovery_scan do bramki             gateways.manage
  GET   /ai-systems/{id}/discovered-resources    zasoby powiązane z systemem
"""
from __future__ import annotations

import logging
from typing import Optional
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from dependencies.auth import CurrentUser, get_current_user, require_permission
from i18n import t
from repositories import ai_systems_repository as systems_repo
from repositories import discovery_repository as repo
from repositories import gateways_repository as gateways_repo
from repositories import providers_repository as providers_repo
from services import discovery as svc
from services import permissions

logger = logging.getLogger(__name__)
router = APIRouter(tags=["discovery"])

MIN_GATEWAY_VERSION = (0, 5, 0)
PROVIDER_KINDS = {"openai", "aiservices"}


def _version_ok(v: Optional[str]) -> bool:
    try:
        parts = tuple(int(x) for x in (v or "").lstrip("lgw-v").split(".")[:3])
    except ValueError:
        return False
    return parts >= MIN_GATEWAY_VERSION


def _uuid(value: str) -> str:
    try:
        return str(UUID(value))
    except ValueError:
        raise HTTPException(404, t("discovery.errors.not_found"))


async def _resource(resource_id: str):
    row = await repo.get_resource(_uuid(resource_id))
    if not row:
        raise HTTPException(404, t("discovery.errors.not_found"))
    return row


def _gateway(g) -> dict:
    return {"id": str(g["id"]), "name": g["name"], "gateway_version": g["gateway_version"],
            "discovery_enabled": bool(g["discovery_enabled"]), "discovery_scopes": int(g["discovery_scopes"] or 0),
            "discovery_last_run": g["discovery_last_run"].isoformat() if g["discovery_last_run"] else None,
            "last_seen_at": g["last_seen_at"].isoformat() if g["last_seen_at"] else None,
            "version_ok": _version_ok(g["gateway_version"]),
            "can_scan": bool(g["discovery_enabled"]) and _version_ok(g["gateway_version"])}


def _run(r) -> dict:
    return {"id": str(r["id"]), "gateway_id": str(r["gateway_id"]) if r["gateway_id"] else None,
            "gateway_name": r["gateway_name"], "scopes": list(r["scopes"] or []),
            "scanned_scopes": list(r["scanned_scopes"] or []), "errors": r["errors"] or [],
            "started_at": r["started_at"].isoformat() if r["started_at"] else None,
            "finished_at": r["finished_at"].isoformat() if r["finished_at"] else None,
            "received_at": r["received_at"].isoformat(), "status": r["status"],
            "resources_total": r["resources_total"], "new_resources": r["new_resources"], "gone_resources": r["gone_resources"]}


@router.get("/discovery")
async def overview(user: CurrentUser = Depends(get_current_user, scope="function")):
    ctx = await svc.coverage_context()
    resources = [svc.resource_dict(r, ctx) for r in await repo.list_resources()]
    gateways = [_gateway(g) for g in await repo.scan_capable_gateways()]
    return {"summary": await svc.summary(), "resources": resources,
            "runs": [_run(r) for r in await repo.list_runs()], "gateways": gateways,
            "can_scan": any(g["can_scan"] for g in gateways)}


@router.get("/discovery/resources/{resource_id}")
async def resource_detail(resource_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    return svc.resource_dict(await _resource(resource_id), await svc.coverage_context())


class LinkBody(BaseModel):
    ai_system_id: str
    note: Optional[str] = Field(None, max_length=1000)


@router.post("/discovery/resources/{resource_id}/link")
async def link(resource_id: str, body: LinkBody,
               user: CurrentUser = Depends(require_permission(permissions.AGENTS_REGISTRY_EDIT))):
    row = await _resource(resource_id)
    system = await systems_repo.get_system(_uuid(body.ai_system_id))
    if not system:
        raise HTTPException(404, t("discovery.errors.system_not_found"))
    await repo.set_decision(str(row["id"]), status="linked", ai_system_id=str(system["id"]), provider_id=None,
                            note=body.note, user_id=user.id)
    return await resource_detail(str(row["id"]), user)


class CreateSystemBody(BaseModel):
    name: Optional[str] = Field(None, max_length=200)
    note: Optional[str] = Field(None, max_length=1000)


@router.post("/discovery/resources/{resource_id}/create-system", status_code=201)
async def create_system(resource_id: str, body: CreateSystemBody,
                        user: CurrentUser = Depends(require_permission(permissions.AGENTS_REGISTER))):
    """Nowy system AI z zasobu — w etapie proposed (zgłoszenie do cyklu życia, jak POST /ai-systems)."""
    row = await _resource(resource_id)
    models = ", ".join(sorted({d.get("model") or d.get("name") for d in (row["deployments"] or []) if d})) or "—"
    values = {"name": (body.name or row["name"])[:200],
              "description": t("discovery.system_description", type=row["resource_type"], location=row["location"] or "—",
                               models=models)}
    system_id = str(await systems_repo.insert_system(values, user.id))
    await systems_repo.set_stage(system_id, "proposed", None)
    await systems_repo.insert_version(system_id, 1, [], user.id, "discovery")
    await repo.set_decision(str(row["id"]), status="linked", ai_system_id=system_id, provider_id=None,
                            note=body.note, user_id=user.id)
    return {"ai_system_id": system_id, "resource": await resource_detail(str(row["id"]), user)}


class CreateProviderBody(BaseModel):
    name: Optional[str] = Field(None, max_length=200)
    max_data_sensitivity: str = "internal"


@router.post("/discovery/resources/{resource_id}/create-provider", status_code=201)
async def create_provider(resource_id: str, body: CreateProviderBody,
                          user: CurrentUser = Depends(require_permission(permissions.PROVIDERS_MANAGE))):
    """Dostawca organizacji typu azure z endpointem zasobu — BEZ klucza: poświadczenie zostaje u klienta
    (Local Gateway: GOVAI_LGW_PROVIDER_KEY_… albo tożsamość zarządzana)."""
    row = await _resource(resource_id)
    if row["resource_type"] != "microsoft.cognitiveservices/accounts" or (row["kind"] or "").lower() not in PROVIDER_KINDS:
        raise HTTPException(422, t("discovery.errors.not_a_model_endpoint"))
    if not row["endpoint"]:
        raise HTTPException(422, t("discovery.errors.no_endpoint"))
    if body.max_data_sensitivity not in ("public", "internal", "confidential", "privileged"):
        raise HTTPException(422, t("discovery.errors.invalid_sensitivity"))
    models = sorted({d.get("name") for d in (row["deployments"] or []) if d and d.get("name")})
    prov = await providers_repo.insert_provider(
        name=(body.name or f"{row['name']} (Azure)")[:200], provider_type="azure", model_ids=models,
        base_url=row["endpoint"], api_key_env=None, max_data_sensitivity=body.max_data_sensitivity, priority=100,
        notes=t("discovery.provider_note"), created_by=user.id, api_key_encrypted=None, api_version=None)
    await repo.set_decision(str(row["id"]), status="linked", ai_system_id=None, provider_id=str(prov["id"]),
                            note=None, user_id=user.id)
    logger.info("Dostawca z odkrywania: %s → %s (%s)", row["resource_id"], prov["name"], user.email)
    return {"provider_id": str(prov["id"]), "resource": await resource_detail(str(row["id"]), user)}


class IgnoreBody(BaseModel):
    note: str = Field(min_length=3, max_length=1000)


@router.post("/discovery/resources/{resource_id}/ignore")
async def ignore(resource_id: str, body: IgnoreBody,
                 user: CurrentUser = Depends(require_permission(permissions.GATEWAYS_MANAGE))):
    row = await _resource(resource_id)
    await repo.set_decision(str(row["id"]), status="ignored", ai_system_id=None, provider_id=None,
                            note=body.note.strip(), user_id=user.id)
    return await resource_detail(str(row["id"]), user)


class ScanBody(BaseModel):
    gateway_id: Optional[str] = None


@router.post("/discovery/scan", status_code=201)
async def scan(body: ScanBody, user: CurrentUser = Depends(require_permission(permissions.GATEWAYS_MANAGE))):
    """Polecenie discovery_scan do bramek z włączonym odkrywaniem (≥ 0.5.0) — wszystkich albo wskazanej."""
    targets = [g for g in await repo.scan_capable_gateways()
               if bool(g["discovery_enabled"]) and _version_ok(g["gateway_version"])
               and (not body.gateway_id or str(g["id"]) == body.gateway_id)]
    if not targets:
        raise HTTPException(409, t("discovery.errors.no_capable_gateway"))
    created = []
    for g in targets:
        cmd = await gateways_repo.insert_command(str(uuid4()), str(g["id"]), "discovery_scan", {}, user.id)
        created.append({"gateway_id": str(g["id"]), "command_id": str(cmd["id"])})
    logger.info("Skan odkrywania zlecony przez %s dla %d bramek", user.email, len(created))
    return {"commands": created}


@router.get("/ai-systems/{system_id}/discovered-resources")
async def for_system(system_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    ctx = await svc.coverage_context()
    return [svc.resource_dict(r, ctx) for r in await repo.resources_for_system(_uuid(system_id))]
