"""
Budżety agentów i statystyki wykorzystania (koszty, wywołania, tokeny) — jedyne miejsce SQL dla:
- ekranu „Wykorzystanie” (routers/usage.py), w kontekście organizacji (tenant_db, RLS),
- pętli powiadomień o budżecie (services/budget_alerts.py): lista organizacji w platform_db, reszta w tenant_db,
- heartbeatu Local Gateway (agenci zablokowani budżetem — routers/edge.py).
Miesiąc budżetowy = miesiąc kalendarzowy UTC. Koszt = SUM(audit_log.cost_eur) — wywołania bramki hostowanej
i zdarzenia importowane z bramek lokalnych liczą się razem.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from database import get_pool

MONTH_START_SQL = "date_trunc('month', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'"

# Filtry wspólne dla zapytań statystyk: okres [from, to), opcjonalnie agent, funkcja, klient (atrybucja).
_FILTERS = """time >= $1 AND time < $2
              AND ($3::uuid IS NULL OR agent_id = $3::uuid)
              AND ($4::text IS NULL OR metadata->'attribution'->>'feature' = $4::text)
              AND ($5::text IS NULL OR metadata->'attribution'->>'client' = $5::text)"""


def _args(start: datetime, end: datetime, agent_id: Optional[str], feature: Optional[str],
          client: Optional[str]) -> list[Any]:
    return [start, end, agent_id, feature, client]


# ── Budżety (kontekst organizacji) ────────────────────────────────────────────

async def agents_budget_rows() -> list:
    """Agenci organizacji (bez wycofanych) z polami budżetu i wydatkiem w bieżącym miesiącu."""
    pool = get_pool()
    return await pool.fetch(f"""
        SELECT a.id, a.name, a.status::text AS status, a.risk_level::text AS risk_level,
               COALESCE(a.monthly_budget_eur, 0)::float AS monthly_budget_eur,
               COALESCE(a.cost_alert_threshold_eur, 0)::float AS cost_alert_threshold_eur,
               a.budget_enforcement, a.budget_notify_emails, a.owner_email, a.technical_contact_email,
               COALESCE(s.spend, 0)::float AS month_spend_eur,
               COALESCE(s.calls, 0) AS month_calls,
               COALESCE(s.blocked, 0) AS month_budget_blocked
          FROM agents a
          LEFT JOIN (
              SELECT agent_id,
                     SUM(cost_eur) AS spend,
                     COUNT(*) FILTER (WHERE event_type = 'call_completed') AS calls,
                     COUNT(*) FILTER (WHERE event_type = 'budget_exceeded') AS blocked
                FROM audit_log
               WHERE time >= {MONTH_START_SQL}
               GROUP BY agent_id
          ) s ON s.agent_id = a.id
         WHERE a.status <> 'retired'
         ORDER BY a.name""")


async def budget_blocked_agent_ids() -> list[str]:
    """Agenci w trybie block, których wydatek w bieżącym miesiącu osiągnął budżet (dla Local Gateway)."""
    pool = get_pool()
    rows = await pool.fetch(f"""
        SELECT a.id
          FROM agents a
          JOIN (SELECT agent_id, SUM(cost_eur) AS spend FROM audit_log
                 WHERE time >= {MONTH_START_SQL} GROUP BY agent_id) s ON s.agent_id = a.id
         WHERE a.budget_enforcement = 'block' AND COALESCE(a.monthly_budget_eur, 0) > 0
           AND s.spend >= a.monthly_budget_eur""")
    return [str(r["id"]) for r in rows]


async def admin_recipients() -> list:
    """Administratorzy organizacji (partner, it_admin), aktywni — e-mail i język."""
    pool = get_pool()
    return await pool.fetch(
        """SELECT email, locale FROM users
            WHERE role::text IN ('partner', 'it_admin') AND status::text = 'active' AND NOT is_super_admin""")


async def user_locales(emails: list[str]) -> dict[str, Optional[str]]:
    """Język użytkowników organizacji po e-mailu (odbiorcy spoza listy użytkowników → domyślny)."""
    if not emails:
        return {}
    pool = get_pool()
    rows = await pool.fetch("SELECT lower(email) AS email, locale FROM users WHERE lower(email) = ANY($1::text[])",
                            [e.lower() for e in emails])
    return {r["email"]: r["locale"] for r in rows}


async def insert_alert(agent_id: str, period: str, level: str, spend: float, budget: float,
                       threshold: Optional[float], enforcement: str) -> Optional[int]:
    """Zapis powiadomienia; None, gdy dla (agent, miesiąc, poziom) już było (UNIQUE)."""
    pool = get_pool()
    return await pool.fetchval(
        """INSERT INTO budget_alerts (agent_id, period, level, spend_eur, budget_eur, threshold_eur, enforcement)
           VALUES ($1, $2, $3, $4, $5, $6, $7)
           ON CONFLICT (tenant_id, agent_id, period, level) DO NOTHING
           RETURNING id""",
        agent_id, period, level, spend, budget, threshold, enforcement)


async def update_alert_delivery(alert_id: int, delivery: str, recipients: list[str], error: Optional[str]) -> None:
    pool = get_pool()
    await pool.execute(
        "UPDATE budget_alerts SET delivery = $2, recipients = $3::text[], error = $4 WHERE id = $1",
        alert_id, delivery, recipients, error)


async def list_alerts(start: datetime, end: datetime, agent_id: Optional[str], limit: int = 200) -> list:
    pool = get_pool()
    return await pool.fetch(
        """SELECT b.id, b.agent_id, a.name AS agent_name, b.period, b.level, b.spend_eur::float AS spend_eur,
                  b.budget_eur::float AS budget_eur, b.threshold_eur::float AS threshold_eur, b.enforcement,
                  b.recipients, b.delivery, b.created_at
             FROM budget_alerts b JOIN agents a ON a.id = b.agent_id
            WHERE b.created_at >= $1 AND b.created_at < $2 AND ($3::uuid IS NULL OR b.agent_id = $3::uuid)
            ORDER BY b.created_at DESC LIMIT $4""",
        start, end, agent_id, limit)


# ── Lista organizacji do pętli powiadomień (platform_db) ─────────────────────

async def tenants_with_budgets() -> list:
    pool = get_pool()
    return await pool.fetch(
        """SELECT DISTINCT t.id, t.slug
             FROM agents a JOIN tenants t ON t.id = a.tenant_id
            WHERE COALESCE(a.monthly_budget_eur, 0) > 0 AND a.budget_enforcement <> 'off'
              AND a.status <> 'retired' AND t.status = 'active' AND t.deleted_at IS NULL""")


# ── Statystyki wykorzystania (kontekst organizacji) ──────────────────────────

async def usage_totals(start, end, agent_id=None, feature=None, client=None):
    pool = get_pool()
    return await pool.fetchrow(f"""
        SELECT COALESCE(SUM(cost_eur), 0)::float AS cost_eur,
               COUNT(*) FILTER (WHERE event_type = 'call_completed') AS calls,
               COALESCE(SUM(tokens_in), 0) AS tokens_in,
               COALESCE(SUM(tokens_out), 0) AS tokens_out,
               COUNT(*) FILTER (WHERE policy_result = 'blocked') AS blocked,
               COUNT(*) FILTER (WHERE event_type = 'budget_exceeded') AS budget_blocked,
               COUNT(*) FILTER (WHERE event_type IN ('llm_error', 'no_eligible_provider')) AS errors,
               COALESCE(AVG(latency_ms) FILTER (WHERE event_type = 'call_completed'), 0)::float AS avg_latency_ms
          FROM audit_log WHERE {_FILTERS}""", *_args(start, end, agent_id, feature, client))


async def usage_timeseries(start, end, bucket: str, agent_id=None, feature=None, client=None):
    pool = get_pool()
    return await pool.fetch(f"""
        SELECT date_trunc('{bucket}', time AT TIME ZONE 'UTC') AS bucket,
               COALESCE(SUM(cost_eur), 0)::float AS cost_eur,
               COUNT(*) FILTER (WHERE event_type = 'call_completed') AS calls,
               COUNT(*) FILTER (WHERE policy_result = 'blocked') AS blocked
          FROM audit_log WHERE {_FILTERS}
         GROUP BY 1 ORDER BY 1""", *_args(start, end, agent_id, feature, client))


async def usage_timeseries_by_agent(start, end, bucket: str, agent_id=None, feature=None, client=None):
    """Seria czasowa w podziale na agenta (wykres warstwowy). agent_id NULL = zdarzenia bez agenta."""
    pool = get_pool()
    return await pool.fetch(f"""
        SELECT date_trunc('{bucket}', time AT TIME ZONE 'UTC') AS bucket,
               agent_id::text AS agent_id,
               COALESCE(SUM(cost_eur), 0)::float AS cost_eur,
               COUNT(*) FILTER (WHERE event_type = 'call_completed') AS calls
          FROM audit_log WHERE {_FILTERS}
         GROUP BY 1, 2 ORDER BY 1""", *_args(start, end, agent_id, feature, client))


_DIMENSIONS = {
    "agent": "agent_id::text",
    "feature": "COALESCE(metadata->'attribution'->>'feature', '')",
    "client": "COALESCE(metadata->'attribution'->>'client', '')",
    "model": "COALESCE(model_used, '')",
}


async def usage_breakdown(dimension: str, start, end, agent_id=None, feature=None, client=None, limit: int = 50):
    expr = _DIMENSIONS[dimension]
    pool = get_pool()
    return await pool.fetch(f"""
        SELECT {expr} AS key,
               COALESCE(SUM(cost_eur), 0)::float AS cost_eur,
               COUNT(*) FILTER (WHERE event_type = 'call_completed') AS calls,
               COALESCE(SUM(tokens_in), 0) AS tokens_in,
               COALESCE(SUM(tokens_out), 0) AS tokens_out,
               COUNT(*) FILTER (WHERE policy_result = 'blocked') AS blocked
          FROM audit_log WHERE {_FILTERS}
         GROUP BY 1 ORDER BY 2 DESC, 3 DESC LIMIT {int(limit)}""", *_args(start, end, agent_id, feature, client))


async def agent_names() -> dict[str, str]:
    pool = get_pool()
    rows = await pool.fetch("SELECT id::text AS id, name FROM agents")
    return {r["id"]: r["name"] for r in rows}


async def agent_filter_options(start, end) -> list:
    """Agenci do filtra: aktywni w rejestrze oraz wycofani, którzy mają zdarzenia w okresie."""
    pool = get_pool()
    return await pool.fetch(
        """SELECT a.id::text AS id, a.name, a.status::text AS status
             FROM agents a
            WHERE a.status <> 'retired'
               OR EXISTS (SELECT 1 FROM audit_log l
                           WHERE l.agent_id = a.id AND l.time >= $1 AND l.time < $2)
            ORDER BY lower(a.name), a.created_at""", start, end)


async def filter_values(start, end) -> dict[str, list[str]]:
    """Wartości do filtrów funkcji i klienta (z atrybucji) w okresie."""
    pool = get_pool()
    rows = await pool.fetch("""
        SELECT DISTINCT metadata->'attribution'->>'feature' AS feature, metadata->'attribution'->>'client' AS client
          FROM audit_log WHERE time >= $1 AND time < $2 AND metadata ? 'attribution'""", start, end)
    return {"features": sorted({r["feature"] for r in rows if r["feature"]}),
            "clients": sorted({r["client"] for r in rows if r["client"]})}
