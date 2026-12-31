"""
Uprawnienia narzędzi agenta (050; Ricardo CTO-04 „Access policy”): polityka czytaj/pisz/wykonaj per narzędzie,
tryb off | monitor | enforce egzekwowany w bramce, zmiany wyłącznie przez wnioski z akceptacją (maker–checker).

  GET  /agents/{id}/tools                 polityka, tryb, wnioski (oczekujące i historia), bramki < 0.4.0
  POST /agents/{id}/tools/changes         wniosek o zmianę {set, remove, mode, default, note}      — tools.manage
  GET  /agents/{id}/tools/observed        narzędzia z ruchu (30 dni) + „byłoby zablokowane” (7 dni)
  POST /tools/changes/{id}/approve        akceptacja — osoba inna niż autor (poza demo)            — tools.approve
  POST /tools/changes/{id}/reject         odrzucenie                                                — tools.approve
  POST /tools/changes/{id}/cancel         wycofanie przez autora
  GET  /tools/overview                    widok zbiorczy CTO: agenci wg trybu, oczekujące, narzędzia bez przeglądu

Bramka widzi tylko deklaracje narzędzi i wywołania modelu — wykonanie dzieje się w aplikacji klienta, więc w panelu
i audycie narzędzia są „obserwowane”, nie „zweryfikowane”.
"""
from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from dependencies.auth import CurrentUser, get_current_user, require_permission
from i18n import t
from repositories import ai_systems_repository as systems_repo
from repositories import tool_policy_repository as repo
from services import lifecycle, permissions

router = APIRouter(tags=["tools"])

LGW_MIN_VERSION = (0, 4, 0)


class ToolRule(BaseModel):
    tool_name: str = Field(min_length=1, max_length=100)
    access: Literal["read", "write", "execute"]
    decision: Literal["allow", "deny", "approval_required"]
    note: Optional[str] = Field(default=None, max_length=500)


class ChangeRequest(BaseModel):
    set: list[ToolRule] = Field(default_factory=list, max_length=200)
    remove: list[str] = Field(default_factory=list, max_length=200)
    mode: Optional[Literal["off", "monitor", "enforce"]] = None
    default: Optional[Literal["allow", "deny"]] = None
    note: Optional[str] = Field(default=None, max_length=1000)


class Decision(BaseModel):
    note: Optional[str] = Field(default=None, max_length=1000)


def _iso(v):
    return v.isoformat() if v is not None else None


def _change_dict(r) -> dict:
    return {"id": str(r["id"]), "agent_id": str(r["agent_id"]), "agent_name": r["agent_name"], "change": r["change"],
            "previous": r["previous"], "note": r["note"], "status": r["status"],
            "requested_by": str(r["requested_by"]) if r["requested_by"] else None, "requested_by_name": r["requested_by_name"],
            "decided_by_name": r["decided_by_name"], "decided_at": _iso(r["decided_at"]), "decision_note": r["decision_note"],
            "created_at": _iso(r["created_at"])}


async def _agent_or_404(agent_id: str):
    try:
        row = await repo.agent_state(agent_id)
    except Exception:
        row = None
    if row is None:
        raise HTTPException(404, t("tools.errors.agent_not_found"))
    return row


@router.get("/agents/{agent_id}/tools")
async def get_tools(agent_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    agent = await _agent_or_404(agent_id)
    pending = [_change_dict(r) for r in await repo.changes(agent_id, "pending")]
    history = [_change_dict(r) for r in await repo.changes(agent_id, limit=50)]
    return {
        "agent_id": str(agent["id"]), "agent_name": agent["name"],
        "mode": agent["tool_policy_mode"], "default": agent["tool_default"],
        "policies": [{"id": str(p["id"]), "tool_name": p["tool_name"], "access": p["access"], "decision": p["decision"],
                      "note": p["note"], "approved_at": _iso(p["approved_at"]), "approved_by_name": p["approved_by_name"]}
                     for p in await repo.policies(agent_id)],
        "pending": pending, "history": history,
        "lgw_min_version": ".".join(map(str, LGW_MIN_VERSION)),
        "outdated_gateways": await repo.other_gateways_outdated(LGW_MIN_VERSION),
        "can_manage": user.has_permission(permissions.TOOLS_MANAGE),
        "can_approve": user.has_permission(permissions.TOOLS_APPROVE),
    }


@router.post("/agents/{agent_id}/tools/changes", status_code=201)
async def request_change(agent_id: str, body: ChangeRequest,
                         user: CurrentUser = Depends(require_permission(permissions.TOOLS_MANAGE))):
    agent = await _agent_or_404(agent_id)
    names = [r.tool_name.strip() for r in body.set]
    if len(set(names)) != len(names) or set(names) & {n.strip() for n in body.remove}:
        raise HTTPException(422, t("tools.errors.duplicate_tool"))
    current = {p["tool_name"]: {"access": p["access"], "decision": p["decision"], "note": p["note"]}
               for p in await repo.policies(agent_id)}
    change: dict = {}
    sets = [{"tool_name": r.tool_name.strip(), "access": r.access, "decision": r.decision, "note": r.note} for r in body.set]
    if sets:
        change["set"] = sets
    removes = [n.strip() for n in body.remove if n.strip() in current]
    if removes:
        change["remove"] = removes
    if body.mode and body.mode != agent["tool_policy_mode"]:
        change["mode"] = body.mode
    if body.default and body.default != agent["tool_default"]:
        change["default"] = body.default
    if not change:
        raise HTTPException(422, t("tools.errors.empty_change"))
    previous = {"mode": agent["tool_policy_mode"], "default": agent["tool_default"],
                "rules": {n: current[n] for n in [*names, *removes] if n in current}}
    cid = await repo.insert_change(agent_id, change, previous, body.note, user.id)
    return _change_dict(await repo.get_change(cid))


@router.get("/agents/{agent_id}/tools/observed")
async def observed(agent_id: str, days: int = Query(30, ge=1, le=90), block_days: int = Query(7, ge=1, le=90),
                   user: CurrentUser = Depends(get_current_user, scope="function")):
    await _agent_or_404(agent_id)
    return {
        "days": days, "block_days": block_days, "observed_label": "observed",
        "tools": [{"tool_name": r["tool_name"], "declared": int(r["declared"]), "called": int(r["called"]),
                   "last_seen": _iso(r["last_seen"]), "in_policy": bool(r["in_policy"])}
                  for r in await repo.observed_tools(agent_id, days)],
        "would_block": [{"tool_name": r["tool_name"], "kind": r["kind"], "count": int(r["n"]), "last_seen": _iso(r["last_seen"])}
                        for r in await repo.would_block(agent_id, block_days)],
    }


async def _pending_or_404(change_id: str):
    try:
        row = await repo.get_change(change_id)
    except Exception:
        row = None
    if row is None:
        raise HTTPException(404, t("tools.errors.change_not_found"))
    if row["status"] != "pending":
        raise HTTPException(409, t("tools.errors.change_not_pending"))
    return row


@router.post("/tools/changes/{change_id}/approve")
async def approve(change_id: str, body: Decision = Decision(),
                  user: CurrentUser = Depends(require_permission(permissions.TOOLS_APPROVE))):
    row = await _pending_or_404(change_id)
    settings = await systems_repo.lifecycle_settings(user.tenant_id)
    allow_self = bool(settings["allow_self_approval"]) if settings else False
    if lifecycle.self_approval_conflict(user.id, row["requested_by"], None, allow_self):
        raise HTTPException(403, t("tools.errors.self_approval"))
    if not await repo.apply_change(change_id, str(row["agent_id"]), row["change"] or {}, user.id, body.note):
        raise HTTPException(409, t("tools.errors.change_not_pending"))
    return _change_dict(await repo.get_change(change_id))


@router.post("/tools/changes/{change_id}/reject")
async def reject(change_id: str, body: Decision = Decision(),
                 user: CurrentUser = Depends(require_permission(permissions.TOOLS_APPROVE))):
    await _pending_or_404(change_id)
    await repo.set_change_status(change_id, "rejected", user.id, body.note)
    return _change_dict(await repo.get_change(change_id))


@router.post("/tools/changes/{change_id}/cancel")
async def cancel(change_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    row = await _pending_or_404(change_id)
    if str(row["requested_by"] or "") != user.id:
        raise HTTPException(403, t("tools.errors.cancel_forbidden"))
    await repo.set_change_status(change_id, "cancelled", user.id, None)
    return _change_dict(await repo.get_change(change_id))


@router.get("/tools/overview")
async def overview(user: CurrentUser = Depends(get_current_user, scope="function")):
    if not (user.has_permission(permissions.TOOLS_MANAGE) or user.has_permission(permissions.TOOLS_APPROVE)
            or user.has_permission(permissions.GATEWAYS_MANAGE)):
        raise HTTPException(403, t("tools.errors.forbidden"))
    modes, agents, unreviewed = await repo.overview()
    return {
        "by_mode": {r["mode"]: int(r["n"]) for r in modes},
        "agents": [{"id": str(a["id"]), "name": a["name"], "status": a["status"], "mode": a["tool_policy_mode"],
                    "default": a["tool_default"], "policies": int(a["policies"]), "pending": int(a["pending"])} for a in agents],
        "pending": [_change_dict(r) for r in await repo.changes(status="pending", limit=100)],
        "unreviewed": [{"agent_id": str(u["agent_id"]), "agent_name": u["agent_name"], "tool_name": u["tool_name"],
                        "reason": u["reason"], "access": u["access"]} for u in unreviewed],
        "lgw_min_version": ".".join(map(str, LGW_MIN_VERSION)),
    }
