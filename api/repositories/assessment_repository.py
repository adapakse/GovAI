"""
Repozytorium oceny i dowodów (migracja 037) — JEDYNE miejsce z SQL dla tabel system_obligations, evidence,
evidence_requirements, remediation_actions, risks. Kontekst organizacji otwiera get_current_user (RLS);
tenant_id wpisuje baza. Funkcje zwracają Record / list[Record].
"""
from __future__ import annotations

from datetime import date
from typing import Any, Optional

from database import get_pool

_USER = "COALESCE(u.full_name, u.email)"


# ── Obowiązki ─────────────────────────────────────────────────────────────────

async def obligations_for_system(system_id: str):
    """Deklaracje i walidacje systemu z nazwiskami autorów (jedno zapytanie, klucz = requirement_id)."""
    pool = get_pool()
    return await pool.fetch(
        f"""SELECT o.id, o.requirement_id, o.declared_status, o.declared_note, o.declared_at, o.declared_by, o.needs_revalidation,
                   {_USER.replace('u.', 'd.')} AS declared_by_name,
                   o.validation_status, o.validation_note, o.validated_at, o.validated_by,
                   {_USER.replace('u.', 'v.')} AS validated_by_name
            FROM system_obligations o
            LEFT JOIN users d ON d.id = o.declared_by
            LEFT JOIN users v ON v.id = o.validated_by
            WHERE o.system_id = $1""",
        system_id,
    )


async def agent_declarations(system_id: str) -> list:
    """Samo-deklaracje komponentów (agents.compliance_decl) — źródło zastępcze sprzed 037, tylko do odczytu."""
    pool = get_pool()
    return await pool.fetch(
        "SELECT compliance_decl FROM agents WHERE ai_system_id = $1 AND compliance_decl IS NOT NULL ORDER BY created_at",
        system_id,
    )


async def evidence_counts(system_id: str):
    """Liczba aktualnych dowodów per wymaganie (tylko status current)."""
    pool = get_pool()
    return await pool.fetch(
        """SELECT er.requirement_id, COUNT(*) AS n,
                  COUNT(*) FILTER (WHERE e.review_status = 'accepted') AS accepted
           FROM evidence_requirements er JOIN evidence e ON e.id = er.evidence_id
           WHERE e.system_id = $1 AND e.status = 'current'
           GROUP BY er.requirement_id""",
        system_id,
    )


async def open_action_counts(system_id: str):
    pool = get_pool()
    return await pool.fetch(
        """SELECT requirement_id, COUNT(*) AS n FROM remediation_actions
           WHERE system_id = $1 AND status IN ('open', 'in_progress') AND requirement_id IS NOT NULL
           GROUP BY requirement_id""",
        system_id,
    )


async def declare(system_id: str, requirement_id: str, status: str, note: Optional[str], user_id: str):
    """Deklaracja właściciela; każda zmiana deklaracji cofa walidację do pending."""
    pool = get_pool()
    return await pool.fetchrow(
        """INSERT INTO system_obligations (system_id, requirement_id, declared_status, declared_note, declared_by)
           VALUES ($1, $2, $3, $4, $5)
           ON CONFLICT (tenant_id, system_id, requirement_id) DO UPDATE SET
               declared_status = EXCLUDED.declared_status, declared_note = EXCLUDED.declared_note,
               declared_by = EXCLUDED.declared_by, declared_at = NOW(),
               validation_status = 'pending', validation_note = NULL, validated_by = NULL, validated_at = NULL,
               needs_revalidation = false, updated_at = NOW()
           RETURNING *""",
        system_id, requirement_id, status, note, user_id,
    )


async def get_obligation(system_id: str, requirement_id: str):
    pool = get_pool()
    return await pool.fetchrow(
        "SELECT * FROM system_obligations WHERE system_id = $1 AND requirement_id = $2", system_id, requirement_id,
    )


async def validate(system_id: str, requirement_id: str, status: str, note: Optional[str], user_id: str):
    pool = get_pool()
    return await pool.fetchrow(
        """UPDATE system_obligations SET validation_status = $3, validation_note = $4, validated_by = $5,
                  validated_at = NOW(), needs_revalidation = false, updated_at = NOW()
           WHERE system_id = $1 AND requirement_id = $2 RETURNING *""",
        system_id, requirement_id, status, note, user_id,
    )


# ── Dowody ────────────────────────────────────────────────────────────────────

_EVIDENCE_COLS = """e.id, e.system_id, e.title, e.kind, e.description, e.file_name, e.mime_type, e.size_bytes, e.sha256,
                    e.storage, e.version, e.supersedes_id, e.status, e.valid_until, e.review_status, e.review_note,
                    e.reviewed_at, e.created_at, e.uploaded_by,
                    COALESCE(up.full_name, up.email) AS uploaded_by_name, COALESCE(rv.full_name, rv.email) AS reviewed_by_name,
                    COALESCE((SELECT array_agg(er.requirement_id) FROM evidence_requirements er WHERE er.evidence_id = e.id), '{}') AS requirement_ids"""
_EVIDENCE_FROM = "FROM evidence e LEFT JOIN users up ON up.id = e.uploaded_by LEFT JOIN users rv ON rv.id = e.reviewed_by"


async def list_evidence(system_id: str, include_history: bool = False):
    pool = get_pool()
    where = "" if include_history else " AND e.status = 'current'"
    return await pool.fetch(
        f"SELECT {_EVIDENCE_COLS} {_EVIDENCE_FROM} WHERE e.system_id = $1{where} ORDER BY e.created_at DESC", system_id,
    )


async def get_evidence(evidence_id: str):
    pool = get_pool()
    return await pool.fetchrow(f"SELECT {_EVIDENCE_COLS} {_EVIDENCE_FROM} WHERE e.id = $1", evidence_id)


async def get_evidence_content(evidence_id: str):
    pool = get_pool()
    return await pool.fetchrow(
        "SELECT file_name, mime_type, size_bytes, storage, storage_ref, content FROM evidence WHERE id = $1", evidence_id,
    )


async def insert_evidence(system_id: str, *, evidence_id: Optional[str] = None, title: str, kind: str, description: Optional[str], file_name: str,
                          mime_type: str, size_bytes: int, sha256: str, storage: str, storage_ref: Optional[str],
                          content: Optional[bytes], valid_until: Optional[date], uploaded_by: str,
                          supersedes_id: Optional[str]) -> str:
    """Nowy dowód; gdy zastępuje poprzedni — przejmuje jego numer wersji + 1 i oznacza poprzedni jako superseded."""
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            version = 1
            if supersedes_id:
                prev = await conn.fetchrow(
                    "UPDATE evidence SET status = 'superseded' WHERE id = $1 AND system_id = $2 AND status = 'current' RETURNING version",
                    supersedes_id, system_id,
                )
                version = (prev["version"] if prev else 0) + 1
            eid = await conn.fetchval(
                """INSERT INTO evidence (id, system_id, title, kind, description, file_name, mime_type, size_bytes, sha256,
                                         storage, storage_ref, content, version, supersedes_id, valid_until, uploaded_by)
                   VALUES (COALESCE($16::uuid, gen_random_uuid()), $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15) RETURNING id""",
                system_id, title, kind, description, file_name, mime_type, size_bytes, sha256,
                storage, storage_ref, content, version, supersedes_id, valid_until, uploaded_by, evidence_id,
            )
            if supersedes_id:
                # powiązania z wymaganiami przechodzą na nową wersję
                await conn.execute(
                    """INSERT INTO evidence_requirements (evidence_id, requirement_id)
                       SELECT $1, requirement_id FROM evidence_requirements WHERE evidence_id = $2
                       ON CONFLICT DO NOTHING""",
                    eid, supersedes_id,
                )
            return str(eid)


async def set_evidence_requirements(evidence_id: str, requirement_ids: list[str]) -> None:
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("DELETE FROM evidence_requirements WHERE evidence_id = $1", evidence_id)
            for rid in requirement_ids:
                await conn.execute(
                    "INSERT INTO evidence_requirements (evidence_id, requirement_id) VALUES ($1, $2) ON CONFLICT DO NOTHING",
                    evidence_id, rid,
                )


async def review_evidence(evidence_id: str, status: str, note: Optional[str], user_id: str):
    pool = get_pool()
    return await pool.fetchrow(
        """UPDATE evidence SET review_status = $2, review_note = $3, reviewed_by = $4, reviewed_at = NOW()
           WHERE id = $1 RETURNING id""",
        evidence_id, status, note, user_id,
    )


async def withdraw_evidence(evidence_id: str):
    pool = get_pool()
    return await pool.fetchrow(
        "UPDATE evidence SET status = 'withdrawn' WHERE id = $1 AND status = 'current' RETURNING id", evidence_id,
    )


async def requirement_ids_exist(ids: list[str]) -> set[str]:
    """Istniejące wymagania (katalog platformy + własne organizacji, RLS)."""
    if not ids:
        return set()
    pool = get_pool()
    rows = await pool.fetch("SELECT id FROM ai_act_requirements WHERE id = ANY($1::uuid[])", ids)
    return {str(r["id"]) for r in rows}


# ── Działania naprawcze ───────────────────────────────────────────────────────

_ACTION_COLS = """a.id, a.system_id, s.name AS system_name, a.requirement_id, r.article_ref, a.risk_id, a.title, a.description,
                  a.severity, a.status, a.source, a.owner_user_id, COALESCE(o.full_name, o.email) AS owner_name, a.due_date,
                  a.closure_note, a.closed_at, COALESCE(c.full_name, c.email) AS closed_by_name, a.created_at, a.updated_at,
                  (a.status IN ('open', 'in_progress') AND a.due_date IS NOT NULL AND a.due_date < CURRENT_DATE) AS overdue"""
_ACTION_FROM = """FROM remediation_actions a JOIN ai_systems s ON s.id = a.system_id
                  LEFT JOIN ai_act_requirements r ON r.id = a.requirement_id
                  LEFT JOIN users o ON o.id = a.owner_user_id LEFT JOIN users c ON c.id = a.closed_by"""


async def list_actions(system_id: Optional[str] = None, only_open: bool = False):
    pool = get_pool()
    conds, params = [], []
    if system_id:
        params.append(system_id); conds.append(f"a.system_id = ${len(params)}")
    if only_open:
        conds.append("a.status IN ('open', 'in_progress')")
    where = ("WHERE " + " AND ".join(conds)) if conds else ""
    return await pool.fetch(
        f"""SELECT {_ACTION_COLS} {_ACTION_FROM} {where}
            ORDER BY (a.status IN ('open', 'in_progress')) DESC, a.due_date NULLS LAST, a.created_at DESC""",
        *params,
    )


async def get_action(action_id: str):
    pool = get_pool()
    return await pool.fetchrow(f"SELECT {_ACTION_COLS} {_ACTION_FROM} WHERE a.id = $1", action_id)


async def insert_action(system_id: str, values: dict[str, Any], created_by: str) -> str:
    pool = get_pool()
    return str(await pool.fetchval(
        """INSERT INTO remediation_actions (system_id, requirement_id, risk_id, title, description, severity, source,
                                            owner_user_id, due_date, created_by)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10) RETURNING id""",
        system_id, values.get("requirement_id"), values.get("risk_id"), values["title"], values.get("description"),
        values.get("severity", "major"), values.get("source", "manual"), values.get("owner_user_id"),
        values.get("due_date"), created_by,
    ))


async def update_action(action_id: str, values: dict[str, Any], closer: Optional[str] = None):
    pool = get_pool()
    sets, params = [], [action_id]
    for col in ("title", "description", "severity", "status", "owner_user_id", "due_date", "closure_note", "requirement_id"):
        if col in values:
            params.append(values[col]); sets.append(f"{col} = ${len(params)}")
    if closer is not None:
        params.append(closer); sets.append(f"closed_by = ${len(params)}"); sets.append("closed_at = NOW()")
    elif values.get("status") in ("open", "in_progress"):
        sets.append("closed_by = NULL"); sets.append("closed_at = NULL"); sets.append("closure_note = NULL")
    if not sets:
        return await pool.fetchrow("SELECT id FROM remediation_actions WHERE id = $1", action_id)
    sets.append("updated_at = NOW()")
    return await pool.fetchrow(
        f"UPDATE remediation_actions SET {', '.join(sets)} WHERE id = $1 RETURNING id", *params,
    )


# ── Rejestr ryzyk ─────────────────────────────────────────────────────────────

_RISK_COLS = """k.id, k.system_id, s.name AS system_name, k.title, k.description, k.category, k.likelihood, k.impact, k.score,
                k.treatment, k.status, k.owner_user_id, COALESCE(o.full_name, o.email) AS owner_name, k.review_date,
                k.accepted_at, COALESCE(a.full_name, a.email) AS accepted_by_name, k.acceptance_note, k.created_at, k.updated_at,
                (SELECT COUNT(*) FROM remediation_actions ra WHERE ra.risk_id = k.id AND ra.status IN ('open', 'in_progress')) AS open_actions"""
_RISK_FROM = """FROM risks k JOIN ai_systems s ON s.id = k.system_id
                LEFT JOIN users o ON o.id = k.owner_user_id LEFT JOIN users a ON a.id = k.accepted_by"""


async def list_risks(system_id: Optional[str] = None, only_open: bool = False):
    pool = get_pool()
    conds, params = [], []
    if system_id:
        params.append(system_id); conds.append(f"k.system_id = ${len(params)}")
    if only_open:
        conds.append("k.status <> 'closed'")
    where = ("WHERE " + " AND ".join(conds)) if conds else ""
    return await pool.fetch(f"SELECT {_RISK_COLS} {_RISK_FROM} {where} ORDER BY k.score DESC, k.created_at DESC", *params)


async def get_risk(risk_id: str):
    pool = get_pool()
    return await pool.fetchrow(f"SELECT {_RISK_COLS} {_RISK_FROM} WHERE k.id = $1", risk_id)


async def insert_risk(system_id: str, values: dict[str, Any], created_by: str) -> str:
    pool = get_pool()
    return str(await pool.fetchval(
        """INSERT INTO risks (system_id, title, description, category, likelihood, impact, treatment, owner_user_id,
                              review_date, created_by)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10) RETURNING id""",
        system_id, values["title"], values.get("description"), values.get("category", "operational"),
        values["likelihood"], values["impact"], values.get("treatment", "mitigate"), values.get("owner_user_id"),
        values.get("review_date"), created_by,
    ))


async def update_risk(risk_id: str, values: dict[str, Any], acceptor: Optional[str] = None):
    pool = get_pool()
    sets, params = [], [risk_id]
    for col in ("title", "description", "category", "likelihood", "impact", "treatment", "status", "owner_user_id",
                "review_date", "acceptance_note"):
        if col in values:
            params.append(values[col]); sets.append(f"{col} = ${len(params)}")
    if acceptor is not None:
        params.append(acceptor); sets.append(f"accepted_by = ${len(params)}"); sets.append("accepted_at = NOW()")
    if not sets:
        return await pool.fetchrow("SELECT id FROM risks WHERE id = $1", risk_id)
    sets.append("updated_at = NOW()")
    return await pool.fetchrow(f"UPDATE risks SET {', '.join(sets)} WHERE id = $1 RETURNING id", *params)


async def summary_for_system(system_id: str) -> dict:
    """Liczniki do nagłówka paszportu: dowody, otwarte działania (w tym przeterminowane), ryzyka (najwyższy wynik)."""
    pool = get_pool()
    row = await pool.fetchrow(
        """SELECT
             (SELECT COUNT(*) FROM evidence e WHERE e.system_id = $1 AND e.status = 'current') AS evidence_current,
             (SELECT COUNT(*) FROM remediation_actions a WHERE a.system_id = $1 AND a.status IN ('open', 'in_progress')) AS actions_open,
             (SELECT COUNT(*) FROM remediation_actions a WHERE a.system_id = $1 AND a.status IN ('open', 'in_progress')
                 AND a.due_date IS NOT NULL AND a.due_date < CURRENT_DATE) AS actions_overdue,
             (SELECT COUNT(*) FROM risks k WHERE k.system_id = $1 AND k.status <> 'closed') AS risks_open,
             (SELECT MAX(score) FROM risks k WHERE k.system_id = $1 AND k.status <> 'closed') AS risk_max_score""",
        system_id,
    )
    return dict(row)
