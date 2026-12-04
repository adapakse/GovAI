"""Repozytorium bramek Local Gateway (gateways, gateway_enrollment_tokens). Jedyne miejsce SQL."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from database import get_pool

_GATEWAY_COLUMNS = """id, tenant_id, name, environment, status, deployment_kind, gateway_version,
                      bundle_version, outbox_pending, last_seen_at, enrolled_at, revoked_at,
                      created_by, created_at, updated_at"""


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
