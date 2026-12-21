"""
Widoki ról (krok 1g).

  GET /workspace            które widoki są dostępne dla użytkownika (z uprawnień)
  GET /workspace/{kind}     dane widoku: cro | compliance | cto | ceo | board

Każdy widok zwraca te same bloki (systems, approvals, obligations, evidence, actions, risks, gateway, decisions,
reviews) w zakresie odpowiednim dla roli; frontend decyduje o układzie. Rada (board) dostaje wyłącznie agregaty —
bez list operacyjnych z nazwiskami właścicieli i treścią działań.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from dependencies.auth import CurrentUser, get_current_user
from i18n import t
from repositories import workspace_repository as repo
from services import workspaces

router = APIRouter(prefix="/workspace", tags=["workspace"])


@router.get("")
async def list_workspaces(user: CurrentUser = Depends(get_current_user, scope="function")):
    return {"available": workspaces.available(user.permissions)}


@router.get("/{kind}")
async def workspace(kind: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    if kind not in workspaces.WORKSPACES:
        raise HTTPException(404, t("workspace.errors.unknown"))
    if not workspaces.can_open(kind, user.permissions):
        raise HTTPException(403, t("workspace.errors.forbidden"))
    out: dict = {"kind": kind, "systems": await repo.systems_by_stage_and_risk()}
    if kind == "cro":
        out["risks"] = await repo.risks_overview()
        out["approvals"] = [a for a in await repo.pending_approvals_by_gate() if "risk" in (a["pending_gates"] or [])]
        out["actions"] = await repo.actions_overview()
        out["obligations"] = await repo.obligations_overview()
    elif kind == "compliance":
        out["obligations"] = await repo.obligations_overview()
        out["evidence"] = await repo.evidence_overview(60)
        out["approvals"] = [a for a in await repo.pending_approvals_by_gate() if "classification" in (a["pending_gates"] or [])]
        out["actions"] = await repo.actions_overview()
        out["reviews_overdue"] = await repo.reviews_overdue()
    elif kind == "cto":
        out["gateway"] = await repo.gateway_overview(7)
        out["approvals"] = [a for a in await repo.pending_approvals_by_gate() if "technical" in (a["pending_gates"] or [])]
        out["actions"] = await repo.actions_overview()
    elif kind == "ceo":
        out["approvals"] = [a for a in await repo.pending_approvals_by_gate() if "production" in (a["pending_gates"] or [])]
        out["risks"] = await repo.risks_overview()
        out["actions"] = await repo.actions_overview()
        out["obligations"] = await repo.obligations_overview()
        out["gateway"] = await repo.gateway_overview(30)
        out["decisions"] = await repo.decisions_recent(90)
    elif kind == "board":
        risks = await repo.risks_overview()
        actions = await repo.actions_overview()
        obligations = await repo.obligations_overview()
        evidence = await repo.evidence_overview(90)
        gateway = await repo.gateway_overview(90)
        # tylko agregaty — bez list z nazwiskami i treścią
        out["risks"] = {k: v for k, v in risks.items() if k != "items"}
        out["actions"] = {k: v for k, v in actions.items() if k != "items"}
        out["obligations"] = {k: v for k, v in obligations.items() if k != "systems"}
        out["evidence"] = {k: v for k, v in evidence.items() if k != "expiring_items"}
        out["gateway"] = {"calls": gateway["calls"], "oversight_pending": gateway["oversight_pending"]}
        out["decisions"] = await repo.decisions_recent(90)
        out["approvals_pending"] = len(await repo.pending_approvals_by_gate())
    return out
