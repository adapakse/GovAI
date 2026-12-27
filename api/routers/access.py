"""
Tożsamości agentów (051; Ricardo „Access differentiation”, CTO-04 „least privilege and approval history”).

  GET  /agents/{id}/access                      efektywne uprawnienia + ustalenia najmniejszych uprawnień
  GET  /agents/{id}/access/history              historia dostępu (dziennik 051 ∪ wnioski narzędzi 050 ∪ cykl życia 034)
  GET  /agents/{id}/access/activity             wywołania per poświadczenie i bramka (30 dni)
  GET  /agents/{id}/access/requests             wnioski o rozszerzenie dostępu agenta
  POST /agents/{id}/credentials                 rejestr poświadczenia (certyfikat / workload identity)   — api_keys.manage
  POST /agents/{id}/credentials/{cid}/revoke    unieważnienie poświadczenia (natychmiast)                 — api_keys.manage
  POST /auth/api-keys/{id}/rotate               rotacja klucza z okresem nakładania                      — api_keys.manage
  POST /auth/api-keys/{id}/suspend              zawieszenie (natychmiast)                                — api_keys.manage
  POST /auth/api-keys/{id}/reactivate           reaktywacja (rozszerzenie — wniosek, gdy wymaga akceptacji) — api_keys.manage
  PATCH /auth/api-keys/{id}                     właściciel techniczny, środowisko                        — api_keys.manage
  POST /access/requests/{id}/approve|reject     decyzja (osoba inna niż autor poza demo)                 — tools.approve
  POST /access/requests/{id}/cancel             wycofanie przez autora
  GET  /access/overview                         widok zbiorczy CTO

Poświadczenia client_certificate i workload_identity są w tym etapie tylko rejestrem — bramka ich nie weryfikuje (3d).
Sekrety kluczy nigdy nie trafiają do odpowiedzi poza jednorazowym wydaniem (create/rotate).
"""
from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator

from dependencies.auth import CurrentUser, get_current_user, require_permission
from i18n import t
from repositories import access_repository as repo
from repositories import ai_systems_repository as systems_repo
from services import access, lifecycle, permissions, settings_service
from services.auth_service import create_api_key

logger = logging.getLogger(__name__)
router = APIRouter(tags=["access"])


class CredentialCreate(BaseModel):
    kind: Literal["client_certificate", "workload_identity"]
    name: str = Field(min_length=1, max_length=200)
    cert_thumbprint: Optional[str] = Field(default=None, max_length=100)
    issuer: Optional[str] = Field(default=None, max_length=500)
    subject: Optional[str] = Field(default=None, max_length=500)
    audience: Optional[str] = Field(default=None, max_length=500)
    owner_user_id: Optional[str] = None
    environment: Optional[Literal["dev", "test", "prod"]] = None
    expires_at: Optional[datetime] = None

    @field_validator("cert_thumbprint")
    @classmethod
    def thumb(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        v = re.sub(r"[^0-9a-fA-F]", "", v).lower()
        if len(v) != 64:
            raise ValueError(t("access.errors.invalid_thumbprint"))
        return v


class KeyMeta(BaseModel):
    owner_user_id: Optional[str] = None
    environment: Optional[Literal["dev", "test", "prod"]] = None


class Decision(BaseModel):
    note: Optional[str] = Field(default=None, max_length=1000)


def _iso(v):
    return v.isoformat() if v is not None else None


def _request_dict(r) -> dict:
    return {"id": str(r["id"]), "agent_id": str(r["agent_id"]), "agent_name": r["agent_name"], "kind": r["kind"],
            "change": r["change"], "previous": r["previous"], "api_key_id": str(r["api_key_id"]) if r["api_key_id"] else None,
            "note": r["note"], "status": r["status"], "requested_by": str(r["requested_by"]) if r["requested_by"] else None,
            "requested_by_name": r["requested_by_name"], "decided_by_name": r["decided_by_name"],
            "decided_at": _iso(r["decided_at"]), "decision_note": r["decision_note"], "created_at": _iso(r["created_at"])}


def _can_read(user: CurrentUser) -> bool:
    return any(user.has_permission(p) for p in (permissions.API_KEYS_MANAGE, permissions.TOOLS_MANAGE,
                                                 permissions.TOOLS_APPROVE, permissions.AGENTS_GATEWAY_SETTINGS,
                                                 permissions.GATEWAYS_MANAGE))


def _require_read(user: CurrentUser) -> None:
    if not _can_read(user):
        raise HTTPException(403, t("access.errors.forbidden"))


async def _agent_or_404(agent_id: str):
    try:
        row = await repo.agent(agent_id)
    except Exception:
        row = None
    if row is None:
        raise HTTPException(404, t("access.errors.agent_not_found"))
    return row


async def _key_or_404(key_id: str):
    try:
        row = await repo.get_key(key_id)
    except Exception:
        row = None
    if row is None:
        raise HTTPException(404, t("auth.errors.api_key_not_found"))
    return row


# ── Agent: dostęp, historia, aktywność ───────────────────────────────────────────────────────────────────────

@router.get("/agents/{agent_id}/access")
async def get_access(agent_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    _require_read(user)
    await _agent_or_404(agent_id)
    data = await access.effective_access(agent_id)
    data["pending_requests"] = [_request_dict(r) for r in await repo.requests(agent_id=agent_id, status="pending")]
    return data


@router.get("/agents/{agent_id}/access/history")
async def get_history(agent_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    _require_read(user)
    await _agent_or_404(agent_id)
    return [{"at": _iso(h["at"]), "source": h["source"], "kind": h["kind"], "detail": h["detail"], "ref": h["ref"],
             "actor_name": h["actor_name"]} for h in await repo.history(agent_id)]


@router.get("/agents/{agent_id}/access/activity")
async def get_activity(agent_id: str, days: int = Query(30, ge=1, le=90),
                       user: CurrentUser = Depends(get_current_user, scope="function")):
    _require_read(user)
    await _agent_or_404(agent_id)
    return [{"api_key_id": r["api_key_id"], "prefix": r["key_prefix"], "key_name": r["key_name"],
             "gateway": r["gateway_name"] or None, "calls": int(r["calls"]), "blocked": int(r["blocked"]),
             "last_at": _iso(r["last_at"])} for r in await repo.activity(agent_id, days)]


@router.get("/agents/{agent_id}/access/requests")
async def get_requests(agent_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    _require_read(user)
    await _agent_or_404(agent_id)
    return [_request_dict(r) for r in await repo.requests(agent_id=agent_id, limit=100)]


# ── Poświadczenia inne niż klucz ─────────────────────────────────────────────────────────────────────────────

@router.post("/agents/{agent_id}/credentials", status_code=201)
async def add_credential(agent_id: str, body: CredentialCreate,
                         user: CurrentUser = Depends(require_permission(permissions.API_KEYS_MANAGE))):
    await _agent_or_404(agent_id)
    if body.kind == "client_certificate" and not body.cert_thumbprint:
        raise HTTPException(422, t("access.errors.invalid_thumbprint"))
    if body.kind == "workload_identity" and not (body.issuer and body.subject):
        raise HTTPException(422, t("access.errors.workload_fields"))
    cid = await repo.add_credential(agent_id, body.model_dump(), user.id)
    await repo.log_event("credential_added", user.id, agent_id=agent_id, credential_id=cid,
                         detail={"kind": body.kind, "name": body.name})
    return {"id": cid}


@router.post("/agents/{agent_id}/credentials/{credential_id}/revoke")
async def revoke_credential(agent_id: str, credential_id: str,
                            user: CurrentUser = Depends(require_permission(permissions.API_KEYS_MANAGE))):
    await _agent_or_404(agent_id)
    try:
        ok = await repo.revoke_credential(agent_id, credential_id)
    except Exception:
        ok = False
    if not ok:
        raise HTTPException(404, t("access.errors.credential_not_found"))
    await repo.log_event("credential_revoked", user.id, agent_id=agent_id, credential_id=credential_id)
    return {"status": "revoked"}


# ── Klucze API: rotacja, zawieszenie, reaktywacja, metadane ──────────────────────────────────────────────────

@router.patch("/auth/api-keys/{key_id}")
async def update_key_meta(key_id: str, body: KeyMeta,
                          user: CurrentUser = Depends(require_permission(permissions.API_KEYS_MANAGE))):
    await _key_or_404(key_id)
    await repo.set_key_meta(key_id, body.owner_user_id, body.environment)
    return access.key_dict(await repo.get_key(key_id))


@router.post("/auth/api-keys/{key_id}/rotate", status_code=201)
async def rotate_key(key_id: str, user: CurrentUser = Depends(require_permission(permissions.API_KEYS_MANAGE))):
    """Nowy klucz z tymi samymi atrybutami; stary działa jeszcze przez okres nakładania. Rotacja nie rozszerza
    dostępu (ten sam agent i zakres), więc nie wymaga wniosku — o ile stary klucz jest aktywny i zatwierdzony."""
    old = await _key_or_404(key_id)
    if access.key_status(old) != "active":
        raise HTTPException(409, t("access.errors.key_not_active"))
    new = await create_api_key(name=old["name"], created_by=user.id,
                               agent_id=str(old["agent_id"]) if old["agent_id"] else None,
                               expires_days=None, attribution=old["attribution"] or {}, pilot=bool(old["pilot"]))
    await repo.set_key_meta(new["id"], str(old["owner_user_id"]) if old["owner_user_id"] else user.id, old["environment"])
    overlap = settings_service.get_number("access.rotation_overlap_hours", 24)
    await repo.mark_rotated(key_id, new["id"], overlap)
    await repo.log_event("key_rotated", user.id, agent_id=str(old["agent_id"]) if old["agent_id"] else None,
                         api_key_id=new["id"], detail={"old_key_id": key_id, "old_prefix": old["key_prefix"],
                                                       "new_prefix": new["key_prefix"], "overlap_hours": overlap})
    logger.info("Rotacja klucza %s… → %s… — %s", old["key_prefix"], new["key_prefix"], user.email)
    return {"key": new["key"], "id": new["id"], "key_prefix": new["key_prefix"], "old_key_id": key_id, "overlap_hours": overlap}


@router.post("/auth/api-keys/{key_id}/suspend")
async def suspend_key(key_id: str, user: CurrentUser = Depends(require_permission(permissions.API_KEYS_MANAGE))):
    k = await _key_or_404(key_id)
    if not await repo.suspend_key(key_id):
        raise HTTPException(409, t("access.errors.key_not_active"))
    await repo.log_event("key_suspended", user.id, agent_id=str(k["agent_id"]) if k["agent_id"] else None, api_key_id=key_id,
                         detail={"prefix": k["key_prefix"]})
    return access.key_dict(await repo.get_key(key_id))


@router.post("/auth/api-keys/{key_id}/reactivate")
async def reactivate_key(key_id: str, user: CurrentUser = Depends(require_permission(permissions.API_KEYS_MANAGE))):
    k = await _key_or_404(key_id)
    if access.key_status(k) != "suspended":
        raise HTTPException(409, t("access.errors.key_not_suspended"))
    agent_id = str(k["agent_id"]) if k["agent_id"] else None
    stage = await repo.lifecycle_stage(agent_id) if agent_id else None
    if agent_id and await access.requires_approval(stage):
        rid = await repo.create_request(agent_id, "key_activation", {"api_key_id": key_id, "reactivate": True,
                                                                     "prefix": k["key_prefix"]}, {}, None, user.id, key_id)
        await repo.log_event("request_submitted", user.id, agent_id=agent_id, api_key_id=key_id, detail={"request_id": rid, "kind": "key_activation"})
        return {"status": "pending_approval", "request_id": rid}
    await repo.reactivate_key(key_id)
    await repo.log_event("key_reactivated", user.id, agent_id=agent_id, api_key_id=key_id, detail={"prefix": k["key_prefix"]})
    return access.key_dict(await repo.get_key(key_id))


# ── Wnioski o rozszerzenie dostępu ───────────────────────────────────────────────────────────────────────────

async def _pending_or_404(request_id: str):
    try:
        row = await repo.get_request(request_id)
    except Exception:
        row = None
    if row is None:
        raise HTTPException(404, t("access.errors.request_not_found"))
    if row["status"] != "pending":
        raise HTTPException(409, t("access.errors.request_not_pending"))
    return row


async def _apply(row) -> None:
    agent_id = str(row["agent_id"])
    change = row["change"] or {}
    if row["kind"] == "key_activation":
        key_id = str(row["api_key_id"]) if row["api_key_id"] else change.get("api_key_id")
        if change.get("reactivate"):
            await repo.reactivate_key(key_id)
        else:
            await repo.activate_pending(key_id)
    elif row["kind"] == "models":
        await repo.apply_models(agent_id, change.get("allowed_models"), change.get("model_id"))
    elif row["kind"] == "pii_mode":
        await repo.apply_pii_mode(agent_id, change["pii_mode"])


@router.post("/access/requests/{request_id}/approve")
async def approve(request_id: str, body: Decision = Decision(),
                  user: CurrentUser = Depends(require_permission(permissions.TOOLS_APPROVE))):
    row = await _pending_or_404(request_id)
    settings = await systems_repo.lifecycle_settings(user.tenant_id)
    allow_self = bool(settings["allow_self_approval"]) if settings else False
    if lifecycle.self_approval_conflict(user.id, row["requested_by"], None, allow_self):
        raise HTTPException(403, t("access.errors.self_approval"))
    if not await repo.set_request_status(request_id, "approved", user.id, body.note):
        raise HTTPException(409, t("access.errors.request_not_pending"))
    await _apply(row)
    await repo.log_event("request_approved", user.id, agent_id=str(row["agent_id"]),
                         api_key_id=str(row["api_key_id"]) if row["api_key_id"] else None,
                         detail={"request_id": request_id, "kind": row["kind"], "change": row["change"]})
    return _request_dict(await repo.get_request(request_id))


@router.post("/access/requests/{request_id}/reject")
async def reject(request_id: str, body: Decision = Decision(),
                 user: CurrentUser = Depends(require_permission(permissions.TOOLS_APPROVE))):
    row = await _pending_or_404(request_id)
    await repo.set_request_status(request_id, "rejected", user.id, body.note)
    if row["kind"] == "key_activation" and row["api_key_id"] and not (row["change"] or {}).get("reactivate"):
        await repo.reject_pending(str(row["api_key_id"]))
    await repo.log_event("request_rejected", user.id, agent_id=str(row["agent_id"]),
                         detail={"request_id": request_id, "kind": row["kind"]})
    return _request_dict(await repo.get_request(request_id))


@router.post("/access/requests/{request_id}/cancel")
async def cancel(request_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    row = await _pending_or_404(request_id)
    if str(row["requested_by"] or "") != user.id:
        raise HTTPException(403, t("access.errors.cancel_forbidden"))
    await repo.set_request_status(request_id, "cancelled", user.id, None)
    if row["kind"] == "key_activation" and row["api_key_id"] and not (row["change"] or {}).get("reactivate"):
        await repo.reject_pending(str(row["api_key_id"]))
    await repo.log_event("request_cancelled", user.id, agent_id=str(row["agent_id"]), detail={"request_id": request_id})
    return _request_dict(await repo.get_request(request_id))


# ── Widok zbiorczy CTO ───────────────────────────────────────────────────────────────────────────────────────

@router.get("/access/overview")
async def overview(user: CurrentUser = Depends(get_current_user, scope="function")):
    _require_read(user)
    agents = []
    totals = {"critical": 0, "major": 0, "minor": 0}
    for a in await repo.overview_agents():
        data = await access.effective_access(str(a["id"]))
        if data is None:
            continue
        f = data["findings"]
        for x in f:
            totals[x["severity"]] += 1
        agents.append({"id": str(a["id"]), "name": a["name"], "status": a["status"], "lifecycle_stage": a["lifecycle_stage"],
                       "keys": int(a["keys"]), "findings": f,
                       "worst": f[0]["severity"] if f else None})
    order = {"critical": 0, "major": 1, "minor": 2, None: 3}
    agents.sort(key=lambda x: (order[x["worst"]], x["name"]))
    max_age = settings_service.get_int("access.key_max_age_days", 180)
    return {
        "totals": totals,
        "agents": agents,
        "keys_overdue_rotation": [access.key_dict(k) for k in await repo.keys_overdue_rotation(max_age)],
        "shared_keys": [access.key_dict(k) for k in await repo.shared_keys()],
        "pending": [_request_dict(r) for r in await repo.requests(status="pending", limit=100)],
        "key_max_age_days": max_age,
    }
