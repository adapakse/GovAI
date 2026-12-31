"""Repozytorium bramek Local Gateway (gateways, gateway_enrollment_tokens). Jedyne miejsce SQL."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from database import get_pool

_GATEWAY_COLUMNS = """id, tenant_id, name, environment, status, deployment_kind, gateway_version,
                      bundle_version, outbox_pending, last_seen_at, enrolled_at, revoked_at,
                      created_by, created_at, updated_at, content_url"""


async def list_gateways():
    pool = get_pool()
    return await pool.fetch(f"SELECT {_GATEWAY_COLUMNS} FROM gateways ORDER BY environment, name")


async def get_gateway(gateway_id: str):
    pool = get_pool()
    return await pool.fetchrow(f"SELECT {_GATEWAY_COLUMNS} FROM gateways WHERE id = $1", gateway_id)


async def insert_gateway(gateway_id: str, name: str, environment: str, created_by: str):
    pool = get_pool()
    return await pool.fetchrow(
        f"""INSERT INTO gateways (id, name, environment, created_by)
            VALUES ($1, $2, $3, $4)
            RETURNING {_GATEWAY_COLUMNS}""",
        gateway_id, name, environment, created_by,
    )


async def insert_enrollment_token(token_id: str, gateway_id: str, token_hash: str,
                                  expires_at: datetime, created_by: str) -> None:
    pool = get_pool()
    # Nowy token unieważnia poprzednie nieużyte tokeny tej bramki.
    await pool.execute(
        "UPDATE gateway_enrollment_tokens SET used_at = NOW() WHERE gateway_id = $1 AND used_at IS NULL",
        gateway_id,
    )
    await pool.execute(
        """INSERT INTO gateway_enrollment_tokens (id, gateway_id, token_hash, expires_at, created_by)
           VALUES ($1, $2, $3, $4, $5)""",
        token_id, gateway_id, token_hash, expires_at, created_by,
    )


async def revoke_gateway(gateway_id: str):
    pool = get_pool()
    await pool.execute(
        "UPDATE gateway_enrollment_tokens SET used_at = NOW() WHERE gateway_id = $1 AND used_at IS NULL",
        gateway_id,
    )
    return await pool.fetchrow(
        f"""UPDATE gateways SET status = 'revoked', revoked_at = NOW(), updated_at = NOW()
            WHERE id = $1 AND status <> 'revoked'
            RETURNING {_GATEWAY_COLUMNS}""",
        gateway_id,
    )


# ── Rejestracja z bramki (tryb platformy: organizacja nie jest jeszcze znana) ──────────

async def find_enrollment_token(token_hash: str):
    """Ważny, nieużyty token po skrócie — razem z organizacją i bramką."""
    pool = get_pool()
    return await pool.fetchrow(
        """SELECT t.id, t.tenant_id, t.gateway_id, g.status AS gateway_status
           FROM gateway_enrollment_tokens t
           JOIN gateways g ON g.id = t.gateway_id
           WHERE t.token_hash = $1 AND t.used_at IS NULL AND t.expires_at > NOW()""",
        token_hash,
    )


async def complete_enrollment(token_id: str, gateway_id: str, signing_pubkey: str,
                              encryption_pubkey: str, deployment_kind: Optional[str],
                              gateway_version: Optional[str]):
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            used = await conn.execute(
                "UPDATE gateway_enrollment_tokens SET used_at = NOW() WHERE id = $1 AND used_at IS NULL",
                token_id,
            )
            if used != "UPDATE 1":
                return None
            return await conn.fetchrow(
                f"""UPDATE gateways
                    SET status = 'active', signing_pubkey = $2, encryption_pubkey = $3,
                        deployment_kind = $4, gateway_version = $5, enrolled_at = NOW(),
                        last_seen_at = NOW(), updated_at = NOW()
                    WHERE id = $1 AND status = 'pending'
                    RETURNING {_GATEWAY_COLUMNS}""",
                gateway_id, signing_pubkey, encryption_pubkey, deployment_kind, gateway_version,
            )


# ── Pakiet konfiguracji (E2.2) — stan organizacji w jej kontekście RLS ─────────────────

async def bundle_tenant():
    pool = get_pool()
    return await pool.fetchrow(
        """SELECT t.id, t.slug, t.status, t.is_demo, ls.lifecycle_enforced
             FROM tenants t, LATERAL tenant_lifecycle_settings(t.id) ls WHERE t.id = current_tenant_id()""")


async def bundle_agents():
    pool = get_pool()
    return await pool.fetch(
        """SELECT a.id, a.name, a.status, a.risk_level, a.requires_oversight, a.model_id, a.allowed_models, a.pii_mode,
                  a.pii_profile, a.feature_rules, a.allowed_data_cats, a.monthly_budget_eur, a.budget_enforcement,
                  a.annex_iii_cat, a.owner_email, a.team, a.failover_allowed,
                  a.tool_policy_mode, a.tool_default, a.tool_rules, lg.lifecycle_stage
           FROM agents a, LATERAL agent_lifecycle_gate(a.id) lg WHERE a.status <> 'retired' ORDER BY a.id""")


async def bundle_policies():
    pool = get_pool()
    return await pool.fetch(
        """SELECT policy_code, name, rule_type, priority, condition_json, action_json
           FROM policies WHERE active = true ORDER BY priority, policy_code""")


async def bundle_api_keys():
    pool = get_pool()
    return await pool.fetch(
        """SELECT id, key_hash, agent_id, expires_at, attribution, pilot FROM api_keys
           WHERE active = true AND (expires_at IS NULL OR expires_at > NOW()) ORDER BY id""")


async def bundle_providers():
    """Dostawcy widoczni organizacji — własni (bez kluczy) i platformy tylko dla demo (zasada bramki).

    Bez filtra is_healthy: zdrowie liczone z platformy nie mówi nic o osiągalności zasobu z sieci klienta (prywatny
    endpoint widoczny tylko dla bramki lokalnej — incydent INT 22–25.12.2026, migracja 049). Bramka lokalna ma własne
    ponowienia i wyłącznik obwodu (0.3.0). Wyłączenie dostawcy dla bramki lokalnej: active = false."""
    pool = get_pool()
    return await pool.fetch(
        """SELECT p.id, p.name, p.provider_type, p.model_ids, p.base_url, p.max_data_sensitivity,
                  p.priority, p.api_version
           FROM providers p
           WHERE p.active = true
             AND (p.tenant_id = current_tenant_id()
                  OR (p.tenant_id IS NULL AND EXISTS (SELECT 1 FROM tenants t WHERE t.id = current_tenant_id() AND t.is_demo)))
           ORDER BY p.id""")


# ── API brzegowe (E2.3): uwierzytelnianie, polecenia, zdarzenia, heartbeat ────────────────

async def gateway_auth_record(gateway_id: str):
    """Dane do weryfikacji podpisu — tryb platformy (organizacja wynika z bramki)."""
    pool = get_pool()
    return await pool.fetchrow(
        "SELECT id, tenant_id, status, signing_pubkey, log_level FROM gateways WHERE id = $1", gateway_id)


async def set_content_url(gateway_id: str, content_url: Optional[str]):
    """Adres strony podglądu treści bramki w sieci klienta (E4.1) — tylko do budowy linku w panelu."""
    pool = get_pool()
    return await pool.fetchrow(
        f"UPDATE gateways SET content_url = $2, updated_at = NOW() WHERE id = $1 RETURNING {_GATEWAY_COLUMNS}",
        gateway_id, content_url)


async def record_journal_anchor(gateway_id: str, seq: int, head: str) -> str:
    """Kotwica łańcucha skrótów lokalnego dziennika treści (E3.4). Zwraca: new | same | conflict (ten sam seq,
    inny skrót — dziennik przepisany) | regressed (seq mniejszy niż ostatnia kotwica — dziennik skrócony)."""
    pool = get_pool()
    row = await pool.fetchrow(
        "SELECT head FROM gateway_journal_anchors WHERE gateway_id = $1 AND seq = $2", gateway_id, seq)
    if row:
        return "same" if row["head"] == head else "conflict"
    last = await pool.fetchrow(
        "SELECT seq FROM gateway_journal_anchors WHERE gateway_id = $1 ORDER BY seq DESC LIMIT 1", gateway_id)
    if last and last["seq"] > seq:
        return "regressed"
    await pool.execute(
        "INSERT INTO gateway_journal_anchors (gateway_id, seq, head) VALUES ($1, $2, $3) ON CONFLICT DO NOTHING",
        gateway_id, seq, head)
    return "new"


async def list_journal_anchors(gateway_id: str, after_seq: int = 0, limit: int = 500):
    pool = get_pool()
    return await pool.fetch(
        "SELECT seq, head, received_at FROM gateway_journal_anchors WHERE gateway_id = $1 AND seq > $2 "
        "ORDER BY seq LIMIT $3", gateway_id, after_seq, limit)


async def rotate_gateway_keys(gateway_id: str, signing_pubkey: str, encryption_pubkey: str):
    """Rotacja kluczy bramki (żądanie podpisane starym kluczem — routers/edge.py). Tylko bramka aktywna."""
    pool = get_pool()
    return await pool.fetchrow(
        f"""UPDATE gateways SET signing_pubkey = $2, encryption_pubkey = $3, updated_at = NOW()
            WHERE id = $1 AND status = 'active' RETURNING {_GATEWAY_COLUMNS}""",
        gateway_id, signing_pubkey, encryption_pubkey)


async def register_nonce(gateway_id: str, nonce: str) -> bool:
    """True = nonce nowy (zapisany); False = powtórzenie. Stare nonce sprzątane przy okazji."""
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("DELETE FROM gateway_nonces WHERE seen_at < NOW() - INTERVAL '15 minutes' AND gateway_id = $1", gateway_id)
            status = await conn.execute(
                "INSERT INTO gateway_nonces (gateway_id, nonce) VALUES ($1, $2) ON CONFLICT DO NOTHING",
                gateway_id, nonce)
    return status == "INSERT 0 1"


async def touch_heartbeat(gateway_id: str, gateway_version: Optional[str], bundle_digest: Optional[str],
                          outbox_pending: Optional[int], deployment_kind: Optional[str]) -> None:
    pool = get_pool()
    await pool.execute(
        """UPDATE gateways SET last_seen_at = NOW(), updated_at = NOW(),
               gateway_version = COALESCE($2, gateway_version),
               outbox_pending = COALESCE($3, outbox_pending),
               deployment_kind = COALESCE($4, deployment_kind),
               bundle_version = COALESCE($5, bundle_version)
           WHERE id = $1""",
        gateway_id, gateway_version, outbox_pending, deployment_kind,
        int(bundle_digest[:15], 16) if bundle_digest else None,
    )


async def mark_bundle_delivered(gateway_id: str, digest: str) -> None:
    pool = get_pool()
    await pool.execute("UPDATE gateways SET bundle_version = $2, last_seen_at = NOW() WHERE id = $1",
                       gateway_id, int(digest[:15], 16))


async def insert_command(command_id: str, gateway_id: str, command: str, params: dict, created_by: str):
    pool = get_pool()
    return await pool.fetchrow(
        """INSERT INTO gateway_commands (id, gateway_id, command, params, created_by)
           VALUES ($1, $2, $3, $4::jsonb, $5)
           RETURNING id, gateway_id, command, params, status, created_at, expires_at""",
        command_id, gateway_id, command, params, created_by)


async def list_commands(gateway_id: str, limit: int = 50):
    pool = get_pool()
    return await pool.fetch(
        """SELECT id, command, params, status, result, created_at, delivered_at, acked_at, expires_at
           FROM gateway_commands WHERE gateway_id = $1 ORDER BY created_at DESC LIMIT $2""", gateway_id, limit)


async def pending_commands_for_delivery(gateway_id: str):
    """Polecenia do dostarczenia; oznaczane 'delivered' (ponowne pobranie przed ack zwraca je znowu)."""
    pool = get_pool()
    await pool.execute(
        "UPDATE gateway_commands SET status = 'expired' WHERE gateway_id = $1 AND status IN ('pending','delivered') AND expires_at < NOW()",
        gateway_id)
    rows = await pool.fetch(
        """UPDATE gateway_commands SET status = 'delivered', delivered_at = COALESCE(delivered_at, NOW())
           WHERE gateway_id = $1 AND status IN ('pending', 'delivered')
           RETURNING id, command, params, created_at, expires_at""", gateway_id)
    return rows


async def ack_command(gateway_id: str, command_id: str, ok: bool, result: Optional[dict]):
    pool = get_pool()
    return await pool.fetchrow(
        """UPDATE gateway_commands SET status = $3, acked_at = NOW(), result = $4::jsonb
           WHERE id = $2 AND gateway_id = $1 AND status IN ('pending', 'delivered')
           RETURNING id, status""",
        gateway_id, command_id, "acked" if ok else "failed", result or {})


async def import_events(gateway_id: str, audit_rows: list[tuple], oversight_rows: list[tuple],
                        seen: list[tuple]) -> tuple[int, int]:
    """Zapis partii w jednej transakcji: audyt, nadzór, znaczniki widzianych zdarzeń.
    Zwraca (zaimportowane, pominięte jako duplikaty)."""
    pool = get_pool()
    imported = skipped = 0
    async with pool.acquire() as conn:
        async with conn.transaction():
            for (event_id, seq), audit_row, oversight_row in zip(seen, audit_rows, oversight_rows):
                status = await conn.execute(
                    "INSERT INTO gateway_events_seen (gateway_id, event_id, seq) VALUES ($1, $2, $3) ON CONFLICT DO NOTHING",
                    gateway_id, event_id, seq)
                if status != "INSERT 0 1":
                    skipped += 1
                    continue
                if audit_row is not None:
                    await conn.execute(_EDGE_AUDIT_INSERT, *audit_row)
                if oversight_row is not None:
                    await conn.execute(_EDGE_OVERSIGHT_INSERT, *oversight_row)
                imported += 1
            if seen:
                max_seq = max(s for _, s in seen)
                await conn.execute(
                    """UPDATE gateways SET last_event_seq = GREATEST(COALESCE(last_event_seq, 0), $2),
                           event_gaps = event_gaps + $3, last_seen_at = NOW()
                       WHERE id = $1""",
                    gateway_id, max_seq, 0)
    return imported, skipped


async def last_event_seq(gateway_id: str) -> Optional[int]:
    pool = get_pool()
    return await pool.fetchval("SELECT last_event_seq FROM gateways WHERE id = $1", gateway_id)


async def add_event_gaps(gateway_id: str, gaps: int) -> None:
    if gaps <= 0:
        return
    pool = get_pool()
    await pool.execute("UPDATE gateways SET event_gaps = event_gaps + $2 WHERE id = $1", gateway_id, gaps)


# Zdarzenia z bramki — tylko metadane (lista pól w routers/edge.py). call_id = event_id.
_EDGE_AUDIT_INSERT = """
INSERT INTO audit_log (
    time, agent_id, agent_name, task_id, call_id, event_type,
    policy_result, policy_id, pii_categories, pii_count,
    input_hash, output_hash, model_used, latency_ms,
    tokens_in, tokens_out, cost_eur, block_reason, metadata,
    data_sensitivity, provider_id
) VALUES (
    $1, $2::uuid, $3, $4, $5::uuid, $6,
    $7::audit_result, $8, $9::text[], $10,
    $11, $12, $13, $14,
    $15, $16, $17, $18, $19::jsonb,
    $20::data_sensitivity_level, $21::uuid
)
"""

_EDGE_OVERSIGHT_INSERT = """
INSERT INTO oversight_queue (
    id, agent_id, task_id, decision_type, agent_decision, input_hash, status, ttl_expires_at, created_at, gateway_id
) VALUES ($1::uuid, $2::uuid, $3, $4, $5, $6, 'pending', $7, $8, $9::uuid)
ON CONFLICT DO NOTHING
"""


async def known_agent_ids(agent_ids: list[str]) -> set[str]:
    """Agenci organizacji bieżącego kontekstu spośród podanych — audit_log.agent_id nie ma FK,
    więc import zdarzeń z bramki sprawdza przynależność sam (obcy agent = odrzucenie partii)."""
    if not agent_ids:
        return set()
    pool = get_pool()
    rows = await pool.fetch("SELECT id FROM agents WHERE id = ANY($1::uuid[])", agent_ids)
    return {str(r["id"]) for r in rows}
