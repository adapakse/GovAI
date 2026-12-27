"""
Repozytorium migawek pakietów (039) — JEDYNE miejsce z SQL dla tabeli snapshots. Kontekst organizacji (RLS);
tabela jest dopisywana (brak UPDATE/DELETE dla roli aplikacji).
"""
from __future__ import annotations

from typing import Any, Optional

from database import get_pool

_COLS = """s.id, s.kind, s.title, s.period_days, s.kpis, s.diff, s.previous_id, s.created_at,
           COALESCE(u.full_name, u.email) AS created_by_name"""
_FROM = "FROM snapshots s LEFT JOIN users u ON u.id = s.created_by"


async def latest(kind: str):
    pool = get_pool()
    return await pool.fetchrow(f"SELECT {_COLS}, s.payload {_FROM} WHERE s.kind = $1 ORDER BY s.created_at DESC LIMIT 1", kind)


async def list_for_kind(kind: str, limit: int = 50):
    pool = get_pool()
    return await pool.fetch(f"SELECT {_COLS} {_FROM} WHERE s.kind = $1 ORDER BY s.created_at DESC LIMIT $2", kind, limit)


async def get(snapshot_id: str):
    pool = get_pool()
    return await pool.fetchrow(f"SELECT {_COLS}, s.payload {_FROM} WHERE s.id = $1", snapshot_id)


async def insert(kind: str, title: str, period_days: int, payload: dict[str, Any], kpis: dict[str, Any],
                 diff: Optional[dict[str, Any]], previous_id: Optional[str], created_by: str) -> str:
    pool = get_pool()
    return str(await pool.fetchval(
        """INSERT INTO snapshots (kind, title, period_days, payload, kpis, diff, previous_id, created_by)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8) RETURNING id""",
        kind, title, period_days, payload, kpis, diff, previous_id, created_by,
    ))
