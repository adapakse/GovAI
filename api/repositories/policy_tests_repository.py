"""
Repozytorium symulatora polityk (045) — JEDYNE miejsce z SQL dla tabel policy_test_cases i policy_simulations.
Kontekst organizacji (RLS).
"""
from __future__ import annotations

from typing import Any, Optional

from database import get_pool

_CASE_COLS = """c.id, c.agent_id, a.name AS agent_name, c.name, c.messages, c.model, c.expected, c.expected_pii,
                c.last_result, c.last_outcome, c.last_detail, c.last_run_at, c.created_by, c.created_at, c.updated_at"""
_FROM = "FROM policy_test_cases c JOIN agents a ON a.id = c.agent_id"


async def list_cases(agent_id: Optional[str] = None):
    pool = get_pool()
    if agent_id:
        return await pool.fetch(f"SELECT {_CASE_COLS} {_FROM} WHERE c.agent_id = $1 ORDER BY c.created_at", agent_id)
    return await pool.fetch(f"SELECT {_CASE_COLS} {_FROM} ORDER BY a.name, c.created_at")


async def get_case(case_id: str):
    return await get_pool().fetchrow(f"SELECT {_CASE_COLS} {_FROM} WHERE c.id = $1", case_id)


async def insert_case(agent_id: str, name: str, messages: list[dict[str, Any]], model: Optional[str], expected: str,
                      expected_pii: list[str], created_by: str) -> str:
    return str(await get_pool().fetchval(
        """INSERT INTO policy_test_cases (agent_id, name, messages, model, expected, expected_pii, created_by)
           VALUES ($1, $2, $3, $4, $5, $6, $7) RETURNING id""",
        agent_id, name, messages, model, expected, expected_pii, created_by))


async def update_case(case_id: str, *, name: Optional[str], messages: Optional[list], model: Any, expected: Optional[str],
                      expected_pii: Optional[list[str]]) -> bool:
    sets, params = [], []
    for col, val in (("name", name), ("messages", messages), ("expected", expected), ("expected_pii", expected_pii)):
        if val is not None:
            params.append(val); sets.append(f"{col} = ${len(params)}")
    if model is not None:
        params.append(model or None); sets.append(f"model = ${len(params)}")
    if not sets:
        return True
    params.append(case_id)
    r = await get_pool().execute(f"UPDATE policy_test_cases SET {', '.join(sets)}, updated_at = NOW() WHERE id = ${len(params)}", *params)
    return r.endswith("1")


async def delete_case(case_id: str) -> bool:
    r = await get_pool().execute("DELETE FROM policy_test_cases WHERE id = $1", case_id)
    return r.endswith("1")


async def record_result(case_id: str, result: str, outcome: Optional[str], detail: dict[str, Any]) -> None:
    await get_pool().execute(
        """UPDATE policy_test_cases SET last_result = $2, last_outcome = $3, last_detail = $4, last_run_at = NOW(),
                  updated_at = NOW() WHERE id = $1""", case_id, result, outcome, detail)


async def log_simulation(agent_id: Optional[str], user_id: Optional[str], kind: str, outcome: Optional[str],
                         overrides: list[str], summary: dict[str, Any]) -> None:
    await get_pool().execute(
        """INSERT INTO policy_simulations (agent_id, user_id, kind, outcome, overrides, summary)
           VALUES ($1, $2, $3, $4, $5, $6)""", agent_id, user_id, kind, outcome, overrides, summary)


async def list_simulations(limit: int = 50):
    return await get_pool().fetch(
        """SELECT s.id, s.agent_id, a.name AS agent_name, COALESCE(u.full_name, u.email) AS user_name, s.kind, s.outcome,
                  s.overrides, s.summary, s.created_at
             FROM policy_simulations s LEFT JOIN agents a ON a.id = s.agent_id LEFT JOIN users u ON u.id = s.user_id
            ORDER BY s.created_at DESC LIMIT $1""", limit)


async def upsert_notification(user_id: str, kind: str, object_type: Optional[str], object_id: Optional[str],
                              payload: dict[str, Any]) -> None:
    """Powiadomienie odnawialne: to samo (użytkownik, rodzaj, obiekt) wraca jako nieprzeczytane z nową treścią
    (inaczej niż powiadomienia o wydaniach, które są jednorazowe)."""
    await get_pool().execute(
        """INSERT INTO notifications (user_id, kind, object_type, object_id, payload) VALUES ($1, $2, $3, $4, $5)
           ON CONFLICT (tenant_id, user_id, kind, object_id) DO UPDATE
              SET payload = EXCLUDED.payload, read_at = NULL, created_at = NOW(), sent_email_at = NULL, email_error = NULL""",
        user_id, kind, object_type, object_id, payload)
