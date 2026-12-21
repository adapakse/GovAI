import asyncio
import logging
import os
from contextlib import asynccontextmanager

# Local Gateway: sekret do skrótów treści/pseudonimizacji z wolumenu, gdy klient go nie podał —
# musi być w środowisku PRZED importem proxy/openai_compat (klucze HMAC liczone przy imporcie).
if os.environ.get("GOVAI_MODE", "hosted").lower() == "lgw":
    from lgw.local_secret import ensure_hash_secret
    from lgw.settings import settings as _lgw_settings
    ensure_hash_secret(_lgw_settings.data_dir)

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

import app_settings
from auth_middleware import AuthMiddleware
from config import settings
import runtime
from i18n import DEFAULT_LOCALE, match_locale, set_locale, t
from openai_compat import GatewayError, error_response, from_http_exception
from pii_scanner import PIIScanner
from policy_engine import PolicyEngine
from dialects import DIALECTS
from proxy import handle_chat_completion, init_components
import simulate as simulate_mod

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


async def _policy_refresh_loop(policy_engine: PolicyEngine) -> None:
    """Odświeża parametry (wszystkich organizacji) i reguły polityk organizacji
    obecnych w cache — bez restartu gateway."""
    while True:
        await asyncio.sleep(app_settings.get_int("intervals.policy_refresh_seconds", 60))
        await app_settings.load()
        await policy_engine.refresh_all(runtime.config.active_policies)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("GovAI Gateway uruchamiana...")

    # Źródło konfiguracji i ujście zdarzeń (runtime.py): bramka hostowana — baza i Redis;
    # Local Gateway (GOVAI_MODE=lgw) — podpisany pakiet z dysku i outbox (lgw/boot.py).
    lgw_mode = os.environ.get("GOVAI_MODE", "hosted").lower() == "lgw"
    if lgw_mode:
        from lgw import boot as lgw_boot
        await lgw_boot.start()
    await runtime.config.start()
    await runtime.events.start()
    await app_settings.load()

    pii = PIIScanner()
    # Reguły polityk ładowane leniwie per organizacja (proxy: ensure_loaded).
    policy = PolicyEngine()

    init_components(pii, policy)

    refresh_task = asyncio.create_task(_policy_refresh_loop(policy))
    logger.info("GovAI Gateway gotowa — nasłuchuje na porcie 8001")

    yield

    refresh_task.cancel()
    try:
        await refresh_task
    except asyncio.CancelledError:
        pass

    if lgw_mode:
        await lgw_boot.stop()
    await runtime.events.stop()
    await runtime.config.stop()
    logger.info("GovAI Gateway zatrzymana")


app = FastAPI(
    title="GOVai Security Gateway",
    description=(
        "Bramka bezpieczeństwa AI — każde wywołanie agenta jest skanowane pod kątem PII, "
        "oceniane przez silnik polityk i rejestrowane w dzienniku audytowym zgodnym z EU AI Act."
    ),
    version="0.1.0",
    lifespan=lifespan,
)

class LocaleMiddleware:
    """Ustawia język żądania (i18n.get_locale) z Accept-Language, a gdy go brak
    lub jest nieobsługiwany — z domyślnego języka instancji (app_settings
    i18n.default_locale). Czyste ASGI, żeby contextvar był widoczny w AuthMiddleware
    i endpointach."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            header = next(
                (v.decode("latin-1") for k, v in scope.get("headers", []) if k == b"accept-language"),
                None,
            )
            # Organizacja nie jest tu jeszcze znana — domyślny język platformy;
            # AuthMiddleware podmienia go na domyślny język organizacji.
            set_locale(match_locale(header) or app_settings.get_str("i18n.default_locale", DEFAULT_LOCALE))
        await self.app(scope, receive, send)


# Kolejność: ostatnio dodany = zewnętrzny. LocaleMiddleware musi otaczać AuthMiddleware,
# żeby odpowiedzi 401 też były w języku żądania.
app.add_middleware(AuthMiddleware)
app.add_middleware(LocaleMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ── Błędy w formacie OpenAI: {"error": {"message", "type", "code", ...}} ──────────
# Pole "detail" zostaje (zgodność wsteczna z dotychczasowym formatem FastAPI).

@app.exception_handler(GatewayError)
async def _gateway_error_handler(request: Request, exc: GatewayError):
    return exc.to_response()


@app.exception_handler(StarletteHTTPException)
async def _http_error_handler(request: Request, exc: StarletteHTTPException):
    return from_http_exception(exc.status_code, exc.detail, headers=getattr(exc, "headers", None))


@app.exception_handler(Exception)
async def _unexpected_error_handler(request: Request, exc: Exception):
    logger.exception("Nieobsłużony błąd bramki: %s", exc)
    return error_response(500, t("errors.internal"), code="internal_error")


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    """
    Główny endpoint bramki — kompatybilny z OpenAI Chat Completions API.
    Opis integracji: docs/gateway-api.md.

    Uwierzytelnienie: Authorization: Bearer gai_… (klucz API), X-API-Key: gai_…
    albo Authorization: Bearer <JWT panelu>.
    Nagłówki:
    - X-Agent-ID: UUID agenta (opcjonalny przy kluczu przypisanym do agenta)
    - X-Task-ID: (opcjonalny) identyfikator zadania dla korelacji logów
    - X-GovAI-Feature / X-GovAI-End-User / X-GovAI-Client: (opcjonalne) atrybucja w audycie
    Odpowiedzi: 200 chat.completion, 202 oczekuje na nadzór człowieka, błędy {"error": {...}}.
    """
    return await handle_chat_completion(request)


@app.post("/openai/deployments/{deployment}/chat/completions")
async def azure_chat_completions(deployment: str, request: Request):
    """
    Dialekt Azure OpenAI (E8.1, „0 zmian w kodzie klienta”): SDK Azure OpenAI z podmienionym endpointem i kluczem
    (`api-key: gai_…`) działa bez zmian w kodzie. Nazwa deploymentu = model (albo jedyny dozwolony model agenta);
    `api-version` przyjmowany i ignorowany. Odpowiedź w kształcie chat.completion — SDK Azure ją akceptuje.
    """
    return await handle_chat_completion(request, deployment=deployment)


@app.post("/v1/messages")
async def anthropic_messages(request: Request):
    """
    Dialekt Anthropic Messages API (E8.4): SDK Anthropic z `base_url` bramki i `api_key=gai_…` (nagłówek
    `x-api-key`) działa bez zmian w kodzie — treść żądania/odpowiedzi/błędów w kształcie Anthropic.
    Odwzorowanie i ograniczenia (stream, document, narzędzia wbudowane): docs/gateway-api.md §3b.
    """
    return await handle_chat_completion(request, dialect=DIALECTS["anthropic"])


@app.post("/v1/responses")
async def openai_responses(request: Request):
    """
    Dialekt OpenAI Responses API (E8.4): `client.responses.create(...)` z SDK OpenAI. Bramka jest bezstanowa —
    `previous_response_id` i narzędzia wbudowane OpenAI → 400. Odwzorowanie: docs/gateway-api.md §3c.
    """
    return await handle_chat_completion(request, dialect=DIALECTS["responses"])


@app.post("/v1beta/models/{model}:generateContent")
@app.post("/v1/models/{model}:generateContent")
async def gemini_generate_content(model: str, request: Request):
    """
    Dialekt Google Gemini (E8.4): SDK google-genai z `http_options.base_url` bramki i `api_key=gai_…` (nagłówek
    `x-goog-api-key`). Model ze ścieżki (albo jedyny dozwolony model agenta — mapowanie 1:1 jak w dialekcie Azure).
    Odwzorowanie: docs/gateway-api.md §3d. Strumień: `:streamGenerateContent?alt=sse` (E8.3).
    """
    return await handle_chat_completion(request, dialect=DIALECTS["gemini"], route_model=model)


@app.post("/v1beta/models/{model}:streamGenerateContent")
@app.post("/v1/models/{model}:streamGenerateContent")
async def gemini_stream_generate_content(model: str, request: Request):
    """Strumień Gemini (E8.3) — tylko `?alt=sse` (tak woła SDK google-genai); bez `alt=sse` 400."""
    if request.query_params.get("alt") != "sse":
        raise GatewayError(400, t("errors.invalidParam", param="alt"), code="unsupported_value", param="alt")
    return await handle_chat_completion(request, dialect=DIALECTS["gemini"], route_model=model, stream=True)


# Local Gateway: strona podglądu treści sprawy nadzoru (token platformy) i status decyzji dla aplikacji.
if os.environ.get("GOVAI_MODE", "hosted").lower() == "lgw":
    from lgw.content_page import router as _lgw_content_router
    app.include_router(_lgw_content_router)


@app.post("/internal/simulate")
async def internal_simulate(request: Request):
    """Symulator polityk (2b): pełna decyzja bramki bez wywołania dostawcy i bez audytu. Tylko tokenem panelu
    (JWT) — API woła z tożsamości użytkownika; klucz API agenta nie uruchamia symulacji."""
    if getattr(request.state, "auth_via", None) != "jwt":
        raise GatewayError(403, t("errors.simulateRequiresPanel"), code="simulate_requires_panel")
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict):
        raise GatewayError(400, t("errors.invalidJson"), code="invalid_json")
    return JSONResponse(await simulate_mod.simulate(request.state.tenant_id, body))


@app.post("/internal/failover-plan")
async def internal_failover_plan(request: Request):
    """Plan przełączenia (CORE-12): co przejmie ruch agentów, gdy wskazany dostawca padnie — dry-run routingu."""
    if getattr(request.state, "auth_via", None) != "jwt":
        raise GatewayError(403, t("errors.simulateRequiresPanel"), code="simulate_requires_panel")
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict) or not isinstance(body.get("agents"), list) or not body.get("provider_id"):
        raise GatewayError(400, t("errors.invalidJson"), code="invalid_json")
    sensitivity = body.get("sensitivity") if body.get("sensitivity") in ("public", "internal", "confidential", "privileged") else "internal"
    return JSONResponse(await simulate_mod.failover_plan(request.state.tenant_id, str(body["provider_id"]), body["agents"], sensitivity))


@app.get("/health")
async def health():
    """Status zdrowia bramki i jej zależności."""
    checks = {**await runtime.config.health(), **await runtime.events.health()}
    checks["pii_scanner"] = "ok"
    checks["policy_engine"] = "ok"

    overall = "healthy" if all(v == "ok" for v in checks.values()) else "degraded"
    return {"status": overall, "checks": checks, "version": "0.1.0"}


@app.get("/")
async def root():
    return {
        "service": "GovAI Security Gateway",
        "version": "0.1.0",
        "docs": "/docs",
        "health": "/health",
        "endpoint": "POST /v1/chat/completions",
    }
