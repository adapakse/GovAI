"""
Repozytorium SSO i MFA (048) — JEDYNE miejsce z SQL dla tenant_sso, tenant_sso_domains, user_recovery_codes,
auth_events i kolumn MFA w users.

Konfiguracja organizacji: w kontekście organizacji (RLS). Funkcje *_platform: w platform_db() — wyłącznie
logowanie (discover, start, callback, enforce) i panel super-admina.
"""
from __future__ import annotations

from typing import Any, Optional

from database import get_pool

_CFG = """s.id, s.tenant_id, s.provider_kind, s.display_name, s.entra_tenant_id, s.issuer, s.client_id,
          s.client_secret_encrypted, s.scopes, s.email_claim, s.name_claim, s.groups_claim, s.group_role_map,
          s.default_role, s.enabled, s.enforce, s.jit_provisioning, s.last_test_at, s.last_test_ok,
          s.last_test_error, s.created_at, s.updated_at"""


# ── Konfiguracja (kontekst organizacji) ─────────────────────────────────────────

async def get_config():
    return await get_pool().fetchrow(f"SELECT {_CFG} FROM tenant_sso s")


async def upsert_config(values: dict[str, Any]) -> None:
    cols = list(values)
    placeholders = ", ".join(f"${i}" for i in range(1, len(cols) + 1))
    updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in cols)
    await get_pool().execute(
        f"""INSERT INTO tenant_sso ({', '.join(cols)}) VALUES ({placeholders})
            ON CONFLICT (tenant_id) DO UPDATE SET {updates}, updated_at = NOW()""",
        *values.values(),
    )


async def delete_config() -> None:
    await get_pool().execute("DELETE FROM tenant_sso")


async def set_test_result(ok: bool, error: Optional[str]) -> None:
    await get_pool().execute(
        "UPDATE tenant_sso SET last_test_at = NOW(), last_test_ok = $1, last_test_error = $2", ok, error)


async def list_domains():
    return await get_pool().fetch(
        "SELECT id, domain, verify_token, verified, verified_at, verified_by, created_at FROM tenant_sso_domains ORDER BY domain")


async def domain_taken(domain: str) -> bool:
    return bool(await get_pool().fetchval("SELECT sso_domain_taken($1)", domain))


async def add_domain(domain: str) -> str:
    return str(await get_pool().fetchval("INSERT INTO tenant_sso_domains (domain) VALUES ($1) RETURNING id", domain))


async def get_domain(domain_id: str):
    return await get_pool().fetchrow(
        "SELECT id, domain, verify_token, verified FROM tenant_sso_domains WHERE id = $1", domain_id)


async def delete_domain(domain_id: str) -> bool:
    return (await get_pool().execute("DELETE FROM tenant_sso_domains WHERE id = $1", domain_id)) != "DELETE 0"


async def mark_domain_verified(domain_id: str, by: str) -> None:
    await get_pool().execute(
        "UPDATE tenant_sso_domains SET verified = true, verified_at = NOW(), verified_by = $2 WHERE id = $1",
        domain_id, by)


async def has_verified_domain() -> bool:
    return bool(await get_pool().fetchval("SELECT EXISTS (SELECT 1 FROM tenant_sso_domains WHERE verified)"))


async def exempt_users():
    return await get_pool().fetch(
        "SELECT id, email, full_name, status FROM users WHERE sso_exempt ORDER BY email")


async def active_exempt_count() -> int:
    return int(await get_pool().fetchval("SELECT count(*) FROM users WHERE sso_exempt AND status = 'active'"))


async def set_sso_exempt(user_id: str, exempt: bool) -> bool:
    return (await get_pool().execute(
        "UPDATE users SET sso_exempt = $2, updated_at = NOW() WHERE id = $1", user_id, exempt)) != "UPDATE 0"


# ── Logowanie (platform_db) ─────────────────────────────────────────────────────

async def discover_platform(domain: str, tenant_id: Optional[str]):
    """Dostawca dla zweryfikowanej domeny e-mail (aktywna organizacja, SSO włączone)."""
    return await get_pool().fetchrow(
        """SELECT t.id AS tenant_id, t.slug, s.display_name
             FROM tenant_sso_domains d
             JOIN tenant_sso s ON s.tenant_id = d.tenant_id
             JOIN tenants t ON t.id = d.tenant_id
            WHERE d.domain = $1 AND d.verified AND s.enabled
              AND t.status = 'active' AND t.deleted_at IS NULL
              AND ($2::uuid IS NULL OR t.id = $2::uuid)""",
        domain, tenant_id)


async def config_by_slug_platform(slug: str):
    return await get_pool().fetchrow(
        f"""SELECT {_CFG}, t.slug AS tenant_slug FROM tenant_sso s JOIN tenants t ON t.id = s.tenant_id
            WHERE t.slug = $1 AND s.enabled AND t.status = 'active' AND t.deleted_at IS NULL""", slug)


async def config_by_tenant_platform(tenant_id: str):
    return await get_pool().fetchrow(
        f"SELECT {_CFG} FROM tenant_sso s WHERE s.tenant_id = $1 AND s.enabled", tenant_id)


async def tenant_domain_platform(tenant_id: str, domain: str):
    return await get_pool().fetchrow(
        "SELECT domain, verified FROM tenant_sso_domains WHERE tenant_id = $1 AND domain = $2", tenant_id, domain)


async def enforced_for_platform(tenant_id: str, domain: str) -> bool:
    """Czy logowanie hasłem jest zablokowane dla konta z tej domeny w tej organizacji."""
    return bool(await get_pool().fetchval(
        """SELECT EXISTS (SELECT 1 FROM tenant_sso s JOIN tenant_sso_domains d ON d.tenant_id = s.tenant_id
                           WHERE s.tenant_id = $1 AND d.domain = $2 AND s.enabled AND s.enforce)""",
        tenant_id, domain))


async def user_in_tenant_platform(tenant_id: str, email: str):
    return await get_pool().fetchrow(
        "SELECT id, status FROM users WHERE tenant_id = $1 AND lower(email) = $2", tenant_id, email.lower())


async def sso_status_platform() -> dict[str, dict]:
    rows = await get_pool().fetch(
        """SELECT s.tenant_id, s.provider_kind, s.display_name, s.enabled, s.enforce,
                  (SELECT count(*) FROM tenant_sso_domains d WHERE d.tenant_id = s.tenant_id) AS domains,
                  (SELECT count(*) FROM tenant_sso_domains d WHERE d.tenant_id = s.tenant_id AND d.verified) AS verified
             FROM tenant_sso s""")
    return {str(r["tenant_id"]): {k: r[k] for k in ("provider_kind", "display_name", "enabled", "enforce",
                                                      "domains", "verified")} for r in rows}


async def tenant_domains_platform(tenant_id: str):
    return await get_pool().fetch(
        "SELECT id, domain, verified, verified_at, verified_by FROM tenant_sso_domains WHERE tenant_id = $1 ORDER BY domain",
        tenant_id)


async def verify_domain_platform(tenant_id: str, domain_id: str, by: str) -> Optional[str]:
    return await get_pool().fetchval(
        """UPDATE tenant_sso_domains SET verified = true, verified_at = NOW(), verified_by = $3
            WHERE tenant_id = $1 AND id = $2 RETURNING domain""", tenant_id, domain_id, by)


# ── MFA ─────────────────────────────────────────────────────────────────────────

async def mfa_state(user_id: str):
    return await get_pool().fetchrow(
        """SELECT id, tenant_id, email, mfa_enabled, mfa_totp_secret_encrypted, mfa_last_step, password_hash
             FROM users WHERE id = $1""", user_id)


async def set_pending_secret(user_id: str, secret_encrypted: str) -> None:
    await get_pool().execute(
        """UPDATE users SET mfa_totp_secret_encrypted = $2, mfa_enabled = false, mfa_last_step = NULL,
                            updated_at = NOW() WHERE id = $1""", user_id, secret_encrypted)


async def enable_mfa(user_id: str, step: int) -> None:
    await get_pool().execute(
        """UPDATE users SET mfa_enabled = true, mfa_enrolled_at = NOW(), mfa_last_step = $2, updated_at = NOW()
            WHERE id = $1""", user_id, step)


async def consume_step(user_id: str, step: int) -> bool:
    """Atomowo zapisuje użyty krok TOTP; False = krok już użyty (ponowne użycie kodu)."""
    return await get_pool().fetchval(
        """UPDATE users SET mfa_last_step = $2 WHERE id = $1 AND (mfa_last_step IS NULL OR mfa_last_step < $2)
           RETURNING true""", user_id, step) is not None


async def clear_mfa(user_id: str) -> None:
    pool = get_pool()
    await pool.execute(
        """UPDATE users SET mfa_enabled = false, mfa_totp_secret_encrypted = NULL, mfa_enrolled_at = NULL,
                            mfa_last_step = NULL, updated_at = NOW() WHERE id = $1""", user_id)
    await pool.execute("DELETE FROM user_recovery_codes WHERE user_id = $1", user_id)


async def replace_recovery_codes(user_id: str, tenant_id: str, hashes: list[str]) -> None:
    pool = get_pool()
    await pool.execute("DELETE FROM user_recovery_codes WHERE user_id = $1", user_id)
    await pool.executemany(
        "INSERT INTO user_recovery_codes (user_id, tenant_id, code_hash) VALUES ($1, $2, $3)",
        [(user_id, tenant_id, h) for h in hashes])


async def unused_recovery_codes(user_id: str):
    return await get_pool().fetch(
        "SELECT id, code_hash FROM user_recovery_codes WHERE user_id = $1 AND used_at IS NULL", user_id)


async def use_recovery_code(code_id: str) -> bool:
    return await get_pool().fetchval(
        "UPDATE user_recovery_codes SET used_at = NOW() WHERE id = $1 AND used_at IS NULL RETURNING true",
        code_id) is not None


async def recovery_codes_left(user_id: str) -> int:
    return int(await get_pool().fetchval(
        "SELECT count(*) FROM user_recovery_codes WHERE user_id = $1 AND used_at IS NULL", user_id))


# ── Dziennik logowań ────────────────────────────────────────────────────────────

async def log_event(tenant_id: str, user_id: Optional[str], email: Optional[str], method: str, result: str,
                    reason: Optional[str] = None, ip: Optional[str] = None) -> None:
    """Wołane w platform_db (logowanie) albo w kontekście organizacji — tenant_id z rekordu konta, nie od klienta."""
    await get_pool().execute(
        """INSERT INTO auth_events (tenant_id, user_id, email, method, result, reason, ip_address)
           VALUES ($1, $2, $3, $4, $5, $6, $7)""",
        tenant_id, user_id, (email or "")[:254] or None, method, result, (reason or "")[:200] or None, ip)


async def list_events(limit: int = 100):
    return await get_pool().fetch(
        """SELECT id, user_id, email, method, result, reason, ip_address, created_at
             FROM auth_events ORDER BY created_at DESC LIMIT $1""", limit)


# ── Konta zakładane przy pierwszym logowaniu SSO (kontekst organizacji) ─────────

async def role_exists(code: str) -> bool:
    return bool(await get_pool().fetchval(
        "SELECT EXISTS (SELECT 1 FROM roles WHERE tenant_id = current_tenant_id() AND code = $1)", code))


async def set_user_roles(user_id: str, role_codes: list[str]) -> None:
    """Role konta JIT: dokładnie podane (rola z enumu users.role nadana triggerem 031 jest zastępowana)."""
    pool = get_pool()
    await pool.execute("DELETE FROM user_roles WHERE user_id = $1", user_id)
    await pool.execute(
        """INSERT INTO user_roles (user_id, role_id)
           SELECT $1, r.id FROM roles r WHERE r.tenant_id = current_tenant_id() AND r.code = ANY($2::text[])
           ON CONFLICT DO NOTHING""", user_id, role_codes)
