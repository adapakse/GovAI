"""
Wskaźniki ryzyka KRI (044; CRO-04 apetyt na ryzyko, CTO-06 alerty).

  GET  /kris                       lista z ostatnią wartością i statusem (+ definicje kodów)
  GET  /kris/overview              per KRI: wartość, progi, trend 7 punktów, naruszenia 30 dni
  POST /kris                       własny KRI (kri.manage)
  PATCH /kris/{id}                 progi, okno, zakres, anomalia, auto_incident (kri.manage)
  DELETE /kris/{id}                tylko własne (nie domyślne) (kri.manage)
  GET  /kris/{id}/history
  GET  /kris/breaches              naruszenia (status open|acknowledged|resolved, days)
  POST /kris/breaches/{id}/acknowledge | resolve | incident   (incidents.manage lub kri.manage)
  POST /platform/kris/run          przebieg zadania tła na żądanie (super-admin; testy)
Odczyt: jak incydenty (role z dostępem do widoków CRO / CTO / Compliance / Zarządu).
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from dependencies.auth import CurrentUser, get_current_user, require_permission, require_super_admin
from i18n import t
from repositories import incidents_repository as incidents_repo
from repositories import kri_repository as repo
from services import incidents as incidents_svc
from services import kri as svc
from services import permissions

router = APIRouter(prefix="/kris", tags=["kris"])
platform_router = APIRouter(prefix="/platform/kris", tags=["platform"])


def _err(key: str, status: int = 400, **params: Any) -> HTTPException:
    return HTTPException(status, t(f"kris.errors.{key}", **params))


def _iso(v: Any) -> Any:
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    return v


def _num(v: Any) -> Any:
    return float(v) if v is not None and not isinstance(v, (str, bool)) and hasattr(v, "__float__") else v


def _kri(r) -> dict[str, Any]:
    d = {k: _iso(v) for k, v in dict(r).items()}
    for k in ("id", "scope_id", "owner_user_id"):
        if d.get(k) is not None:
            d[k] = str(d[k])
    for k in ("warn_threshold", "critical_threshold", "anomaly_factor", "last_value"):
        d[k] = _num(d.get(k))
    d["open_breaches"] = int(d.get("open_breaches") or 0)
    d["unit"] = svc.DEFINITIONS[r["code"]]["unit"]
    return d


def _breach(r) -> dict[str, Any]:
    d = {k: _iso(v) for k, v in dict(r).items()}
    for k in ("id", "kri_id", "scope_id", "acknowledged_by", "resolved_by", "incident_id"):
        if d.get(k) is not None:
            d[k] = str(d[k])
    for k in ("peak_value", "threshold", "baseline"):
        d[k] = _num(d.get(k))
    d["unit"] = svc.DEFINITIONS[r["code"]]["unit"]
    return d


async def _reader(user: CurrentUser = Depends(get_current_user, scope="function")) -> CurrentUser:
    if not (incidents_svc.can_read(user.permissions) or user.has_permission(permissions.KRI_MANAGE)):
        raise HTTPException(403, t("auth.errors.permission_forbidden", required="kri.manage"))
    return user


class KriCreate(BaseModel):
    code: str
    name: str = Field(min_length=2, max_length=120)
    scope: str = "tenant"
    scope_id: Optional[str] = None
    time_window: str = "24h"
    direction: str = "above"
    warn_threshold: Optional[float] = None
    critical_threshold: Optional[float] = None
    anomaly_factor: float = Field(default=3, ge=1.1, le=20)
    anomaly_windows: int = Field(default=7, ge=3, le=30)
    anomaly_enabled: bool = True
    auto_incident: bool = False
    enabled: bool = True
    owner_user_id: Optional[str] = None


class KriUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=2, max_length=120)
    scope: Optional[str] = None
    scope_id: Optional[str] = None
    time_window: Optional[str] = None
    direction: Optional[str] = None
    warn_threshold: Optional[float] = None
    critical_threshold: Optional[float] = None
    anomaly_factor: Optional[float] = Field(default=None, ge=1.1, le=20)
    anomaly_windows: Optional[int] = Field(default=None, ge=3, le=30)
    anomaly_enabled: Optional[bool] = None
    auto_incident: Optional[bool] = None
    enabled: Optional[bool] = None
    owner_user_id: Optional[str] = None


class BreachNote(BaseModel):
    note: Optional[str] = None


def _validate(values: dict[str, Any]) -> None:
    if "code" in values and values["code"] not in svc.DEFINITIONS:
        raise _err("invalid_code", 422)
    if values.get("scope") not in (None, "tenant", "system", "agent"):
        raise _err("invalid_scope", 422)
    if values.get("scope") in ("system", "agent") and not values.get("scope_id"):
        raise _err("scope_id_required", 422)
    if values.get("time_window") not in (None, "1h", "24h", "7d", "30d"):
        raise _err("invalid_window", 422)
    if values.get("direction") not in (None, "above", "below"):
        raise _err("invalid_direction", 422)


@router.get("")
async def list_kris(category: Optional[str] = None, user: CurrentUser = Depends(_reader)):
    rows = await repo.list_kris(category)
    return {"items": [_kri(r) for r in rows],
            "definitions": {c: {"category": d["category"], "unit": d["unit"], "window": d["window"], "direction": d["direction"]}
                            for c, d in svc.DEFINITIONS.items()},
            "can_manage": user.has_permission(permissions.KRI_MANAGE)}


@router.get("/overview")
async def overview(category: Optional[str] = None, user: CurrentUser = Depends(_reader)):
    rows = await repo.list_kris(category)
    out = []
    for r in rows:
        k = _kri(r)
        k["trend"] = await repo.trend(str(r["id"]), 7)
        k["breaches_30d"] = len(await repo.list_breaches(None, 30, str(r["id"])))
        out.append(k)
    open_breaches = await repo.list_breaches("open", 365)
    return {"items": out, "breaches_open": [_breach(b) for b in open_breaches]}


@router.get("/breaches")
async def list_breaches(status: Optional[str] = None, days: int = 30, kri_id: Optional[str] = None,
                        user: CurrentUser = Depends(_reader)):
    return {"items": [_breach(b) for b in await repo.list_breaches(status, days, kri_id)],
            "can_triage": user.has_permission(permissions.INCIDENTS_MANAGE, permissions.KRI_MANAGE)}


@router.post("", status_code=201)
async def create_kri(body: KriCreate, user: CurrentUser = Depends(require_permission(permissions.KRI_MANAGE))):
    values = body.model_dump()
    _validate(values)
    if values["warn_threshold"] is None and values["critical_threshold"] is None:
        raise _err("threshold_required", 422)
    values.setdefault("category", svc.DEFINITIONS[values["code"]]["category"])
    kid = await repo.insert_kri(values, user.id)
    return _kri(await repo.get_kri(kid))


@router.patch("/{kri_id}")
async def update_kri(kri_id: str, body: KriUpdate, user: CurrentUser = Depends(require_permission(permissions.KRI_MANAGE))):
    if not await repo.get_kri(kri_id):
        raise _err("not_found", 404)
    values = body.model_dump(exclude_unset=True)
    _validate(values)
    await repo.update_kri(kri_id, values)
    return _kri(await repo.get_kri(kri_id))


@router.delete("/{kri_id}", status_code=204)
async def delete_kri(kri_id: str, user: CurrentUser = Depends(require_permission(permissions.KRI_MANAGE))):
    row = await repo.get_kri(kri_id)
    if not row:
        raise _err("not_found", 404)
    if row["is_default"]:
        raise _err("default_not_deletable", 409)
    await repo.delete_kri(kri_id)


@router.get("/{kri_id}/history")
async def kri_history(kri_id: str, limit: int = 60, user: CurrentUser = Depends(_reader)):
    row = await repo.get_kri(kri_id)
    if not row:
        raise _err("not_found", 404)
    return {"kri": _kri(row),
            "values": [{"computed_at": v["computed_at"].isoformat(), "value": float(v["value"]), "status": v["status"]}
                       for v in reversed(await repo.history(kri_id, min(limit, 500)))],
            "breaches": [_breach(b) for b in await repo.list_breaches(None, 365, kri_id)]}


async def _triager(user: CurrentUser = Depends(get_current_user, scope="function")) -> CurrentUser:
    if not user.has_permission(permissions.INCIDENTS_MANAGE, permissions.KRI_MANAGE):
        raise HTTPException(403, t("auth.errors.permission_forbidden", required="kri.manage"))
    return user


@router.post("/breaches/{breach_id}/acknowledge")
async def acknowledge(breach_id: str, body: BreachNote, user: CurrentUser = Depends(_triager)):
    b = await repo.get_breach(breach_id)
    if not b:
        raise _err("breach_not_found", 404)
    if b["status"] != "open":
        raise _err("breach_not_open", 409)
    await repo.set_breach_status(breach_id, "acknowledged", user.id, body.note)
    return _breach(await repo.get_breach(breach_id))


@router.post("/breaches/{breach_id}/resolve")
async def resolve(breach_id: str, body: BreachNote, user: CurrentUser = Depends(_triager)):
    b = await repo.get_breach(breach_id)
    if not b:
        raise _err("breach_not_found", 404)
    if b["status"] == "resolved":
        raise _err("breach_resolved", 409)
    await repo.set_breach_status(breach_id, "resolved", user.id, body.note)
    return _breach(await repo.get_breach(breach_id))


@router.post("/breaches/{breach_id}/incident", status_code=201)
async def breach_incident(breach_id: str, body: BreachNote, user: CurrentUser = Depends(require_permission(permissions.INCIDENTS_MANAGE))):
    b = await repo.get_breach(breach_id)
    if not b:
        raise _err("breach_not_found", 404)
    existing = await incidents_repo.find_open_by_source("kri_breach", breach_id)
    if existing:
        raise _err("incident_exists", 409, number=f"INC-{int(existing['seq']):04d}")
    d = svc.DEFINITIONS[b["code"]]
    iid = await incidents_svc.create(
        {"title": f"KRI {b['kri_name']}: {float(b['peak_value']):g}{d['unit']}", "severity": "critical" if b["level"] == "critical" else "major",
         "kind": d["incident_kind"], "source": "kri_breach", "source_ref": breach_id, "description": body.note,
         "system_id": str(b["scope_id"]) if b["scope"] == "system" and b["scope_id"] else None,
         "agent_id": str(b["scope_id"]) if b["scope"] == "agent" and b["scope_id"] else None},
        user.id, user.full_name or user.email)
    await repo.link_incident(breach_id, iid)
    if b["status"] == "open":
        await repo.set_breach_status(breach_id, "acknowledged", user.id, None)
    return {"incident_id": iid, "breach": _breach(await repo.get_breach(breach_id))}


@platform_router.post("/run")
async def run_now(user: CurrentUser = Depends(require_super_admin)):
    """Przebieg zadania KRI dla wszystkich organizacji (platforma / testy)."""
    return await svc.run_once()
