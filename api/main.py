import asyncio
import logging
import re
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from config import settings
from database import close_pool, init_pool
from i18n import DEFAULT_LOCALE, match_locale, set_locale
from services import evidence_storage, provider_health
from routers import sso as sso_router
from routers import tool_policies as tool_policies_router
from routers import access as access_router
from routers import discovery as discovery_router
from routers import organization as organization_router
from routers import integrations as integrations_router
from routers import value as value_router
from routers import (
    agents, audit, auth, compliance, dashboard, demo, edge, gateways, oversight, platform,
    policies, providers, public, reports, settings as settings_router, usage, ai_systems, legal_sources, lifecycle, assessment, workspace, snapshots, threads, governance, notifications, regulatory as regulatory_router, catalog, incidents, kris,
)
from routers.dashboard import set_redis
from services.redis_client import create_redis
from services import budget_alerts, integrations, kri, kv, oversight_ttl, regulatory, settings_service

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


class _RedactTokenFilter(logging.Filter):
    """Maskuje wartości token= / access_token= w liniach logów uvicorn (adresy żądań i WebSocket), żeby żaden
    klient przekazujący token w adresie nie zostawił go w logach dostępu."""
    _re = re.compile(r"((?:access_)?token=)[^&\s\"']+")

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        if "token=" in msg:
            record.msg, record.args = self._re.sub(r"\1***", msg), None
        return True


for _name in ("uvicorn.access", "uvicorn.error", "uvicorn"):
    logging.getLogger(_name).addFilter(_RedactTokenFilter())


async def _settings_refresh_loop(interval: int = 60) -> None:
    """Odświeża cache parametrów z DB co N sekund — bez restartu."""
    while True:
        await asyncio.sleep(interval)
        await settings_service.load()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # magazyn dowodów: blob bez konfiguracji zatrzymuje start (fail closed)
    logger.info("Magazyn dowodów: %s", evidence_storage.validate_config())
    logger.info("GovAI API uruchamiana...")
    await init_pool()
    await settings_service.load()

    redis = await create_redis(settings.redis_url)
    set_redis(redis)
    kv.set_client(redis)

    refresh_task = asyncio.create_task(_settings_refresh_loop())
    # Eskalacja przeterminowanych spraw nadzoru — w API, nie w bramce (E2.4; LGW nie ma bazy).
    ttl_task = asyncio.create_task(oversight_ttl.ttl_loop(redis))
    # Powiadomienia o budżecie agentów (e-mail; jedno na agenta, miesiąc i poziom — UNIQUE w bazie).
    budget_task = asyncio.create_task(budget_alerts.alert_loop())
    # Wdrożenia opublikowanych wydań katalogu w organizacjach: migawki, różnice, zadania, powiadomienia (041).
    rollout_task = asyncio.create_task(regulatory.rollout_loop())
    # Zdrowie dostawców (045): sondy / ocena z ruchu, histereza is_healthy, powiadomienia.
    health_task = asyncio.create_task(provider_health.health_loop())
    # Wskaźniki ryzyka KRI: wartości, naruszenia progów i anomalie, powiadomienia, auto-incydenty (044).
    kri_task = asyncio.create_task(kri.kri_loop())
    # Integracje (053): strumień zdarzeń, webhooki, eksport do Microsoft Sentinel.
    integrations_task = asyncio.create_task(integrations.integrations_loop())
    logger.info("GovAI API gotowa")
    yield

    for task in (refresh_task, ttl_task, budget_task, rollout_task, health_task, kri_task, integrations_task):
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    await close_pool()
    await redis.aclose()
    logger.info("GovAI API zatrzymana")


app = FastAPI(
    redirect_slashes=False,
    title="GOVai API",
    description=(
        "Backend API platformy GOVai — zarządzanie agentami AI zgodnie z EU AI Act. "
        "Rejestr agentów, polityki, nadzór człowieka, dziennik audytowy."
    ),
    version="0.4.0",
    lifespan=lifespan,
)

class LocaleMiddleware:
    """Ustawia język żądania (i18n.get_locale) z Accept-Language, a gdy go brak
    lub jest nieobsługiwany — z domyślnego języka instancji. Czyste ASGI, żeby
    contextvar był widoczny w endpointach, zależnościach i walidatorach."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            header = next(
                (v.decode("latin-1") for k, v in scope.get("headers", []) if k == b"accept-language"),
                None,
            )
            set_locale(match_locale(header) or settings_service.get_str("i18n.default_locale", DEFAULT_LOCALE))
        await self.app(scope, receive, send)


def _tenant_origin_regex() -> Optional[str]:
    """Originy subdomen organizacji: https://<slug>.<domena> dla domen z
    TENANT_BASE_DOMAINS (obok listy ALLOWED_ORIGINS). Bez domen — brak."""
    domains = settings.tenant_base_domains
    if not domains:
        return None
    alternatives = "|".join(re.escape(d) for d in domains)
    return rf"https://[a-z0-9]([a-z0-9-]*[a-z0-9])?\.({alternatives})(:\d+)?"


app.add_middleware(LocaleMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_origin_regex=_tenant_origin_regex(),
    allow_credentials=True,
    expose_headers=["X-GovAI-Error"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(sso_router.public)   # /auth/sso/* — logowanie jednokrotne (048)
app.include_router(sso_router.router)   # /sso — konfiguracja SSO organizacji (048)
app.include_router(tool_policies_router.router)  # /agents/{id}/tools, /tools/* — uprawnienia narzędzi (050)
app.include_router(access_router.router)  # /agents/{id}/access, /access/*, rotacja kluczy — tożsamości agentów (051)
app.include_router(agents.router)
app.include_router(policies.router)
app.include_router(compliance.router)
app.include_router(oversight.router)
app.include_router(audit.router)
app.include_router(dashboard.router)
app.include_router(reports.router)
app.include_router(providers.router)
app.include_router(demo.router)
app.include_router(settings_router.router)
app.include_router(platform.router)
app.include_router(gateways.router)
app.include_router(edge.router)
app.include_router(public.router)
app.include_router(usage.router)
app.include_router(lifecycle.router)   # przed ai_systems: trasy /ai-systems/lifecycle/* nie mogą trafić w /{system_id}
app.include_router(ai_systems.router)
app.include_router(assessment.router)
app.include_router(workspace.router)  # /ai-systems/{id}/obligations|evidence|actions|risks, /assessment/*
app.include_router(snapshots.router)  # /workspace/{kind}/snapshots — migawki pakietów (039)
app.include_router(threads.router)  # /threads — wątki opinii i pytań (047)
app.include_router(governance.router)  # /decisions, /commitments, /committees (047)
app.include_router(incidents.router)  # /incidents — incydenty (044)
app.include_router(kris.router)  # /kris — wskaźniki ryzyka (044)
app.include_router(integrations_router.router)  # /integrations — webhooki i Sentinel (053)
app.include_router(integrations_router.platform_router)  # /platform/integrations/run
app.include_router(kris.platform_router)  # /platform/kris/run
app.include_router(organization_router.router)  # /organization/profile — profil prawny organizacji (055)
app.include_router(discovery_router.router)  # /discovery, /ai-systems/{id}/discovered-resources (052)
app.include_router(value_router.router)  # /value, /ai-systems/{id}/value — wartość biznesowa (054)
app.include_router(notifications.router)  # /notifications — skrzynka powiadomień (041)
app.include_router(regulatory_router.router)  # /compliance/changes, /ai-systems/{id}/compliance/changes (041)
app.include_router(catalog.router)  # /platform/catalog — wydania katalogu wymagań (040)
app.include_router(legal_sources.router)


@app.get("/")
async def root():
    return {
        "service": "GOVai API",
        "version": "0.3.0",
        "docs": "/docs",
        "endpoints": {
            "agents":    "GET/POST /agents",
            "policies":  "GET/POST /policies",
            "oversight": "GET /oversight/pending",
            "audit":     "GET /audit",
            "dashboard": "GET /dashboard/summary",
            "ws":        "WS /ws/live-feed",
        },
    }


@app.get("/health")
async def health():
    from database import raw_pool
    try:
        await raw_pool().fetchval("SELECT 1")
        db = "ok"
    except Exception as e:
        db = f"error: {e}"
    return {"status": "ok" if db == "ok" else "degraded", "postgres": db, "version": "0.3.0"}
