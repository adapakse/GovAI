"""
Repozytorium KRI (044) — JEDYNE miejsce z SQL dla kris, kri_values, kri_breaches oraz zapytań liczących
wartości wskaźników z audytu, rejestru i zadań. Kontekst organizacji (RLS).
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any, Optional

from database import get_pool

def _json_row(r) -> dict[str, Any]:
    """Wiersz gotowy do JSONB (migawki pakietów): UUID → str, daty → ISO, Decimal → float."""
    d = dict(r)
    for k, v in d.items():
        if hasattr(v, "isoformat"):
            d[k] = v.isoformat()
        elif hasattr(v, "hex") and not isinstance(v, (str, bytes)):
            d[k] = str(v)
        elif type(v).__name__ == "Decimal":
            d[k] = float(v)
    return d


_COLS = """k.id, k.code, k.name, k.category, k.scope, k.scope_id, k.time_window, k.direction, k.warn_threshold,
           k.critical_threshold, k.anomaly_factor, k.anomaly_windows, k.anomaly_enabled, k.auto_incident, k.enabled,
           k.is_default, k.owner_user_id, COALESCE(u.full_name, u.email) AS owner_name, k.last_value, k.last_status,
           k.last_computed_at, k.created_at,
           CASE k.scope WHEN 'system' THEN (SELECT name FROM ai_systems WHERE id = k.scope_id)
                        WHEN 'agent' THEN (SELECT name FROM agents WHERE id = k.scope_id) END AS scope_name,
           (SELECT COUNT(*) FROM kri_breaches b WHERE b.kri_id = k.id AND b.status IN ('open', 'acknowledged')) AS open_breaches"""
_FROM = "FROM kris k LEFT JOIN users u ON u.id = k.owner_user_id"

_WINDOW = {"1h": timedelta(hours=1), "24h": timedelta(hours=24), "7d": timedelta(days=7), "30d": timedelta(days=30)}


async def list_kris(category: Optional[str] = None, enabled_only: bool = False) -> list:
    conds, params = ["1=1"], []
    if category:
        params.append(category); conds.append(f"k.category = ${len(params)}")
    if enabled_only:
        conds.append("k.enabled")
    return await get_pool().fetch(
        f"SELECT {_COLS} {_FROM} WHERE {' AND '.join(conds)} ORDER BY k.category, k.name", *params)


async def get_kri(kri_id: str):
    return await get_pool().fetchrow(f"SELECT {_COLS} {_FROM} WHERE k.id = $1", kri_id)


async def count_kris() -> int:
    return int(await get_pool().fetchval("SELECT COUNT(*) FROM kris") or 0)


async def insert_kri(values: dict[str, Any], created_by: Optional[str], is_default: bool = False) -> str:
    return str(await get_pool().fetchval(
        """INSERT INTO kris (code, name, category, scope, scope_id, time_window, direction, warn_threshold, critical_threshold,
                             anomaly_factor, anomaly_windows, anomaly_enabled, auto_incident, enabled, is_default, owner_user_id, created_by)
           VALUES ($1, $2, $3, $4, $5::uuid, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16::uuid, $17::uuid) RETURNING id""",
        values["code"], values["name"], values["category"], values.get("scope", "tenant"), values.get("scope_id"),
        values.get("time_window", "24h"), values.get("direction", "above"), values.get("warn_threshold"),
        values.get("critical_threshold"), values.get("anomaly_factor", 3), values.get("anomaly_windows", 7),
        values.get("anomaly_enabled", True), values.get("auto_incident", False), values.get("enabled", True), is_default,
        values.get("owner_user_id"), created_by))


async def update_kri(kri_id: str, values: dict[str, Any]) -> None:
    allowed = ("name", "time_window", "direction", "warn_threshold", "critical_threshold", "anomaly_factor", "anomaly_windows",
               "anomaly_enabled", "auto_incident", "enabled", "owner_user_id", "scope", "scope_id")
    sets, params = [], []
    for k in allowed:
        if k in values:
            params.append(values[k])
            cast = "::uuid" if k in ("owner_user_id", "scope_id") else ""
            sets.append(f"{k} = ${len(params)}{cast}")
    if not sets:
        return
    params.append(kri_id)
    await get_pool().execute(f"UPDATE kris SET {', '.join(sets)}, updated_at = NOW() WHERE id = ${len(params)}", *params)


async def delete_kri(kri_id: str) -> bool:
    return (await get_pool().execute("DELETE FROM kris WHERE id = $1 AND NOT is_default", kri_id)) == "DELETE 1"


async def record_value(kri_id: str, value: float, status: str) -> None:
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("INSERT INTO kri_values (kri_id, value, status) VALUES ($1, $2, $3)", kri_id, value, status)
            await conn.execute(
                "UPDATE kris SET last_value = $2, last_status = $3, last_computed_at = NOW() WHERE id = $1", kri_id, value, status)


async def previous_values(kri_id: str, n: int) -> list[float]:
    rows = await get_pool().fetch(
        "SELECT value FROM kri_values WHERE kri_id = $1 ORDER BY computed_at DESC LIMIT $2", kri_id, n)
    return [float(r["value"]) for r in rows]


async def history(kri_id: str, limit: int = 60) -> list:
    return await get_pool().fetch(
        "SELECT computed_at, value, status FROM kri_values WHERE kri_id = $1 ORDER BY computed_at DESC LIMIT $2", kri_id, limit)


async def trend(kri_id: str, points: int = 7) -> list[dict[str, Any]]:
    rows = await get_pool().fetch(
        "SELECT computed_at, value, status FROM kri_values WHERE kri_id = $1 ORDER BY computed_at DESC LIMIT $2", kri_id, points)
    return [{"computed_at": r["computed_at"].isoformat(), "value": float(r["value"]), "status": r["status"]} for r in reversed(rows)]


# ── Naruszenia ──────────────────────────────────────────────────────────────

_BCOLS = """b.id, b.kri_id, k.code, k.name AS kri_name, k.category, k.scope, k.scope_id, b.kind, b.level, b.status, b.started_at,
            b.ended_at, b.peak_value, b.threshold, b.baseline, b.acknowledged_by, b.acknowledged_at, b.resolved_by, b.note,
            b.incident_id, (SELECT seq FROM incidents i WHERE i.id = b.incident_id) AS incident_seq"""


async def open_breach(kri_id: str, kind: str):
    return await get_pool().fetchrow(
        f"SELECT {_BCOLS} FROM kri_breaches b JOIN kris k ON k.id = b.kri_id WHERE b.kri_id = $1 AND b.kind = $2 AND b.status IN ('open', 'acknowledged')",
        kri_id, kind)


async def insert_breach(kri_id: str, kind: str, level: str, peak: float, threshold: Optional[float], baseline: Optional[float]) -> str:
    return str(await get_pool().fetchval(
        """INSERT INTO kri_breaches (kri_id, kind, level, peak_value, threshold, baseline) VALUES ($1, $2, $3, $4, $5, $6) RETURNING id""",
        kri_id, kind, level, peak, threshold, baseline))


async def bump_breach(breach_id: str, value: float, level: str) -> None:
    await get_pool().execute(
        """UPDATE kri_breaches SET peak_value = GREATEST(peak_value, $2),
                  level = CASE WHEN $3 = 'critical' THEN 'critical' ELSE level END
            WHERE id = $1""", breach_id, value, level)


async def end_breach(breach_id: str) -> None:
    await get_pool().execute(
        "UPDATE kri_breaches SET status = 'resolved', ended_at = COALESCE(ended_at, NOW()) WHERE id = $1 AND status <> 'resolved'", breach_id)


async def get_breach(breach_id: str):
    return await get_pool().fetchrow(f"SELECT {_BCOLS} FROM kri_breaches b JOIN kris k ON k.id = b.kri_id WHERE b.id = $1", breach_id)


async def list_breaches(status: Optional[str] = None, days: int = 30, kri_id: Optional[str] = None, limit: int = 200) -> list:
    conds, params = ["b.started_at > NOW() - ($1::int || ' days')::interval"], [days]
    if status == "open":
        conds.append("b.status IN ('open', 'acknowledged')")
    elif status:
        params.append(status); conds.append(f"b.status = ${len(params)}")
    if kri_id:
        params.append(kri_id); conds.append(f"b.kri_id = ${len(params)}::uuid")
    params.append(limit)
    return await get_pool().fetch(
        f"""SELECT {_BCOLS} FROM kri_breaches b JOIN kris k ON k.id = b.kri_id WHERE {' AND '.join(conds)}
            ORDER BY (b.status IN ('open', 'acknowledged')) DESC, b.level = 'critical' DESC, b.started_at DESC LIMIT ${len(params)}""",
        *params)


async def set_breach_status(breach_id: str, status: str, user_id: str, note: Optional[str]) -> None:
    await get_pool().execute(
        """UPDATE kri_breaches
              SET status = $2,
                  acknowledged_by = CASE WHEN $2 = 'acknowledged' THEN $3::uuid ELSE acknowledged_by END,
                  acknowledged_at = CASE WHEN $2 = 'acknowledged' THEN NOW() ELSE acknowledged_at END,
                  resolved_by = CASE WHEN $2 = 'resolved' THEN $3::uuid ELSE resolved_by END,
                  ended_at = CASE WHEN $2 = 'resolved' THEN COALESCE(ended_at, NOW()) ELSE ended_at END,
                  note = COALESCE($4, note)
            WHERE id = $1""", breach_id, status, user_id, note)


async def link_incident(breach_id: str, incident_id: str) -> None:
    await get_pool().execute("UPDATE kri_breaches SET incident_id = $2 WHERE id = $1", breach_id, incident_id)


async def overview(categories: Optional[list[str]] = None) -> dict[str, Any]:
    """Blok widoku roli: liczba KRI wg statusu, naruszenia otwarte, lista wskaźników poza normą."""
    pool = get_pool()
    cond = "AND k.category = ANY($1::text[])" if categories else ""
    params = [categories] if categories else []
    row = await pool.fetchrow(
        f"""SELECT COUNT(*) FILTER (WHERE k.enabled) AS enabled,
                   COUNT(*) FILTER (WHERE k.enabled AND k.last_status = 'critical') AS critical,
                   COUNT(*) FILTER (WHERE k.enabled AND k.last_status = 'warn') AS warn,
                   (SELECT COUNT(*) FROM kri_breaches b JOIN kris k2 ON k2.id = b.kri_id
                     WHERE b.status IN ('open', 'acknowledged') {cond.replace('k.', 'k2.')}) AS breaches_open,
                   (SELECT COUNT(*) FROM kri_breaches b JOIN kris k2 ON k2.id = b.kri_id
                     WHERE b.started_at > NOW() - INTERVAL '30 days' {cond.replace('k.', 'k2.')}) AS breaches_30d
              FROM kris k WHERE 1=1 {cond}""", *params)
    items = await pool.fetch(
        f"""SELECT {_COLS} {_FROM} WHERE k.enabled AND k.last_status IN ('warn', 'critical') {cond} ORDER BY k.last_status = 'critical' DESC, k.name LIMIT 10""",
        *params)
    return {**{k: int(v) for k, v in dict(row).items()}, "items": [_json_row(r) for r in items]}


# ── Liczenie wartości ────────────────────────────────────────────────────────

def _scope_sql(scope: str, param_idx: int) -> str:
    if scope == "agent":
        return f"AND l.agent_id = ${param_idx}::uuid"
    if scope == "system":
        return f"AND l.agent_id IN (SELECT id FROM agents WHERE ai_system_id = ${param_idx}::uuid)"
    return ""


async def compute(code: str, scope: str, scope_id: Optional[str], time_window: str) -> float:
    pool = get_pool()
    iv = _WINDOW.get(time_window, timedelta(hours=24))
    if code in ("blocked_ratio", "pii_detections", "cost_eur", "error_ratio"):
        scope_sql = _scope_sql(scope, 2) if scope != "tenant" else ""
        params: list[Any] = [iv] + ([scope_id] if scope != "tenant" else [])
        row = await pool.fetchrow(
            f"""SELECT COUNT(*) AS total,
                       COUNT(*) FILTER (WHERE l.policy_result = 'blocked') AS blocked,
                       COUNT(*) FILTER (WHERE l.event_type = 'llm_error' OR l.policy_result = 'error') AS errors,
                       COALESCE(SUM(l.pii_count), 0) AS pii, COALESCE(SUM(l.cost_eur), 0) AS cost
                  FROM audit_log l WHERE l.time > NOW() - $1::interval {scope_sql}""", *params)
        total = int(row["total"] or 0)
        if code == "blocked_ratio":
            return round(100.0 * int(row["blocked"]) / total, 2) if total else 0.0
        if code == "error_ratio":
            return round(100.0 * int(row["errors"]) / total, 2) if total else 0.0
        if code == "pii_detections":
            return float(row["pii"])
        return round(float(row["cost"]), 2)
    if code == "oversight_pending_age_h":
        scope_sql = ""
        params = []
        if scope == "agent":
            scope_sql, params = "AND agent_id = $1::uuid", [scope_id]
        elif scope == "system":
            scope_sql, params = "AND agent_id IN (SELECT id FROM agents WHERE ai_system_id = $1::uuid)", [scope_id]
        v = await pool.fetchval(
            f"SELECT MAX(EXTRACT(EPOCH FROM (NOW() - created_at)) / 3600.0) FROM oversight_queue WHERE status = 'pending' {scope_sql}", *params)
        return round(float(v or 0), 2)
    if code == "actions_overdue":
        scope_sql, params = ("AND system_id = $1::uuid", [scope_id]) if scope == "system" else ("", [])
        v = await pool.fetchval(
            f"SELECT COUNT(*) FROM remediation_actions WHERE status IN ('open', 'in_progress') AND due_date < CURRENT_DATE {scope_sql}", *params)
        return float(v or 0)
    if code == "commitments_overdue":
        v = await pool.fetchval(
            "SELECT COUNT(*) FROM commitments WHERE status IN ('open', 'in_progress') AND due_date < CURRENT_DATE")
        return float(v or 0)
    if code == "evidence_expired":
        scope_sql, params = ("AND system_id = $1::uuid", [scope_id]) if scope == "system" else ("", [])
        v = await pool.fetchval(
            f"SELECT COUNT(*) FROM evidence WHERE status = 'current' AND valid_until IS NOT NULL AND valid_until < CURRENT_DATE {scope_sql}", *params)
        return float(v or 0)
    if code == "providers_without_failover":
        # agenci bez planu awaryjnego: suma „uncovered” z ostatniego testu przełączenia każdego dostawcy (045)
        v = await pool.fetchval(
            """SELECT COALESCE(SUM(t.uncovered), 0) FROM (
                   SELECT DISTINCT ON (provider_id) uncovered FROM provider_failover_tests ORDER BY provider_id, run_at DESC) t""")
        return float(v or 0)
    if code == "keys_overdue_rotation":
        from services import settings_service
        v = await pool.fetchval(
            """SELECT COUNT(*) FROM api_keys WHERE active AND rotated_at IS NULL
                 AND created_at < NOW() - make_interval(days => $1)""", settings_service.get_int("access.key_max_age_days", 180))
        return float(v or 0)
    if code == "unmanaged_ai_resources":
        from repositories import discovery_repository
        return float(await discovery_repository.unmanaged_count())
    if code == "tools_unreviewed_write_execute":
        from repositories import tool_policy_repository
        rows = await tool_policy_repository.unreviewed_tools(max(1, iv.days or 1))
        return float(len(rows))
    if code == "high_risk_without_validation":
        # systemy wysokiego ryzyka w pilocie/produkcji z co najmniej jednym obowiązkiem bez walidacji albo niezadeklarowanym
        v = await pool.fetchval(
            """SELECT COUNT(*) FROM ai_systems s
                WHERE s.lifecycle_stage IN ('pilot', 'production')
                  AND EXISTS (SELECT 1 FROM agents a WHERE a.ai_system_id = s.id AND a.risk_level IN ('high', 'unacceptable'))
                  AND (EXISTS (SELECT 1 FROM system_obligations o WHERE o.system_id = s.id AND o.validation_status <> 'validated')
                       OR NOT EXISTS (SELECT 1 FROM system_obligations o WHERE o.system_id = s.id))""")
        return float(v or 0)
    return 0.0
