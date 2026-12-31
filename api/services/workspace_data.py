"""
Dane widoku roli (038) w jednym miejscu — używane przez GET /workspace/{kind} i przez migawki pakietów (039),
żeby migawka była dokładnie tym, co rola widzi na ekranie w chwili zapisu.
"""
from __future__ import annotations

from repositories import regulatory_llm_repository as llm_repo
from repositories import incidents_repository as incidents_repo
from repositories import kri_repository as kri_repo
from repositories import workspace_repository as repo
from services import value as value_svc
from services.incidents import COMPLIANCE_KINDS, TECHNICAL_KINDS


async def _governance(**kw) -> dict:
    from services.governance import governance_block       # import leniwy: governance importuje repozytoria widoków
    return await governance_block(**kw)


async def build(kind: str) -> dict:
    out: dict = {"kind": kind, "systems": await repo.systems_by_stage_and_risk()}
    if kind == "cro":
        out["risks"] = await repo.risks_overview()
        out["approvals"] = [a for a in await repo.pending_approvals_by_gate() if "risk" in (a["pending_gates"] or [])]
        out["actions"] = await repo.actions_overview()
        out["obligations"] = await repo.obligations_overview()
        out["incidents"] = await incidents_repo.overview()
        out["kris"] = await kri_repo.overview()
    elif kind == "compliance":
        out["obligations"] = await repo.obligations_overview()
        out["evidence"] = await repo.evidence_overview(60)
        out["approvals"] = [a for a in await repo.pending_approvals_by_gate() if "classification" in (a["pending_gates"] or [])]
        out["actions"] = await repo.actions_overview()
        out["reviews_overdue"] = await repo.reviews_overdue()
        out["regulatory"] = await llm_repo.regulatory_overview()      # zmiany przepisów (042): ostatnie wdrożone wydanie
        out["incidents"] = await incidents_repo.overview(list(COMPLIANCE_KINDS))
        out["kris"] = await kri_repo.overview(["compliance"])
    elif kind == "cto":
        out["gateway"] = await repo.gateway_overview(7)
        out["approvals"] = [a for a in await repo.pending_approvals_by_gate() if "technical" in (a["pending_gates"] or [])]
        out["actions"] = await repo.actions_overview()
        out["incidents"] = await incidents_repo.overview(list(TECHNICAL_KINDS))
        out["kris"] = await kri_repo.overview(["technical"])
        # tożsamości agentów (051): klucze do rotacji, wspólne, nieużywane, bez właściciela, wnioski o rozszerzenie
        from repositories import access_repository as access_repo
        from services import settings_service as _settings
        out["access"] = await access_repo.summary(_settings.get_int("access.key_max_age_days", 180))
        # odkrywanie (052): pokrycie odkrytych zasobów AI — tylko liczby
        from services import discovery as _discovery
        out["discovery"] = await _discovery.summary()
        # integracje (053): stan webhooków i konektora Sentinel
        from repositories import integrations_repository as integrations_repo
        stats = await integrations_repo.delivery_stats()
        sentinel = await integrations_repo.get_connector("sentinel")
        out["integrations"] = {**{k: int(stats[k] or 0) for k in stats.keys()},
                               "sentinel_enabled": bool(sentinel and sentinel["enabled"]),
                               "sentinel_error": bool(sentinel and sentinel["enabled"] and sentinel["last_error"])}
    elif kind == "ceo":
        out["approvals"] = [a for a in await repo.pending_approvals_by_gate() if "production" in (a["pending_gates"] or [])]
        out["risks"] = await repo.risks_overview()
        out["actions"] = await repo.actions_overview()
        out["obligations"] = await repo.obligations_overview()
        out["gateway"] = await repo.gateway_overview(30)
        out["decisions"] = await repo.decisions_recent(90)
        inc = await incidents_repo.overview()
        out["incidents"] = {**inc, "items": [i for i in inc["items"] if i["severity"] == "critical"]}
        kr = await kri_repo.overview()
        out["kris"] = {**kr, "items": [k for k in kr["items"] if k["last_status"] == "critical"]}
        # ład (047): pytania rady do zarządu, decyzje zarządu, zobowiązania, opinie niezależne
        out["governance"] = await _governance()
        # wartość biznesowa (054, CEO-01/03): portfel z rekomendacją; limity ryzyka wygrywają z wartością
        out["value"] = await value_svc.workspace_summary()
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
        # incydenty istotne (critical/major w kwartale) i naruszenia apetytu — tylko liczby
        out["incidents"] = {k: v for k, v in (await incidents_repo.overview()).items() if k != "items"}
        out["kris"] = {k: v for k, v in (await kri_repo.overview()).items() if k != "items"}
        # BOARD-01..07 (047): pytania rady z odpowiedziami, opinie niezależne, decyzje i zobowiązania, komitety z pakietami
        out["governance"] = await _governance(aggregates_only=True)
        out["value"] = await value_svc.workspace_summary(aggregates_only=True)   # tylko sumy, bez nazw systemów
    return out
