"""
Odkrywanie systemów AI (052, etap 3c): przyjęcie wyniku skanu z Local Gateway, dopasowanie do rejestru,
pokrycie i powiadomienia. Skan wykonuje bramka u klienta jego tożsamością — tu wyłącznie metadane.

Pokrycie zasobu (Ricardo: „Discovery coverage is relative to known systems, not proof of completeness”):
  unmanaged   — brak powiązania z systemem AI i z dostawcą organizacji, nie zignorowany
  known       — powiązany z systemem AI albo dostawcą (albo świadomie zignorowany z uzasadnieniem)
  monitored   — dostawca organizacji wskazuje endpoint zasobu (host) i był ruch przez bramkę w 30 dniach
  controlled  — monitorowany + agent systemu w trybie enforce polityki narzędzi albo egzekwowany cykl życia
"""
from __future__ import annotations

import logging
from typing import Any, Optional
from urllib.parse import urlparse

from repositories import discovery_repository as repo
from repositories import regulatory_repository as regulatory_repo

logger = logging.getLogger(__name__)

COVERAGE = ("unmanaged", "known", "monitored", "controlled")
KIND_UNMANAGED = "discovery.unmanaged"
KIND_SECURITY = "discovery.security"
MAX_RESOURCES_PER_PART = 500


def host_of(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    u = url.strip()
    if "://" not in u:
        u = "https://" + u
    try:
        h = urlparse(u).hostname
    except ValueError:
        return None
    return h.lower() if h else None


def security_finding(r: Any) -> bool:
    """Publiczny dostęp sieciowy + uwierzytelnianie kluczem lokalnym — ustalenie bezpieczeństwa."""
    pna = (r.get("public_network_access") if isinstance(r, dict) else r["public_network_access"]) or ""
    local = r.get("local_auth_enabled") if isinstance(r, dict) else r["local_auth_enabled"]
    return pna.lower() == "enabled" and local is True


async def coverage_context() -> dict[str, Any]:
    providers = await repo.own_providers_with_hosts()
    hosts: dict[str, dict[str, Any]] = {}
    for p in providers:
        h = host_of(p["base_url"])
        if h:
            cur = hosts.get(h)
            hosts[h] = {"provider_id": str(p["id"]), "name": p["name"],
                        "traffic": bool(p["has_traffic"]) or bool(cur and cur["traffic"])}
    return {"hosts": hosts, "enforced_systems": await repo.systems_with_enforced_agents(),
            "lifecycle_enforced": await repo.lifecycle_enforced()}


def coverage_of(r: Any, ctx: dict[str, Any]) -> str:
    status = r["status"]
    host = r["endpoint_host"]
    match = ctx["hosts"].get(host) if host else None
    linked = bool(r["ai_system_id"] or r["provider_id"] or match)
    if not linked:
        return "known" if status == "ignored" else "unmanaged"
    if match and match["traffic"]:
        system = str(r["ai_system_id"]) if r["ai_system_id"] else None
        if ctx["lifecycle_enforced"] or (system and system in ctx["enforced_systems"]):
            return "controlled"
        return "monitored"
    return "known"


def resource_dict(r: Any, ctx: dict[str, Any]) -> dict[str, Any]:
    d = {k: r[k] for k in ("source", "resource_id", "resource_type", "kind", "name", "location", "subscription_id",
                           "resource_group", "endpoint", "endpoint_host", "public_network_access", "private_endpoints",
                           "local_auth_enabled", "created_in_azure_at", "deployments", "tags", "status", "note",
                           "ai_system_name", "provider_name", "gateway_name", "decided_by_name")}
    d["id"] = str(r["id"])
    for k in ("ai_system_id", "provider_id", "gateway_id", "last_run_id"):
        d[k] = str(r[k]) if r[k] else None
    for k in ("first_seen_at", "last_seen_at", "decided_at"):
        d[k] = r[k].isoformat() if r[k] else None
    match = ctx["hosts"].get(r["endpoint_host"]) if r["endpoint_host"] else None
    d["matched_provider"] = match
    d["coverage"] = coverage_of(r, ctx)
    d["security_finding"] = security_finding(r)
    return d


async def summary() -> dict[str, Any]:
    """Pokrycie względem odkrytych zasobów + systemów bez zasobu (spoza skanowanych subskrypcji)."""
    ctx = await coverage_context()
    rows = [r for r in await repo.list_resources() if r["status"] != "gone"]
    counts = {c: 0 for c in COVERAGE}
    for r in rows:
        counts[coverage_of(r, ctx)] += 1
    without = await repo.systems_without_resource_count()
    return {"resources": len(rows), "coverage": counts, "systems_without_resource": without,
            "security_findings": sum(1 for r in rows if security_finding(r)),
            "unmanaged": counts["unmanaged"]}


async def ingest_part(gateway_id: str, part: dict[str, Any]) -> dict[str, Any]:
    """Jedna część wyniku z bramki (w kontekście organizacji bramki). Ostatnia część zamyka przebieg:
    oznacza zniknięte zasoby w przeskanowanych subskrypcjach i wysyła powiadomienia o nowych niezarządzanych."""
    run_id = str(part["run_id"])
    existing = await repo.get_run(run_id)
    if existing and existing["gateway_id"] and str(existing["gateway_id"]) != gateway_id:
        raise PermissionError("run belongs to another gateway")
    run = await repo.upsert_run(run_id, gateway_id, part)
    new_unmanaged: list[dict[str, Any]] = []
    security: list[dict[str, Any]] = []
    new_count = 0
    for res in part.get("resources") or []:
        host = host_of(res.get("endpoint"))
        rid, inserted, status = await repo.upsert_resource(run_id, gateway_id, res, host)
        if inserted:
            new_count += 1
            if status == "new":
                new_unmanaged.append({"id": rid, "name": res.get("name"), "type": res.get("type")})
            if security_finding(res):
                security.append({"id": rid, "name": res.get("name"), "type": res.get("type")})
    await repo.add_new_count(run_id, new_count)
    done = int(run["parts_received"]) >= int(run["parts_expected"])
    gone = 0
    if done:
        # „gone” tylko w subskrypcjach przeskanowanych bez błędu — zakres z błędem uprawnień nie kasuje niczego
        subs = [s.split("/", 1)[1] for s in (run["scanned_scopes"] or []) if s.lower().startswith("subscriptions/")]
        gone = await repo.mark_gone(run_id, subs)
        errors = run["errors"] or []
        status = "failed" if errors and not run["scanned_scopes"] else ("partial" if errors else "completed")
        await repo.finish_run(run_id, status, int(run["new_resources"] or 0) + new_count, gone)
    notified = 0
    ctx = await coverage_context() if new_unmanaged else None
    for item in new_unmanaged:
        row = await repo.get_resource(item["id"])
        if row and ctx and coverage_of(row, ctx) == "unmanaged":
            notified += await notify(KIND_UNMANAGED, item, ("gateways.manage", "compliance.validate"))
    for item in security:
        notified += await notify(KIND_SECURITY, item, ("gateways.manage",))
    return {"run_id": run_id, "part": part.get("part"), "parts": part.get("parts"), "completed": done,
            "new": new_count, "gone": gone, "notified": notified}


async def notify(kind: str, item: dict[str, Any], perms: tuple[str, ...]) -> int:
    users = {str(u["id"]) for perm in perms for u in await regulatory_repo.users_with_permission(perm)}
    payload = {"audience": "discovery_unmanaged" if kind == KIND_UNMANAGED else "discovery_security",
               "name": item.get("name") or "", "status": item.get("type") or "", "resource_type": item.get("type")}
    n = 0
    for uid in users:
        if await regulatory_repo.insert_notification(uid, kind, "discovered_resource", item["id"], payload):
            n += 1
    return n
