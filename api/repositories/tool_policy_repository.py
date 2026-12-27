"""
Repozytorium uprawnień narzędzi agenta (050) — JEDYNE miejsce z SQL dla agent_tool_policies, tool_policy_changes
i kolumn agents.tool_policy_mode / tool_default / tool_rules. Kontekst organizacji (RLS).
"""
from __future__ import annotations

from typing import Any, Optional

from database import get_pool

_CHANGE_COLS = """c.id, c.agent_id, c.change, c.previous, c.note, c.status, c.requested_by, c.decided_by, c.decided_at,
                  c.decision_note, c.created_at, a.name AS agent_name,
                  COALESCE(ru.full_name, ru.email) AS requested_by_name, COALESCE(du.full_name, du.email) AS decided_by_name"""
_CHANGE_FROM = """FROM tool_policy_changes c JOIN agents a ON a.id = c.agent_id
                  LEFT JOIN users ru ON ru.id = c.requested_by LEFT JOIN users du ON du.id = c.decided_by"""


async def agent_state(agent_id: str):
    return await get_pool().fetchrow(
        "SELECT id, name, status, tool_policy_mode, tool_default, tool_rules, owner_user_id FROM agents WHERE id = $1", agent_id)


async def policies(agent_id: str):
    return await get_pool().fetch(
        """SELECT p.id, p.tool_name, p.access, p.decision, p.note, p.approved_at, COALESCE(u.full_name, u.email) AS approved_by_name
             FROM agent_tool_policies p LEFT JOIN users u ON u.id = p.approved_by
            WHERE p.agent_id = $1 ORDER BY p.tool_name""", agent_id)


async def changes(agent_id: Optional[str] = None, status: Optional[str] = None, limit: int = 50):
    where, args = [], []
    if agent_id:
        args.append(agent_id); where.append(f"c.agent_id = ${len(args)}")
    if status:
        args.append(status); where.append(f"c.status = ${len(args)}")
    args.append(limit)
    sql = f"SELECT {_CHANGE_COLS} {_CHANGE_FROM} {'WHERE ' + ' AND '.join(where) if where else ''} ORDER BY c.created_at DESC LIMIT ${len(args)}"
    return await get_pool().fetch(sql, *args)


async def get_change(change_id: str):
    return await get_pool().fetchrow(f"SELECT {_CHANGE_COLS} {_CHANGE_FROM} WHERE c.id = $1", change_id)


async def insert_change(agent_id: str, change: dict[str, Any], previous: dict[str, Any], note: Optional[str], user_id: str) -> str:
    return str(await get_pool().fetchval(
        """INSERT INTO tool_policy_changes (agent_id, change, previous, note, requested_by) VALUES ($1, $2, $3, $4, $5) RETURNING id""",
        agent_id, change, previous, note, user_id))


async def set_change_status(change_id: str, status: str, user_id: str, note: Optional[str]) -> None:
    await get_pool().execute(
        """UPDATE tool_policy_changes SET status = $2, decided_by = $3, decided_at = NOW(), decision_note = $4
            WHERE id = $1 AND status = 'pending'""", change_id, status, user_id, note)


async def apply_change(change_id: str, agent_id: str, change: dict[str, Any], user_id: str, note: Optional[str]) -> bool:
    """Wprowadza zatwierdzony wniosek w jednej transakcji: pozycje, tryb, migawka dla bramki, status wniosku."""
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            updated = await conn.execute(
                """UPDATE tool_policy_changes SET status = 'approved', decided_by = $2, decided_at = NOW(), decision_note = $3
                    WHERE id = $1 AND status = 'pending'""", change_id, user_id, note)
            if not updated.endswith(" 1"):
                return False
            for name in change.get("remove") or []:
                await conn.execute("DELETE FROM agent_tool_policies WHERE agent_id = $1 AND tool_name = $2", agent_id, name)
            for item in change.get("set") or []:
                await conn.execute(
                    """INSERT INTO agent_tool_policies (agent_id, tool_name, access, decision, note, approved_by, approved_at)
                       VALUES ($1, $2, $3, $4, $5, $6, NOW())
                       ON CONFLICT (tenant_id, agent_id, tool_name) DO UPDATE
                          SET access = EXCLUDED.access, decision = EXCLUDED.decision, note = EXCLUDED.note,
                              approved_by = EXCLUDED.approved_by, approved_at = NOW(), updated_at = NOW()""",
                    agent_id, item["tool_name"], item["access"], item["decision"], item.get("note"), user_id)
            if change.get("mode"):
                await conn.execute("UPDATE agents SET tool_policy_mode = $2, updated_at = NOW() WHERE id = $1", agent_id, change["mode"])
            if change.get("default"):
                await conn.execute("UPDATE agents SET tool_default = $2, updated_at = NOW() WHERE id = $1", agent_id, change["default"])
            await conn.execute(
                """UPDATE agents a SET tool_rules = COALESCE((
                       SELECT jsonb_object_agg(p.tool_name, jsonb_build_object('access', p.access, 'decision', p.decision))
                         FROM agent_tool_policies p WHERE p.agent_id = a.id), '{}'::jsonb), updated_at = NOW()
                    WHERE a.id = $1""", agent_id)
    return True


async def observed_tools(agent_id: str, days: int = 30):
    """Narzędzia z ruchu agenta (metadane audytu): deklaracje i wywołania modelu w oknie, ostatnie użycie."""
    return await get_pool().fetch(
        """WITH ev AS (
               SELECT l.time, d.name, 'declared' AS kind FROM audit_log l
                 CROSS JOIN LATERAL jsonb_array_elements_text(COALESCE(l.metadata -> 'tools_declared', '[]'::jsonb)) d(name)
                WHERE l.agent_id = $1 AND l.time > NOW() - make_interval(days => $2)
               UNION ALL
               SELECT l.time, c.name, 'called' FROM audit_log l
                 CROSS JOIN LATERAL jsonb_array_elements_text(COALESCE(l.metadata -> 'tool_calls', '[]'::jsonb)) c(name)
                WHERE l.agent_id = $1 AND l.time > NOW() - make_interval(days => $2))
           SELECT ev.name AS tool_name,
                  COUNT(*) FILTER (WHERE kind = 'declared') AS declared, COUNT(*) FILTER (WHERE kind = 'called') AS called,
                  MAX(ev.time) AS last_seen,
                  EXISTS (SELECT 1 FROM agent_tool_policies p WHERE p.agent_id = $1 AND p.tool_name = ev.name) AS in_policy
             FROM ev GROUP BY ev.name ORDER BY called DESC, declared DESC, ev.name LIMIT 200""", agent_id, days)


async def would_block(agent_id: str, days: int = 7):
    """Monitor: ile razy narzędzie zostałoby usunięte / zablokowane w trybie enforce (z metadanych wywołań)."""
    return await get_pool().fetch(
        """SELECT x.name AS tool_name, x.kind, COUNT(*) AS n, MAX(l.time) AS last_seen FROM audit_log l
             CROSS JOIN LATERAL (
                 SELECT n, 'would_block' FROM jsonb_array_elements_text(COALESCE(l.metadata -> 'tool_policy' -> 'would_block', '[]'::jsonb)) n
                 UNION ALL SELECT n, 'approval_required' FROM jsonb_array_elements_text(COALESCE(l.metadata -> 'tool_policy' -> 'approval_required', '[]'::jsonb)) n
                 UNION ALL SELECT n, 'call_not_allowed' FROM jsonb_array_elements_text(COALESCE(l.metadata -> 'calls_not_allowed', '[]'::jsonb)) n
                 UNION ALL SELECT n, 'removed' FROM jsonb_array_elements_text(COALESCE(l.metadata -> 'tool_policy' -> 'removed', '[]'::jsonb)) n
             ) x(name, kind)
            WHERE l.agent_id = $1 AND l.time > NOW() - make_interval(days => $2)
            GROUP BY x.name, x.kind ORDER BY n DESC LIMIT 200""", agent_id, days)


async def overview():
    pool = get_pool()
    modes = await pool.fetch(
        """SELECT tool_policy_mode AS mode, COUNT(*) AS n FROM agents WHERE status <> 'retired' GROUP BY 1""")
    agents = await pool.fetch(
        """SELECT a.id, a.name, a.status, a.tool_policy_mode, a.tool_default,
                  (SELECT COUNT(*) FROM agent_tool_policies p WHERE p.agent_id = a.id) AS policies,
                  (SELECT COUNT(*) FROM tool_policy_changes c WHERE c.agent_id = a.id AND c.status = 'pending') AS pending
             FROM agents a WHERE a.status <> 'retired' ORDER BY a.name LIMIT 500""")
    unreviewed = await unreviewed_tools(30)
    return modes, agents, unreviewed


async def unreviewed_tools(days: int = 7):
    """Narzędzia bez przeglądu: wywołane przez model w oknie, a nieobecne w polityce agenta (dostęp nieznany — mogą
    zapisywać/wykonywać), oraz pozycje write/execute z decyzją allow bez akceptacji (np. przeniesione z rejestracji)."""
    return await get_pool().fetch(
        """SELECT * FROM (
               SELECT DISTINCT ON (l.agent_id, c.name) l.agent_id, a.name AS agent_name, c.name AS tool_name,
                      'not_in_policy' AS reason, NULL::text AS access
                 FROM audit_log l JOIN agents a ON a.id = l.agent_id
                 CROSS JOIN LATERAL jsonb_array_elements_text(COALESCE(l.metadata -> 'tool_calls', '[]'::jsonb)) c(name)
                WHERE l.time > NOW() - make_interval(days => $1)
                  AND NOT EXISTS (SELECT 1 FROM agent_tool_policies p WHERE p.agent_id = l.agent_id AND p.tool_name = c.name)
               UNION ALL
               SELECT p.agent_id, a.name, p.tool_name, 'write_execute_unapproved', p.access
                 FROM agent_tool_policies p JOIN agents a ON a.id = p.agent_id
                WHERE p.access IN ('write', 'execute') AND p.decision = 'allow' AND p.approved_by IS NULL
           ) t ORDER BY agent_name, tool_name LIMIT 500""", days)


async def other_gateways_outdated(min_version: tuple[int, int, int]):
    rows = await get_pool().fetch("SELECT name, gateway_version FROM gateways WHERE revoked_at IS NULL AND status <> 'revoked'")
    out = []
    for r in rows:
        v = _parse(r["gateway_version"])
        if v is not None and v < min_version:
            out.append({"name": r["name"], "gateway_version": r["gateway_version"]})
    return out


def _parse(version: Optional[str]) -> Optional[tuple[int, int, int]]:
    import re
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", version or "")
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None
