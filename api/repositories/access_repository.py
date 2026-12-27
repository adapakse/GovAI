"""
Repozytorium tożsamości agentów (051) — JEDYNE miejsce z SQL dla agent_credentials, access_change_requests,
access_events i kolumn metadanych poświadczeń w api_keys. Kontekst organizacji (RLS).
"""
from __future__ import annotations

from typing import Any, Optional

from database import get_pool

_KEY_COLS = """k.id, k.name, k.key_prefix, k.agent_id, k.expires_at, k.last_used_at, k.active, k.created_at, k.attribution,
               k.pilot, k.owner_user_id, k.environment, k.rotated_from_id, k.rotated_at, k.revoked_at, k.suspended_at,
               k.approval_status, COALESCE(ou.full_name, ou.email) AS owner_name, a.name AS agent_name"""
_KEY_FROM = "FROM api_keys k LEFT JOIN users ou ON ou.id = k.owner_user_id LEFT JOIN agents a ON a.id = k.agent_id"

_REQ_COLS = """r.id, r.agent_id, r.kind, r.change, r.previous, r.api_key_id, r.note, r.status, r.requested_by, r.decided_by,
               r.decided_at, r.decision_note, r.created_at, a.name AS agent_name,
               COALESCE(ru.full_name, ru.email) AS requested_by_name, COALESCE(du.full_name, du.email) AS decided_by_name"""
_REQ_FROM = """FROM access_change_requests r JOIN agents a ON a.id = r.agent_id
               LEFT JOIN users ru ON ru.id = r.requested_by LEFT JOIN users du ON du.id = r.decided_by"""


# ── Agent ────────────────────────────────────────────────────────────────────────────────────────────────────

async def agent(agent_id: str):
    return await get_pool().fetchrow(
        """SELECT a.id, a.name, a.status, a.risk_level, a.model_id, a.allowed_models, a.pii_mode, a.pii_profile,
                  a.feature_rules, a.monthly_budget_eur, a.budget_enforcement, a.requires_oversight, a.owner_user_id,
                  a.technical_contact_email, a.tool_policy_mode, a.tool_default, a.ai_system_id,
                  s.name AS system_name, s.lifecycle_stage, COALESCE(ou.full_name, ou.email) AS owner_name
             FROM agents a LEFT JOIN ai_systems s ON s.id = a.ai_system_id LEFT JOIN users ou ON ou.id = a.owner_user_id
            WHERE a.id = $1""", agent_id)


async def lifecycle_stage(agent_id: str) -> Optional[str]:
    return await get_pool().fetchval(
        "SELECT s.lifecycle_stage FROM agents a LEFT JOIN ai_systems s ON s.id = a.ai_system_id WHERE a.id = $1", agent_id)


async def lifecycle_enforced() -> bool:
    """Czy organizacja egzekwuje cykl życia (034) — tylko wtedy etap „produkcja” jest świadomą decyzją."""
    return bool(await get_pool().fetchval("SELECT lifecycle_enforced FROM tenant_lifecycle_settings(current_tenant_id())"))


async def eligible_providers():
    """Aktywni dostawcy widoczni organizacji (własni + platformy tylko dla demo) — jak w bramce."""
    return await get_pool().fetch(
        """SELECT p.id, p.name, p.provider_type, p.model_ids, p.max_data_sensitivity, p.is_healthy, (p.tenant_id IS NULL) AS is_platform
             FROM providers p
            WHERE p.active = true
              AND (p.tenant_id = current_tenant_id()
                   OR (p.tenant_id IS NULL AND EXISTS (SELECT 1 FROM tenants t WHERE t.id = current_tenant_id() AND t.is_demo)))
            ORDER BY p.priority""")


async def tool_policy_counts(agent_id: str):
    return await get_pool().fetchrow(
        """SELECT COUNT(*) AS total,
                  COUNT(*) FILTER (WHERE access IN ('write', 'execute')) AS write_execute,
                  COUNT(*) FILTER (WHERE access IN ('write', 'execute') AND decision = 'allow') AS write_execute_allowed,
                  COUNT(*) FILTER (WHERE decision = 'deny') AS denied
             FROM agent_tool_policies WHERE agent_id = $1""", agent_id)


async def models_used(agent_id: str, days: int = 30):
    return await get_pool().fetch(
        """SELECT model_used, COUNT(*) AS calls, MAX(time) AS last_at FROM audit_log
            WHERE agent_id = $1 AND time > NOW() - make_interval(days => $2) AND model_used IS NOT NULL
            GROUP BY model_used""", agent_id, days)


# ── Klucze API jako poświadczenia ────────────────────────────────────────────────────────────────────────────

async def keys_for_agent(agent_id: str):
    """Klucze przypięte do agenta oraz klucze innych agentów, których reguły funkcji (E8.7) kierują ruch tutaj."""
    return await get_pool().fetch(
        f"""SELECT {_KEY_COLS}, (k.agent_id = $1) AS direct
              {_KEY_FROM}
             WHERE k.agent_id = $1
                OR EXISTS (SELECT 1 FROM agents src, jsonb_array_elements(COALESCE(src.feature_rules, '[]'::jsonb)) r
                            WHERE src.id = k.agent_id AND r ->> 'agent_id' = $1::text)
             ORDER BY k.created_at DESC""", agent_id)


async def shared_keys():
    """Klucze bez przypisanego agenta — mogą wywołać każdego agenta organizacji."""
    return await get_pool().fetch(f"SELECT {_KEY_COLS} {_KEY_FROM} WHERE k.agent_id IS NULL AND k.active ORDER BY k.created_at DESC")


async def get_key(key_id: str):
    return await get_pool().fetchrow(f"SELECT {_KEY_COLS} {_KEY_FROM} WHERE k.id = $1", key_id)


async def set_key_meta(key_id: str, owner_user_id: Optional[str], environment: Optional[str]) -> None:
    await get_pool().execute(
        "UPDATE api_keys SET owner_user_id = COALESCE($2::uuid, owner_user_id), environment = COALESCE($3, environment) WHERE id = $1",
        key_id, owner_user_id, environment)


async def mark_pending(key_id: str) -> None:
    await get_pool().execute("UPDATE api_keys SET active = false, approval_status = 'pending' WHERE id = $1", key_id)


async def activate_pending(key_id: str) -> bool:
    r = await get_pool().execute(
        "UPDATE api_keys SET active = true, approval_status = 'approved' WHERE id = $1 AND approval_status = 'pending' AND revoked_at IS NULL",
        key_id)
    return r.endswith(" 1")


async def reject_pending(key_id: str) -> None:
    await get_pool().execute("UPDATE api_keys SET approval_status = 'rejected', active = false WHERE id = $1 AND approval_status = 'pending'", key_id)


async def revoke_key(key_id: str, user_id: str) -> bool:
    r = await get_pool().execute(
        "UPDATE api_keys SET active = false, revoked_at = NOW(), revoked_by = $2 WHERE id = $1 AND revoked_at IS NULL", key_id, user_id)
    return r.endswith(" 1")


async def suspend_key(key_id: str) -> bool:
    r = await get_pool().execute(
        "UPDATE api_keys SET active = false, suspended_at = NOW() WHERE id = $1 AND active AND revoked_at IS NULL", key_id)
    return r.endswith(" 1")


async def reactivate_key(key_id: str) -> bool:
    r = await get_pool().execute(
        """UPDATE api_keys SET active = true, suspended_at = NULL
            WHERE id = $1 AND suspended_at IS NOT NULL AND revoked_at IS NULL AND approval_status = 'approved'""", key_id)
    return r.endswith(" 1")


async def mark_rotated(old_key_id: str, new_key_id: str, overlap_hours: float) -> None:
    """Stary klucz ważny jeszcze przez okres nakładania (nie dłużej niż jego dotychczasowe wygaśnięcie)."""
    pool = get_pool()
    await pool.execute(
        """UPDATE api_keys SET rotated_at = NOW(),
                  expires_at = LEAST(COALESCE(expires_at, 'infinity'::timestamptz), NOW() + make_interval(secs => $2))
            WHERE id = $1""", old_key_id, float(overlap_hours) * 3600.0)
    await pool.execute("UPDATE api_keys SET rotated_from_id = $2 WHERE id = $1", new_key_id, old_key_id)


async def keys_overdue_rotation(max_age_days: int):
    return await get_pool().fetch(
        f"""SELECT {_KEY_COLS} {_KEY_FROM}
             WHERE k.active AND k.rotated_at IS NULL AND k.created_at < NOW() - make_interval(days => $1)
             ORDER BY k.created_at""", max_age_days)


# ── Poświadczenia inne niż klucz ─────────────────────────────────────────────────────────────────────────────

async def credentials(agent_id: str):
    return await get_pool().fetch(
        """SELECT c.*, COALESCE(u.full_name, u.email) AS owner_name FROM agent_credentials c
             LEFT JOIN users u ON u.id = c.owner_user_id WHERE c.agent_id = $1 ORDER BY c.created_at DESC""", agent_id)


async def add_credential(agent_id: str, data: dict[str, Any], created_by: str) -> str:
    return str(await get_pool().fetchval(
        """INSERT INTO agent_credentials (agent_id, kind, name, cert_thumbprint, issuer, subject, audience, owner_user_id,
                                          environment, expires_at, created_by)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11) RETURNING id""",
        agent_id, data["kind"], data["name"], data.get("cert_thumbprint"), data.get("issuer"), data.get("subject"),
        data.get("audience"), data.get("owner_user_id"), data.get("environment"), data.get("expires_at"), created_by))


async def revoke_credential(agent_id: str, credential_id: str) -> bool:
    r = await get_pool().execute(
        "UPDATE agent_credentials SET status = 'revoked', revoked_at = NOW() WHERE id = $1 AND agent_id = $2 AND status <> 'revoked'",
        credential_id, agent_id)
    return r.endswith(" 1")


# ── Wnioski i dziennik ───────────────────────────────────────────────────────────────────────────────────────

async def create_request(agent_id: str, kind: str, change: dict[str, Any], previous: dict[str, Any], note: Optional[str],
                         requested_by: str, api_key_id: Optional[str] = None) -> str:
    return str(await get_pool().fetchval(
        """INSERT INTO access_change_requests (agent_id, kind, change, previous, note, requested_by, api_key_id)
           VALUES ($1, $2, $3, $4, $5, $6, $7) RETURNING id""",
        agent_id, kind, change, previous, note, requested_by, api_key_id))


async def get_request(request_id: str):
    return await get_pool().fetchrow(f"SELECT {_REQ_COLS} {_REQ_FROM} WHERE r.id = $1", request_id)


async def requests(agent_id: Optional[str] = None, status: Optional[str] = None, limit: int = 50):
    where, args = [], []
    if agent_id:
        args.append(agent_id); where.append(f"r.agent_id = ${len(args)}")
    if status:
        args.append(status); where.append(f"r.status = ${len(args)}")
    args.append(limit)
    return await get_pool().fetch(
        f"SELECT {_REQ_COLS} {_REQ_FROM} {'WHERE ' + ' AND '.join(where) if where else ''} ORDER BY r.created_at DESC LIMIT ${len(args)}",
        *args)


async def set_request_status(request_id: str, status: str, user_id: str, note: Optional[str]) -> bool:
    r = await get_pool().execute(
        """UPDATE access_change_requests SET status = $2, decided_by = $3, decided_at = NOW(), decision_note = $4
            WHERE id = $1 AND status = 'pending'""", request_id, status, user_id, note)
    return r.endswith(" 1")


async def apply_models(agent_id: str, allowed_models: Optional[list[str]], model_id: Optional[str]) -> None:
    await get_pool().execute(
        """UPDATE agents SET allowed_models = COALESCE($2::text[], allowed_models), model_id = COALESCE($3, model_id),
                  updated_at = NOW() WHERE id = $1""", agent_id, allowed_models, model_id)


async def apply_pii_mode(agent_id: str, pii_mode: str) -> None:
    await get_pool().execute("UPDATE agents SET pii_mode = $2, updated_at = NOW() WHERE id = $1", agent_id, pii_mode)


async def log_event(kind: str, actor_id: Optional[str], agent_id: Optional[str] = None, api_key_id: Optional[str] = None,
                    credential_id: Optional[str] = None, detail: Optional[dict[str, Any]] = None) -> None:
    await get_pool().execute(
        """INSERT INTO access_events (kind, actor_id, agent_id, api_key_id, credential_id, detail)
           VALUES ($1, $2, $3, $4, $5, $6)""", kind, actor_id, agent_id, api_key_id, credential_id, detail or {})


async def history(agent_id: str, limit: int = 200):
    """Historia dostępu: dziennik dostępu (051) ∪ wnioski o narzędzia (050) ∪ decyzje cyklu życia systemu (034)."""
    return await get_pool().fetch(
        """SELECT * FROM (
             SELECT e.created_at AS at, 'access' AS source, e.kind, e.detail, e.api_key_id::text AS ref,
                    COALESCE(u.full_name, u.email) AS actor_name
               FROM access_events e LEFT JOIN users u ON u.id = e.actor_id WHERE e.agent_id = $1
             UNION ALL
             SELECT COALESCE(c.decided_at, c.created_at), 'tools', 'tools_' || c.status, c.change, c.id::text,
                    COALESCE(du.full_name, du.email, ru.full_name, ru.email)
               FROM tool_policy_changes c LEFT JOIN users ru ON ru.id = c.requested_by LEFT JOIN users du ON du.id = c.decided_by
              WHERE c.agent_id = $1
             UNION ALL
             SELECT COALESCE(q.decided_at, q.created_at), 'lifecycle', 'lifecycle_' || q.status,
                    jsonb_build_object('target_stage', q.target_stage), q.id::text, COALESCE(u.full_name, u.email)
               FROM approval_requests q JOIN agents a ON a.ai_system_id = q.system_id
               LEFT JOIN users u ON u.id = q.requested_by
              WHERE a.id = $1
           ) h ORDER BY at DESC LIMIT $2""", agent_id, limit)


async def activity(agent_id: str, days: int = 30):
    """Wywołania per poświadczenie (id klucza z atrybucji, E8.2) i bramka (hostowana / nazwa LGW)."""
    return await get_pool().fetch(
        """SELECT a.metadata -> 'attribution' ->> 'api_key_id' AS api_key_id, k.key_prefix, k.name AS key_name,
                  COALESCE(g.name, '') AS gateway_name, COUNT(*) AS calls,
                  COUNT(*) FILTER (WHERE a.policy_result = 'blocked') AS blocked, MAX(a.time) AS last_at
             FROM audit_log a
             LEFT JOIN api_keys k ON k.id::text = a.metadata -> 'attribution' ->> 'api_key_id'
             LEFT JOIN gateways g ON g.id::text = a.metadata ->> 'gateway_id'
            WHERE a.agent_id = $1 AND a.time > NOW() - make_interval(days => $2)
            GROUP BY 1, 2, 3, 4 ORDER BY calls DESC LIMIT 50""", agent_id, days)


async def overview_agents():
    return await get_pool().fetch(
        """SELECT a.id, a.name, a.status, a.owner_user_id, a.tool_policy_mode, a.requires_oversight, s.lifecycle_stage,
                  (SELECT COUNT(*) FROM api_keys k WHERE k.agent_id = a.id AND k.active) AS keys
             FROM agents a LEFT JOIN ai_systems s ON s.id = a.ai_system_id
            WHERE a.status <> 'retired' ORDER BY a.name""")


async def summary(max_age_days: int) -> dict[str, int]:
    """Blok „dostęp agentów” widoku CTO i pakietów (051) — same liczby, bez list z sekretami."""
    r = await get_pool().fetchrow(
        """SELECT
             (SELECT COUNT(*) FROM api_keys WHERE active AND rotated_at IS NULL
                AND created_at < NOW() - make_interval(days => $1)) AS keys_overdue_rotation,
             (SELECT COUNT(*) FROM api_keys WHERE active AND agent_id IS NULL) AS shared_keys,
             (SELECT COUNT(*) FROM api_keys WHERE active AND (last_used_at IS NULL OR last_used_at < NOW() - interval '30 days')) AS keys_unused,
             (SELECT COUNT(*) FROM api_keys WHERE active AND owner_user_id IS NULL) AS keys_without_owner,
             (SELECT COUNT(*) FROM access_change_requests WHERE status = 'pending') AS requests_pending,
             (SELECT COUNT(*) FROM agent_credentials WHERE status = 'active') AS other_credentials""", max_age_days)
    return {k: int(r[k] or 0) for k in r.keys()}
