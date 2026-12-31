"""
Wartość biznesowa systemów AI (054; plan Ricardo CEO-02 uzasadnienie i walidacja, CEO-03 portfel, CEO-01 wskaźniki,
CEO-06 minimalnie — grupowanie po jednostkach organizacyjnych).

Zasady:
- szacunki (przypadek wartości) i wyniki rzeczywiste (kwartały) są osobno; oba walidują Finanse (value.validate),
  zawsze osoba inna niż składający — chyba że organizacja demo dopuszcza samoakceptację;
- koszt użycia modeli (audit_log.cost_eur, ostatnie 90 dni × 365/90, przeliczony kursem value.eur_rate) jest
  informacyjny: pokazany obok przypadku, nie zmienia zwalidowanych liczb;
- limity ryzyka wygrywają z wartością: ryzyko ≥ value.risk_score_limit, otwarty incydent krytyczny albo krytyczne
  naruszenie KRI systemu wykluczają rekomendację „accelerate” — system wysokiej wartości dostaje „control”.
  Odstępstwo od rekomendacji to decyzja zarządu w rejestrze decyzji (047), nie zmiana liczb.
"""
from __future__ import annotations

import re
from typing import Any, Optional

from repositories import value_repository as repo
from services import settings_service

BENEFIT_KINDS = ("cash_savings", "released_capacity", "additional_revenue", "avoided_losses")
COST_KINDS = ("licences", "development", "run_and_support", "staff", "infrastructure", "other")
RECURRENCES = ("one_off", "annual")
RECOMMENDATIONS = ("accelerate", "control", "reassess", "stop")
PERIOD_RE = re.compile(r"^\d{4}-Q[1-4]$")

# Odczyt wartości: kto zarządza, waliduje, decyduje o portfelu lub nadzoruje ryzyko (rada — tylko agregaty w swoim widoku)
READ_PERMISSIONS = frozenset({"value.manage", "value.validate", "decisions.record", "risk.accept", "risk.assess",
                              "internal_audit.read"})


class ValueError_(Exception):
    def __init__(self, key: str, status: int = 400):
        super().__init__(key)
        self.key, self.status = key, status


def can_read(permissions: frozenset[str] | set[str]) -> bool:
    return bool(READ_PERMISSIONS & set(permissions))


def currency() -> str:
    return (settings_service.get_str("value.currency", "EUR") or "EUR").upper()[:3]


def eur_rate() -> float:
    r = settings_service.get_number("value.eur_rate", 1.0)
    return r if r and r > 0 else 1.0


def _f(v: Any) -> float:
    return float(v or 0)


def case_metrics(horizon_years: int, benefits: list[dict[str, Any]], costs: list[dict[str, Any]]) -> dict[str, Any]:
    """Wskaźniki przypadku w walucie organizacji (rocznie). Koszt jednorazowy rozkładany na horyzont."""
    horizon = max(1, int(horizon_years or 1))
    annual_benefit = sum(_f(b["annual_amount"]) for b in benefits)
    recurring = sum(_f(c["amount"]) for c in costs if c["recurrence"] == "annual")
    one_off = sum(_f(c["amount"]) for c in costs if c["recurrence"] == "one_off")
    annual_cost = recurring + one_off / horizon
    net = annual_benefit - annual_cost
    roi = round(net / annual_cost * 100, 1) if annual_cost > 0 else None
    monthly_gain = (annual_benefit - recurring) / 12
    payback = round(one_off / monthly_gain, 1) if one_off > 0 and monthly_gain > 0 else (0.0 if one_off == 0 and monthly_gain > 0 else None)
    by_kind = {k: 0.0 for k in BENEFIT_KINDS}
    for b in benefits:
        by_kind[b["kind"]] = by_kind.get(b["kind"], 0.0) + _f(b["annual_amount"])
    return {"annual_benefit": round(annual_benefit, 2), "annual_recurring_cost": round(recurring, 2),
            "one_off_cost": round(one_off, 2), "annual_cost": round(annual_cost, 2), "annual_net": round(net, 2),
            "roi_pct": roi, "payback_months": payback, "benefit_by_kind": {k: round(v, 2) for k, v in by_kind.items()},
            "horizon_years": horizon, "horizon_net": round(net * horizon, 2)}


def model_usage(model_cost_eur_90d: float) -> dict[str, float]:
    annual_eur = model_cost_eur_90d * 365 / 90
    return {"cost_eur_90d": round(model_cost_eur_90d, 2), "annual_eur": round(annual_eur, 2),
            "annual": round(annual_eur * eur_rate(), 2)}


def classify(metrics: Optional[dict[str, Any]], signals: dict[str, int]) -> dict[str, Any]:
    """Pole macierzy portfela. Limity ryzyka wygrywają z wartością."""
    reasons: list[str] = []
    if signals.get("risks_over_limit"):
        reasons.append("risk_over_limit")
    if signals.get("critical_incidents"):
        reasons.append("critical_incident")
    if signals.get("critical_kri_breaches"):
        reasons.append("critical_kri")
    high_risk = bool(reasons)
    if metrics is None:
        reasons.append("no_validated_case")
        return {"value_level": "unknown", "risk_level": "high" if high_risk else "within_limits",
                "recommendation": "stop" if high_risk else "reassess", "risk_override": False, "reasons": reasons}
    threshold = settings_service.get_number("value.high_roi_pct", 100.0)
    roi = metrics.get("roi_pct")
    high_value = (roi is not None and roi >= threshold) or (roi is None and metrics["annual_net"] > 0)
    reasons.append("roi_above_threshold" if high_value else "roi_below_threshold")
    if high_value:
        rec = "control" if high_risk else "accelerate"
    else:
        rec = "stop" if high_risk else "reassess"
    return {"value_level": "high" if high_value else "low", "risk_level": "high" if high_risk else "within_limits",
            "recommendation": rec, "risk_override": high_value and high_risk, "reasons": reasons}


def _row(r: Any) -> dict[str, Any]:
    from repositories.governance_repository import json_row
    return json_row(r)


async def cases_with_lines(rows: list[Any]) -> list[dict[str, Any]]:
    cases = [_row(r) for r in rows]
    benefits, costs = await repo.case_lines([c["id"] for c in cases])
    for c in cases:
        c["benefits"] = [{k: (float(v) if k in ("annual_amount", "hours_per_year") and v is not None else v)
                          for k, v in dict(b).items() if k != "case_id"} for b in benefits if str(b["case_id"]) == c["id"]]
        c["costs"] = [{k: (float(v) if k == "amount" else v) for k, v in dict(x).items() if k != "case_id"}
                      for x in costs if str(x["case_id"]) == c["id"]]
        c["metrics"] = case_metrics(c["horizon_years"], c["benefits"], c["costs"])
    return cases


async def portfolio() -> dict[str, Any]:
    limit = int(settings_service.get_number("value.risk_score_limit", 15))
    rows = await repo.portfolio_rows(limit)
    validated_ids = [str(r["validated_case_id"]) for r in rows if r["validated_case_id"]]
    benefits, costs = await repo.case_lines(validated_ids)
    actuals = {str(a["system_id"]): a for a in await repo.validated_actuals_totals()}
    items: list[dict[str, Any]] = []
    for r in rows:
        sid = str(r["id"])
        metrics = None
        if r["validated_case_id"]:
            cid = str(r["validated_case_id"])
            metrics = case_metrics(r["horizon_years"],
                                   [dict(b) for b in benefits if str(b["case_id"]) == cid],
                                   [dict(c) for c in costs if str(c["case_id"]) == cid])
        signals = {k: int(r[k] or 0) for k in ("risks_over_limit", "critical_incidents", "critical_kri_breaches")}
        a = actuals.get(sid)
        items.append({
            "system_id": sid, "name": r["name"], "lifecycle_stage": r["lifecycle_stage"], "risk_tier": r["risk_level"],
            "org_unit_id": str(r["org_unit_id"]) if r["org_unit_id"] else None, "org_unit_name": r["org_unit_name"],
            "validated_version": r["validated_version"], "latest_version": r["latest_version"], "latest_status": r["latest_status"],
            "metrics": metrics, "max_risk_score": int(r["max_risk_score"] or 0), **signals,
            "model_usage": model_usage(_f(r["model_cost_eur_90d"])),
            "actuals": {"benefit": round(_f(a["benefit"]), 2), "cost": round(_f(a["cost"]), 2), "quarters": int(a["quarters"])} if a else None,
            "last_decision": {"id": str(r["last_decision_id"]), "seq": r["last_decision_seq"], "title": r["last_decision_title"]}
            if r["last_decision_id"] else None,
            **classify(metrics, signals),
        })
    return {"currency": currency(), "risk_score_limit": limit,
            "high_roi_pct": settings_service.get_number("value.high_roi_pct", 100.0),
            "items": items, "summary": summarize(items), "by_org_unit": by_org_unit(items)}


def summarize(items: list[dict[str, Any]]) -> dict[str, Any]:
    with_case = [i for i in items if i["metrics"]]
    rec = {k: 0 for k in RECOMMENDATIONS}
    for i in items:
        rec[i["recommendation"]] += 1
    return {
        "systems": len(items), "with_validated_case": len(with_case), "without_case": len(items) - len(with_case),
        "annual_benefit": round(sum(i["metrics"]["annual_benefit"] for i in with_case), 2),
        "annual_cost": round(sum(i["metrics"]["annual_cost"] for i in with_case), 2),
        "annual_net": round(sum(i["metrics"]["annual_net"] for i in with_case), 2),
        "model_usage_annual": round(sum(i["model_usage"]["annual"] for i in items), 2),
        "realised_benefit": round(sum((i["actuals"] or {}).get("benefit", 0) for i in items), 2),
        "realised_cost": round(sum((i["actuals"] or {}).get("cost", 0) for i in items), 2),
        "risk_overrides": sum(1 for i in items if i["risk_override"]),
        "by_recommendation": rec,
    }


def by_org_unit(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for i in items:
        key = i["org_unit_id"] or ""
        g = groups.setdefault(key, {"org_unit_id": i["org_unit_id"], "name": i["org_unit_name"], "systems": 0,
                                    "annual_benefit": 0.0, "annual_cost": 0.0, "annual_net": 0.0})
        g["systems"] += 1
        if i["metrics"]:
            for k in ("annual_benefit", "annual_cost", "annual_net"):
                g[k] = round(g[k] + i["metrics"][k], 2)
    return sorted(groups.values(), key=lambda g: (g["org_unit_id"] is None, -(g["annual_net"] or 0)))


async def workspace_summary(aggregates_only: bool = False) -> dict[str, Any]:
    """Wskaźniki wartości do widoków Zarządu (CEO-01) i Rady (tylko agregaty, bez nazw systemów)."""
    p = await portfolio()
    cases, actuals = await repo.pending_validations()
    out: dict[str, Any] = {"currency": p["currency"], **p["summary"],
                           "pending_validations": len(cases) + len(actuals)}
    if not aggregates_only:
        out["items"] = [{k: i[k] for k in ("system_id", "name", "recommendation", "risk_override", "value_level", "risk_level")}
                        | {"annual_net": (i["metrics"] or {}).get("annual_net"), "roi_pct": (i["metrics"] or {}).get("roi_pct")}
                        for i in p["items"]]
    return out
