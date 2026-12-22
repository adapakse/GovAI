"""
Zdrowie dostawców (2b, CORE-12): sonda albo ocena z ruchu, histereza i automatyczne sterowanie is_healthy,
powiadomienia przy zmianie stanu, test przełączenia.

Sonda (health_probe_enabled) to najtańsze wiarygodne wywołanie z poświadczeniem dostawcy:
  openai / deepseek / vllm / custom / azure  GET …/models   (lista modeli — bez tokenów generacji)
  anthropic                                 GET /v1/models  (x-api-key)
  google                                    GET /v1beta/models
  ollama / bielik                           GET /api/tags
Odpowiedź 2xx = ok; 401/403 = błąd poświadczeń (dostawca osiągalny, ale bezużyteczny — traktowane jak porażka);
brak połączenia / timeout / 5xx = porażka. Treść odpowiedzi nie jest zapisywana.

Dostawcy bez sondy są oceniani z ruchu: odsetek błędów dostawcy (llm_error) w ostatnich 15 min
≥ providers.traffic_error_ratio przy co najmniej 5 wywołaniach = porażka; brak ruchu = brak oceny.

Histereza (auto_health): 3 kolejne porażki → is_healthy = false (bramka omija dostawcę przy wyborze),
2 kolejne sukcesy → true. Ręczne przełączenie z panelu zeruje liczniki.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any, Optional

import httpx

from config import settings
from database import platform_db, tenant_db
from repositories import platform_repository as platform_repo
from repositories import policy_tests_repository as notif_repo
from repositories import provider_health_repository as repo
from repositories import regulatory_repository as regulatory_repo
from services import secret_box, settings_service

logger = logging.getLogger(__name__)

KIND_PROVIDER_HEALTH = "provider.health"
FAILURES_TO_UNHEALTHY = 3
SUCCESSES_TO_HEALTHY = 2
MIN_TRAFFIC_CALLS = 5
PLATFORM_KEY_ENVS = {"ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY", "GOOGLE_API_KEY", "AZURE_OPENAI_API_KEY"}

_DEFAULT_BASE = {
    "openai": "https://api.openai.com/v1",
    "deepseek": "https://api.deepseek.com",
    "anthropic": "https://api.anthropic.com/v1",
    "google": "https://generativelanguage.googleapis.com/v1beta",
}


def _api_key(p: Any) -> Optional[str]:
    if p["api_key_encrypted"] and not p["is_platform"]:
        try:
            return secret_box.decrypt(p["api_key_encrypted"])
        except Exception:
            return None
    env = p["api_key_env"]
    if env and env in PLATFORM_KEY_ENVS and not p["base_url"]:
        return os.environ.get(env) or None
    return None


def probe_request(p: Any) -> Optional[tuple[str, dict[str, str]]]:
    """(URL, nagłówki) sondy dla dostawcy albo None, gdy typ nie ma taniej sondy."""
    ptype = p["provider_type"]
    base = (p["base_url"] or _DEFAULT_BASE.get(ptype) or "").rstrip("/")
    key = _api_key(p)
    if ptype in ("openai", "deepseek", "vllm", "custom"):
        if not base:
            return None
        return f"{base}/models", ({"Authorization": f"Bearer {key}"} if key else {})
    if ptype == "azure":
        endpoint = base or (os.environ.get("AZURE_OPENAI_ENDPOINT") or "").rstrip("/")
        if not endpoint:
            return None
        version = p["api_version"] or settings_service.get_str("gateway.azure_api_version", "2024-10-21")
        return f"{endpoint}/openai/models?api-version={version}", ({"api-key": key} if key else {})
    if ptype == "anthropic":
        return f"{base}/models", ({"x-api-key": key, "anthropic-version": "2023-06-01"} if key else {"anthropic-version": "2023-06-01"})
    if ptype == "google":
        return (f"{base}/models?key={key}" if key else f"{base}/models"), {}
    if ptype in ("ollama", "bielik"):
        if not base:
            return None
        root = base[:-3] if base.endswith("/v1") else base
        return f"{root}/api/tags", {}
    return None


async def probe(p: Any, timeout: float = 8.0) -> dict[str, Any]:
    req = probe_request(p)
    if req is None:
        return {"ok": False, "latency_ms": None, "status_code": None, "error": "no_probe_for_type"}
    url, headers = req
    t0 = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            r = await client.get(url, headers=headers)
        latency = int((time.monotonic() - t0) * 1000)
        if 200 <= r.status_code < 300:
            return {"ok": True, "latency_ms": latency, "status_code": r.status_code, "error": None}
        error = "unauthorized" if r.status_code in (401, 403) else ("rate_limited" if r.status_code == 429 else f"http_{r.status_code}")
        return {"ok": False, "latency_ms": latency, "status_code": r.status_code, "error": error}
    except httpx.TimeoutException:
        return {"ok": False, "latency_ms": int((time.monotonic() - t0) * 1000), "status_code": None, "error": "timeout"}
    except httpx.HTTPError as exc:
        return {"ok": False, "latency_ms": None, "status_code": None, "error": type(exc).__name__}


async def evaluate_traffic(p: Any) -> Optional[dict[str, Any]]:
    """Ocena z ruchu w ostatnich 15 min; None = za mało danych."""
    w = await repo.traffic_window(str(p["id"]))
    total, errors = int(w["total"] or 0), int(w["errors"] or 0)
    if total < MIN_TRAFFIC_CALLS:
        return None
    threshold = settings_service.get_number("providers.traffic_error_ratio", 0.5)
    ratio = errors / total
    return {"ok": ratio < threshold, "latency_ms": int(w["avg_latency_ms"]) if w["avg_latency_ms"] is not None else None,
            "status_code": None, "error": None if ratio < threshold else "error_ratio",
            "detail": {"calls": total, "errors": errors, "ratio": round(ratio, 3), "threshold": threshold}}


async def apply(p: Any, result: dict[str, Any], source: str) -> Optional[bool]:
    """Zapis sprawdzenia + histereza. Zwraca nowy stan is_healthy, gdy się zmienił; inaczej None."""
    # Historia (provider_health_checks) jest tabelą organizacji z RLS — dostawca platformy (tenant_id NULL) nie ma
    # organizacji, więc jego sprawdzeń nie zapisujemy: stan i liczniki histerezy są w wierszu providers.
    if not p["is_platform"]:
        await repo.insert_check(str(p["id"]), source, bool(result["ok"]), result.get("latency_ms"),
                                result.get("status_code"), result.get("error"), result.get("detail") or {})
    state = await repo.apply_probe(str(p["id"]), bool(result["ok"]), result.get("latency_ms"), result.get("error"))
    if state is None or not state["auto_health"]:
        return None
    if state["is_healthy"] and state["consecutive_failures"] >= FAILURES_TO_UNHEALTHY:
        await repo.set_health(str(p["id"]), False)
        logger.warning("Dostawca %s oznaczony jako chory (%s: %s)", p["name"], source, result.get("error"))
        return False
    if not state["is_healthy"] and state["consecutive_successes"] >= SUCCESSES_TO_HEALTHY:
        await repo.set_health(str(p["id"]), True)
        logger.info("Dostawca %s znów zdrowy (%s)", p["name"], source)
        return True
    return None


async def notify_change(p: Any, healthy: bool, source: str, error: Optional[str]) -> int:
    users = {str(u["id"]): u for perm in ("providers.manage", "gateways.manage")
             for u in await regulatory_repo.users_with_permission(perm)}
    payload = {"audience": "provider_health", "provider_id": str(p["id"]), "name": p["name"], "healthy": healthy,
               "status": "healthy" if healthy else "unhealthy", "source": source, "error": error}
    for uid in users:
        await notif_repo.upsert_notification(uid, KIND_PROVIDER_HEALTH, "provider", str(p["id"]), payload)
    return len(users)


def _due(p: Any, now: float) -> bool:
    last = p["last_probe_at"]
    interval = int(p["health_probe_interval_s"] or 300)
    return last is None or (now - last.timestamp()) >= interval


async def check_provider(p: Any, force: bool = False) -> dict[str, Any]:
    """Jedno sprawdzenie dostawcy (sonda albo ruch); zwraca wynik i ewentualną zmianę stanu."""
    now = time.time()
    if not force and not _due(p, now):
        return {"skipped": True}
    # Sonda tylko, gdy da się ją zbudować: dostawca bez adresu (np. Azure bez endpointu) albo typu bez metody sondy
    # przechodzi na ocenę z ruchu — brak sondy to nie awaria dostawcy (inaczej po 3 przebiegach bramka by go omijała).
    if p["health_probe_enabled"] and probe_request(p) is not None:
        result, source = await probe(p), "probe"
    else:
        traffic = await evaluate_traffic(p)
        if traffic is None:
            return {"skipped": True, "reason": "no_traffic"}
        result, source = traffic, "traffic"
    changed = await apply(p, result, source)
    out = {"provider_id": str(p["id"]), "name": p["name"], "source": source, "ok": result["ok"], "error": result.get("error"),
           "latency_ms": result.get("latency_ms"), "changed": changed}
    if changed is not None and not p["is_platform"]:
        out["notified"] = await notify_change(p, changed, source, result.get("error"))
    return out


async def run_once(force: bool = False) -> dict[str, int]:
    """Przebieg dla wszystkich organizacji (własni dostawcy) i dostawców platformy."""
    counts = {"checked": 0, "unhealthy": 0, "recovered": 0, "skipped": 0, "failed": 0}
    async with platform_db():
        tenants = await platform_repo.list_tenants()
    for tenant in tenants:
        if tenant.get("status") != "active" or tenant.get("deleted_at"):
            continue
        tid = str(tenant["id"])
        try:
            async with tenant_db(tid):
                providers = await repo.providers_for_health()
                for p in providers:
                    r = await check_provider(p, force)
                    _count(counts, r)
                await repo.prune_history()
            if any(True for _ in providers):
                from services import regulatory
                await regulatory.send_pending_emails(tid, tenant["slug"])
        except Exception:
            counts["failed"] += 1
            logger.exception("Sprawdzenie dostawców organizacji %s nie powiodło się", tenant.get("slug"))
    try:
        async with platform_db():
            for p in await repo.providers_for_health(platform_only=True):
                _count(counts, await check_provider(p, force))
    except Exception:
        counts["failed"] += 1
        logger.exception("Sprawdzenie dostawców platformy nie powiodło się")
    return counts


def _count(counts: dict[str, int], r: dict[str, Any]) -> None:
    if r.get("skipped"):
        counts["skipped"] += 1
        return
    counts["checked"] += 1
    if r.get("changed") is False:
        counts["unhealthy"] += 1
    elif r.get("changed") is True:
        counts["recovered"] += 1


async def health_loop() -> None:
    interval = max(30, int(getattr(settings, "provider_health_interval_seconds", 300)))
    await asyncio.sleep(min(interval, 20))
    while True:
        try:
            counts = await run_once()
            if counts["checked"]:
                logger.info("Zdrowie dostawców: %s", counts)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Pętla zdrowia dostawców: błąd przebiegu")
        await asyncio.sleep(interval)
