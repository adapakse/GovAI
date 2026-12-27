"""
Router /providers — zarządzanie dostawcami modeli LLM.
Dostęp: partner, it_admin.

Multitenancy: lista = providerzy platformy (tenant_id NULL, is_platform=true)
+ własni providerzy organizacji. Wiersze platformy są dla organizacji tylko do
odczytu (403); super-admin zmienia je w trybie platformy (platform_db).
"""
from __future__ import annotations

import logging
import re
from contextlib import nullcontext
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from database import platform_db
from dependencies.auth import CurrentUser, get_current_user, require_permission
from services import permissions
from i18n import t
from repositories import providers_repository as providers_repo
from repositories import provider_health_repository as health_repo
from dependencies.auth import require_super_admin
from services import gateway_client, provider_health, secret_box

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/providers", tags=["providers"])

_WRITE_ROLES = require_permission(permissions.PROVIDERS_MANAGE)

# ── Schematy ───────────────────────────────────────────────────────────────────

VALID_SENSITIVITY = {"public", "internal", "confidential", "privileged"}
VALID_TYPES = {"openai", "anthropic", "deepseek", "google", "bielik", "ollama", "vllm", "custom", "azure"}

# Zmienne środowiskowe z kluczami platformy, do których provider może się odwołać
# (api_key_env). Bez białej listy dowolna zmienna procesu gatewaya (np. JWT_SECRET,
# DB_PASSWORD) mogła trafić do dostawcy jako klucz. Trzymaj w synchronizacji z
# gateway/models.py (PLATFORM_KEY_ENVS).
PLATFORM_KEY_ENVS = {"ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY", "GOOGLE_API_KEY", "AZURE_OPENAI_API_KEY"}

# Azure OpenAI (provider_type 'azure'): klucz platformy działa tylko z endpointem
# platformy z env bramki (AZURE_OPENAI_ENDPOINT), więc bez base_url; własny klucz
# organizacji — z base_url zasobu Azure. model_ids = nazwy wdrożeń (deployment).
AZURE_PLATFORM_KEY_ENV = "AZURE_OPENAI_API_KEY"
_API_VERSION_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}(-preview)?$")


def _validate_azure(provider_type: str, api_key_env: Optional[str], base_url: Optional[str],
                    api_version: Optional[str]) -> None:
    if api_key_env == AZURE_PLATFORM_KEY_ENV and provider_type != "azure":
        raise HTTPException(400, t("providers.errors.azure_key_config"))
    if provider_type != "azure":
        return
    if api_key_env and api_key_env != AZURE_PLATFORM_KEY_ENV:
        raise HTTPException(400, t("providers.errors.azure_key_config"))
    if not api_key_env and not base_url:
        raise HTTPException(400, t("providers.errors.azure_key_config"))
    if api_version and not _API_VERSION_RE.match(api_version):
        raise HTTPException(400, t("providers.errors.invalid_api_version"))


def _validate_key_config(api_key_env: Optional[str], base_url: Optional[str]) -> None:
    """Klucz platformy tylko z białej listy i nigdy razem z własnym base_url —
    inaczej klucz platformy dałoby się wysłać na dowolny serwer."""
    if api_key_env and api_key_env not in PLATFORM_KEY_ENVS:
        raise HTTPException(400, t("providers.errors.key_env_not_allowed", allowed=", ".join(sorted(PLATFORM_KEY_ENVS))))
    if api_key_env and base_url:
        raise HTTPException(400, t("providers.errors.key_env_with_base_url"))


def _validate_own_key(api_key_env: Optional[str], has_own_key: bool) -> None:
    """Własny klucz organizacji (api_key) i klucz platformy (api_key_env) wykluczają się.
    Własny klucz może iść z własnym base_url — należy do organizacji."""
    if api_key_env and has_own_key:
        raise HTTPException(400, t("providers.errors.key_and_key_env"))


def _encrypt_key(api_key: str) -> str:
    if not secret_box.is_configured():
        raise HTTPException(503, t("providers.errors.key_encryption_unavailable"))
    return secret_box.encrypt(api_key)


class ProviderCreate(BaseModel):
    name: str
    provider_type: str
    model_ids: list[str] = []
    base_url: Optional[str] = None
    api_key_env: Optional[str] = None
    # Własny klucz organizacji — tylko zapis (szyfrowany, nigdy nie wraca w odpowiedzi)
    api_key: Optional[str] = None
    max_data_sensitivity: str = "internal"
    priority: int = 100
    notes: Optional[str] = None
    # Azure OpenAI: api-version (np. 2024-10-21); puste = domyślna bramki
    api_version: Optional[str] = None
    # true = provider platformy (wspólny dla wszystkich organizacji) — tylko super-admin
    is_platform: bool = False


class ProviderUpdate(BaseModel):
    name: Optional[str] = None
    model_ids: Optional[list[str]] = None
    base_url: Optional[str] = None
    api_key_env: Optional[str] = None
    # None = bez zmian, "" = usuń własny klucz, wartość = nowy klucz
    api_key: Optional[str] = None
    max_data_sensitivity: Optional[str] = None
    priority: Optional[int] = None
    active: Optional[bool] = None
    is_healthy: Optional[bool] = None
    notes: Optional[str] = None
    # None = bez zmian, "" = domyślna bramki
    api_version: Optional[str] = None


# ── Helpers ────────────────────────────────────────────────────────────────────

def _row_to_dict(row) -> dict:
    d = dict(row)
    d["id"] = str(d["id"])
    if d.get("created_by"):
        d["created_by"] = str(d["created_by"])
    for k, v in d.items():
        if hasattr(v, "isoformat"):
            d[k] = v.isoformat()
    if "model_ids" in d and d["model_ids"] is not None:
        d["model_ids"] = list(d["model_ids"])
    return d


def _deny_platform_write(user: CurrentUser) -> None:
    if not user.is_super_admin:
        raise HTTPException(403, t("providers.errors.platform_read_only"))


async def _get_writable(provider_id: str, user: CurrentUser):
    """Provider do zmiany: 404 gdy niewidoczny, 403 gdy to wiersz platformy,
    a użytkownik nie jest super-adminem (RLS i tak odrzuciłby zapis — jako 500)."""
    existing = await providers_repo.get_provider(provider_id)
    if not existing:
        raise HTTPException(404, t("providers.errors.not_found"))
    if existing["is_platform"]:
        _deny_platform_write(user)
    return existing


def _write_scope(is_platform: bool):
    """Wiersze platformy zapisujemy w trybie platformy, własne — w kontekście żądania."""
    return platform_db() if is_platform else nullcontext()


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.get("")
async def list_providers(
    active_only: bool = False,
    user: CurrentUser = Depends(get_current_user, scope="function"),
):
    rows = await providers_repo.list_providers(active_only=active_only)
    return [_row_to_dict(r) for r in rows]


@router.get("/{provider_id}")
async def get_provider(
    provider_id: str,
    user: CurrentUser = Depends(get_current_user, scope="function"),
):
    row = await providers_repo.get_provider(provider_id)
    if not row:
        raise HTTPException(status_code=404, detail=t("providers.errors.not_found"))
    return _row_to_dict(row)


@router.post("", status_code=201)
async def create_provider(
    body: ProviderCreate,
    user: CurrentUser = Depends(_WRITE_ROLES),
):
    if body.provider_type not in VALID_TYPES:
        raise HTTPException(400, t("providers.errors.invalid_type", allowed=sorted(VALID_TYPES)))
    if body.max_data_sensitivity not in VALID_SENSITIVITY:
        raise HTTPException(400, t("providers.errors.invalid_sensitivity", allowed=sorted(VALID_SENSITIVITY)))
    _validate_key_config(body.api_key_env, body.base_url)
    _validate_own_key(body.api_key_env, bool(body.api_key))
    _validate_azure(body.provider_type, body.api_key_env, body.base_url, body.api_version)
    if body.is_platform:
        _deny_platform_write(user)
    encrypted = _encrypt_key(body.api_key) if body.api_key else None

    # tenant_id z DEFAULT current_tenant_id(): w kontekście organizacji — jej
    # własny wiersz; w trybie platformy — NULL (provider platformy).
    async with _write_scope(body.is_platform):
        row = await providers_repo.insert_provider(
            name=body.name,
            provider_type=body.provider_type,
            model_ids=body.model_ids,
            base_url=body.base_url,
            api_key_env=body.api_key_env,
            max_data_sensitivity=body.max_data_sensitivity,
            priority=body.priority,
            notes=body.notes,
            created_by=user.id,
            api_key_encrypted=encrypted,
            api_version=body.api_version or None,
        )
    logger.info("Provider '%s' utworzony przez %s (platforma: %s)", body.name, user.email, body.is_platform)
    return _row_to_dict(row)


@router.patch("/{provider_id}")
async def update_provider(
    provider_id: str,
    body: ProviderUpdate,
    user: CurrentUser = Depends(_WRITE_ROLES),
):
    existing = await _get_writable(provider_id, user)

    if body.max_data_sensitivity and body.max_data_sensitivity not in VALID_SENSITIVITY:
        raise HTTPException(400, t("providers.errors.invalid_sensitivity", allowed=sorted(VALID_SENSITIVITY)))
    # PATCH nie czyści pól (None = bez zmian) — walidujemy stan po zmianie.
    effective_key_env = body.api_key_env if body.api_key_env is not None else existing["api_key_env"]
    _validate_key_config(
        effective_key_env,
        body.base_url if body.base_url is not None else existing["base_url"],
    )
    _validate_own_key(
        effective_key_env,
        bool(body.api_key) if body.api_key is not None else bool(existing["has_api_key"]),
    )
    _validate_azure(
        existing["provider_type"],
        effective_key_env,
        body.base_url if body.base_url is not None else existing["base_url"],
        body.api_version if body.api_version is not None else existing["api_version"],
    )
    if body.api_key is None:
        new_key = None
    elif body.api_key == "":
        new_key = providers_repo.CLEAR
    else:
        new_key = _encrypt_key(body.api_key)

    async with _write_scope(existing["is_platform"]):
        row = await providers_repo.update_provider(
            provider_id,
            name=body.name,
            base_url=body.base_url,
            api_key_env=body.api_key_env,
            priority=body.priority,
            active=body.active,
            is_healthy=body.is_healthy,
            notes=body.notes,
            model_ids=body.model_ids,
            max_data_sensitivity=body.max_data_sensitivity,
            api_key_encrypted=new_key,
            api_version=body.api_version,
        )
    if row is None:
        return _row_to_dict(existing)

    logger.info("Provider '%s' zaktualizowany przez %s", provider_id, user.email)
    return _row_to_dict(row)


@router.delete("/{provider_id}")
async def delete_provider(
    provider_id: str,
    user: CurrentUser = Depends(_WRITE_ROLES),
):
    # Jawna kontrola konieczna: polityka RLS katalogu przy DELETE sprawdza tylko
    # USING (widoczność), a wiersze platformy są widoczne dla organizacji.
    existing = await _get_writable(provider_id, user)
    async with _write_scope(existing["is_platform"]):
        row = await providers_repo.delete_provider(provider_id)
    if not row:
        raise HTTPException(404, t("providers.errors.not_found"))
    logger.info("Provider '%s' usunięty przez %s", row["name"], user.email)
    return {"deleted": str(row["id"]), "name": row["name"]}


class ProbeSettings(BaseModel):
    health_probe_enabled: Optional[bool] = None
    health_probe_interval_s: Optional[int] = None
    auto_health: Optional[bool] = None


@router.patch("/{provider_id}/probe")
async def update_probe_settings(provider_id: str, body: ProbeSettings, user: CurrentUser = Depends(_WRITE_ROLES)):
    """Próbkowanie zdrowia (045): włączenie sondy, interwał, automatyczne sterowanie is_healthy."""
    existing = await _get_writable(provider_id, user)
    if body.health_probe_interval_s is not None and not (30 <= body.health_probe_interval_s <= 86400):
        raise HTTPException(422, t("providers.errors.invalid_probe_interval"))
    async with _write_scope(existing["is_platform"]):
        await health_repo.set_probe_settings(provider_id, enabled=body.health_probe_enabled,
                                             interval_s=body.health_probe_interval_s, auto_health=body.auto_health)
        row = await providers_repo.get_provider(provider_id)
    return _row_to_dict(row)


@router.post("/{provider_id}/probe")
async def run_probe_now(provider_id: str, user: CurrentUser = Depends(_WRITE_ROLES)):
    """Natychmiastowe sprawdzenie dostawcy (sonda, gdy włączona; inaczej ocena z ruchu) — bez czekania na pętlę."""
    existing = await _get_writable(provider_id, user)
    async with _write_scope(existing["is_platform"]):
        p = await health_repo.provider_for_probe(provider_id)
        if p is None:
            raise HTTPException(404, t("providers.errors.not_found"))
        # bez celu sondy (brak adresu / typu) — ocena z ruchu, jak w pętli; brak sondy to nie awaria dostawcy
        if p["health_probe_enabled"] and provider_health.probe_request(p) is not None:
            result = await provider_health.apply(p, await provider_health.probe(p), "probe")
            out = {"source": "probe"}
        else:
            traffic = await provider_health.evaluate_traffic(p)
            if traffic is None:
                return {"source": "traffic", "skipped": True, "reason": "no_traffic"}
            result = await provider_health.apply(p, traffic, "traffic")
            out = {"source": "traffic"}
        if result is not None and not p["is_platform"]:
            await provider_health.notify_change(p, result, out["source"], None)
        row = await providers_repo.get_provider(provider_id)
    return {**out, "changed": result, "provider": _row_to_dict(row)}


@router.get("/{provider_id}/health-history")
async def health_history(provider_id: str, limit: int = 50, user: CurrentUser = Depends(get_current_user, scope="function")):
    existing = await providers_repo.get_provider(provider_id)
    if not existing:
        raise HTTPException(404, t("providers.errors.not_found"))
    async with _write_scope(existing["is_platform"]):
        rows = await health_repo.history(provider_id, max(1, min(limit, 500)))
        last = await health_repo.last_failover_test(provider_id) if not existing["is_platform"] else None
    return {"checks": [{**dict(r), "id": str(r["id"]), "checked_at": r["checked_at"].isoformat()} for r in rows],
            "last_failover_test": ({**dict(last), "id": str(last["id"]), "run_at": last["run_at"].isoformat()} if last else None)}


@router.post("/{provider_id}/failover-test")
async def failover_test(provider_id: str, sensitivity: str = "internal", user: CurrentUser = Depends(_WRITE_ROLES)):
    """Test przełączenia (CORE-12): co przejmie ruch agentów organizacji, gdy ten dostawca będzie niedostępny
    (dry-run routingu w bramce, bez ruchu). Wynik zapisywany; agenci bez planu awaryjnego → do naprawy."""
    existing = await providers_repo.get_provider(provider_id)
    if not existing:
        raise HTTPException(404, t("providers.errors.not_found"))
    if sensitivity not in VALID_SENSITIVITY:
        raise HTTPException(422, t("providers.errors.invalid_sensitivity"))
    agents = [{"id": str(a["id"]), "name": a["name"], "model_id": a["model_id"], "allowed_models": list(a["allowed_models"] or []),
               "failover_allowed": bool(a["failover_allowed"])} for a in await health_repo.agents_for_failover()]
    plan = await gateway_client.post(user, "/internal/failover-plan",
                                     {"provider_id": provider_id, "agents": agents, "sensitivity": sensitivity})
    test_id = await health_repo.insert_failover_test(provider_id, user.id, sensitivity, plan.get("summary") or {}, plan)
    logger.info("Test przełączenia dostawcy %s przez %s: %s", existing["name"], user.email, plan.get("summary"))
    return {"id": test_id, **plan}


@router.post("/platform/health/run", include_in_schema=False)
async def run_health_checks(force: bool = True, user: CurrentUser = Depends(require_super_admin)):
    """Natychmiastowy przebieg pętli zdrowia dostawców we wszystkich organizacjach (panel platformy, testy)."""
    return await provider_health.run_once(force=force)


@router.patch("/{provider_id}/health")
async def update_health(
    provider_id: str,
    healthy: bool,
    user: CurrentUser = Depends(_WRITE_ROLES),
):
    """Ręczna aktualizacja stanu zdrowia providera (np. po teście połączenia)."""
    existing = await _get_writable(provider_id, user)
    async with _write_scope(existing["is_platform"]):
        row = await providers_repo.set_health(provider_id, healthy)
    if not row:
        raise HTTPException(404, t("providers.errors.not_found"))
    return _row_to_dict(row)
