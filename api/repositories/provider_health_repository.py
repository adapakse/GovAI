"""
Repozytorium zdrowia dostawców (045) — JEDYNE miejsce z SQL dla provider_health_checks, provider_failover_tests
i kolumn próbkowania w providers. Kontekst organizacji (RLS) albo platformy (dostawcy platformy, tenant_id NULL).
"""
from __future__ import annotations

from typing import Any, Optional

from database import get_pool

_PROBE_COLS = """id, name, provider_type, base_url, api_key_env, api_key_encrypted, api_version, active, is_healthy,
                 health_probe_enabled, health_probe_interval_s, auto_health, consecutive_failures, consecutive_successes,
                 last_probe_at, last_probe_error, (tenant_id IS NULL) AS is_platform"""


async def providers_for_health(platform_only: bool = False):
    """Aktywni dostawcy do oceny: własne wiersze organizacji (kontekst organizacji) albo wiersze platformy."""
    where = "tenant_id IS NULL" if platform_only else "tenant_id IS NOT NULL"
    return await get_pool().fetch(f"SELECT {_PROBE_COLS} FROM providers WHERE active = true AND {where} ORDER BY priority")


async def provider_for_probe(provider_id: str):
    return await get_pool().fetchrow(f"SELECT {_PROBE_COLS} FROM providers WHERE id = $1", provider_id)


async def set_probe_settings(provider_id: str, *, enabled: Optional[bool], interval_s: Optional[int], auto_health: Optional[bool]):
    sets, params = [], []
    for col, val in (("health_probe_enabled", enabled), ("health_probe_interval_s", interval_s), ("auto_health", auto_health)):
        if val is not None:
            params.append(val); sets.append(f"{col} = ${len(params)}")
    if not sets:
        return None
    params.append(provider_id)
    return await get_pool().fetchrow(
        f"UPDATE providers SET {', '.join(sets)}, updated_at = NOW() WHERE id = ${len(params)} RETURNING id", *params)


async def insert_check(provider_id: str, source: str, ok: bool, latency_ms: Optional[int], status_code: Optional[int],
                       error: Optional[str], detail: dict[str, Any]) -> None:
    await get_pool().execute(
        """INSERT INTO provider_health_checks (provider_id, source, ok, latency_ms, status_code, error, detail)
           VALUES ($1, $2, $3, $4, $5, $6, $7)""", provider_id, source, ok, latency_ms, status_code, error, detail)


async def apply_probe(provider_id: str, ok: bool, latency_ms: Optional[int], error: Optional[str]):
    """Liczniki histerezy + znacznik czasu; zwraca stan po aktualizacji (bez zmiany is_healthy — decyduje serwis)."""
    return await get_pool().fetchrow(
        """UPDATE providers
              SET consecutive_failures  = CASE WHEN $2 THEN 0 ELSE consecutive_failures + 1 END,
                  consecutive_successes = CASE WHEN $2 THEN consecutive_successes + 1 ELSE 0 END,
                  last_probe_at = NOW(), last_probe_latency_ms = $3, last_probe_error = $4, updated_at = NOW()
            WHERE id = $1
        RETURNING id, name, is_healthy, auto_health, consecutive_failures, consecutive_successes""",
        provider_id, ok, latency_ms, error)


async def set_health(provider_id: str, healthy: bool) -> None:
    await get_pool().execute(
        "UPDATE providers SET is_healthy = $2, last_health_check_at = NOW(), updated_at = NOW() WHERE id = $1",
        provider_id, healthy)


async def traffic_window(provider_id: str, minutes: int = 15):
    """Wywołania dostawcy w oknie: łącznie i błędy dostawcy (llm_error) — ocena zdrowia z ruchu."""
    return await get_pool().fetchrow(
        """SELECT COUNT(*) AS total, COUNT(*) FILTER (WHERE event_type = 'llm_error') AS errors,
                  ROUND(AVG(latency_ms) FILTER (WHERE event_type = 'call_completed')) AS avg_latency_ms
             FROM audit_log WHERE provider_id = $1 AND time > NOW() - ($2 || ' minutes')::INTERVAL""",
        provider_id, str(minutes))


async def history(provider_id: str, limit: int = 50):
    return await get_pool().fetch(
        """SELECT id, checked_at, source, ok, latency_ms, status_code, error, detail
             FROM provider_health_checks WHERE provider_id = $1 ORDER BY checked_at DESC LIMIT $2""", provider_id, limit)


async def prune_history(keep_days: int = 30) -> None:
    await get_pool().execute("DELETE FROM provider_health_checks WHERE checked_at < NOW() - ($1 || ' days')::INTERVAL", str(keep_days))


async def agents_for_failover():
    return await get_pool().fetch(
        "SELECT id, name, model_id, allowed_models, failover_allowed FROM agents WHERE status = 'active' ORDER BY name")


async def insert_failover_test(provider_id: str, run_by: str, sensitivity: str, summary: dict[str, int], result: dict[str, Any]) -> str:
    return str(await get_pool().fetchval(
        """INSERT INTO provider_failover_tests (provider_id, run_by, sensitivity, covered, uncovered, unaffected, result)
           VALUES ($1, $2, $3, $4, $5, $6, $7) RETURNING id""",
        provider_id, run_by, sensitivity, summary.get("covered", 0), summary.get("uncovered", 0), summary.get("unaffected", 0), result))


async def last_failover_test(provider_id: str):
    return await get_pool().fetchrow(
        """SELECT f.id, f.run_at, f.sensitivity, f.covered, f.uncovered, f.unaffected, f.result,
                  COALESCE(u.full_name, u.email) AS run_by_name
             FROM provider_failover_tests f LEFT JOIN users u ON u.id = f.run_by
            WHERE f.provider_id = $1 ORDER BY f.run_at DESC LIMIT 1""", provider_id)


async def failover_overview():
    """Ostatni test per dostawca (do strony dostawców i KRI)."""
    return await get_pool().fetch(
        """SELECT DISTINCT ON (provider_id) provider_id, run_at, covered, uncovered, unaffected
             FROM provider_failover_tests ORDER BY provider_id, run_at DESC""")
