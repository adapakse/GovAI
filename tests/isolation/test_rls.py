"""
Baza: Row Level Security dla roli aplikacji govai_app (bez superużytkownika).
Każdy test działa w transakcji wycofywanej na końcu — nic nie zostaje w bazie.
"""
from __future__ import annotations

import asyncio
import uuid

import asyncpg
import pytest

from conftest import app_dsn


def in_tx(fn, tenant_id=None, platform=False):
    """Uruchamia fn(conn) jako govai_app w transakcji (z kontekstem organizacji
    albo platformy, albo bez kontekstu) i zawsze ją wycofuje."""
    async def runner():
        conn = await asyncpg.connect(app_dsn())
        result = None
        try:
            tx = conn.transaction()
            await tx.start()
            try:
                if tenant_id:
                    await conn.execute("SELECT set_config('app.tenant_id', $1, true)", tenant_id)
                if platform:
                    await conn.execute("SELECT set_config('app.platform', 'on', true)")
                result = await fn(conn)
            finally:
                await tx.rollback()
        finally:
            await conn.close()
        return result
    return asyncio.run(runner())


def test_connected_as_non_superuser():
    async def q(conn):
        return await conn.fetchrow(
            "SELECT current_user AS u, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
    row = in_tx(q)
    assert row["u"] == "govai_app"
    assert row["rolsuper"] is False and row["rolbypassrls"] is False


@pytest.mark.parametrize("table", ["agents", "audit_log", "users", "policies", "api_keys",
                                   "oversight_queue", "refresh_tokens", "app_settings_values", "tenants"])
def test_no_context_sees_nothing(orgs, table):
    async def q(conn):
        return await conn.fetchval(f"SELECT count(*) FROM {table}")
    assert in_tx(q) == 0


def test_no_context_catalogs_show_platform_rows_only(orgs):
    async def q(conn):
        return (await conn.fetchval("SELECT count(*) FROM providers WHERE tenant_id IS NOT NULL"),
                await conn.fetchval("SELECT count(*) FROM ai_act_requirements WHERE tenant_id IS NOT NULL"))
    assert in_tx(q) == (0, 0)


@pytest.mark.parametrize("direction", ["A->B", "B->A"])
@pytest.mark.parametrize("table", ["agents", "audit_log", "users", "policies", "api_keys",
                                   "oversight_queue", "refresh_tokens", "app_settings_values",
                                   "providers", "ai_act_requirements"])
def test_tenant_context_sees_only_own_rows(orgs, direction, table):
    actor, other = orgs if direction == "A->B" else orgs[::-1]

    async def q(conn):
        return [str(r["tenant_id"]) if r["tenant_id"] else None
                for r in await conn.fetch(f"SELECT DISTINCT tenant_id FROM {table}")]
    tenants = set(in_tx(q, tenant_id=actor.id))
    assert other.id not in tenants
    assert tenants <= {actor.id, None}
    if table in ("providers", "ai_act_requirements", "agents", "users", "policies", "api_keys",
                 "oversight_queue", "audit_log", "app_settings_values"):
        assert actor.id in tenants, f"{table}: brak własnych wierszy {actor.label} w kontekście"


def test_tenants_table_shows_only_self(orgs):
    a, b = orgs

    async def q(conn):
        return [str(r["id"]) for r in await conn.fetch("SELECT id FROM tenants")]
    assert in_tx(q, tenant_id=a.id) == [a.id]


def test_select_foreign_row_by_id_returns_nothing(orgs):
    a, b = orgs

    async def q(conn):
        return [
            await conn.fetchval("SELECT count(*) FROM agents WHERE id = $1", uuid.UUID(b.agent_id)),
            await conn.fetchval("SELECT count(*) FROM users WHERE id = $1", uuid.UUID(b.partner_id)),
            await conn.fetchval("SELECT count(*) FROM api_keys WHERE id = $1", uuid.UUID(b.api_key_id)),
            await conn.fetchval("SELECT count(*) FROM providers WHERE id = $1", uuid.UUID(b.provider_id)),
            await conn.fetchval("SELECT count(*) FROM audit_log WHERE call_id = $1", uuid.UUID(b.audit_call_id)),
        ]
    assert in_tx(q, tenant_id=a.id) == [0, 0, 0, 0, 0]


INSERT_FOREIGN = {
    "agents": ("INSERT INTO agents (tenant_id, name, owner_name, owner_email) VALUES ($1, 'x', 'x', 'x')", ()),
    "users": ("INSERT INTO users (tenant_id, email, full_name, role) VALUES ($1, 'rls@x.test', 'x', 'reviewer')", ()),
    "policies": ("INSERT INTO policies (tenant_id, name, level, rule_type) VALUES ($1, 'x', 'org', 'deny')", ()),
    "providers": ("INSERT INTO providers (tenant_id, name, provider_type) VALUES ($1, 'x', 'custom')", ()),
    "ai_act_requirements": ("INSERT INTO ai_act_requirements (tenant_id, risk_level, article_ref, "
                            "requirement_title, requirement_text) VALUES ($1, 'minimal', 'x', 'x', 'x')", ()),
    "audit_log": ("INSERT INTO audit_log (tenant_id, agent_id, event_type, policy_result) "
                  "VALUES ($1, gen_random_uuid(), 'x', 'allowed')", ()),
    "app_settings_values": ("INSERT INTO app_settings_values (tenant_id, key, value) "
                            "VALUES ($1, 'pagination.audit_default_limit', '5')", ()),
    # model uprawnień (031)
    "roles": ("INSERT INTO roles (tenant_id, code, name) VALUES ($1, 'rls-x', 'x')", ()),
    "org_units": ("INSERT INTO org_units (tenant_id, code, name) VALUES ($1, 'rls-x', 'x')", ()),
    # systemy AI (032)
    "ai_systems": ("INSERT INTO ai_systems (tenant_id, name) VALUES ($1, 'rls-x')", ()),
    # cykl życia (034)
    "approval_templates": ("INSERT INTO approval_templates (tenant_id, risk_level, target_stage, gates) "
                           "VALUES ($1, 'minimal', 'pilot', '[]'::jsonb)", ()),
    # ocena i dowody (037) — FK złożony do ai_systems innej organizacji też musi paść na RLS
    "risks": ("INSERT INTO risks (tenant_id, system_id, title, likelihood, impact) "
              "VALUES ($1, (SELECT id FROM ai_systems LIMIT 1), 'rls-x', 1, 1)", ()),
    "remediation_actions": ("INSERT INTO remediation_actions (tenant_id, system_id, title) "
                            "VALUES ($1, (SELECT id FROM ai_systems LIMIT 1), 'rls-x')", ()),
    # symulator i zdrowie dostawców (045)
    "policy_test_cases": ("INSERT INTO policy_test_cases (tenant_id, agent_id, name, messages, expected) "
                          "VALUES ($1, (SELECT id FROM agents LIMIT 1), 'rls-x', '[]'::jsonb, 'allowed')", ()),
    "policy_simulations": ("INSERT INTO policy_simulations (tenant_id, kind) VALUES ($1, 'manual')", ()),
    "provider_health_checks": ("INSERT INTO provider_health_checks (tenant_id, provider_id, source, ok) "
                               "VALUES ($1, (SELECT id FROM providers WHERE tenant_id IS NOT NULL LIMIT 1), 'probe', true)", ()),
    "provider_failover_tests": ("INSERT INTO provider_failover_tests (tenant_id, provider_id, result) "
                                "VALUES ($1, (SELECT id FROM providers WHERE tenant_id IS NOT NULL LIMIT 1), '{}'::jsonb)", ()),
    # migawki pakietów (039)
    "snapshots": ("INSERT INTO snapshots (tenant_id, kind, title, payload, kpis) "
                  "VALUES ($1, 'cro', 'rls-x', '{}'::jsonb, '{}'::jsonb)", ()),
    # wdrożenia wydań katalogu (041)
    "catalog_release_rollouts": ("INSERT INTO catalog_release_rollouts (tenant_id, release_id) "
                                 "VALUES ($1, (SELECT id FROM catalog_releases LIMIT 1))", ()),
    "compliance_snapshots": ("INSERT INTO compliance_snapshots (tenant_id, system_id, overall) "
                             "VALUES ($1, (SELECT id FROM ai_systems LIMIT 1), 'unknown')", ()),
    "compliance_deltas": ("INSERT INTO compliance_deltas (tenant_id, system_id, to_release_id, kind, title) "
                          "VALUES ($1, (SELECT id FROM ai_systems LIMIT 1), (SELECT id FROM catalog_releases LIMIT 1), 'new_gap', 'rls-x')", ()),
    "notifications": ("INSERT INTO notifications (tenant_id, user_id, kind) VALUES ($1, (SELECT id FROM users LIMIT 1), 'rls-x')", ()),
    # incydenty i KRI (044)
    "incidents": ("INSERT INTO incidents (tenant_id, seq, title, severity) VALUES ($1, 9999, 'rls-x', 'minor')", ()),
    "incident_events": ("INSERT INTO incident_events (tenant_id, incident_id, kind) VALUES ($1, (SELECT id FROM incidents LIMIT 1), 'note')", ()),
    "kris": ("INSERT INTO kris (tenant_id, code, name, category) VALUES ($1, 'cost_eur', 'rls-x', 'technical')", ()),
    "kri_values": ("INSERT INTO kri_values (tenant_id, kri_id, value, status) VALUES ($1, (SELECT id FROM kris LIMIT 1), 0, 'ok')", ()),
    "kri_breaches": ("INSERT INTO kri_breaches (tenant_id, kri_id, level, peak_value) VALUES ($1, (SELECT id FROM kris LIMIT 1), 'warn', 1)", ()),
    # przemapowanie modelem (042)
    "compliance_remap_suggestions": ("INSERT INTO compliance_remap_suggestions (tenant_id, system_id, release_id, model) "
                                     "VALUES ($1, (SELECT id FROM ai_systems LIMIT 1), (SELECT id FROM catalog_releases LIMIT 1), 'x')", ()),
    # ład (047): wątki, decyzje, zobowiązania, komitety
    "threads": ("INSERT INTO threads (tenant_id, object_type, object_id, kind, title) "
                "VALUES ($1, 'ai_system', gen_random_uuid(), 'comment', 'rls-x')", ()),
    "decisions": ("INSERT INTO decisions (tenant_id, seq, title, body, outcome) VALUES ($1, 999999, 'rls-x', 'management', 'approved')", ()),
    "commitments": ("INSERT INTO commitments (tenant_id, title) VALUES ($1, 'rls-x')", ()),
    "committees": ("INSERT INTO committees (tenant_id, name, mandate) VALUES ($1, 'rls-x', 'custom')", ()),
    # SSO i MFA (048)
    "tenant_sso": ("INSERT INTO tenant_sso (tenant_id, provider_kind, display_name, issuer, client_id) "
                   "VALUES ($1, 'oidc', 'rls-x', 'https://idp.rls.test', 'x')", ()),
    "tenant_sso_domains": ("INSERT INTO tenant_sso_domains (tenant_id, domain) VALUES ($1, 'rls-x.invalid')", ()),
    "user_recovery_codes": ("INSERT INTO user_recovery_codes (tenant_id, user_id, code_hash) "
                            "VALUES ($1, (SELECT id FROM users LIMIT 1), 'x')", ()),
    "auth_events": ("INSERT INTO auth_events (tenant_id, method, result) VALUES ($1, 'password', 'failed')", ()),
    # uprawnienia narzędzi (050) — FK złożony do agenta innej organizacji też musi paść na RLS
    "agent_tool_policies": ("INSERT INTO agent_tool_policies (tenant_id, agent_id, tool_name, access, decision) "
                            "VALUES ($1, (SELECT id FROM agents LIMIT 1), 'rls-x', 'read', 'allow')", ()),
    "tool_policy_changes": ("INSERT INTO tool_policy_changes (tenant_id, agent_id, change) "
                            "VALUES ($1, (SELECT id FROM agents LIMIT 1), '{}'::jsonb)", ()),
    # tożsamości agentów (051)
    "agent_credentials": ("INSERT INTO agent_credentials (tenant_id, agent_id, kind, name, issuer, subject) "
                          "VALUES ($1, (SELECT id FROM agents LIMIT 1), 'workload_identity', 'rls-x', 'i', 's')", ()),
    "access_change_requests": ("INSERT INTO access_change_requests (tenant_id, agent_id, kind, change) "
                               "VALUES ($1, (SELECT id FROM agents LIMIT 1), 'models', '{}'::jsonb)", ()),
    "access_events": ("INSERT INTO access_events (tenant_id, kind) VALUES ($1, 'key_issued')", ()),
    # odkrywanie systemów AI (052)
    "discovery_runs": ("INSERT INTO discovery_runs (id, tenant_id) VALUES (gen_random_uuid(), $1)", ()),
    "discovered_resources": ("INSERT INTO discovered_resources (tenant_id, resource_id, resource_type, name) "
                             "VALUES ($1, '/subscriptions/x/rls-x', 'microsoft.search/searchservices', 'rls-x')", ()),
    # integracje (053)
    "webhook_endpoints": ("INSERT INTO webhook_endpoints (tenant_id, name, url, event_types, secret_encrypted, secret_last4) "
                          "VALUES ($1, 'x', 'https://x.test', ARRAY['*'], 'x', 'xxxx')", ()),
    "siem_connectors": ("INSERT INTO siem_connectors (tenant_id, kind) VALUES ($1, 'sentinel')", ()),
    "integration_events": ("INSERT INTO integration_events (tenant_id, id, type, severity, occurred_at, source) "
                           "VALUES ($1, gen_random_uuid(), 'x', 'info', NOW(), 'x')", ()),
    "integration_audit": ("INSERT INTO integration_audit (tenant_id, action, target_type) VALUES ($1, 'x', 'x')", ()),
    "integration_cursors": ("INSERT INTO integration_cursors (tenant_id, source, last_ts) VALUES ($1, 'x', NOW())", ()),
    "integration_watch": ("INSERT INTO integration_watch (tenant_id, key, state) VALUES ($1, 'x', 'x')", ()),
    # wartość biznesowa (054)
    "value_cases": ("INSERT INTO value_cases (tenant_id, system_id, version) VALUES ($1, (SELECT id FROM ai_systems LIMIT 1), 999)", ()),
    "value_actuals": ("INSERT INTO value_actuals (tenant_id, system_id, period, benefit_amount, cost_amount) "
                      "VALUES ($1, (SELECT id FROM ai_systems LIMIT 1), '2020-Q1', 0, 0)", ()),
}


@pytest.mark.parametrize("table", list(INSERT_FOREIGN))
def test_insert_with_foreign_tenant_id_rejected(orgs, table):
    a, b = orgs
    sql, _ = INSERT_FOREIGN[table]

    async def q(conn):
        await conn.execute(sql, uuid.UUID(b.id))
    with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError, match="row-level security"):
        in_tx(q, tenant_id=a.id)


def test_insert_without_tenant_id_gets_context_tenant(orgs):
    a, _ = orgs

    async def q(conn):
        return await conn.fetchval(
            "INSERT INTO agents (name, owner_name, owner_email) VALUES ('x', 'x', 'x') RETURNING tenant_id")
    assert str(in_tx(q, tenant_id=a.id)) == a.id


def test_insert_platform_catalog_row_rejected(orgs):
    """tenant_id NULL (wiersz platformy) nie do zapisania w kontekście organizacji."""
    a, _ = orgs

    async def q(conn):
        await conn.execute("INSERT INTO providers (tenant_id, name, provider_type) VALUES (NULL, 'x', 'custom')")
    with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError, match="row-level security"):
        in_tx(q, tenant_id=a.id)


def test_update_own_row_to_foreign_tenant_rejected(orgs):
    a, b = orgs

    async def q(conn):
        await conn.execute("UPDATE agents SET tenant_id = $1 WHERE id = $2", uuid.UUID(b.id), uuid.UUID(a.agent_id))
    with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError, match="row-level security"):
        in_tx(q, tenant_id=a.id)


def test_update_delete_foreign_rows_affect_nothing(orgs):
    a, b = orgs

    async def q(conn):
        return [
            await conn.execute("UPDATE agents SET name = 'hacked' WHERE id = $1", uuid.UUID(b.agent_id)),
            await conn.execute("DELETE FROM policies WHERE id = $1", uuid.UUID(b.policy_id)),
            await conn.execute("UPDATE users SET full_name = 'hacked' WHERE tenant_id = $1", uuid.UUID(b.id)),
            await conn.execute("DELETE FROM api_keys WHERE id = $1", uuid.UUID(b.api_key_id)),
            await conn.execute("UPDATE providers SET name = 'hacked' WHERE id = $1", uuid.UUID(b.provider_id)),
            await conn.execute("DELETE FROM ai_act_requirements WHERE id = $1", uuid.UUID(b.requirement_id)),
            await conn.execute("UPDATE tenants SET name = 'hacked' WHERE id = $1", uuid.UUID(b.id)),
        ]
    assert in_tx(q, tenant_id=a.id) == ["UPDATE 0", "DELETE 0", "UPDATE 0", "DELETE 0",
                                        "UPDATE 0", "DELETE 0", "UPDATE 0"]


def test_own_tenant_row_not_writable(orgs):
    """Organizacja widzi swój wiersz w tenants, ale zmiana tylko w trybie platformy."""
    a, _ = orgs

    async def q(conn):
        return await conn.execute("UPDATE tenants SET name = name WHERE id = $1", uuid.UUID(a.id))
    try:
        result = in_tx(q, tenant_id=a.id)
    except asyncpg.exceptions.InsufficientPrivilegeError:
        return
    pytest.fail(f"UPDATE własnego wiersza tenants w kontekście organizacji powiódł się: {result}")


def test_platform_catalog_rows_not_modifiable(orgs, platform_ids):
    a, _ = orgs
    if not platform_ids["providers"] or not platform_ids["requirements"]:
        pytest.skip("Brak wierszy platformy")
    pid = uuid.UUID(platform_ids["providers"][0])
    rid = uuid.UUID(platform_ids["requirements"][0])

    async def q(conn):
        return [
            await conn.fetchval("SELECT count(*) FROM providers WHERE id = $1", pid),  # widoczny
            await conn.execute("UPDATE providers SET notes = 'hacked' WHERE id = $1", pid),
            await conn.execute("DELETE FROM providers WHERE id = $1", pid),
            await conn.execute("UPDATE ai_act_requirements SET requirement_title = 'hacked' WHERE id = $1", rid),
            await conn.execute("DELETE FROM ai_act_requirements WHERE id = $1", rid),
        ]
    assert in_tx(q, tenant_id=a.id) == [1, "UPDATE 0", "DELETE 0", "UPDATE 0", "DELETE 0"]


@pytest.mark.parametrize("table", ["policies", "api_keys", "oversight_queue"])
def test_composite_fk_blocks_foreign_agent(orgs, table):
    """Złożony FK (tenant_id, agent_id): nawet w trybie platformy (bez RLS) nie da się
    powiązać wiersza organizacji A z agentem organizacji B."""
    a, b = orgs
    sql = {
        "policies": "INSERT INTO policies (tenant_id, name, level, rule_type, agent_id) "
                    "VALUES ($1, 'x', 'agent', 'deny', $2)",
        "api_keys": "INSERT INTO api_keys (tenant_id, name, key_hash, key_prefix, agent_id) "
                    "VALUES ($1, 'x', 'x', 'x', $2)",
        "oversight_queue": "INSERT INTO oversight_queue (tenant_id, agent_id, task_id, agent_decision, "
                           "ttl_expires_at) VALUES ($1, $2, 'x', 'x', NOW())",
    }[table]

    async def q(conn):
        await conn.execute(sql, uuid.UUID(a.id), uuid.UUID(b.agent_id))
    for kwargs in ({"tenant_id": a.id}, {"platform": True}):
        with pytest.raises(asyncpg.exceptions.ForeignKeyViolationError):
            in_tx(q, **kwargs)


def test_audit_log_update_delete_blocked_by_trigger(orgs):
    a, _ = orgs
    call = uuid.UUID(a.audit_call_id)

    async def upd(conn):
        await conn.execute("UPDATE audit_log SET block_reason = 'x' WHERE call_id = $1", call)

    async def dele(conn):
        await conn.execute("DELETE FROM audit_log WHERE call_id = $1", call)

    async def purge_non_demo(conn):
        # app.audit_purge działa tylko dla organizacji demo (albo w trybie platformy)
        await conn.execute("SELECT set_config('app.audit_purge', 'on', true)")
        await conn.execute("DELETE FROM audit_log WHERE call_id = $1", call)

    for fn in (upd, dele, purge_non_demo):
        with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError, match="niezmienny"):
            in_tx(fn, tenant_id=a.id)
    # Tryb platformy bez app.audit_purge — także zabronione
    for fn in (upd, dele):
        with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError, match="niezmienny"):
            in_tx(fn, platform=True)


def test_context_setting_is_transaction_local(orgs):
    """set_config(..., true) nie może „przeciekać” poza transakcję na tym samym połączeniu."""
    a, _ = orgs

    async def runner():
        conn = await asyncpg.connect(app_dsn())
        try:
            async with conn.transaction():
                await conn.execute("SELECT set_config('app.tenant_id', $1, true)", a.id)
                inside = await conn.fetchval("SELECT count(*) FROM agents")
            outside = await conn.fetchval("SELECT count(*) FROM agents")
            return inside, outside
        finally:
            await conn.close()
    inside, outside = asyncio.run(runner())
    assert inside >= 1 and outside == 0


@pytest.mark.parametrize("sql", [
    "CREATE TABLE rls_probe (id int)",
    "TRUNCATE agents",
    "TRUNCATE audit_log",
    "ALTER TABLE agents DISABLE ROW LEVEL SECURITY",
    "ALTER TABLE agents NO FORCE ROW LEVEL SECURITY",
    "DROP POLICY tenant_isolation ON agents",
    "SET row_security = off; SELECT count(*) FROM agents",
    "SELECT * FROM schema_migrations",
])
def test_app_role_has_no_ddl_or_bypass(orgs, sql):
    async def q(conn):
        return await conn.execute(sql)
    with pytest.raises(asyncpg.exceptions.PostgresError):
        in_tx(q, tenant_id=orgs[0].id)


def test_set_row_security_off_does_not_bypass(orgs):
    """row_security=off dla roli bez BYPASSRLS → błąd, nie cichy odczyt wszystkiego."""
    async def q(conn):
        await conn.execute("SET LOCAL row_security = off")
        return await conn.fetchval("SELECT count(*) FROM agents")
    try:
        count = in_tx(q)
    except asyncpg.exceptions.PostgresError:
        return
    assert count == 0, f"row_security=off ujawnił {count} wierszy agents"
