"""
Repozytorium systemów AI (migracja 032) — JEDYNE miejsce z SQL dla tabel ai_systems, ai_system_versions
i kolumny agents.ai_system_id. Kontekst organizacji (tenant_db, RLS).

System AI = jedno zastosowanie AI w jednym procesie biznesowym; agenci w bramce są jego komponentami.
Pokrycie monitoringiem liczone z komponentów:
  unmanaged  — brak agenta (system znany, bramka go nie widzi)
  known      — agenci są, ale żaden nie jest aktywny
  monitored  — aktywny agent przechodzi przez bramkę
  controlled — aktywny agent z maskowaniem/blokadą PII albo profilem PII
"""
from __future__ import annotations

from typing import Any, Optional

from database import get_pool

# Kolumny paszportu edytowalne przez API (PATCH) — w tej kolejności trafiają do SET
PASSPORT_FIELDS = (
    "name", "description", "business_process", "owner_name", "owner_email", "owner_user_id", "org_unit_id",
    "jurisdictions", "ai_act_role", "high_risk_basis", "interacts_with_persons", "generates_content",
    "autonomy", "placed_on_market_at", "status",
)
# Zmiana tych pól to „istotna zmiana” paszportu (cykl życia, ponowna ocena po zmianie prawa)
MATERIAL_FIELDS = frozenset({
    "jurisdictions", "ai_act_role", "high_risk_basis", "interacts_with_persons", "generates_content",
    "autonomy", "placed_on_market_at",
})

_COMPONENTS = """
    (SELECT count(*) FROM agents a WHERE a.tenant_id = s.tenant_id AND a.ai_system_id = s.id)::int AS agents_total,
    (SELECT count(*) FROM agents a WHERE a.tenant_id = s.tenant_id AND a.ai_system_id = s.id
       AND a.status = 'active')::int AS agents_active,
    (SELECT max(a.risk_level)::text FROM agents a WHERE a.tenant_id = s.tenant_id AND a.ai_system_id = s.id) AS risk_level,
    (SELECT coalesce(bool_or(a.requires_oversight), false) FROM agents a
       WHERE a.tenant_id = s.tenant_id AND a.ai_system_id = s.id) AS requires_oversight,
    (SELECT coalesce(bool_or(a.status = 'active' AND (a.pii_mode IN ('mask', 'block') OR a.pii_profile IS NOT NULL)), false)
       FROM agents a WHERE a.tenant_id = s.tenant_id AND a.ai_system_id = s.id) AS controlled,
    coalesce((SELECT t.jurisdictions FROM tenants t WHERE t.id = s.tenant_id), ARRAY['EU']) AS tenant_jurisdictions
"""


async def list_systems(status: Optional[str] = None) -> list:
    pool = get_pool()
    where = "WHERE s.status = $1" if status else ""
    args = [status] if status else []
    return await pool.fetch(f"SELECT s.*, {_COMPONENTS} FROM ai_systems s {where} ORDER BY s.name", *args)


async def get_system(system_id: str):
    pool = get_pool()
    return await pool.fetchrow(f"SELECT s.*, {_COMPONENTS} FROM ai_systems s WHERE s.id = $1", system_id)


async def list_components(system_id: str) -> list:
    """Agenci systemu — pola do listy komponentów w paszporcie."""
    pool = get_pool()
    return await pool.fetch(
        """SELECT id, name, status::text AS status, risk_level::text AS risk_level, requires_oversight, model_id,
                  pii_mode, (pii_profile IS NOT NULL) AS has_pii_profile, monthly_budget_eur::float AS monthly_budget_eur
             FROM agents WHERE ai_system_id = $1 ORDER BY name""", system_id)


async def insert_system(values: dict[str, Any], created_by: Optional[str]) -> str:
    pool = get_pool()
    cols = [c for c in PASSPORT_FIELDS if c in values]
    placeholders = ", ".join(f"${i + 1}" for i in range(len(cols)))
    return await pool.fetchval(
        f"INSERT INTO ai_systems ({', '.join(cols)}, created_by) VALUES ({placeholders}, ${len(cols) + 1}) RETURNING id",
        *[values[c] for c in cols], created_by)


async def update_system(system_id: str, values: dict[str, Any], bump_version: bool):
    """Aktualizuje podane pola paszportu; przy bump_version podnosi passport_version. Zwraca wiersz po zmianie."""
    pool = get_pool()
    cols = [c for c in PASSPORT_FIELDS if c in values]
    sets = [f"{c} = ${i + 2}" for i, c in enumerate(cols)] + ["updated_at = NOW()"]
    if bump_version:
        sets.append("passport_version = passport_version + 1")
    return await pool.fetchrow(
        f"UPDATE ai_systems SET {', '.join(sets)} WHERE id = $1 RETURNING *",
        system_id, *[values[c] for c in cols])


async def insert_version(system_id: str, version: int, changed_fields: list[str], changed_by: Optional[str],
                         note: Optional[str]) -> None:
    pool = get_pool()
    await pool.execute(
        """INSERT INTO ai_system_versions (system_id, version, snapshot, changed_fields, changed_by, note)
           VALUES ($1, $2, ai_system_snapshot($1), $3::text[], $4, $5)
           ON CONFLICT (tenant_id, system_id, version) DO NOTHING""",
        system_id, version, changed_fields, changed_by, note)


async def list_versions(system_id: str) -> list:
    pool = get_pool()
    return await pool.fetch(
        """SELECT v.version, v.changed_fields, v.changed_by, u.full_name AS changed_by_name, v.note, v.created_at, v.snapshot
             FROM ai_system_versions v LEFT JOIN users u ON u.id = v.changed_by
            WHERE v.system_id = $1 ORDER BY v.version DESC""", system_id)


async def agent_system_id(agent_id: str) -> Optional[tuple[str, str]]:
    """(ai_system_id, nazwa agenta) albo None, gdy agent nie istnieje w organizacji (RLS)."""
    pool = get_pool()
    row = await pool.fetchrow("SELECT ai_system_id, name FROM agents WHERE id = $1", agent_id)
    return (str(row["ai_system_id"]) if row["ai_system_id"] else None, row["name"]) if row else None


async def move_agent(agent_id: str, system_id: str) -> None:
    pool = get_pool()
    await pool.execute("UPDATE agents SET ai_system_id = $2, updated_at = NOW() WHERE id = $1", agent_id, system_id)


async def delete_empty_system(system_id: str) -> bool:
    """Usuwa system bez komponentów (np. pustą powłokę po przeniesieniu agenta). False, gdy ma agentów."""
    pool = get_pool()
    status = await pool.execute(
        """DELETE FROM ai_systems s WHERE s.id = $1
             AND NOT EXISTS (SELECT 1 FROM agents a WHERE a.tenant_id = s.tenant_id AND a.ai_system_id = s.id)""",
        system_id)
    return status.endswith("1")
