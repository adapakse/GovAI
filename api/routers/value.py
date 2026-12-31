"""
Wartość biznesowa systemów AI (054; CEO-02/03, CEO-01, CEO-06 minimalnie).

  GET    /ai-systems/{id}/value                  przypadki (wersje) z liniami i wskaźnikami, wyniki rzeczywiste, koszt modeli
  PUT    /ai-systems/{id}/value                  zapis wersji roboczej (value.manage); zwalidowany → nowa wersja
  POST   /ai-systems/{id}/value/submit           złożenie do walidacji Finansów (value.manage)
  DELETE /ai-systems/{id}/value/draft            usunięcie wersji roboczej / odrzuconej (value.manage)
  POST   /ai-systems/{id}/value/actuals          wynik kwartału (value.manage); zwalidowany kwartał jest zamknięty
  POST   /value/cases/{id}/decision              {outcome: validated|rejected, note} (value.validate, druga osoba)
  POST   /value/actuals/{id}/decision            j.w. dla kwartału
  GET    /value/validations                      oczekujące walidacje (value.validate albo value.manage)
  GET    /value/portfolio                        macierz portfela z rekomendacją; limity ryzyka wygrywają z wartością
  GET    /value/org-units, POST /value/org-units jednostki organizacyjne (031) do grupowania portfela
Odczyt: services.value.READ_PERMISSIONS.
"""
from __future__ import annotations

import re
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from dependencies.auth import CurrentUser, get_current_user, require_permission
from i18n import t
from repositories import ai_systems_repository as systems_repo
from repositories import regulatory_repository as notif_repo
from repositories import value_repository as repo
from repositories.governance_repository import json_row
from services import permissions
from services import value as svc

router = APIRouter(tags=["value"])

_UUID = re.compile(r"^[0-9a-fA-F-]{36}$")


def _err(key: str, status: int = 400) -> HTTPException:
    return HTTPException(status, t(f"value.errors.{key}"))


def _require_read(user: CurrentUser) -> None:
    if not svc.can_read(user.permissions):
        raise HTTPException(403, t("auth.errors.permission_forbidden", required=", ".join(sorted(svc.READ_PERMISSIONS))))


async def _system(system_id: str):
    if not _UUID.match(system_id):
        raise _err("system_not_found", 404)
    s = await systems_repo.get_system(system_id)
    if not s:
        raise _err("system_not_found", 404)
    return s


async def _self_approval_allowed(user: CurrentUser) -> bool:
    s = await systems_repo.lifecycle_settings(user.tenant_id)
    return bool(s and s["allow_self_approval"])


async def _notify(permission: str, exclude: Optional[str], kind: str, object_type: str, object_id: str,
                  payload: dict[str, Any]) -> None:
    for u in await notif_repo.users_with_permission(permission):
        if str(u["id"]) != (exclude or ""):
            await notif_repo.insert_notification(str(u["id"]), kind, object_type, object_id, payload)


def _actual(r) -> dict[str, Any]:
    return json_row(r)


# ── Karta systemu ────────────────────────────────────────────────────────────────────────────────────────────

@router.get("/ai-systems/{system_id}/value")
async def get_value(system_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    _require_read(user)
    s = await _system(system_id)
    cases = await svc.cases_with_lines(await repo.list_cases(system_id))
    validated = next((c for c in cases if c["status"] == "validated"), None)
    return {
        "system_id": system_id, "system_name": s["name"], "currency": svc.currency(),
        "org_unit_id": str(s["org_unit_id"]) if s["org_unit_id"] else None,
        "current": cases[0] if cases else None, "validated": validated,
        "versions": [{k: c[k] for k in ("id", "version", "status", "created_at", "validated_at", "validated_by_name")} for c in cases],
        "actuals": [_actual(a) for a in await repo.list_actuals(system_id)],
        "model_usage": svc.model_usage(await repo.model_cost_eur_90d(system_id)),
        "can_manage": user.has_permission(permissions.VALUE_MANAGE),
        "can_validate": user.has_permission(permissions.VALUE_VALIDATE),
    }


class BenefitLine(BaseModel):
    kind: str
    description: str = Field(min_length=1, max_length=500)
    annual_amount: float = Field(ge=0, le=1e12)
    hours_per_year: Optional[float] = Field(default=None, ge=0, le=1e7)


class CostLine(BaseModel):
    kind: str
    description: str = Field(min_length=1, max_length=500)
    amount: float = Field(ge=0, le=1e12)
    recurrence: str


class CaseBody(BaseModel):
    summary: Optional[str] = Field(default=None, max_length=4000)
    assumptions: Optional[str] = Field(default=None, max_length=8000)
    horizon_years: int = Field(default=3, ge=1, le=10)
    benefits: list[BenefitLine] = Field(default_factory=list, max_length=30)
    costs: list[CostLine] = Field(default_factory=list, max_length=30)
    # jednostka organizacyjna systemu (CEO-06); pominięta = bez zmian, null = bez jednostki
    org_unit_id: Optional[str] = None
    set_org_unit: bool = False


@router.put("/ai-systems/{system_id}/value")
async def save_value(system_id: str, body: CaseBody,
                     user: CurrentUser = Depends(require_permission(permissions.VALUE_MANAGE))):
    await _system(system_id)
    for b in body.benefits:
        if b.kind not in svc.BENEFIT_KINDS:
            raise _err("invalid_kind", 422)
    for c in body.costs:
        if c.kind not in svc.COST_KINDS or c.recurrence not in svc.RECURRENCES:
            raise _err("invalid_kind", 422)
    if body.set_org_unit and body.org_unit_id is not None:
        if not _UUID.match(body.org_unit_id) or not await repo.org_unit_exists(body.org_unit_id):
            raise _err("org_unit_not_found", 422)
    cases = await repo.list_cases(system_id)
    latest = cases[0] if cases else None
    if latest and latest["status"] == "submitted":
        raise _err("case_under_validation", 409)
    reuse = str(latest["id"]) if latest and latest["status"] in ("draft", "rejected") else None
    cid = await repo.save_case(system_id, reuse, {
        "summary": body.summary, "assumptions": body.assumptions, "horizon_years": body.horizon_years,
        "org_unit_set": body.set_org_unit, "org_unit_id": body.org_unit_id,
    }, [b.model_dump() for b in body.benefits], [c.model_dump() for c in body.costs], user.id)
    return (await svc.cases_with_lines([await repo.get_case(cid)]))[0]


@router.post("/ai-systems/{system_id}/value/submit")
async def submit_value(system_id: str, user: CurrentUser = Depends(require_permission(permissions.VALUE_MANAGE))):
    s = await _system(system_id)
    cases = await repo.list_cases(system_id)
    latest = cases[0] if cases else None
    if not latest or latest["status"] not in ("draft", "rejected"):
        raise _err("nothing_to_submit", 409)
    full = (await svc.cases_with_lines([latest]))[0]
    if not full["benefits"]:
        raise _err("benefits_required", 422)
    await repo.submit_case(str(latest["id"]), user.id)
    await _notify(permissions.VALUE_VALIDATE, user.id, "value.submitted", "value_case", str(latest["id"]),
                  {"audience": "value", "name": s["name"], "title": f"v{latest['version']}", "system_id": system_id})
    return (await svc.cases_with_lines([await repo.get_case(str(latest["id"]))]))[0]


@router.delete("/ai-systems/{system_id}/value/draft", status_code=204)
async def delete_draft(system_id: str, user: CurrentUser = Depends(require_permission(permissions.VALUE_MANAGE))):
    await _system(system_id)
    cases = await repo.list_cases(system_id)
    if not cases or not await repo.delete_draft(str(cases[0]["id"])):
        raise _err("nothing_to_delete", 409)


class Decision(BaseModel):
    outcome: str
    note: Optional[str] = Field(default=None, max_length=4000)


def _check_decision(body: Decision) -> None:
    if body.outcome not in ("validated", "rejected"):
        raise _err("invalid_outcome", 422)
    if body.outcome == "rejected" and not (body.note or "").strip():
        raise _err("rejection_note_required", 422)


@router.post("/value/cases/{case_id}/decision")
async def decide_case(case_id: str, body: Decision, user: CurrentUser = Depends(require_permission(permissions.VALUE_VALIDATE))):
    _check_decision(body)
    if not _UUID.match(case_id):
        raise _err("case_not_found", 404)
    c = await repo.get_case(case_id)
    if not c:
        raise _err("case_not_found", 404)
    if c["status"] != "submitted":
        raise _err("not_submitted", 409)
    if str(c["submitted_by"] or "") == user.id and not await _self_approval_allowed(user):
        raise _err("self_validation_forbidden", 403)
    if not await repo.decide_case(case_id, body.outcome, user.id, user.full_name or user.email, body.note):
        raise _err("not_submitted", 409)
    if c["submitted_by"]:
        await notif_repo.insert_notification(str(c["submitted_by"]), "value.decided", "value_case", case_id,
                                             {"audience": f"value_{body.outcome}", "name": c["system_name"], "title": f"v{c['version']}",
                                              "status": body.outcome, "system_id": str(c["system_id"])})
    return (await svc.cases_with_lines([await repo.get_case(case_id)]))[0]


# ── Wyniki rzeczywiste ───────────────────────────────────────────────────────────────────────────────────────

class ActualBody(BaseModel):
    period: str
    benefit_amount: float = Field(ge=0, le=1e12)
    cost_amount: float = Field(ge=0, le=1e12)
    note: Optional[str] = Field(default=None, max_length=4000)


@router.post("/ai-systems/{system_id}/value/actuals", status_code=201)
async def record_actual(system_id: str, body: ActualBody,
                        user: CurrentUser = Depends(require_permission(permissions.VALUE_MANAGE))):
    s = await _system(system_id)
    if not svc.PERIOD_RE.match(body.period):
        raise _err("invalid_period", 422)
    aid = await repo.upsert_actual(system_id, body.period, body.benefit_amount, body.cost_amount, body.note, user.id)
    if not aid:
        raise _err("period_validated", 409)
    await _notify(permissions.VALUE_VALIDATE, user.id, "value.actual_submitted", "value_actual", aid,
                  {"audience": "value", "name": s["name"], "title": body.period, "system_id": system_id})
    return _actual(await repo.get_actual(aid))


@router.post("/value/actuals/{actual_id}/decision")
async def decide_actual(actual_id: str, body: Decision, user: CurrentUser = Depends(require_permission(permissions.VALUE_VALIDATE))):
    _check_decision(body)
    if not _UUID.match(actual_id):
        raise _err("actual_not_found", 404)
    a = await repo.get_actual(actual_id)
    if not a:
        raise _err("actual_not_found", 404)
    if a["status"] != "pending":
        raise _err("not_submitted", 409)
    if str(a["recorded_by"] or "") == user.id and not await _self_approval_allowed(user):
        raise _err("self_validation_forbidden", 403)
    if not await repo.decide_actual(actual_id, body.outcome, user.id, user.full_name or user.email, body.note):
        raise _err("not_submitted", 409)
    if a["recorded_by"]:
        await notif_repo.insert_notification(str(a["recorded_by"]), "value.decided", "value_actual", actual_id,
                                             {"audience": f"value_{body.outcome}", "name": a["system_name"], "title": a["period"],
                                              "status": body.outcome, "system_id": str(a["system_id"])})
    return _actual(await repo.get_actual(actual_id))


# ── Walidacje, portfel, jednostki ────────────────────────────────────────────────────────────────────────────

@router.get("/value/validations")
async def validations(user: CurrentUser = Depends(require_permission(permissions.VALUE_VALIDATE, permissions.VALUE_MANAGE))):
    cases, actuals = await repo.pending_validations()
    return {"currency": svc.currency(), "cases": await svc.cases_with_lines(cases),
            "actuals": [_actual(a) for a in actuals], "can_validate": user.has_permission(permissions.VALUE_VALIDATE)}


@router.get("/value/portfolio")
async def portfolio(user: CurrentUser = Depends(get_current_user, scope="function")):
    _require_read(user)
    out = await svc.portfolio()
    out["can_manage"] = user.has_permission(permissions.VALUE_MANAGE)
    out["can_validate"] = user.has_permission(permissions.VALUE_VALIDATE)
    out["can_decide"] = user.has_permission(permissions.DECISIONS_RECORD)
    return out


@router.get("/value/org-units")
async def org_units(user: CurrentUser = Depends(get_current_user, scope="function")):
    _require_read(user)
    return [json_row(r) for r in await repo.list_org_units()]


class OrgUnitBody(BaseModel):
    code: str = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_.-]+$")
    name: str = Field(min_length=1, max_length=200)


@router.post("/value/org-units", status_code=201)
async def create_org_unit(body: OrgUnitBody, user: CurrentUser = Depends(require_permission(permissions.VALUE_MANAGE))):
    uid = await repo.insert_org_unit(body.code.strip(), body.name.strip())
    if not uid:
        raise _err("org_unit_exists", 409)
    return {"id": uid, "code": body.code.strip(), "name": body.name.strip()}
