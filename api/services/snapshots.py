"""
Migawki pakietów (039; plan Ricardo CRO-08, COMP-08, CEO-09, BOARD-07): zamrożony stan widoku roli z datą,
płaskie wskaźniki do porównań i różnica względem poprzedniej migawki tego samego rodzaju.

Kto zapisuje: każdy, kto otwiera dany widok — poza radą, której pakiet przygotowuje zarząd/compliance/CRO
(rada czyta, nie sporządza). Migawki są dopisywane; nie ma edycji ani usuwania (dowód „co wiedzieliśmy w dniu X”).
"""
from __future__ import annotations

from typing import Any, Optional

from services import workspaces

BOARD_PACK_AUTHORS = frozenset({"decisions.record", "compliance.validate", "risk.accept"})


def can_create(kind: str, permissions: frozenset[str] | set[str]) -> bool:
    if kind == "board":
        return bool(BOARD_PACK_AUTHORS & set(permissions))
    return workspaces.can_open(kind, permissions)


def kpis_from_payload(p: dict[str, Any]) -> dict[str, float]:
    """Płaskie wskaźniki liczbowe — tylko te, które dany widok zawiera."""
    k: dict[str, float] = {}
    sysm = p.get("systems") or {}
    if sysm:
        br, bs = sysm.get("by_risk") or {}, sysm.get("by_stage") or {}
        k["systems_total"] = sysm.get("total", 0)
        k["systems_high"] = (br.get("high") or 0) + (br.get("unacceptable") or 0)
        k["systems_production"] = bs.get("production") or 0
    r = p.get("risks")
    if r:
        k["risks_open"], k["risks_high"] = r.get("open", 0), r.get("high", 0)
    o = p.get("obligations")
    if o:
        k["obligations_declared"], k["obligations_validated"] = o.get("declared", 0), o.get("validated", 0)
        k["obligations_gaps"] = o.get("declared_gaps", 0)
    e = p.get("evidence")
    if e:
        k["evidence_current"], k["evidence_review"] = e.get("current", 0), e.get("awaiting_review", 0)
        k["evidence_expiring"] = (e.get("expiring") or 0) + (e.get("expired") or 0)
    a = p.get("actions")
    if a:
        k["actions_open"], k["actions_overdue"], k["actions_critical"] = a.get("open", 0), a.get("overdue", 0), a.get("critical_open", 0)
    if isinstance(p.get("approvals"), list):
        k["approvals_pending"] = len(p["approvals"])
    elif isinstance(p.get("approvals_pending"), int):
        k["approvals_pending"] = p["approvals_pending"]
    g = p.get("gateway")
    if g and g.get("calls"):
        c = g["calls"]
        k["calls_total"], k["calls_blocked"], k["calls_pii"] = c.get("total", 0), c.get("blocked", 0), c.get("pii_detected", 0)
        k["cost_eur"] = round(float(c.get("cost_eur") or 0), 2)
    if isinstance(p.get("decisions"), list):
        k["decisions"] = len(p["decisions"])
    v = p.get("value")
    if v:   # wartość biznesowa (054)
        k["value_annual_net"], k["value_realised_benefit"] = v.get("annual_net", 0), v.get("realised_benefit", 0)
        k["value_systems_without_case"], k["value_risk_overrides"] = v.get("without_case", 0), v.get("risk_overrides", 0)
    inc = p.get("incidents")
    if inc:
        k["incidents_open"], k["incidents_critical"] = inc.get("open", 0), inc.get("open_critical", 0)
        k["incidents_material"] = inc.get("material_period", 0)
    kr = p.get("kris")
    if kr:
        k["kri_breaches_open"], k["kri_critical"] = kr.get("breaches_open", 0), kr.get("critical", 0)
    acc = p.get("access")
    if isinstance(acc, dict):
        k["access_keys_overdue"], k["access_shared_keys"] = acc.get("keys_overdue_rotation", 0), acc.get("shared_keys", 0)
        k["access_keys_unused"], k["access_requests_pending"] = acc.get("keys_unused", 0), acc.get("requests_pending", 0)
    dis = p.get("discovery")
    if isinstance(dis, dict):
        cov = dis.get("coverage") or {}
        k["discovery_resources"], k["discovery_unmanaged"] = dis.get("resources", 0), cov.get("unmanaged", 0)
        k["discovery_monitored"] = cov.get("monitored", 0) + cov.get("controlled", 0)
        k["discovery_security_findings"] = dis.get("security_findings", 0)
    reg = p.get("regulatory")
    if isinstance(reg, dict):
        latest = reg.get("latest") or {}
        k["regulatory_systems_affected"] = latest.get("systems_affected", 0)
        k["regulatory_new_gaps"] = latest.get("new_gaps", 0)
        k["regulatory_revalidate"] = reg.get("needs_revalidation", 0)
    gov = p.get("governance")
    if isinstance(gov, dict):
        cs = gov.get("commitments_summary") or {}
        k["board_questions_open"] = gov.get("questions_open", 0)
        k["opinions_dissent"] = gov.get("opinions_dissent", 0)
        k["commitments_open"], k["commitments_overdue"] = cs.get("open", 0), cs.get("overdue", 0)
        k["governance_decisions"] = len(gov.get("decisions") or [])
    return k


def diff(current: dict[str, float], previous: Optional[dict[str, float]]) -> Optional[dict[str, dict[str, float]]]:
    if previous is None:
        return None
    out: dict[str, dict[str, float]] = {}
    for key, cur in current.items():
        prev = previous.get(key)
        if prev is None:
            continue
        out[key] = {"previous": prev, "current": cur, "delta": round(cur - prev, 2)}
    return out
