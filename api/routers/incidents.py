"""
Incydenty (044; CRO-05, CTO-06/07).

  GET  /incidents                      lista (filtry: status, severity, kind, system_id, open)
  POST /incidents                      nowy incydent (incidents.manage)
  GET  /incidents/{id}                 incydent + oś zdarzeń + działania
  PATCH /incidents/{id}                dane incydentu (incidents.manage)
  POST /incidents/{id}/transition      {status, note?, closure_evidence_id?}; zamknięcie: incidents.close,
                                       critical/major wymaga dowodu, critical — maker–checker
  POST /incidents/{id}/escalate        {to: cro|ceo, note?} → powiadomienie właściwej roli
  POST /incidents/{id}/contain         {agent_id, note?} — zawieszenie agenta (agents.status LUB incidents.manage)
  POST /incidents/{id}/release         odwieszenie agenta zawieszonego z incydentu
  POST /incidents/{id}/actions         działanie naprawcze powiązane z incydentem (remediation.manage)
Odczyt: role z dostępem do widoków CRO / CTO / Compliance / Zarządu (services.incidents.READ_PERMISSIONS).
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from dependencies.auth import CurrentUser, get_current_user, require_permission
from i18n import t
from repositories import incidents_repository as repo
from services import incidents as svc
from services import permissions

router = APIRouter(prefix="/incidents", tags=["incidents"])

SEVERITIES = ("critical", "major", "minor")
KINDS = ("security", "pii", "availability", "compliance", "model_behaviour", "cost", "other")


def _err(key: str, status: int = 400, **params: Any) -> HTTPException:
    return HTTPException(status, t(f"incidents.errors.{key}", **params))


def _iso(v: Any) -> Any:
    return v.isoformat() if isinstance(v, (datetime, date)) else v


def _row(r) -> dict[str, Any]:
    d = {k: _iso(v) for k, v in dict(r).items()}
    for k in ("id", "system_id", "agent_id", "owner_user_id", "closure_evidence_id", "closed_by", "contained_agent_id", "created_by"):
        if d.get(k) is not None:
            d[k] = str(d[k])
    d["number"] = f"INC-{int(r['seq']):04d}"
    for k in ("actions_total", "actions_open"):
        d[k] = int(d.get(k) or 0)
    return d


def _event(r) -> dict[str, Any]:
    d = {k: _iso(v) for k, v in dict(r).items()}
    d["id"] = str(d["id"])
    d["user_id"] = str(d["user_id"]) if d.get("user_id") else None
    return d


async def _reader(user: CurrentUser = Depends(get_current_user, scope="function")) -> CurrentUser:
    if not svc.can_read(user.permissions):
        raise HTTPException(403, t("auth.errors.permission_forbidden", required="incidents.manage"))
    return user


async def _load(incident_id: str):
    row = await repo.get_incident(incident_id)
    if not row:
        raise _err("not_found", 404)
    return row


def _raise(exc: svc.IncidentError) -> HTTPException:
    return _err(exc.code, exc.status, **exc.params)


class IncidentCreate(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    description: Optional[str] = None
    severity: str
    kind: str = "other"
    system_id: Optional[str] = None
    agent_id: Optional[str] = None
    impact: Optional[str] = None
    affected_count: Optional[int] = Field(default=None, ge=0)
    root_cause: Optional[str] = None
    detected_at: Optional[datetime] = None
    owner_user_id: Optional[str] = None


class IncidentUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=3, max_length=200)
    description: Optional[str] = None
    severity: Optional[str] = None
    kind: Optional[str] = None
    system_id: Optional[str] = None
    agent_id: Optional[str] = None
    impact: Optional[str] = None
    affected_count: Optional[int] = Field(default=None, ge=0)
    root_cause: Optional[str] = None
    owner_user_id: Optional[str] = None


class Transition(BaseModel):
    status: str
    note: Optional[str] = None
    closure_evidence_id: Optional[str] = None


class Escalate(BaseModel):
    to: str
    note: Optional[str] = None


class Contain(BaseModel):
    agent_id: str
    note: Optional[str] = None


class Note(BaseModel):
    note: Optional[str] = None


class ActionCreate(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    description: Optional[str] = None
    severity: str = "major"
    owner_user_id: Optional[str] = None
    due_date: Optional[date] = None
    system_id: Optional[str] = None


def _validate(severity: Optional[str], kind: Optional[str]) -> None:
    if severity is not None and severity not in SEVERITIES:
        raise _err("invalid_severity", 422)
    if kind is not None and kind not in KINDS:
        raise _err("invalid_kind", 422)


@router.get("")
async def list_incidents(status: Optional[str] = None, severity: Optional[str] = None, kind: Optional[str] = None,
                         system_id: Optional[str] = None, open: bool = Query(default=False),
                         user: CurrentUser = Depends(_reader)):
    rows = await repo.list_incidents(status=status, severity=severity, kind=kind, system_id=system_id, open_only=open)
    return {"items": [_row(r) for r in rows],
            "can_manage": user.has_permission(permissions.INCIDENTS_MANAGE),
            "can_close": user.has_permission(permissions.INCIDENTS_CLOSE)}


@router.post("", status_code=201)
async def create_incident(body: IncidentCreate, user: CurrentUser = Depends(require_permission(permissions.INCIDENTS_MANAGE))):
    _validate(body.severity, body.kind)
    values = body.model_dump()
    iid = await svc.create(values, user.id, user.full_name or user.email)
    return await get_incident(iid, user)


@router.get("/{incident_id}")
async def get_incident(incident_id: str, user: CurrentUser = Depends(_reader)):
    row = await _load(incident_id)
    return {**_row(row), "events": [_event(e) for e in await repo.list_events(incident_id)],
            "actions": [{**{k: _iso(v) for k, v in dict(a).items()}, "id": str(a["id"]), "system_id": str(a["system_id"])}
                        for a in await repo.list_actions(incident_id)]}


@router.patch("/{incident_id}")
async def update_incident(incident_id: str, body: IncidentUpdate,
                          user: CurrentUser = Depends(require_permission(permissions.INCIDENTS_MANAGE))):
    row = await _load(incident_id)
    if row["status"] not in svc.OPEN_STATUSES:
        raise _err("incident_closed", 409)
    values = body.model_dump(exclude_unset=True)
    _validate(values.get("severity"), values.get("kind"))
    await repo.update_incident(incident_id, values)
    await repo.insert_event(incident_id, "updated", user_id=user.id, user_name=user.full_name or user.email,
                            payload={"fields": sorted(values)})
    return await get_incident(incident_id, user)


@router.post("/{incident_id}/transition")
async def transition(incident_id: str, body: Transition, user: CurrentUser = Depends(_reader)):
    row = await _load(incident_id)
    needed = permissions.INCIDENTS_CLOSE if body.status in ("closed", "rejected") else permissions.INCIDENTS_MANAGE
    if not user.has_permission(needed):
        raise HTTPException(403, t("auth.errors.permission_forbidden", required=needed))
    if body.status not in svc.TRANSITIONS:
        raise _err("invalid_status", 422)
    try:
        await svc.transition(row, body.status, user_id=user.id, user_name=user.full_name or user.email, tenant_id=user.tenant_id,
                             note=body.note, closure_evidence_id=body.closure_evidence_id)
    except svc.IncidentError as exc:
        raise _raise(exc)
    return await get_incident(incident_id, user)


@router.post("/{incident_id}/escalate")
async def escalate(incident_id: str, body: Escalate, user: CurrentUser = Depends(require_permission(permissions.INCIDENTS_MANAGE))):
    if body.to not in ("cro", "ceo"):
        raise _err("invalid_escalation", 422)
    row = await _load(incident_id)
    try:
        await svc.escalate(row, body.to, user_id=user.id, user_name=user.full_name or user.email, note=body.note)
    except svc.IncidentError as exc:
        raise _raise(exc)
    return await get_incident(incident_id, user)


@router.post("/{incident_id}/contain")
async def contain(incident_id: str, body: Contain,
                  user: CurrentUser = Depends(require_permission(permissions.INCIDENTS_MANAGE, permissions.AGENTS_STATUS))):
    row = await _load(incident_id)
    try:
        result = await svc.contain(row, body.agent_id, user_id=user.id, user_name=user.full_name or user.email, note=body.note)
    except svc.IncidentError as exc:
        raise _raise(exc)
    return {**await get_incident(incident_id, user), "containment": result}


@router.post("/{incident_id}/release")
async def release(incident_id: str, body: Note,
                  user: CurrentUser = Depends(require_permission(permissions.INCIDENTS_MANAGE, permissions.AGENTS_STATUS))):
    row = await _load(incident_id)
    try:
        result = await svc.release(row, user_id=user.id, user_name=user.full_name or user.email, note=body.note)
    except svc.IncidentError as exc:
        raise _raise(exc)
    return {**await get_incident(incident_id, user), "containment": result}


@router.post("/{incident_id}/actions", status_code=201)
async def add_action(incident_id: str, body: ActionCreate,
                     user: CurrentUser = Depends(require_permission(permissions.REMEDIATION_MANAGE, permissions.INCIDENTS_MANAGE))):
    row = await _load(incident_id)
    if row["status"] not in svc.OPEN_STATUSES:
        raise _err("incident_closed", 409)
    system_id = body.system_id or (str(row["system_id"]) if row["system_id"] else None)
    if not system_id:
        raise _err("system_required_for_action", 422)
    if body.severity not in SEVERITIES:
        raise _err("invalid_severity", 422)
    aid = await repo.insert_action(incident_id, system_id, body.model_dump(), user.id)
    await repo.insert_event(incident_id, "action", user_id=user.id, user_name=user.full_name or user.email,
                            payload={"action_id": aid, "title": body.title})
    return await get_incident(incident_id, user)
