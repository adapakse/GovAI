"""
Dane widoku roli (038) w jednym miejscu — używane przez GET /workspace/{kind} i przez migawki pakietów (039),
żeby migawka była dokładnie tym, co rola widzi na ekranie w chwili zapisu.
"""
from __future__ import annotations

from repositories import regulatory_llm_repository as llm_repo
from repositories import workspace_repository as repo


async def build(kind: str) -> dict:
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
        out["regulatory"] = await llm_repo.regulatory_overview()      # zmiany przepisów (042): ostatnie wdrożone wydanie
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
        out["regulatory"] = await llm_repo.regulatory_overview()      # agregaty bez nazw systemów
    return out
