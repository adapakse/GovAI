"""
Repozytorium danych demo banku (038) — SQL dla posiewu i resetu zestawu „bank” w organizacji demonstracyjnej.
Wołane w kontekście tej organizacji (tenant_db), więc tenant_id wpisuje baza. Reset usuwa wyłącznie obiekty
posiane przez ten moduł (marker w opisie agenta / e-maile użytkowników demo), nigdy konta administratorów.
"""
from __future__ import annotations

from datetime import date
from typing import Any, Optional

from database import get_pool

AGENT_MARKER = "[demo-bank]"
USER_DOMAIN = "meridian-bank.example"


async def insert_agent(a: dict[str, Any]) -> str:
    pool = get_pool()
    return str(await pool.fetchval(
        """INSERT INTO agents (name, description, owner_name, owner_email, team, risk_level, annex_iii_cat,
                               requires_oversight, model_id, monthly_budget_eur, status, processes_personal_data,
                               intended_purpose, next_review_date, compliance_decl)
           VALUES ($1, $2, $3, $4, $5, $6::risk_level, $7, $8, $9, $10, 'active'::agent_status, $11, $12, $13, $14::jsonb)
           RETURNING id""",
        a["name"], f"{AGENT_MARKER} {a['description']}", a["owner_name"], a["owner_email"], a["team"], a["risk_level"],
        a.get("annex_iii_cat"), a.get("requires_oversight", False), a.get("model_id", "gpt-4.1-mini"),
        a.get("monthly_budget_eur", 0), a.get("processes_personal_data", True), a.get("intended_purpose"),
        a.get("next_review_date"), a.get("compliance_decl") or {},
    ))


async def system_of_agent(agent_id: str) -> str:
    pool = get_pool()
    return str(await pool.fetchval("SELECT ai_system_id FROM agents WHERE id = $1", agent_id))


async def insert_user(email: str, full_name: str, legacy_role: str, password_hash: str, department: Optional[str]) -> str:
    """Użytkownik demo: legacy role z enumu (trigger 031 nada rolę law_firm), bankową rolę dopisuje assign_role."""
    pool = get_pool()
    return str(await pool.fetchval(
        """INSERT INTO users (email, full_name, role, password_hash, department, status)
           VALUES ($1, $2, $3::user_role, $4, $5, 'active') RETURNING id""",
        email, full_name, legacy_role, password_hash, department,
    ))


async def assign_role(user_id: str, role_code: str) -> None:
    pool = get_pool()
    await pool.execute(
        """INSERT INTO user_roles (user_id, role_id)
           SELECT $1, r.id FROM roles r WHERE r.tenant_id = current_tenant_id() AND r.code = $2
           ON CONFLICT DO NOTHING""",
        user_id, role_code,
    )


async def insert_obligation(system_id: str, requirement_id: str, status: str, note: Optional[str], declared_by: str,
                            validation: Optional[tuple[str, str, Optional[str]]] = None) -> None:
    """validation = (status, validated_by, note) albo None."""
    pool = get_pool()
    v_status, v_by, v_note = validation or ("pending", None, None)
    await pool.execute(
        """INSERT INTO system_obligations (system_id, requirement_id, declared_status, declared_note, declared_by,
                                           validation_status, validation_note, validated_by, validated_at)
           VALUES ($1, $2, $3, $4, $5, $6::text, $7, $8::uuid, CASE WHEN $6::text = 'pending' THEN NULL ELSE NOW() END)
           ON CONFLICT (tenant_id, system_id, requirement_id) DO NOTHING""",
        system_id, requirement_id, status, note, declared_by, v_status, v_note, v_by,
    )


async def requirements_for(risk_level: str) -> list:
    pool = get_pool()
    return await pool.fetch(
        "SELECT id, article_ref, decl_key FROM ai_act_requirements WHERE active AND risk_level = $1::risk_level ORDER BY sort_order",
        risk_level,
    )


async def insert_evidence(system_id: str, *, title: str, kind: str, description: str, file_name: str, mime: str,
                          content: bytes, sha256: str, valid_until: Optional[date], uploaded_by: str,
                          review: Optional[tuple[str, str]], requirement_ids: list[str]) -> str:
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            r_status, r_by = review or ("pending", None)
            eid = await conn.fetchval(
                """INSERT INTO evidence (system_id, title, kind, description, file_name, mime_type, size_bytes, sha256,
                                         storage, content, valid_until, uploaded_by, review_status, reviewed_by, reviewed_at)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, 'db', $9, $10, $11, $12::text, $13::uuid,
                           CASE WHEN $12::text = 'pending' THEN NULL ELSE NOW() END) RETURNING id""",
                system_id, title, kind, description, file_name, mime, len(content), sha256, content, valid_until,
                uploaded_by, r_status, r_by,
            )
            for rid in requirement_ids:
                await conn.execute(
                    "INSERT INTO evidence_requirements (evidence_id, requirement_id) VALUES ($1, $2) ON CONFLICT DO NOTHING", eid, rid,
                )
            return str(eid)


async def insert_action(system_id: str, a: dict[str, Any], created_by: str) -> str:
    pool = get_pool()
    return str(await pool.fetchval(
        """INSERT INTO remediation_actions (system_id, requirement_id, risk_id, title, description, severity, status, source,
                                            owner_user_id, due_date, closure_note, closed_by, closed_at, created_by)
           VALUES ($1, $2, $3, $4, $5, $6, $7::text, $8, $9, $10, $11, $12::uuid, CASE WHEN $7::text IN ('done', 'cancelled') THEN NOW() END, $13)
           RETURNING id""",
        system_id, a.get("requirement_id"), a.get("risk_id"), a["title"], a.get("description"), a.get("severity", "major"),
        a.get("status", "open"), a.get("source", "manual"), a.get("owner_user_id"), a.get("due_date"), a.get("closure_note"),
        a.get("closed_by"), created_by,
    ))


async def insert_risk(system_id: str, r: dict[str, Any], created_by: str) -> str:
    pool = get_pool()
    return str(await pool.fetchval(
        """INSERT INTO risks (system_id, title, description, category, likelihood, impact, treatment, status, owner_user_id,
                              review_date, accepted_by, accepted_at, acceptance_note, created_by)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11::uuid, CASE WHEN $11::uuid IS NULL THEN NULL ELSE NOW() END, $12, $13)
           RETURNING id""",
        system_id, r["title"], r.get("description"), r.get("category", "operational"), r["likelihood"], r["impact"],
        r.get("treatment", "mitigate"), r.get("status", "open"), r.get("owner_user_id"), r.get("review_date"),
        r.get("accepted_by"), r.get("acceptance_note"), created_by,
    ))


INCIDENT_MARKER = "[demo-bank]"


async def insert_incident(values: dict[str, Any], created_by: str) -> str:
    pool = get_pool()
    iid = await pool.fetchval(
        """INSERT INTO incidents (seq, title, description, severity, kind, status, system_id, agent_id, source, impact, affected_count,
                                  root_cause, detected_at, contained_at, closed_at, owner_user_id, closure_note, closure_evidence_id,
                                  closed_by, created_by)
           VALUES ((SELECT COALESCE(MAX(seq), 0) + 1 FROM incidents), $1, $2, $3, $4, $5, $6::uuid, $7::uuid, 'manual', $8, $9, $10,
                   $11::timestamptz, $12::timestamptz, $13::timestamptz, $14::uuid, $15, $16::uuid, $17::uuid, $18::uuid) RETURNING id""",
        values["title"], INCIDENT_MARKER + " " + values.get("description", ""), values["severity"], values["kind"], values["status"],
        values.get("system_id"), values.get("agent_id"), values.get("impact"), values.get("affected_count"), values.get("root_cause"),
        values.get("detected_at"), values.get("contained_at"), values.get("closed_at"), values.get("owner_user_id"),
        values.get("closure_note"), values.get("closure_evidence_id"), values.get("closed_by"), created_by)
    for ev in values.get("events", []):
        await pool.execute(
            """INSERT INTO incident_events (incident_id, kind, from_status, to_status, note, user_id, user_name, created_at)
               VALUES ($1, $2, $3, $4, $5, $6::uuid, $7, $8::timestamptz)""",
            iid, ev["kind"], ev.get("from_status"), ev.get("to_status"), ev.get("note"), ev.get("user_id"), ev.get("user_name"), ev.get("at"))
    return str(iid)


async def insert_kri_breach(code: str, level: str, peak: float, threshold: float, started_days_ago: int) -> Optional[str]:
    """Otwarte naruszenie domyślnego KRI (gdy zestaw domyślny już istnieje — inaczej posieje go przebieg tła)."""
    pool = get_pool()
    kri_id = await pool.fetchval("SELECT id FROM kris WHERE code = $1 AND is_default LIMIT 1", code)
    if not kri_id:
        return None
    return str(await pool.fetchval(
        """INSERT INTO kri_breaches (kri_id, kind, level, peak_value, threshold, started_at, note)
           VALUES ($1, 'threshold', $2, $3, $4, NOW() - ($5::int || ' days')::interval, $6) RETURNING id""",
        kri_id, level, peak, threshold, started_days_ago, INCIDENT_MARKER))


async def counts() -> dict[str, int]:
    pool = get_pool()
    row = await pool.fetchrow(
        f"""SELECT (SELECT COUNT(*) FROM agents WHERE description LIKE '{AGENT_MARKER}%') AS agents,
                   (SELECT COUNT(*) FROM users WHERE email LIKE '%@{USER_DOMAIN}') AS users,
                   (SELECT COUNT(*) FROM ai_systems) AS systems""",
    )
    return {k: int(v) for k, v in dict(row).items()}


async def reset() -> dict[str, int]:
    """Usuwa posiane obiekty: agenci demo (kaskada: systemy przez trigger? nie — systemy kasujemy jawnie), użytkownicy demo."""
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            # ład (047): wątki i decyzje są niezmienne — usuwa je tylko jawny reset demo (app.audit_purge, jak audit_log)
            await conn.execute("SELECT set_config('app.audit_purge', 'on', true)")
            demo_users = f"SELECT id FROM users WHERE email LIKE '%@{USER_DOMAIN}'"
            await conn.execute(f"DELETE FROM commitments WHERE created_by IN ({demo_users}) OR owner_user_id IN ({demo_users})")
            await conn.execute(f"DELETE FROM threads WHERE created_by IN ({demo_users})")
            await conn.execute(f"DELETE FROM decisions WHERE recorded_by IN ({demo_users})")
            await conn.execute("SELECT set_config('app.audit_purge', 'off', true)")
            await conn.execute(f"UPDATE committees SET member_ids = '{{}}', chair_user_id = NULL WHERE is_default")
            await conn.execute(f"DELETE FROM kri_breaches WHERE note = '{INCIDENT_MARKER}'")
            await conn.execute(f"DELETE FROM incidents WHERE description LIKE '{INCIDENT_MARKER}%'")
            systems = await conn.fetch(
                f"SELECT DISTINCT ai_system_id AS id FROM agents WHERE description LIKE '{AGENT_MARKER}%' AND ai_system_id IS NOT NULL",
            )
            n_agents = await conn.fetchval(
                f"WITH d AS (DELETE FROM agents WHERE description LIKE '{AGENT_MARKER}%' RETURNING 1) SELECT COUNT(*) FROM d",
            )
            n_systems = 0
            for s in systems:
                # dowody nie mają DELETE dla roli aplikacji — usuwa je kaskada po systemie (FK ON DELETE CASCADE)
                n_systems += int(await conn.fetchval(
                    "WITH d AS (DELETE FROM ai_systems WHERE id = $1 RETURNING 1) SELECT COUNT(*) FROM d", s["id"],
                ))
            # jednostki organizacyjne Meridian (054) — tylko posiane (kod meridian-*), po usunięciu systemów
            await conn.execute("UPDATE ai_systems SET org_unit_id = NULL WHERE org_unit_id IN (SELECT id FROM org_units WHERE code LIKE 'meridian-%')")
            await conn.execute("DELETE FROM org_units WHERE code LIKE 'meridian-%'")
            n_users = await conn.fetchval(
                f"WITH d AS (DELETE FROM users WHERE email LIKE '%@{USER_DOMAIN}' AND is_super_admin = false RETURNING 1) SELECT COUNT(*) FROM d",
            )
            return {"agents": int(n_agents), "systems": n_systems, "users": int(n_users)}
