"""
Cykl życia systemu AI z akceptacjami (migracja 034, krok 1d). Prefiks /ai-systems jak paszport.

  GET   /ai-systems/lifecycle/settings                      egzekwowanie i samoakceptacja organizacji
  PATCH /ai-systems/lifecycle/settings                      settings.edit
  GET   /ai-systems/lifecycle/templates                     szablony bramek per ryzyko i etap
  PUT   /ai-systems/lifecycle/templates/{risk}/{stage}      settings.edit
  GET   /ai-systems/lifecycle/pending                       wnioski oczekujące (z flagą: które bramki mogę rozstrzygnąć)
  GET   /ai-systems/{id}/lifecycle                          wniosek bieżący + historia wniosków z decyzjami
  POST  /ai-systems/{id}/lifecycle/requests                 złożenie wniosku o etap        lifecycle.submit
  POST  /ai-systems/{id}/lifecycle/requests/{rid}/decisions decyzja przy bramce            uprawnienie bramki
  POST  /ai-systems/{id}/lifecycle/cancel                   wycofanie wniosku              lifecycle.submit

Reguły (services/lifecycle.py): bramki z szablonu wg poziomu ryzyka systemu (max z komponentów); wniosek bez
bramek jest zatwierdzany od razu; maker–checker po tożsamości (wnioskodawca i właściciel systemu nie zatwierdzają),
chyba że organizacja ma allow_self_approval (demo). Każda zmiana etapu zapisuje wersję paszportu.
"""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, field_validator

from dependencies.auth import CurrentUser, get_current_user, require_permission
from i18n import t
from repositories import ai_systems_repository as repo
from services import lifecycle as lc
from services import permissions

router = APIRouter(prefix="/ai-systems", tags=["lifecycle"])


def _err(key: str, status: int = 400, **params) -> HTTPException:
    return HTTPException(status, t(f"aiSystems.lifecycle.errors.{key}", **params))


def _req(row, decisions: Optional[list] = None) -> dict:
    d = dict(row)
    for k in ("id", "system_id", "requested_by", "tenant_id"):
        if d.get(k) is not None:
            d[k] = str(d[k])
    for k in ("created_at", "decided_at"):
        if d.get(k) is not None:
            d[k] = d[k].isoformat()
    d["risk_level"] = str(d.get("risk_level"))
    if decisions is not None:
        d["decisions"] = [{**dict(x), "user_id": str(x["user_id"]) if x["user_id"] else None,
                           "created_at": x["created_at"].isoformat()} for x in decisions]
    return d


async def _system_or_404(system_id: str):
    row = await repo.get_system(system_id)
    if not row:
        raise HTTPException(404, t("aiSystems.errors.not_found"))
    return row


async def _settings(user: CurrentUser) -> dict:
    row = await repo.lifecycle_settings(user.tenant_id)
    return {"lifecycle_enforced": bool(row and row["lifecycle_enforced"]),
            "allow_self_approval": bool(row and row["allow_self_approval"])}


# ── Ustawienia i szablony ─────────────────────────────────────────────────────

class SettingsUpdate(BaseModel):
    lifecycle_enforced: Optional[bool] = None
    allow_self_approval: Optional[bool] = None


@router.get("/lifecycle/settings")
async def get_settings(user: CurrentUser = Depends(get_current_user, scope="function")):
    return await _settings(user)


@router.patch("/lifecycle/settings")
async def update_settings(body: SettingsUpdate,
                          user: CurrentUser = Depends(require_permission(permissions.SETTINGS_EDIT))):
    row = await repo.set_lifecycle_settings(user.tenant_id, body.lifecycle_enforced, body.allow_self_approval)
    return {"lifecycle_enforced": bool(row["lifecycle_enforced"]), "allow_self_approval": bool(row["allow_self_approval"])}


class TemplateUpdate(BaseModel):
    gates: list[dict]
    blocked: bool = False

    @field_validator("gates")
    @classmethod
    def gates_ok(cls, v: list[dict]) -> list[dict]:
        out = []
        for g in v[:10]:
            gate, perm = str(g.get("gate", "")).strip()[:40], str(g.get("permission", "")).strip()
            if not gate or not perm.startswith("lifecycle."):
                raise ValueError(t("aiSystems.lifecycle.errors.invalid_gates"))
            out.append({"gate": gate, "permission": perm, "min_approvals": max(1, min(int(g.get("min_approvals") or 1), 10))})
        return out


@router.get("/lifecycle/templates")
async def list_templates(user: CurrentUser = Depends(get_current_user, scope="function")):
    return [{**dict(r), "id": str(r["id"]), "updated_at": r["updated_at"].isoformat()} for r in await repo.list_templates()]


@router.put("/lifecycle/templates/{risk_level}/{target_stage}")
async def put_template(risk_level: str, target_stage: str, body: TemplateUpdate,
                       user: CurrentUser = Depends(require_permission(permissions.SETTINGS_EDIT))):
    if risk_level not in ("minimal", "limited", "high", "unacceptable") or target_stage not in lc.TARGETS:
        raise HTTPException(422, t("aiSystems.lifecycle.errors.invalid_gates"))
    r = await repo.upsert_template(risk_level, target_stage, body.gates, body.blocked)
    return {**dict(r), "id": str(r["id"]), "updated_at": r["updated_at"].isoformat()}


# ── Wnioski ───────────────────────────────────────────────────────────────────

@router.get("/lifecycle/pending")
async def pending(user: CurrentUser = Depends(get_current_user, scope="function")):
    settings = await _settings(user)
    out = []
    for r in await repo.pending_requests_all():
        gates = list(r["gates"] or [])
        conflict = lc.self_approval_conflict(user.id, r["requested_by"], r["owner_user_id"], settings["allow_self_approval"])
        mine = [g["gate"] for g in gates if g.get("status") == "pending" and lc.user_can_decide(g, user.permissions)] if not conflict else []
        out.append({**_req(r), "owner_user_id": str(r["owner_user_id"]) if r["owner_user_id"] else None,
                    "can_decide_gates": mine})
    return out


@router.get("/{system_id}/lifecycle")
async def system_lifecycle(system_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    system = await _system_or_404(system_id)
    settings = await _settings(user)
    history = []
    current = None
    for r in await repo.list_requests(system_id):
        item = _req(r, await repo.list_decisions(str(r["id"])))
        if r["status"] == "pending":
            conflict = lc.self_approval_conflict(user.id, r["requested_by"], system["owner_user_id"], settings["allow_self_approval"])
            item["can_decide_gates"] = [] if conflict else [
                g["gate"] for g in r["gates"] if g.get("status") == "pending" and lc.user_can_decide(g, user.permissions)]
            item["self_approval_conflict"] = conflict
            current = item
        history.append(item)
    risk = system["risk_level"] or "minimal"
    pilot_tpl = await repo.get_template(risk, "pilot")
    prod_tpl = await repo.get_template(risk, "production")
    pilot_empty = bool(pilot_tpl) and not list(pilot_tpl["gates"] or []) and not pilot_tpl["blocked"]
    return {
        "stage": system["lifecycle_stage"], "note": system["lifecycle_note"], "risk_level": risk,
        "settings": settings,
        "can_request": {tgt: lc.can_request(system["lifecycle_stage"], tgt, pilot_empty)
                        and not (tpl and tpl["blocked"]) and current is None
                        for tgt, tpl in (("pilot", pilot_tpl), ("production", prod_tpl))},
        "templates": {tgt: ({"gates": list(tpl["gates"] or []), "blocked": bool(tpl["blocked"])} if tpl else None)
                      for tgt, tpl in (("pilot", pilot_tpl), ("production", prod_tpl))},
        "current": current, "history": history,
    }


class RequestCreate(BaseModel):
    target_stage: str
    note: Optional[str] = None

    @field_validator("target_stage")
    @classmethod
    def target_ok(cls, v: str) -> str:
        if v not in lc.TARGETS:
            raise ValueError("target_stage: pilot | production")
        return v


@router.post("/{system_id}/lifecycle/requests", status_code=201)
async def create_request(system_id: str, body: RequestCreate,
                         user: CurrentUser = Depends(require_permission(permissions.LIFECYCLE_SUBMIT))):
    system = await _system_or_404(system_id)
    if await repo.pending_request(system_id):
        raise _err("pending_exists", 409)
    risk = system["risk_level"] or "minimal"
    pilot_tpl = await repo.get_template(risk, "pilot")
    tpl = await repo.get_template(risk, body.target_stage)
    if tpl is None or tpl["blocked"]:
        raise _err("stage_blocked", 409, to=body.target_stage)
    pilot_empty = bool(pilot_tpl) and not list(pilot_tpl["gates"] or []) and not pilot_tpl["blocked"]
    if not lc.can_request(system["lifecycle_stage"], body.target_stage, pilot_empty):
        raise _err("invalid_transition", 409, **{"from": system["lifecycle_stage"], "to": body.target_stage})
    gates = lc.snapshot_gates(list(tpl["gates"] or []))
    status = "approved" if not gates else "pending"
    row = await repo.insert_request(system_id, body.target_stage, user.id, int(system["passport_version"]), risk,
                                    gates, status, (body.note or "")[:1000] or None)
    if status == "approved":
        await _apply_stage(system_id, system, body.target_stage, str(row["id"]), user.id, "auto")
    elif system["lifecycle_stage"] in ("proposed", "rejected"):
        await repo.set_stage(system_id, "assessment", f"request:{row['id']}")
        await _version(system_id, user.id, "lifecycle:assessment")
    return await system_lifecycle(system_id, user)


class DecisionCreate(BaseModel):
    gate: str
    decision: str
    comment: Optional[str] = None

    @field_validator("decision")
    @classmethod
    def decision_ok(cls, v: str) -> str:
        if v not in lc.DECISIONS:
            raise ValueError("decision: approve | reject | return | reservation")
        return v


@router.post("/{system_id}/lifecycle/requests/{request_id}/decisions")
async def decide(system_id: str, request_id: str, body: DecisionCreate,
                 user: CurrentUser = Depends(get_current_user, scope="function")):
    system = await _system_or_404(system_id)
    req = await repo.get_request(request_id)
    if not req or str(req["system_id"]) != system_id:
        raise _err("request_not_found", 404)
    if req["status"] != "pending":
        raise _err("request_not_pending", 409)
    gates = list(req["gates"] or [])
    gate = lc.find_gate(gates, body.gate)
    if gate is None:
        raise _err("gate_not_found", 404, gate=body.gate)
    if gate.get("status") != "pending":
        raise _err("gate_closed", 409)
    if not lc.user_can_decide(gate, user.permissions):
        raise _err("no_permission_for_gate", 403, gate=body.gate, permission=gate.get("permission"))
    settings = await _settings(user)
    if body.decision != "reservation" and lc.self_approval_conflict(
            user.id, req["requested_by"], system["owner_user_id"], settings["allow_self_approval"]):
        raise _err("self_approval_forbidden", 403)
    if body.decision in ("reject", "return") and not (body.comment or "").strip():
        raise _err("comment_required", 422)
    await repo.insert_decision(request_id, body.gate, user.id, user.email, body.decision, (body.comment or "")[:2000] or None)
    new_gates, status = lc.apply_decision(gates, body.gate, body.decision, user.id)
    await repo.update_request(request_id, new_gates, status)
    new_stage = lc.stage_after(status, req["target_stage"], system["lifecycle_stage"])
    if new_stage:
        if status == "approved":
            await _apply_stage(system_id, system, req["target_stage"], request_id, user.id, body.decision)
        else:
            await repo.set_stage(system_id, new_stage, f"{status}:{request_id}")
            await _version(system_id, user.id, f"lifecycle:{new_stage}")
    return await system_lifecycle(system_id, user)


@router.post("/{system_id}/lifecycle/cancel")
async def cancel(system_id: str, user: CurrentUser = Depends(require_permission(permissions.LIFECYCLE_SUBMIT))):
    system = await _system_or_404(system_id)
    n = await repo.cancel_pending(system_id, f"cancelled_by:{user.id}")
    if n and system["lifecycle_stage"] == "assessment":
        await repo.set_stage(system_id, "proposed", "cancelled")
        await _version(system_id, user.id, "lifecycle:proposed")
    return await system_lifecycle(system_id, user)


# ── Pomocnicze ────────────────────────────────────────────────────────────────

async def _version(system_id: str, user_id: str, note: str) -> None:
    row = await repo.update_system(system_id, {}, bump_version=True)
    if row:
        await repo.insert_version(system_id, int(row["passport_version"]), ["lifecycle_stage"], user_id, note)


async def _apply_stage(system_id: str, system: Any, target: str, request_id: str, user_id: str, how: str) -> None:
    await repo.set_stage(system_id, target, f"approved:{request_id}")
    await _version(system_id, user_id, f"lifecycle:{target}")
