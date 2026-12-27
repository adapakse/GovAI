"""
Repozytorium incydentów (044) — JEDYNE miejsce z SQL dla tabel incidents i incident_events.
Kontekst organizacji (RLS). Numer incydentu (seq) nadawany w INSERT z maksimum w organizacji
(UNIQUE (tenant_id, seq) chroni przed duplikatem przy równoległym zapisie — wtedy wyjątek i ponowienie w serwisie).
"""
from __future__ import annotations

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


_COLS = """i.id, i.seq, i.title, i.description, i.severity, i.kind, i.status, i.system_id, s.name AS system_name,
           i.agent_id, a.name AS agent_name, a.status AS agent_status, i.source, i.source_ref, i.impact, i.affected_count,
           i.root_cause, i.detected_at, i.contained_at, i.closed_at, i.owner_user_id,
           COALESCE(o.full_name, o.email) AS owner_name, i.escalated_to, i.escalated_at, i.closure_note,
           i.closure_evidence_id, e.title AS closure_evidence_title, i.closed_by, i.contained_agent_id,
           i.created_by, COALESCE(c.full_name, c.email) AS created_by_name, i.created_at, i.updated_at,
           (SELECT COUNT(*) FROM remediation_actions ra WHERE ra.incident_id = i.id) AS actions_total,
           (SELECT COUNT(*) FROM remediation_actions ra WHERE ra.incident_id = i.id AND ra.status IN ('open', 'in_progress')) AS actions_open"""
_FROM = """FROM incidents i
           LEFT JOIN ai_systems s ON s.id = i.system_id
           LEFT JOIN agents a ON a.id = i.agent_id
           LEFT JOIN users o ON o.id = i.owner_user_id
           LEFT JOIN users c ON c.id = i.created_by
           LEFT JOIN evidence e ON e.id = i.closure_evidence_id"""


async def list_incidents(*, status: Optional[str] = None, severity: Optional[str] = None, kind: Optional[str] = None,
                         system_id: Optional[str] = None, open_only: bool = False, limit: int = 200) -> list:
    conds, params = ["1=1"], []
    if status:
        params.append(status); conds.append(f"i.status = ${len(params)}")
    if open_only:
        conds.append("i.status IN ('open', 'investigating', 'contained')")
    if severity:
        params.append(severity); conds.append(f"i.severity = ${len(params)}")
    if kind:
        params.append(kind); conds.append(f"i.kind = ${len(params)}")
    if system_id:
        params.append(system_id); conds.append(f"i.system_id = ${len(params)}::uuid")
    params.append(limit)
    return await get_pool().fetch(
        f"""SELECT {_COLS} {_FROM} WHERE {' AND '.join(conds)}
            ORDER BY (i.status IN ('open', 'investigating', 'contained')) DESC,
                     CASE i.severity WHEN 'critical' THEN 0 WHEN 'major' THEN 1 ELSE 2 END, i.detected_at DESC
            LIMIT ${len(params)}""", *params)


async def get_incident(incident_id: str):
    return await get_pool().fetchrow(f"SELECT {_COLS} {_FROM} WHERE i.id = $1", incident_id)


async def find_open_by_source(source: str, source_ref: str):
    return await get_pool().fetchrow(
        """SELECT id, seq, status FROM incidents
            WHERE source = $1 AND source_ref = $2 AND status IN ('open', 'investigating', 'contained') LIMIT 1""",
        source, source_ref)


async def insert_incident(values: dict[str, Any], created_by: Optional[str]) -> str:
    """seq = max + 1 w organizacji (RLS zawęża do organizacji)."""
    return str(await get_pool().fetchval(
        """INSERT INTO incidents (seq, title, description, severity, kind, system_id, agent_id, source, source_ref, impact,
                                  affected_count, root_cause, detected_at, owner_user_id, created_by)
           VALUES ((SELECT COALESCE(MAX(seq), 0) + 1 FROM incidents), $1, $2, $3, $4, $5::uuid, $6::uuid, $7, $8, $9, $10, $11,
                   COALESCE($12::timestamptz, NOW()), $13::uuid, $14::uuid)
           RETURNING id""",
        values["title"], values.get("description"), values["severity"], values.get("kind", "other"),
        values.get("system_id"), values.get("agent_id"), values.get("source", "manual"), values.get("source_ref"),
        values.get("impact"), values.get("affected_count"), values.get("root_cause"), values.get("detected_at"),
        values.get("owner_user_id"), created_by))


async def update_incident(incident_id: str, values: dict[str, Any]) -> None:
    allowed = ("title", "description", "severity", "kind", "system_id", "agent_id", "impact", "affected_count", "root_cause",
               "owner_user_id", "detected_at")
    sets, params = [], []
    for k in allowed:
        if k in values:
            params.append(values[k])
            cast = "::uuid" if k in ("system_id", "agent_id", "owner_user_id") else ("::timestamptz" if k == "detected_at" else "")
            sets.append(f"{k} = ${len(params)}{cast}")
    if not sets:
        return
    params.append(incident_id)
    await get_pool().execute(f"UPDATE incidents SET {', '.join(sets)}, updated_at = NOW() WHERE id = ${len(params)}", *params)


async def set_status(incident_id: str, status: str, *, closure_note: Optional[str] = None,
                     closure_evidence_id: Optional[str] = None, closed_by: Optional[str] = None) -> None:
    await get_pool().execute(
        """UPDATE incidents SET status = $2,
                  contained_at = CASE WHEN $2 = 'contained' AND contained_at IS NULL THEN NOW() ELSE contained_at END,
                  closed_at = CASE WHEN $2 IN ('closed', 'rejected') THEN NOW() ELSE NULL END,
                  closure_note = CASE WHEN $2 IN ('closed', 'rejected') THEN $3 ELSE closure_note END,
                  closure_evidence_id = CASE WHEN $2 = 'closed' THEN $4::uuid ELSE closure_evidence_id END,
                  closed_by = CASE WHEN $2 IN ('closed', 'rejected') THEN $5::uuid ELSE NULL END,
                  updated_at = NOW()
            WHERE id = $1""", incident_id, status, closure_note, closure_evidence_id, closed_by)


async def set_escalation(incident_id: str, target: str, user_id: str) -> None:
    await get_pool().execute(
        "UPDATE incidents SET escalated_to = $2, escalated_at = NOW(), escalated_by = $3, updated_at = NOW() WHERE id = $1",
        incident_id, target, user_id)


async def set_contained_agent(incident_id: str, agent_id: Optional[str]) -> None:
    await get_pool().execute(
        "UPDATE incidents SET contained_agent_id = $2::uuid, updated_at = NOW() WHERE id = $1", incident_id, agent_id)


async def insert_event(incident_id: str, kind: str, *, from_status: Optional[str] = None, to_status: Optional[str] = None,
                       note: Optional[str] = None, payload: Optional[dict[str, Any]] = None, user_id: Optional[str] = None,
                       user_name: Optional[str] = None) -> str:
    return str(await get_pool().fetchval(
        """INSERT INTO incident_events (incident_id, kind, from_status, to_status, note, payload, user_id, user_name)
           VALUES ($1, $2, $3, $4, $5, $6, $7::uuid, $8) RETURNING id""",
        incident_id, kind, from_status, to_status, note, payload or {}, user_id, user_name))


async def list_events(incident_id: str) -> list:
    return await get_pool().fetch(
        """SELECT id, kind, from_status, to_status, note, payload, user_id, user_name, created_at
             FROM incident_events WHERE incident_id = $1 ORDER BY created_at, id""", incident_id)


async def list_actions(incident_id: str) -> list:
    return await get_pool().fetch(
        """SELECT a.id, a.title, a.severity, a.status, a.due_date, a.system_id, s.name AS system_name,
                  COALESCE(u.full_name, u.email) AS owner_name
             FROM remediation_actions a JOIN ai_systems s ON s.id = a.system_id LEFT JOIN users u ON u.id = a.owner_user_id
            WHERE a.incident_id = $1 ORDER BY a.created_at""", incident_id)


async def insert_action(incident_id: str, system_id: str, values: dict[str, Any], created_by: str) -> str:
    return str(await get_pool().fetchval(
        """INSERT INTO remediation_actions (system_id, incident_id, title, description, severity, source, owner_user_id, due_date, created_by)
           VALUES ($1, $2, $3, $4, $5, 'incident', $6::uuid, $7, $8) RETURNING id""",
        system_id, incident_id, values["title"], values.get("description"), values.get("severity", "major"),
        values.get("owner_user_id"), values.get("due_date"), created_by))


async def evidence_exists(evidence_id: str, system_id: Optional[str]) -> bool:
    row = await get_pool().fetchrow("SELECT system_id FROM evidence WHERE id = $1 AND status = 'current'", evidence_id)
    if not row:
        return False
    return system_id is None or str(row["system_id"]) == str(system_id)


async def overview(kinds: Optional[list[str]] = None, days: int = 90) -> dict[str, Any]:
    """Blok widoku roli: otwarte wg wagi, krytyczne bez właściciela, średni czas zamknięcia, top 5 otwartych."""
    pool = get_pool()
    cond = "AND i.kind = ANY($2::text[])" if kinds else ""
    params: list[Any] = [days] + ([kinds] if kinds else [])
    row = await pool.fetchrow(
        f"""SELECT COUNT(*) FILTER (WHERE i.status IN ('open', 'investigating', 'contained')) AS open,
                   COUNT(*) FILTER (WHERE i.status IN ('open', 'investigating', 'contained') AND i.severity = 'critical') AS open_critical,
                   COUNT(*) FILTER (WHERE i.status IN ('open', 'investigating', 'contained') AND i.severity = 'major') AS open_major,
                   COUNT(*) FILTER (WHERE i.status IN ('open', 'investigating', 'contained') AND i.severity = 'critical' AND i.owner_user_id IS NULL) AS critical_unowned,
                   COUNT(*) FILTER (WHERE i.status = 'closed' AND i.closed_at > NOW() - ($1::int || ' days')::interval) AS closed_period,
                   COUNT(*) FILTER (WHERE i.severity IN ('critical', 'major') AND i.detected_at > NOW() - ($1::int || ' days')::interval) AS material_period,
                   COALESCE(AVG(EXTRACT(EPOCH FROM (i.closed_at - i.detected_at)) / 86400.0)
                            FILTER (WHERE i.status = 'closed' AND i.closed_at > NOW() - ($1::int || ' days')::interval), 0) AS avg_close_days,
                   COUNT(*) FILTER (WHERE i.escalated_to IS NOT NULL AND i.status IN ('open', 'investigating', 'contained')) AS escalated_open
              FROM incidents i WHERE 1=1 {cond}""", *params)
    top = await pool.fetch(
        f"""SELECT i.id, i.seq, i.title, i.severity, i.kind, i.status, i.detected_at, i.system_id, s.name AS system_name,
                   COALESCE(u.full_name, u.email) AS owner_name, i.escalated_to
              FROM incidents i LEFT JOIN ai_systems s ON s.id = i.system_id LEFT JOIN users u ON u.id = i.owner_user_id
             WHERE i.status IN ('open', 'investigating', 'contained') {cond.replace('$2', '$1') if kinds else ''}
             ORDER BY CASE i.severity WHEN 'critical' THEN 0 WHEN 'major' THEN 1 ELSE 2 END, i.detected_at DESC LIMIT 5""",
        *([kinds] if kinds else []))
    out = {k: (round(float(v), 1) if k == "avg_close_days" else int(v)) for k, v in dict(row).items()}
    out["days"] = days
    out["items"] = [_json_row(r) for r in top]
    return out
