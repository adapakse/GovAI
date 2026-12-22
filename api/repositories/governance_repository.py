"""
Repozytorium ładu (047) — JEDYNE miejsce z SQL dla tabel threads, thread_posts, decisions, commitments i committees.
Kontekst organizacji (RLS). Posty i decyzje są tylko dopisywane (REVOKE / trigger w bazie); numer decyzji (seq)
nadawany w INSERT z maksimum w organizacji, UNIQUE (tenant_id, seq) chroni przed duplikatem.
"""
from __future__ import annotations

from datetime import date
from typing import Any, Optional

from database import get_pool


def json_row(r) -> dict[str, Any]:
    """Wiersz gotowy do JSON/JSONB: UUID → str, daty → ISO, Decimal → float."""
    d = dict(r)
    for k, v in d.items():
        if hasattr(v, "isoformat"):
            d[k] = v.isoformat()
        elif hasattr(v, "hex") and not isinstance(v, (str, bytes)):
            d[k] = str(v)
        elif type(v).__name__ == "Decimal":
            d[k] = float(v)
        elif isinstance(v, list):
            d[k] = [str(x) if hasattr(x, "hex") and not isinstance(x, (str, bytes)) else x for x in v]
    return d


# ── Obiekty, przy których wiszą wątki ──────────────────────────────────────────────────────────────────────────

# typ obiektu → (tabela, kolumna systemu albo None, czy obiekt sam jest systemem)
OBJECT_TABLES: dict[str, tuple[str, Optional[str]]] = {
    "ai_system": ("ai_systems", "id"),
    "risk": ("risks", "system_id"),
    "incident": ("incidents", "system_id"),
    "obligation": ("system_obligations", "system_id"),
    "evidence": ("evidence", "system_id"),
    "lifecycle_request": ("approval_requests", "system_id"),
    "snapshot": ("snapshots", None),
    "kri_breach": ("kri_breaches", None),
    "remediation_action": ("remediation_actions", "system_id"),
    "decision": ("decisions", "system_id"),
    "committee": ("committees", None),
}


async def object_system(object_type: str, object_id: str) -> tuple[bool, Optional[str]]:
    """(czy obiekt istnieje w organizacji, system którego dotyczy). RLS ogranicza do organizacji użytkownika."""
    table, sys_col = OBJECT_TABLES[object_type]
    col = sys_col or "NULL::uuid"
    row = await get_pool().fetchrow(f"SELECT {col} AS system_id FROM {table} WHERE id = $1::uuid", object_id)
    if row is None:
        return False, None
    return True, (str(row["system_id"]) if row["system_id"] else None)


# ── Wątki ──────────────────────────────────────────────────────────────────────────────────────────────────────

_THREAD_COLS = """t.id, t.object_type, t.object_id, t.system_id, s.name AS system_name, t.kind, t.is_board_question, t.stance,
                  t.title, t.status, t.addressed_to, t.addressed_user_id, COALESCE(au.full_name, au.email) AS addressed_user_name,
                  t.addressed_committee_id, c.name AS addressed_committee_name, t.due_date, t.created_by, t.created_by_name,
                  t.created_at, t.closed_by, t.closed_at, t.updated_at,
                  (SELECT COUNT(*) FROM thread_posts p WHERE p.thread_id = t.id) AS posts_count,
                  (SELECT p.body FROM thread_posts p WHERE p.thread_id = t.id ORDER BY p.created_at LIMIT 1) AS first_body,
                  (SELECT p.body FROM thread_posts p WHERE p.thread_id = t.id AND p.author_id IS DISTINCT FROM t.created_by
                    ORDER BY p.created_at DESC LIMIT 1) AS last_answer,
                  (SELECT p.author_name FROM thread_posts p WHERE p.thread_id = t.id AND p.author_id IS DISTINCT FROM t.created_by
                    ORDER BY p.created_at DESC LIMIT 1) AS last_answer_by,
                  (t.status <> 'closed' AND t.due_date IS NOT NULL AND t.due_date < CURRENT_DATE) AS overdue"""
_THREAD_FROM = """FROM threads t
                  LEFT JOIN ai_systems s ON s.id = t.system_id
                  LEFT JOIN users au ON au.id = t.addressed_user_id
                  LEFT JOIN committees c ON c.id = t.addressed_committee_id"""


async def insert_thread(v: dict[str, Any]) -> str:
    return str(await get_pool().fetchval(
        """INSERT INTO threads (object_type, object_id, system_id, kind, is_board_question, stance, title, addressed_to,
                                addressed_user_id, addressed_committee_id, due_date, created_by, created_by_name)
           VALUES ($1, $2::uuid, $3::uuid, $4, $5, $6, $7, $8, $9::uuid, $10::uuid, $11, $12::uuid, $13) RETURNING id""",
        v["object_type"], v["object_id"], v.get("system_id"), v["kind"], v.get("is_board_question", False), v.get("stance"),
        v["title"], v.get("addressed_to"), v.get("addressed_user_id"), v.get("addressed_committee_id"), v.get("due_date"),
        v["created_by"], v.get("created_by_name")))


async def insert_post(thread_id: str, author_id: str, author_name: str, role_snapshot: Optional[str], body: str) -> str:
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            pid = await conn.fetchval(
                """INSERT INTO thread_posts (thread_id, author_id, author_name, author_role_snapshot, body)
                   VALUES ($1::uuid, $2::uuid, $3, $4, $5) RETURNING id""",
                thread_id, author_id, author_name, role_snapshot, body)
            await conn.execute("UPDATE threads SET updated_at = NOW() WHERE id = $1::uuid", thread_id)
            return str(pid)


async def set_thread_status(thread_id: str, status: str, user_id: Optional[str] = None) -> None:
    if status == "closed":
        await get_pool().execute(
            "UPDATE threads SET status = 'closed', closed_by = $2::uuid, closed_at = NOW(), updated_at = NOW() WHERE id = $1::uuid",
            thread_id, user_id)
    else:
        await get_pool().execute("UPDATE threads SET status = $2, updated_at = NOW() WHERE id = $1::uuid", thread_id, status)


async def get_thread(thread_id: str):
    return await get_pool().fetchrow(f"SELECT {_THREAD_COLS} {_THREAD_FROM} WHERE t.id = $1::uuid", thread_id)


async def list_posts(thread_id: str):
    return await get_pool().fetch(
        """SELECT id, author_id, author_name, author_role_snapshot, body, created_at FROM thread_posts
            WHERE thread_id = $1::uuid ORDER BY created_at""", thread_id)


async def list_threads(*, object_type: Optional[str] = None, object_id: Optional[str] = None, kind: Optional[str] = None,
                       board_only: bool = False, open_only: bool = False, committee_id: Optional[str] = None,
                       limit: int = 100):
    cond, params = ["1=1"], []
    if object_type:
        params.append(object_type); cond.append(f"t.object_type = ${len(params)}")
    if object_id:
        params.append(object_id); cond.append(f"t.object_id = ${len(params)}::uuid")
    if kind:
        params.append(kind); cond.append(f"t.kind = ${len(params)}")
    if board_only:
        cond.append("t.is_board_question")
    if open_only:
        cond.append("t.status <> 'closed'")
    if committee_id:
        params.append(committee_id); cond.append(f"t.addressed_committee_id = ${len(params)}::uuid")
    params.append(limit)
    return await get_pool().fetch(
        f"SELECT {_THREAD_COLS} {_THREAD_FROM} WHERE {' AND '.join(cond)} ORDER BY t.status = 'closed', t.updated_at DESC LIMIT ${len(params)}",
        *params)


async def threads_addressed(user_id: str, permissions: list[str], committee_ids: list[str]):
    """Otwarte wątki adresowane do mnie (osobiście, przez uprawnienie albo komitet) lub założone przeze mnie."""
    return await get_pool().fetch(
        f"""SELECT {_THREAD_COLS}, (t.created_by = $1::uuid) AS mine {_THREAD_FROM}
             WHERE t.status <> 'closed'
               AND (t.created_by = $1::uuid OR t.addressed_user_id = $1::uuid OR t.addressed_to = ANY($2::text[])
                    OR t.addressed_committee_id = ANY($3::uuid[]))
             ORDER BY t.due_date NULLS LAST, t.updated_at DESC LIMIT 100""",
        user_id, permissions, committee_ids)


async def thread_participants(thread_id: str) -> list[str]:
    rows = await get_pool().fetch(
        "SELECT DISTINCT author_id FROM thread_posts WHERE thread_id = $1::uuid AND author_id IS NOT NULL", thread_id)
    return [str(r["author_id"]) for r in rows]


async def threads_due_for_reminder():
    """Otwarte wątki po terminie bez wysłanego przypomnienia (pętla KRI wysyła je raz)."""
    return await get_pool().fetch(
        f"""SELECT {_THREAD_COLS} {_THREAD_FROM}
             WHERE t.status <> 'closed' AND t.due_date IS NOT NULL AND t.due_date < CURRENT_DATE AND t.reminder_sent_at IS NULL""")


async def mark_reminder(thread_id: str) -> None:
    await get_pool().execute("UPDATE threads SET reminder_sent_at = NOW() WHERE id = $1::uuid", thread_id)


async def opinions(limit: int = 20):
    """Opinie niezależne (BOARD-04) — stanowisko obok oceny, bez jej zmiany."""
    return await get_pool().fetch(
        f"SELECT {_THREAD_COLS} {_THREAD_FROM} WHERE t.kind = 'independent_opinion' ORDER BY t.created_at DESC LIMIT $1", limit)


# ── Decyzje ────────────────────────────────────────────────────────────────────────────────────────────────────

_DEC_COLS = """d.id, d.seq, d.title, d.context, d.recommendation, d.alternatives, d.body, d.committee_id, c.name AS committee_name,
               d.decided_at, d.outcome, d.rationale, d.related, d.system_id, s.name AS system_name, d.source_type, d.source_id,
               d.supersedes_id, d.recorded_by, d.recorded_by_name, d.created_at,
               (SELECT n.id FROM decisions n WHERE n.supersedes_id = d.id ORDER BY n.created_at DESC LIMIT 1) AS superseded_by,
               (SELECT COUNT(*) FROM commitments m WHERE m.decision_id = d.id) AS commitments_total,
               (SELECT COUNT(*) FROM commitments m WHERE m.decision_id = d.id AND m.status IN ('open', 'in_progress')) AS commitments_open"""
_DEC_FROM = """FROM decisions d LEFT JOIN committees c ON c.id = d.committee_id LEFT JOIN ai_systems s ON s.id = d.system_id"""


async def insert_decision(v: dict[str, Any]) -> str:
    return str(await get_pool().fetchval(
        """INSERT INTO decisions (seq, title, context, recommendation, alternatives, body, committee_id, decided_at, outcome,
                                  rationale, related, system_id, source_type, source_id, supersedes_id, recorded_by, recorded_by_name)
           VALUES ((SELECT COALESCE(MAX(seq), 0) + 1 FROM decisions), $1, $2, $3, $4, $5, $6::uuid, $7, $8, $9, $10, $11::uuid,
                   $12, $13::uuid, $14::uuid, $15::uuid, $16) RETURNING id""",
        v["title"], v.get("context"), v.get("recommendation"), v.get("alternatives") or [], v["body"], v.get("committee_id"),
        v.get("decided_at") or date.today(), v["outcome"], v.get("rationale"), v.get("related") or [], v.get("system_id"),
        v.get("source_type"), v.get("source_id"), v.get("supersedes_id"), v["recorded_by"], v.get("recorded_by_name")))


async def get_decision(decision_id: str):
    return await get_pool().fetchrow(f"SELECT {_DEC_COLS} {_DEC_FROM} WHERE d.id = $1::uuid", decision_id)


async def list_decisions(*, body: Optional[str] = None, committee_id: Optional[str] = None, days: Optional[int] = None,
                         limit: int = 100):
    cond, params = ["1=1"], []
    if body:
        params.append(body); cond.append(f"d.body = ${len(params)}")
    if committee_id:
        params.append(committee_id); cond.append(f"d.committee_id = ${len(params)}::uuid")
    if days:
        params.append(days); cond.append(f"d.decided_at > CURRENT_DATE - ${len(params)}::int")
    params.append(limit)
    return await get_pool().fetch(
        f"SELECT {_DEC_COLS} {_DEC_FROM} WHERE {' AND '.join(cond)} ORDER BY d.decided_at DESC, d.seq DESC LIMIT ${len(params)}",
        *params)


async def lifecycle_decisions(days: int = 365, limit: int = 100):
    """Decyzje z cyklu życia systemów (034) — do wspólnego widoku „Decyzje” (bez kopiowania danych)."""
    return await get_pool().fetch(
        """SELECT r.id, r.system_id, s.name AS system_name, r.target_stage, r.status AS outcome, r.decided_at, r.risk_level
             FROM approval_requests r JOIN ai_systems s ON s.id = r.system_id
            WHERE r.status IN ('approved', 'rejected') AND r.decided_at > NOW() - ($1::int || ' days')::interval
            ORDER BY r.decided_at DESC LIMIT $2""", days, limit)


# ── Zobowiązania ───────────────────────────────────────────────────────────────────────────────────────────────

_COM_COLS = """m.id, m.title, m.description, m.decision_id, d.seq AS decision_seq, d.title AS decision_title, m.thread_id,
               t.title AS thread_title, m.owner_user_id, COALESCE(o.full_name, o.email) AS owner_name, m.due_date, m.status,
               m.evidence_id, e.title AS evidence_title, m.closure_note, m.remediation_action_id, m.created_at, m.closed_at,
               (m.status IN ('open', 'in_progress') AND m.due_date IS NOT NULL AND m.due_date < CURRENT_DATE) AS overdue"""
_COM_FROM = """FROM commitments m LEFT JOIN decisions d ON d.id = m.decision_id LEFT JOIN threads t ON t.id = m.thread_id
               LEFT JOIN users o ON o.id = m.owner_user_id LEFT JOIN evidence e ON e.id = m.evidence_id"""


async def insert_commitment(v: dict[str, Any]) -> str:
    return str(await get_pool().fetchval(
        """INSERT INTO commitments (title, description, decision_id, thread_id, owner_user_id, due_date, remediation_action_id, created_by)
           VALUES ($1, $2, $3::uuid, $4::uuid, $5::uuid, $6, $7::uuid, $8::uuid) RETURNING id""",
        v["title"], v.get("description"), v.get("decision_id"), v.get("thread_id"), v.get("owner_user_id"), v.get("due_date"),
        v.get("remediation_action_id"), v["created_by"]))


async def get_commitment(commitment_id: str):
    return await get_pool().fetchrow(f"SELECT {_COM_COLS} {_COM_FROM} WHERE m.id = $1::uuid", commitment_id)


async def list_commitments(*, open_only: bool = False, decision_ids: Optional[list[str]] = None, limit: int = 200):
    cond, params = ["1=1"], []
    if open_only:
        cond.append("m.status IN ('open', 'in_progress')")
    if decision_ids is not None:
        params.append(decision_ids); cond.append(f"m.decision_id = ANY(${len(params)}::uuid[])")
    params.append(limit)
    return await get_pool().fetch(
        f"""SELECT {_COM_COLS} {_COM_FROM} WHERE {' AND '.join(cond)}
            ORDER BY m.status IN ('done', 'cancelled'), m.due_date NULLS LAST LIMIT ${len(params)}""", *params)


async def update_commitment(commitment_id: str, *, status: str, user_id: str, evidence_id: Optional[str],
                            closure_note: Optional[str]) -> None:
    closing = status in ("done", "cancelled")
    await get_pool().execute(
        """UPDATE commitments SET status = $2, evidence_id = COALESCE($3::uuid, evidence_id),
                  closure_note = COALESCE($4, closure_note),
                  closed_at = CASE WHEN $5 THEN NOW() ELSE NULL END, closed_by = CASE WHEN $5 THEN $6::uuid ELSE NULL END,
                  updated_at = NOW() WHERE id = $1::uuid""",
        commitment_id, status, evidence_id, closure_note, closing, user_id)


async def commitments_overdue_unnotified():
    return await get_pool().fetch(
        f"""SELECT {_COM_COLS} {_COM_FROM} WHERE m.status IN ('open', 'in_progress') AND m.due_date < CURRENT_DATE
              AND m.overdue_notified_at IS NULL""")


async def mark_commitment_notified(commitment_id: str) -> None:
    await get_pool().execute("UPDATE commitments SET overdue_notified_at = NOW() WHERE id = $1::uuid", commitment_id)


async def commitments_summary() -> dict[str, int]:
    row = await get_pool().fetchrow(
        """SELECT COUNT(*) FILTER (WHERE status IN ('open', 'in_progress')) AS open,
                  COUNT(*) FILTER (WHERE status IN ('open', 'in_progress') AND due_date < CURRENT_DATE) AS overdue,
                  COUNT(*) FILTER (WHERE status = 'done' AND closed_at > NOW() - interval '90 days') AS done_90d
             FROM commitments""")
    return {k: int(v or 0) for k, v in dict(row).items()}


# ── Komitety ───────────────────────────────────────────────────────────────────────────────────────────────────

_CMT_COLS = """c.id, c.name, c.mandate, c.description, c.member_ids, c.chair_user_id, COALESCE(ch.full_name, ch.email) AS chair_name,
               c.cadence, c.blocks, c.system_filter, c.is_default, c.created_at, c.updated_at,
               (SELECT MAX(sn.created_at) FROM snapshots sn WHERE sn.committee_id = c.id) AS last_pack_at,
               (SELECT COUNT(*) FROM threads t WHERE t.addressed_committee_id = c.id AND t.status <> 'closed') AS open_threads"""
_CMT_FROM = "FROM committees c LEFT JOIN users ch ON ch.id = c.chair_user_id"


async def list_committees():
    return await get_pool().fetch(f"SELECT {_CMT_COLS} {_CMT_FROM} ORDER BY c.is_default DESC, c.name")


async def get_committee(committee_id: str):
    return await get_pool().fetchrow(f"SELECT {_CMT_COLS} {_CMT_FROM} WHERE c.id = $1::uuid", committee_id)


async def committees_of_member(user_id: str) -> list[str]:
    rows = await get_pool().fetch(
        "SELECT id FROM committees WHERE $1::uuid = ANY(member_ids) OR chair_user_id = $1::uuid", user_id)
    return [str(r["id"]) for r in rows]


async def committee_member_users(committee_id: str) -> list[str]:
    row = await get_pool().fetchrow("SELECT member_ids, chair_user_id FROM committees WHERE id = $1::uuid", committee_id)
    if not row:
        return []
    ids = {str(x) for x in (row["member_ids"] or [])}
    if row["chair_user_id"]:
        ids.add(str(row["chair_user_id"]))
    return sorted(ids)


async def valid_user_ids(ids: list[str]) -> list[str]:
    if not ids:
        return []
    rows = await get_pool().fetch("SELECT id FROM users WHERE id = ANY($1::uuid[])", ids)
    return [str(r["id"]) for r in rows]


async def insert_committee(v: dict[str, Any], created_by: str) -> str:
    return str(await get_pool().fetchval(
        """INSERT INTO committees (name, mandate, description, member_ids, chair_user_id, cadence, blocks, system_filter, created_by)
           VALUES ($1, $2, $3, $4::uuid[], $5::uuid, $6, $7::text[], $8, $9::uuid) RETURNING id""",
        v["name"], v["mandate"], v.get("description"), v.get("member_ids") or [], v.get("chair_user_id"), v.get("cadence"),
        v.get("blocks") or [], v.get("system_filter") or "all", created_by))


async def update_committee(committee_id: str, v: dict[str, Any]) -> None:
    sets, params = [], [committee_id]
    casts = {"member_ids": "::uuid[]", "chair_user_id": "::uuid", "blocks": "::text[]"}
    for k in ("name", "mandate", "description", "member_ids", "chair_user_id", "cadence", "blocks", "system_filter"):
        if k in v:
            params.append(v[k]); sets.append(f"{k} = ${len(params)}{casts.get(k, '')}")
    if not sets:
        return
    await get_pool().execute(f"UPDATE committees SET {', '.join(sets)}, updated_at = NOW() WHERE id = $1::uuid", *params)


async def delete_committee(committee_id: str) -> bool:
    res = await get_pool().execute("DELETE FROM committees WHERE id = $1::uuid", committee_id)
    return res.endswith(" 1")


async def high_risk_system_ids() -> set[str]:
    rows = await get_pool().fetch(
        """SELECT s.id FROM ai_systems s
            WHERE EXISTS (SELECT 1 FROM agents a WHERE a.ai_system_id = s.id AND a.risk_level IN ('high', 'unacceptable'))""")
    return {str(r["id"]) for r in rows}


# ── Migawki komitetu ───────────────────────────────────────────────────────────────────────────────────────────

_SNAP_COLS = """s.id, s.kind, s.committee_id, s.title, s.period_days, s.kpis, s.diff, s.previous_id, s.created_at,
                COALESCE(u.full_name, u.email) AS created_by_name"""
_SNAP_FROM = "FROM snapshots s LEFT JOIN users u ON u.id = s.created_by"


async def latest_committee_snapshot(committee_id: str):
    return await get_pool().fetchrow(
        f"SELECT {_SNAP_COLS}, s.payload {_SNAP_FROM} WHERE s.committee_id = $1::uuid ORDER BY s.created_at DESC LIMIT 1",
        committee_id)


async def list_committee_snapshots(committee_id: str, limit: int = 50):
    return await get_pool().fetch(
        f"SELECT {_SNAP_COLS} {_SNAP_FROM} WHERE s.committee_id = $1::uuid ORDER BY s.created_at DESC LIMIT $2",
        committee_id, limit)


async def get_committee_snapshot(snapshot_id: str):
    return await get_pool().fetchrow(f"SELECT {_SNAP_COLS}, s.payload {_SNAP_FROM} WHERE s.id = $1::uuid", snapshot_id)


async def insert_committee_snapshot(committee_id: str, title: str, period_days: int, payload: dict[str, Any],
                                    kpis: dict[str, Any], diff: Optional[dict[str, Any]], previous_id: Optional[str],
                                    created_by: str) -> str:
    return str(await get_pool().fetchval(
        """INSERT INTO snapshots (kind, committee_id, title, period_days, payload, kpis, diff, previous_id, created_by)
           VALUES ('committee', $1::uuid, $2, $3, $4, $5, $6, $7::uuid, $8::uuid) RETURNING id""",
        committee_id, title, period_days, payload, kpis, diff, previous_id, created_by))


async def active_users():
    """Użytkownicy organizacji do wyboru członków komitetu (tylko dla committees.manage — bez e-maili w liście)."""
    return await get_pool().fetch(
        "SELECT id, COALESCE(NULLIF(full_name, ''), email) AS name FROM users WHERE status = 'active' ORDER BY 2")
