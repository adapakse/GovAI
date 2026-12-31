"""
Repozytorium dziennika audytowego — JEDYNE miejsce z SQL dla tabeli audit_log.

Routery i serwisy nigdy nie składają zapytań samodzielnie; wołają te funkcje.
Wszystkie wartości przekazywane jako parametry pozycyjne ($n) — brak interpolacji.
Funkcje zwracają surowy wynik asyncpg (Record / list[Record]) — konwersję
na dict wykonuje router.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional


from database import get_pool


# PII bieżącej tury (metadata.pii_new, od 2026-12-08); starsze wpisy — liczba z całego żądania.
PII_NEW_COUNT_SQL = "COALESCE((metadata->'pii_new'->>'count')::int, pii_count)"


async def list_audit(
    days: int,
    limit: int,
    offset: int,
    agent_id: Optional[str] = None,
    event_type: Optional[str] = None,
    policy_result: Optional[str] = None,
    has_pii: Optional[str] = None,
    date_from: Optional[datetime] = None,
    date_to: Optional[datetime] = None,
    feature: Optional[str] = None,
    pii_category: Optional[str] = None,
    credential_id: Optional[str] = None,
):
    """Filtry: okres (date_from/date_to — dowolny zakres z godziną; bez nich ostatnie `days` dni), agent,
    zdarzenie, wynik, PII (true | false | new — PII w bieżącej wiadomości, bez historii rozmowy),
    funkcja (atrybucja), kategoria PII (w całym żądaniu)."""
    pool = get_pool()
    if date_from or date_to:
        conditions, params = [], []
        idx = 1
        if date_from:
            conditions.append(f"time >= ${idx}"); params.append(date_from); idx += 1
        if date_to:
            conditions.append(f"time < ${idx}"); params.append(date_to); idx += 1
    else:
        conditions = ["time > NOW() - ($1 || ' days')::INTERVAL"]
        params = [str(days)]
        idx = 2

    if agent_id:
        conditions.append(f"agent_id = ${idx}"); params.append(agent_id); idx += 1
    if event_type:
        conditions.append(f"event_type = ${idx}"); params.append(event_type); idx += 1
    if policy_result:
        conditions.append(f"policy_result = ${idx}::audit_result"); params.append(policy_result); idx += 1
    if has_pii == "true":
        conditions.append("pii_count > 0")
    elif has_pii == "false":
        conditions.append("pii_count = 0")
    elif has_pii == "new":
        conditions.append(f"{PII_NEW_COUNT_SQL} > 0")
    if feature:
        conditions.append(f"metadata->'attribution'->>'feature' = ${idx}"); params.append(feature); idx += 1
    if pii_category:
        conditions.append(f"${idx} = ANY(pii_categories)"); params.append(pii_category); idx += 1
    if credential_id:
        # tożsamość (051): poświadczenie, które wykonało wywołanie — id klucza z atrybucji bramki (E8.2)
        conditions.append(f"metadata->'attribution'->>'api_key_id' = ${idx}"); params.append(credential_id); idx += 1

    where = " AND ".join(conditions)
    return await pool.fetch(
        f"""SELECT time, id, agent_id, agent_name, task_id, call_id,
                   event_type, policy_result, policy_id,
                   pii_categories, pii_count,
                   input_hash, output_hash, model_used,
                   latency_ms, tokens_in, tokens_out, cost_eur, block_reason,
                   metadata
            FROM audit_log
            WHERE {where}
            ORDER BY time DESC
            LIMIT ${idx} OFFSET ${idx+1}""",
        *params, limit, offset,
    )


async def summary(days: int):
    pool = get_pool()
    return await pool.fetchrow(
        """SELECT
               COUNT(*)                                              AS total_calls,
               COUNT(DISTINCT agent_id)                             AS unique_agents,
               COUNT(*) FILTER (WHERE policy_result = 'blocked')    AS blocked,
               COUNT(*) FILTER (WHERE policy_result = 'oversight_required') AS oversight,
               COUNT(*) FILTER (WHERE pii_count > 0)                AS pii_detected,
               COALESCE(SUM(cost_eur), 0)                           AS total_cost_eur,
               ROUND(AVG(latency_ms))                               AS avg_latency_ms
           FROM audit_log
           WHERE time > NOW() - ($1 || ' days')::INTERVAL""",
        str(days),
    )


async def get_call(call_id: str):
    pool = get_pool()
    return await pool.fetchrow(
        "SELECT * FROM audit_log WHERE call_id = $1 ORDER BY time DESC LIMIT 1",
        call_id,
    )


async def filter_values(date_from: datetime, date_to: datetime) -> dict[str, list[str]]:
    """Wartości do filtrów Dziennika w okresie: funkcje (atrybucja) i kategorie PII."""
    pool = get_pool()
    features = await pool.fetch(
        """SELECT DISTINCT metadata->'attribution'->>'feature' AS v FROM audit_log
            WHERE time >= $1 AND time < $2 AND metadata->'attribution' ? 'feature'""", date_from, date_to)
    categories = await pool.fetch(
        """SELECT DISTINCT unnest(pii_categories) AS v FROM audit_log
            WHERE time >= $1 AND time < $2 AND pii_count > 0""", date_from, date_to)
    return {"features": sorted({r["v"] for r in features if r["v"]}),
            "pii_categories": sorted({r["v"] for r in categories if r["v"]})}


# ── Oś czasu wywołań (045, CTO-03) ───────────────────────────────────────────

_TRACE_COLS = """time, id, agent_id, agent_name, task_id, call_id, event_type, policy_result, policy_id,
                 pii_categories, pii_count, input_hash, output_hash, model_used, latency_ms, tokens_in, tokens_out,
                 cost_eur, block_reason, metadata, data_sensitivity, provider_id"""


async def trace_by_call(call_id: str):
    return await get_pool().fetch(f"SELECT {_TRACE_COLS} FROM audit_log WHERE call_id = $1 ORDER BY time", call_id)


async def trace_by_task(task_id: str, limit: int = 200):
    return await get_pool().fetch(f"SELECT {_TRACE_COLS} FROM audit_log WHERE task_id = $1 ORDER BY time LIMIT $2", task_id, limit)


async def oversight_for_task(task_id: str):
    return await get_pool().fetch(
        """SELECT id, agent_id, status::text AS status, decision_type, created_at, reviewed_at, reviewer_id, reviewer_decision
             FROM oversight_queue WHERE task_id = $1 ORDER BY created_at""", task_id)


async def provider_names(ids: list[str]) -> dict[str, str]:
    if not ids:
        return {}
    rows = await get_pool().fetch("SELECT id, name FROM providers WHERE id = ANY($1::uuid[])", ids)
    return {str(r["id"]): r["name"] for r in rows}


async def incidents_for_call(call_id: str):
    """Incydenty powiązane z wywołaniem (source_ref = call_id) — tylko gdy tabela incydentów istnieje (etap 2a)."""
    pool = get_pool()
    if await pool.fetchval("SELECT to_regclass('public.incidents')") is None:
        return []
    return await pool.fetch(
        "SELECT id, seq, title, severity, status FROM incidents WHERE source_ref = $1 ORDER BY created_at", call_id)
