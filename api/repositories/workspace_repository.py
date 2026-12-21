"""
Repozytorium widoków ról (krok 1g) — zapytania zbiorcze w kontekście organizacji (RLS). Każda funkcja zwraca
dict/list gotowy do serializacji; nic tu nie zapisuje.
"""
from __future__ import annotations

from typing import Any

from database import get_pool


def _rows(rows) -> list[dict]:
    out = []
    for r in rows:
        d = dict(r)
        for k, v in d.items():
            if hasattr(v, "isoformat"):
                d[k] = v.isoformat()
            elif hasattr(v, "hex") and not isinstance(v, (str, bytes)):
                d[k] = str(v)
        out.append(d)
    return out


async def systems_by_stage_and_risk() -> dict[str, Any]:
    pool = get_pool()
    rows = await pool.fetch(
        """SELECT s.lifecycle_stage, COALESCE(MAX(a.risk_level::text), 'none') AS risk_level, COUNT(DISTINCT s.id) AS n
           FROM ai_systems s LEFT JOIN agents a ON a.ai_system_id = s.id AND a.status <> 'retired'
           GROUP BY s.id, s.lifecycle_stage""",
    )
    by_stage: dict[str, int] = {}
    by_risk: dict[str, int] = {}
    for r in rows:
        by_stage[r["lifecycle_stage"]] = by_stage.get(r["lifecycle_stage"], 0) + 1
        by_risk[r["risk_level"]] = by_risk.get(r["risk_level"], 0) + 1
    total = await pool.fetchval("SELECT COUNT(*) FROM ai_systems")
    return {"total": int(total or 0), "by_stage": by_stage, "by_risk": by_risk}


async def pending_approvals_by_gate() -> list[dict]:
    """Oczekujące wnioski z nazwą systemu i bramkami, które jeszcze czekają."""
    pool = get_pool()
    rows = await pool.fetch(
        """SELECT r.id, r.system_id, s.name AS system_name, r.target_stage, r.risk_level, r.created_at,
                  (SELECT array_agg(g->>'gate') FROM jsonb_array_elements(r.gates) g WHERE g->>'status' = 'pending') AS pending_gates
           FROM approval_requests r JOIN ai_systems s ON s.id = r.system_id
           WHERE r.status = 'pending' ORDER BY r.created_at""",
    )
    return _rows(rows)


async def obligations_overview() -> dict[str, Any]:
    """Deklaracje i walidacje w całej organizacji + luki wg systemu (systemy wysokiego ryzyka pierwsze)."""
    pool = get_pool()
    totals = await pool.fetchrow(
        """SELECT COUNT(*) AS declared,
                  COUNT(*) FILTER (WHERE validation_status = 'validated') AS validated,
                  COUNT(*) FILTER (WHERE validation_status = 'pending') AS awaiting_validation,
                  COUNT(*) FILTER (WHERE validation_status = 'rejected') AS rejected,
                  COUNT(*) FILTER (WHERE declared_status IN ('no', 'partial')) AS declared_gaps
           FROM system_obligations""",
    )
    per_system = await pool.fetch(
        """WITH sys AS (
               SELECT s.id, s.name, s.lifecycle_stage, COALESCE(MAX(a.risk_level::text), 'minimal') AS risk_level
               FROM ai_systems s LEFT JOIN agents a ON a.ai_system_id = s.id AND a.status <> 'retired'
               GROUP BY s.id
           ), req AS (
               SELECT sys.id AS system_id, COUNT(r.id) AS required
               FROM sys JOIN ai_act_requirements r ON r.active AND r.risk_level::text = sys.risk_level
               GROUP BY sys.id
           )
           SELECT sys.id AS system_id, sys.name, sys.risk_level, sys.lifecycle_stage,
                  COALESCE(req.required, 0) AS required,
                  COUNT(o.id) AS declared,
                  COUNT(o.id) FILTER (WHERE o.validation_status = 'validated') AS validated,
                  COUNT(o.id) FILTER (WHERE o.declared_status IN ('no', 'partial')) AS declared_gaps
           FROM sys LEFT JOIN req ON req.system_id = sys.id
           LEFT JOIN system_obligations o ON o.system_id = sys.id
           GROUP BY sys.id, sys.name, sys.risk_level, sys.lifecycle_stage, req.required
           ORDER BY CASE sys.risk_level WHEN 'unacceptable' THEN 0 WHEN 'high' THEN 1 WHEN 'limited' THEN 2 ELSE 3 END, sys.name""",
    )
    return {**{k: int(v) for k, v in dict(totals).items()}, "systems": _rows(per_system)}


async def evidence_overview(days: int = 60) -> dict[str, Any]:
    pool = get_pool()
    row = await pool.fetchrow(
        """SELECT COUNT(*) FILTER (WHERE status = 'current') AS current,
                  COUNT(*) FILTER (WHERE status = 'current' AND review_status = 'pending') AS awaiting_review,
                  COUNT(*) FILTER (WHERE status = 'current' AND valid_until IS NOT NULL AND valid_until < CURRENT_DATE) AS expired,
                  COUNT(*) FILTER (WHERE status = 'current' AND valid_until IS NOT NULL
                                     AND valid_until >= CURRENT_DATE AND valid_until < CURRENT_DATE + $1::int) AS expiring
           FROM evidence""",
        days,
    )
    expiring = await pool.fetch(
        """SELECT e.id, e.title, e.valid_until, e.system_id, s.name AS system_name, e.review_status
           FROM evidence e JOIN ai_systems s ON s.id = e.system_id
           WHERE e.status = 'current' AND e.valid_until IS NOT NULL AND e.valid_until < CURRENT_DATE + $1::int
           ORDER BY e.valid_until LIMIT 20""",
        days,
    )
    return {**{k: int(v) for k, v in dict(row).items()}, "expiring_items": _rows(expiring)}


async def actions_overview() -> dict[str, Any]:
    pool = get_pool()
    row = await pool.fetchrow(
        """SELECT COUNT(*) FILTER (WHERE status IN ('open', 'in_progress')) AS open,
                  COUNT(*) FILTER (WHERE status IN ('open', 'in_progress') AND due_date < CURRENT_DATE) AS overdue,
                  COUNT(*) FILTER (WHERE status IN ('open', 'in_progress') AND severity = 'critical') AS critical_open,
                  COUNT(*) FILTER (WHERE status = 'done' AND closed_at > NOW() - INTERVAL '30 days') AS done_30d
           FROM remediation_actions""",
    )
    top = await pool.fetch(
        """SELECT a.id, a.title, a.severity, a.status, a.due_date, a.system_id, s.name AS system_name,
                  COALESCE(u.full_name, u.email) AS owner_name,
                  (a.due_date IS NOT NULL AND a.due_date < CURRENT_DATE) AS overdue
           FROM remediation_actions a JOIN ai_systems s ON s.id = a.system_id LEFT JOIN users u ON u.id = a.owner_user_id
           WHERE a.status IN ('open', 'in_progress')
           ORDER BY (a.due_date IS NOT NULL AND a.due_date < CURRENT_DATE) DESC,
                    CASE a.severity WHEN 'critical' THEN 0 WHEN 'major' THEN 1 ELSE 2 END, a.due_date NULLS LAST LIMIT 20""",
    )
    return {**{k: int(v) for k, v in dict(row).items()}, "items": _rows(top)}


async def risks_overview() -> dict[str, Any]:
    pool = get_pool()
    row = await pool.fetchrow(
        """SELECT COUNT(*) FILTER (WHERE status <> 'closed') AS open,
                  COUNT(*) FILTER (WHERE status <> 'closed' AND score >= 15) AS high,
                  COUNT(*) FILTER (WHERE status = 'accepted') AS accepted,
                  COUNT(*) FILTER (WHERE status <> 'closed' AND review_date IS NOT NULL AND review_date < CURRENT_DATE) AS review_overdue,
                  COALESCE(MAX(score) FILTER (WHERE status <> 'closed'), 0) AS max_score
           FROM risks""",
    )
    heat = await pool.fetch(
        "SELECT likelihood, impact, COUNT(*) AS n FROM risks WHERE status <> 'closed' GROUP BY likelihood, impact",
    )
    top = await pool.fetch(
        """SELECT k.id, k.title, k.category, k.likelihood, k.impact, k.score, k.treatment, k.status, k.review_date,
                  k.system_id, s.name AS system_name, COALESCE(u.full_name, u.email) AS owner_name
           FROM risks k JOIN ai_systems s ON s.id = k.system_id LEFT JOIN users u ON u.id = k.owner_user_id
           WHERE k.status <> 'closed' ORDER BY k.score DESC, k.created_at LIMIT 15""",
    )
    return {**{k: int(v) for k, v in dict(row).items()},
            "heatmap": [{"likelihood": r["likelihood"], "impact": r["impact"], "n": int(r["n"])} for r in heat],
            "items": _rows(top)}


async def gateway_overview(days: int = 7) -> dict[str, Any]:
    pool = get_pool()
    calls = await pool.fetchrow(
        """SELECT COUNT(*) AS total,
                  COUNT(*) FILTER (WHERE policy_result = 'blocked') AS blocked,
                  COUNT(*) FILTER (WHERE event_type = 'budget_exceeded') AS budget_blocked,
                  COUNT(*) FILTER (WHERE event_type = 'agent_not_approved') AS lifecycle_blocked,
                  COUNT(*) FILTER (WHERE event_type = 'llm_error') AS errors,
                  COALESCE(SUM(cost_eur), 0) AS cost_eur,
                  COALESCE(SUM(pii_count), 0) AS pii_detected
           FROM audit_log WHERE time > NOW() - ($1::int || ' days')::interval""",
        days,
    )
    gateways = await pool.fetch(
        """SELECT id, name, status, gateway_version, last_seen_at, outbox_pending,
                  (status = 'active' AND (last_seen_at IS NULL OR last_seen_at < NOW() - INTERVAL '15 minutes')) AS stale
           FROM gateways WHERE status <> 'revoked' ORDER BY name""",
    )
    agents = await pool.fetchrow(
        """SELECT COUNT(*) FILTER (WHERE status = 'active') AS active,
                  COUNT(*) FILTER (WHERE status = 'suspended') AS suspended,
                  COUNT(*) FILTER (WHERE status = 'quarantined') AS quarantined,
                  COUNT(*) FILTER (WHERE budget_enforcement = 'block') AS budget_block
           FROM agents WHERE status <> 'retired'""",
    )
    oversight = await pool.fetchval("SELECT COUNT(*) FROM oversight_queue WHERE status = 'pending'")
    c = dict(calls)
    return {
        "calls": {"total": int(c["total"]), "blocked": int(c["blocked"]), "budget_blocked": int(c["budget_blocked"]),
                  "lifecycle_blocked": int(c["lifecycle_blocked"]), "errors": int(c["errors"]),
                  "cost_eur": float(c["cost_eur"]), "pii_detected": int(c["pii_detected"]), "days": days},
        "gateways": _rows(gateways),
        "agents": {k: int(v) for k, v in dict(agents).items()},
        "oversight_pending": int(oversight or 0),
    }


async def decisions_recent(days: int = 90) -> list[dict]:
    """Rozstrzygnięte wnioski (zatwierdzone/odrzucone) z ostatniego okresu — historia decyzji dla zarządu i rady."""
    pool = get_pool()
    rows = await pool.fetch(
        """SELECT r.id, r.system_id, s.name AS system_name, r.target_stage, r.status, r.decided_at, r.risk_level
           FROM approval_requests r JOIN ai_systems s ON s.id = r.system_id
           WHERE r.status IN ('approved', 'rejected') AND r.decided_at > NOW() - ($1::int || ' days')::interval
           ORDER BY r.decided_at DESC LIMIT 20""",
        days,
    )
    return _rows(rows)


async def reviews_overdue() -> list[dict]:
    """Agenci z zaległym przeglądem rejestru (next_review_date w przeszłości)."""
    pool = get_pool()
    rows = await pool.fetch(
        """SELECT a.id, a.name, a.risk_level, a.next_review_date, a.ai_system_id AS system_id
           FROM agents a WHERE a.status <> 'retired' AND a.next_review_date IS NOT NULL AND a.next_review_date < CURRENT_DATE
           ORDER BY a.next_review_date LIMIT 20""",
    )
    return _rows(rows)
