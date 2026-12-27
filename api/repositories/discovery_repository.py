"""
Repozytorium odkrywania systemów AI (052) — JEDYNE miejsce z SQL dla discovery_runs i discovered_resources.
Kontekst organizacji (RLS): zapis wyniku z bramki idzie w tenant_db organizacji bramki (/edge/v1/discovery).
"""
from __future__ import annotations

from typing import Any, Optional

import asyncpg

from database import get_pool

_RES_COLS = """r.id, r.source, r.resource_id, r.resource_type, r.kind, r.name, r.location, r.subscription_id,
               r.resource_group, r.endpoint, r.endpoint_host, r.public_network_access, r.private_endpoints,
               r.local_auth_enabled, r.created_in_azure_at, r.deployments, r.tags, r.first_seen_at, r.last_seen_at,
               r.last_run_id, r.gateway_id, r.status, r.ai_system_id, r.provider_id, r.note, r.decided_at,
               s.name AS ai_system_name, p.name AS provider_name, g.name AS gateway_name,
               COALESCE(u.full_name, u.email) AS decided_by_name"""
_RES_FROM = """FROM discovered_resources r
               LEFT JOIN ai_systems s ON s.id = r.ai_system_id
               LEFT JOIN providers p ON p.id = r.provider_id
               LEFT JOIN gateways g ON g.id = r.gateway_id
               LEFT JOIN users u ON u.id = r.decided_by"""


# ── przebiegi ─────────────────────────────────────────────────────────────────

async def get_run(run_id: str):
    return await get_pool().fetchrow("SELECT * FROM discovery_runs WHERE id = $1", run_id)


async def upsert_run(run_id: str, gateway_id: str, part: dict[str, Any]) -> Any:
    """Pierwsza część zakłada przebieg, kolejne zwiększają licznik części (idempotentnie po numerze części
    nie śledzimy — bramka wysyła części raz; ponowienie całości nadpisuje liczniki tym samym wynikiem)."""
    try:
        return await _upsert_run(run_id, gateway_id, part)
    except asyncpg.exceptions.InsufficientPrivilegeError:
        # ten sam run_id istnieje w innej organizacji (RLS odrzuca aktualizację cudzego wiersza)
        raise PermissionError("run belongs to another organization")


async def _upsert_run(run_id: str, gateway_id: str, part: dict[str, Any]) -> Any:
    return await get_pool().fetchrow(
        """INSERT INTO discovery_runs (id, gateway_id, scopes, scanned_scopes, errors, started_at, finished_at,
                                       parts_expected, parts_received, resources_total)
           VALUES ($1, $2, $3, $4, $5, $6::timestamptz, $7::timestamptz, $8, 1, $9)
           ON CONFLICT (id) DO UPDATE SET parts_received = discovery_runs.parts_received + 1,
               received_at = NOW()
           RETURNING *""",
        run_id, gateway_id, part.get("scopes") or [], part.get("scanned_scopes") or [], part.get("errors") or [],
        part.get("started_at"), part.get("finished_at"), int(part.get("parts") or 1), int(part.get("resources_total") or 0))


async def finish_run(run_id: str, status: str, new_count: int, gone_count: int) -> None:
    await get_pool().execute(
        "UPDATE discovery_runs SET status = $2, new_resources = $3, gone_resources = $4 WHERE id = $1",
        run_id, status, new_count, gone_count)


async def add_new_count(run_id: str, n: int) -> None:
    if n:
        await get_pool().execute("UPDATE discovery_runs SET new_resources = new_resources + $2 WHERE id = $1", run_id, n)


async def list_runs(limit: int = 30):
    return await get_pool().fetch(
        """SELECT d.*, g.name AS gateway_name FROM discovery_runs d LEFT JOIN gateways g ON g.id = d.gateway_id
            ORDER BY d.received_at DESC LIMIT $1""", limit)


# ── zasoby ────────────────────────────────────────────────────────────────────

async def upsert_resource(run_id: str, gateway_id: str, r: dict[str, Any], host: Optional[str]) -> tuple[str, bool, Optional[str]]:
    """Wstawia albo odświeża zasób; zwraca (id, czy nowy, poprzedni status). Status gone wraca do poprzedniego."""
    row = await get_pool().fetchrow(
        """INSERT INTO discovered_resources (source, resource_id, resource_type, kind, name, location, subscription_id,
                                             resource_group, endpoint, endpoint_host, public_network_access,
                                             private_endpoints, local_auth_enabled, created_in_azure_at, deployments,
                                             tags, last_run_id, gateway_id)
           VALUES ('azure', $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17)
           ON CONFLICT (tenant_id, source, resource_id) DO UPDATE SET
               resource_type = EXCLUDED.resource_type, kind = EXCLUDED.kind, name = EXCLUDED.name,
               location = EXCLUDED.location, subscription_id = EXCLUDED.subscription_id,
               resource_group = EXCLUDED.resource_group, endpoint = EXCLUDED.endpoint,
               endpoint_host = EXCLUDED.endpoint_host, public_network_access = EXCLUDED.public_network_access,
               private_endpoints = EXCLUDED.private_endpoints, local_auth_enabled = EXCLUDED.local_auth_enabled,
               created_in_azure_at = EXCLUDED.created_in_azure_at, deployments = EXCLUDED.deployments,
               tags = EXCLUDED.tags, last_seen_at = NOW(), last_run_id = EXCLUDED.last_run_id,
               gateway_id = EXCLUDED.gateway_id,
               status = CASE WHEN discovered_resources.status = 'gone'
                             THEN COALESCE(discovered_resources.status_before_gone, 'new')
                             ELSE discovered_resources.status END,
               status_before_gone = NULL
           RETURNING id, (xmax = 0) AS inserted, status""",
        r["resource_id"].lower(), r["type"], r.get("kind"), r.get("name") or r["resource_id"], r.get("location"),
        r.get("subscription_id"), r.get("resource_group"), r.get("endpoint"), host, r.get("public_network_access"),
        int(r.get("private_endpoints") or 0), r.get("local_auth_enabled"), r.get("created_at"),
        r.get("deployments") or [], r.get("tags") or {}, run_id, gateway_id)
    return str(row["id"]), bool(row["inserted"]), row["status"]


async def mark_gone(run_id: str, subscription_ids: list[str]) -> int:
    """Zasoby z przeskanowanych subskrypcji, których nie było w tym przebiegu → gone (poprzedni status zapamiętany)."""
    if not subscription_ids:
        return 0
    status = await get_pool().execute(
        """UPDATE discovered_resources SET status_before_gone = status, status = 'gone'
            WHERE source = 'azure' AND status <> 'gone' AND lower(subscription_id) = ANY($2::text[])
              AND (last_run_id IS DISTINCT FROM $1)""",
        run_id, [s.lower() for s in subscription_ids])
    return int(status.split()[-1])


async def list_resources():
    return await get_pool().fetch(f"SELECT {_RES_COLS} {_RES_FROM} ORDER BY r.status = 'gone', r.last_seen_at DESC")


async def get_resource(resource_id: str):
    return await get_pool().fetchrow(f"SELECT {_RES_COLS} {_RES_FROM} WHERE r.id = $1", resource_id)


async def resources_for_system(system_id: str):
    return await get_pool().fetch(f"SELECT {_RES_COLS} {_RES_FROM} WHERE r.ai_system_id = $1 ORDER BY r.name", system_id)


async def set_decision(resource_id: str, *, status: str, ai_system_id: Optional[str], provider_id: Optional[str],
                       note: Optional[str], user_id: str):
    return await get_pool().fetchrow(
        """UPDATE discovered_resources
              SET status = $2, ai_system_id = COALESCE($3::uuid, ai_system_id),
                  provider_id = COALESCE($4::uuid, provider_id), note = COALESCE($5, note),
                  decided_by = $6, decided_at = NOW()
            WHERE id = $1 RETURNING id""",
        resource_id, status, ai_system_id, provider_id, note, user_id)


async def own_provider(provider_id: str):
    """Dostawca WŁASNY organizacji (RLS zwraca też wiersze platformy — tu jawnie odrzucamy)."""
    return await get_pool().fetchrow("SELECT id, name, base_url FROM providers WHERE id = $1 AND tenant_id IS NOT NULL", provider_id)


async def own_providers_with_hosts():
    """Dostawcy organizacji z hostem endpointu i informacją o ruchu w ostatnich 30 dniach."""
    return await get_pool().fetch(
        """SELECT p.id, p.name, p.base_url,
                  EXISTS (SELECT 1 FROM audit_log a WHERE a.provider_id = p.id AND a.time > NOW() - INTERVAL '30 days')
                      AS has_traffic
             FROM providers p WHERE p.tenant_id IS NOT NULL AND p.active""")


async def systems_with_enforced_agents() -> set[str]:
    """Systemy AI, których co najmniej jeden agent ma politykę narzędzi w trybie enforce (050)."""
    rows = await get_pool().fetch(
        "SELECT DISTINCT ai_system_id FROM agents WHERE tool_policy_mode = 'enforce' AND ai_system_id IS NOT NULL")
    return {str(r['ai_system_id']) for r in rows}


async def lifecycle_enforced() -> bool:
    # tenants pod RLS — odczyt funkcją SECURITY DEFINER z 034 (jak ai_systems_repository.lifecycle_settings)
    return bool(await get_pool().fetchval(
        "SELECT lifecycle_enforced FROM tenant_lifecycle_settings(current_tenant_id())"))


async def systems_without_resource_count() -> int:
    """Systemy AI bez powiązanego zasobu — liczone w mianowniku pokrycia (system spoza skanowanych subskrypcji)."""
    return int(await get_pool().fetchval(
        """SELECT COUNT(*) FROM ai_systems s WHERE s.status <> 'retired'
              AND NOT EXISTS (SELECT 1 FROM discovered_resources r WHERE r.ai_system_id = s.id AND r.status <> 'gone')""") or 0)


async def unmanaged_count() -> int:
    """KRI unmanaged_ai_resources: zasoby nowe (bez decyzji) — bez powiązania i bez zignorowania."""
    return int(await get_pool().fetchval(
        "SELECT COUNT(*) FROM discovered_resources WHERE status = 'new' AND ai_system_id IS NULL AND provider_id IS NULL") or 0)


# ── bramki ────────────────────────────────────────────────────────────────────

async def update_gateway_discovery(gateway_id: str, enabled: bool, scopes: int, last_run: Optional[float]) -> None:
    await get_pool().execute(
        """UPDATE gateways SET discovery_enabled = $2, discovery_scopes = $3,
               discovery_last_run = COALESCE(to_timestamp($4), discovery_last_run) WHERE id = $1""",
        gateway_id, enabled, scopes, last_run)


async def scan_capable_gateways():
    return await get_pool().fetch(
        """SELECT id, name, gateway_version, discovery_enabled, discovery_scopes, discovery_last_run, last_seen_at
             FROM gateways WHERE status = 'active' AND revoked_at IS NULL ORDER BY name""")
