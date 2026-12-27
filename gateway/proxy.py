import asyncio
import contextvars
import hashlib
import hmac
import json
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Optional
from uuid import uuid4

import litellm
from fastapi import Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, StreamingResponse

import app_settings
from config import settings
import runtime
from i18n import t
from message_content import has_images, message_text, response_texts
from tool_policy import ToolPolicy, evaluate_request, evaluate_response
from models import (
    AZURE_PLATFORM_ENDPOINT_ENV,
    AZURE_PLATFORM_KEY_ENV,
    PII_MODES,
    AgentRecord,
    AuditEntry,
    ContentRecord,
    PIIScanResult,
    PolicyDecision,
    ProviderRecord,
)
from openai_compat import (
    SOFT_PARAMS,
    GatewayError,
    build_attribution,
    extract_llm_params,
    oversight_pending_body,
    pseudonymize_user,
    wants_json,
)
from attribution import apply_key_attribution, match_rule
from dialects import Dialect, DialectError, OPENAI as OPENAI_DIALECT
from openai_compat import error_body as _error_body, error_type_for as _error_type_for
from streaming import PseudonymRestorer, StreamState, split_for_demo
from pii_profile import from_agent_config
from pii_scanner import PIIScanner
from policy_engine import PolicyEngine
from services.data_sensitivity import DataSensitivityClassifier
from services.provider_selector import select_provider
from resilience import attempt_plan, call_with_resilience

logger = logging.getLogger(__name__)

_pii_scanner: PIIScanner | None = None
_policy_engine: PolicyEngine | None = None
_sensitivity_classifier: DataSensitivityClassifier = DataSensitivityClassifier()

# Analiza PII (Presidio + spaCy) jest synchroniczna i obciąża CPU — wykonywana
# poza pętlą zdarzeń, żeby jedno długie żądanie nie blokowało pozostałych
# (ani /health). Osobna pula zamiast wielu workerów uvicorn: workerzy mnożyliby
# pamięć modeli spaCy i zadania tła (pętla TTL nadzoru, odświeżanie polityk).
# Domyślnie 1 wątek — analizy są szeregowane (bez założeń o współbieżności spaCy).
_pii_executor = ThreadPoolExecutor(max_workers=max(1, settings.pii_scan_threads), thread_name_prefix="pii")


async def _run_pii(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Uruchamia analizę PII w puli wątków z kontekstem żądania (contextvars:
    organizacja → próg PII z app_settings, język)."""
    ctx = contextvars.copy_context()
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_pii_executor, lambda: ctx.run(fn, *args, **kwargs))


# ── Tryb demo — gotowe odpowiedzi bez wywoływania Anthropic ───────────────────
# agent_id → klucz tekstu w gateway/i18n/locales/<locale>/demo.json
_DEMO_RESPONSE_KEYS: dict[str, str] = {
    "a1000000-0000-0000-0000-000000000001": "demo.responses.customerService",  # Obsługa Klienta
    "a2000000-0000-0000-0000-000000000002": "demo.responses.creditScoring",    # Ocena Kredytowa
    "a3000000-0000-0000-0000-000000000003": "demo.responses.recruitment",      # Rekrutacja
}


def _demo_response(agent_id: str, messages: list[dict]) -> str:
    """Zwraca gotową odpowiedź dla trybu demo (w języku żądania)."""
    if agent_id in _DEMO_RESPONSE_KEYS:
        return t(_DEMO_RESPONSE_KEYS[agent_id])
    system = next((message_text(m) for m in messages if m.get("role") == "system"), "")
    if any(k in system.lower() for k in ["kredyt", "ocena", "wniosek"]):
        return t("demo.responses.creditScoring")
    if any(k in system.lower() for k in ["cv", "rekrut", "kandydat"]):
        return t("demo.responses.recruitment")
    return t("demo.responses.generic")


def init_components(pii: PIIScanner, policy: PolicyEngine) -> None:
    global _pii_scanner, _policy_engine
    _pii_scanner = pii
    _policy_engine = policy


def _block_reason(code: str, **params: Any) -> dict[str, Any]:
    """Pola AuditEntry dla powodu blokady/błędu: tekst (block_reason, dla zgodności
    wstecznej, w języku żądania) + kod i parametry, z których API tłumaczy powód
    na język czytającego (api/services/block_reasons.py)."""
    params = {k: str(v) for k, v in params.items()}
    return {
        "block_reason": t(f"blockReasons.{code}", **params),
        "block_reason_code": code,
        "block_reason_params": params,
    }


def _content_hash_key() -> Optional[bytes]:
    # Klucz skrótów treści wyprowadzony z sekretu bramki (w LGW — sekret lokalny klienta).
    secret = os.environ.get("PROVIDER_KEYS_SECRET", "")
    return hmac.new(secret.encode(), b"govai-content-hash-v1", hashlib.sha256).digest() if secret else None


_CONTENT_HASH_KEY = _content_hash_key()


def _hash(text: str, tenant_id: str = "") -> str:
    """Skrót treści do audytu (bez treści). HMAC kluczem bramki i organizacji — goły SHA-256 krótkiego
    promptu dało się odgadnąć słownikowo. Bez sekretu (testy lokalne) — SHA-256 jak dotąd."""
    data = f"{tenant_id}\x00{text}".encode()
    if _CONTENT_HASH_KEY:
        return hmac.new(_CONTENT_HASH_KEY, data, hashlib.sha256).hexdigest()[:32]
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _safe_error(exc: Exception, status: int) -> str:
    """Opis błędu dostawcy do audytu i metadanych — bez treści wyjątku (komunikat dostawcy może
    cytować prompt). Pełny komunikat tylko w logu bramki."""
    provider_status = getattr(exc, "status_code", None)
    suffix = f", HTTP {provider_status}" if provider_status else ""
    return f"{type(exc).__name__}{suffix} → {status}"


_DEFAULT_RATES = {
    "claude-haiku-4-5-20251001": [0.00025, 0.00125],
    "claude-sonnet-4-6":         [0.003,   0.015],
    "claude-opus-4-8":           [0.015,   0.075],
    "gpt-4o":                    [0.005,   0.015],
    "gpt-4o-mini":               [0.00015, 0.0006],
    "deepseek-chat":             [0.00014, 0.00028],
    "gpt-4.1-mini":              [0.0004,  0.0016],
    "gpt-4.1-nano":              [0.0001,  0.0004],
}


def _estimate_cost(model: str, tokens_in: int, tokens_out: int) -> float:
    """Przybliżony koszt w EUR — stawki i kurs z parametrów (app_settings)."""
    rates = app_settings.get_json("pricing.model_rates", _DEFAULT_RATES)
    default_rate = app_settings.get_json("pricing.default_rate", [0.003, 0.015])
    usd_to_eur = app_settings.get_number("pricing.usd_to_eur", 0.93)

    rate_in, rate_out = rates.get(model, default_rate)
    usd = (tokens_in / 1000) * rate_in + (tokens_out / 1000) * rate_out
    return round(usd * usd_to_eur, 8)



# provider_type → prefiks wymagany przez LiteLLM (custom_llm_provider), żeby
# jawnie wskazać dostawcę zamiast polegać na jego statycznym rejestrze nazw
# modeli — ten rejestr NIE zna np. "claude-haiku-4-5-20251001"/"claude-sonnet-4-6"
# (modele nowsze niż wydanie zainstalowanej wersji litellm), więc bez prefiksu
# rzuca "LLM Provider NOT provided".
_LITELLM_PREFIX = {
    "anthropic": "anthropic",
    "openai":    "openai",
    "deepseek":  "deepseek",
    "google":    "gemini",
    "bielik":    "ollama",
    # Azure OpenAI: nazwa modelu = nazwa wdrożenia (deployment) w zasobie Azure.
    "azure":     "azure",
}


_JSON_ONLY_INSTRUCTION = "Respond with a single valid JSON object only, with no text before or after it."


def _anthropic_json_object_as_instruction(llm_params: dict, messages: list[dict]) -> list[dict]:
    """
    response_format {"type": "json_object"} (bez schematu) dla Anthropic: LiteLLM zamienia go na
    wymuszone narzędzie json_tool_call z pustym schematem — model zwraca wtedy pusty obiekt {},
    a definicja narzędzia dokłada setki tokenów (2026-12-02, Worktrips CRM, Claude Haiku).
    Zamiast tego: bez response_format, polecenie zwrócenia samego JSON w wiadomości systemowej.
    json_schema zostaje bez zmian (schemat trafia do narzędzia i działa).
    """
    rf = llm_params.get("response_format")
    if not isinstance(rf, dict) or rf.get("type") != "json_object":
        return messages
    llm_params.pop("response_format")
    out = [dict(m) for m in messages]
    for m in out:
        if m.get("role") == "system" and isinstance(m.get("content"), str):
            m["content"] = f"{m['content']}\n\n{_JSON_ONLY_INSTRUCTION}"
            return out
    return [{"role": "system", "content": _JSON_ONLY_INSTRUCTION}, *out]


def _provider_model_name(provider: ProviderRecord, preferred_model: str) -> str:
    return preferred_model if preferred_model in provider.model_ids else (
        provider.model_ids[0] if provider.model_ids else preferred_model
    )


def _litellm_provider(provider: ProviderRecord) -> Optional[str]:
    if provider.provider_type in ('ollama', 'bielik'):
        return "ollama"
    if provider.provider_type in ('vllm', 'custom') and provider.base_url:
        return "openai"
    return _LITELLM_PREFIX.get(provider.provider_type)


def _build_litellm_model(provider: ProviderRecord, preferred_model: str) -> str:
    """
    Buduje identyfikator modelu dla LiteLLM z uwzględnieniem providera.
    Zawsze jawny prefiks custom_llm_provider — nigdy bez, nawet dla dostawców
    "standardowych" (Anthropic/OpenAI/DeepSeek/Google), bo LiteLLM inaczej
    próbuje zgadywać dostawcę po nazwie modelu z własnego statycznego rejestru.
    """
    model_name = _provider_model_name(provider, preferred_model)
    prefix = _litellm_provider(provider)
    return f"{prefix}/{model_name}" if prefix else model_name


def _provider_call_kwargs(provider: ProviderRecord) -> dict[str, Any]:
    """api_base / api_key / api_version dla LiteLLM.

    Zasada kluczy: własny klucz organizacji (zaszyfrowany) może iść na własny
    base_url; klucz platformy (env, biała lista) — nigdy na base_url providera.
    Azure OpenAI z kluczem platformy używa wyłącznie endpointu platformy z env.
    """
    kwargs: dict[str, Any] = {}
    if provider.base_url:
        kwargs["api_base"] = provider.base_url

    if provider.provider_type == "azure" and provider.azure_ad_token_provider is not None:
        # Azure OpenAI tożsamością Entra ID (Local Gateway): token zamiast klucza — klucz nie istnieje.
        kwargs["azure_ad_token_provider"] = provider.azure_ad_token_provider
        kwargs["api_version"] = provider.api_version or settings.azure_api_version
        return kwargs

    api_key = provider.resolve_api_key()
    if api_key:
        kwargs["api_key"] = api_key
    # Domyślny klucz platformy tylko dla oficjalnego endpointu dostawcy — nigdy
    # dla providera z własnym base_url (klucz trafiłby na dowolny serwer).
    elif provider.base_url:
        pass
    elif provider.provider_type == "anthropic" and settings.anthropic_api_key:
        kwargs["api_key"] = settings.anthropic_api_key
    elif provider.provider_type == "deepseek" and settings.deepseek_api_key:
        kwargs["api_key"] = settings.deepseek_api_key

    if provider.provider_type == "azure":
        kwargs["api_version"] = provider.api_version or settings.azure_api_version
        if not provider.base_url and provider.api_key_env == AZURE_PLATFORM_KEY_ENV:
            endpoint = os.environ.get(AZURE_PLATFORM_ENDPOINT_ENV)
            if endpoint:
                kwargs["api_base"] = endpoint
    return kwargs


def _supported_params(model_name: str, provider: Optional[str]) -> Optional[set[str]]:
    try:
        supported = litellm.get_supported_openai_params(model=model_name, custom_llm_provider=provider)
        return set(supported) if supported else None
    except Exception:
        return None


def _llm_error_status(exc: Exception) -> tuple[int, str]:
    """(status HTTP, code) dla błędu wywołania modelu."""
    if isinstance(exc, (litellm.exceptions.Timeout, asyncio.TimeoutError, TimeoutError)):
        return 504, "timeout"
    status = getattr(exc, "status_code", None)
    if status in (400, 404, 422):
        # Odrzucone przez dostawcę parametry żądania (np. schemat response_format).
        return 400, "provider_invalid_request"
    if status == 429:
        return 429, "provider_rate_limited"
    return 502, "provider_error"


async def handle_chat_completion(request: Request, deployment: Optional[str] = None,
                                 dialect: Optional[Dialect] = None, route_model: Optional[str] = None,
                                 stream: Optional[bool] = None) -> Any:
    """
    Główna ścieżka bramki — każde wywołanie agenta przechodzi tu.

    Kolejność sprawdzeń:
    1. Weryfikacja agenta (rejestr) i wybór modelu (pole "model" z allowed_models agenta)
    2. Skan PII wejścia (Presidio) wg agents.pii_mode: mask | audit | block
    3. Ocena polityk (reguły) — blocked/oversight_required kończą tu, PRZED wyborem
       providera (decyzja polityki musi wygrywać z awarią routingu, nie odwrotnie)
    3.5. Klasyfikacja wrażliwości danych
    3.6. Wybór providera LLM — tylko dla zapytań "allowed"
    4. Wywołanie modelu LLM (LiteLLM) lub kolejka nadzoru (HTTP 202)
    5. Skan PII wyjścia (treść + argumenty tool_calls)
    6. Zapis do dziennika audytowego (asynchroniczny, z atrybucją wywołania)

    Błędy: GatewayError → format OpenAI {"error": {...}} (main.py).
    """
    call_id = str(uuid4())
    task_id = request.headers.get("X-Task-ID", str(uuid4()))
    agent_id = request.headers.get("X-Agent-ID", "")

    # Klucz API przypisany do agenta (api_keys.agent_id) może wywoływać wyłącznie
    # tego agenta — bez tego dowolny ważny klucz działał za dowolny X-Agent-ID.
    # Brak nagłówka przy kluczu przypisanym do agenta = agent z klucza.
    key_agent_id = getattr(request.state, "auth_agent_id", None)
    if key_agent_id:
        if not agent_id:
            agent_id = key_agent_id
        elif agent_id != key_agent_id:
            logger.warning("Klucz API agenta %s użyty dla X-Agent-ID %s — odrzucono", key_agent_id, agent_id)
            raise GatewayError(403, t("errors.apiKeyAgentMismatch", agent_id=agent_id),
                               code="api_key_agent_mismatch")

    if not agent_id:
        raise GatewayError(400, t("errors.missingAgentId"), code="missing_agent_id")

    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict):
        raise GatewayError(400, t("errors.invalidJson"), code="invalid_json")
    if dialect is not None:
        # E8.4: żądanie w dialekcie dostawcy (Anthropic Messages, OpenAI Responses) → kształt wewnętrzny
        # (OpenAI Chat Completions); odpowiedzi z powrotem przez render() niżej.
        try:
            body = dialect.to_internal(body)
        except DialectError as exc:
            raise GatewayError(400, str(exc), code=exc.code, param=exc.param)

    def render(completion: dict[str, Any]) -> dict[str, Any]:
        return dialect.from_completion(completion, body) if dialect is not None else completion

    # E8.3: strumień SSE — z treści (`stream: true`) albo z trasy (Gemini `:streamGenerateContent`).
    stream_requested = bool(stream) if stream is not None else bool(body.get("stream"))

    messages = body.get("messages")
    if not messages or not isinstance(messages, list) or not all(isinstance(m, dict) for m in messages):
        raise GatewayError(400, t("errors.missingMessages"), code="missing_messages", param="messages")

    llm_params = extract_llm_params(body)
    requested_model = body.get("model")
    if requested_model is not None and not isinstance(requested_model, str):
        raise GatewayError(400, t("errors.invalidParam", param="model"), code="invalid_value", param="model")
    requested_model = (requested_model or "").strip()
    if deployment is not None:
        # Dialekt Azure OpenAI (E8.1): model = nazwa deploymentu ze ścieżki (SDK wysyła w treści tę samą nazwę).
        requested_model = deployment.strip()
    elif route_model is not None:
        # Dialekt z modelem w ścieżce (Gemini `models/{model}:generateContent`) — jak deployment w Azure.
        requested_model = route_model.strip()

    # ── 1. Weryfikacja agenta ──────────────────────────────────────────────────
    # Organizacja ustalona w AuthMiddleware (klucz API / JWT). Agent spoza
    # organizacji jest dla niej nieznany.
    tenant_id: str = request.state.tenant_id
    agent = await runtime.config.agent(tenant_id, agent_id)

    # Metadane wspólne dla wszystkich wpisów audytu tego wywołania.
    common_metadata: dict[str, Any] = {}
    attribution = build_attribution(request.headers, body, request.state)
    # Etykiety klucza API uzupełniają brakujące pola (nagłówki z kodu mają pierwszeństwo) — E8.2
    apply_key_attribution(attribution, getattr(request.state, "auth_key_attribution", None))
    if attribution:
        common_metadata["attribution"] = attribution
    images = has_images(messages)
    if images:
        common_metadata["has_images"] = True
    if deployment is not None:
        common_metadata["api_dialect"] = "azure-openai"
        common_metadata["deployment"] = deployment[:100]
    elif dialect is not None:
        common_metadata["api_dialect"] = dialect.api_dialect
    if stream_requested:
        common_metadata["stream"] = True
    tools_declared = _tool_names(body.get("tools"))
    if tools_declared:
        common_metadata["tools_declared"] = tools_declared

    def audit(**fields: Any) -> None:
        metadata = {**common_metadata, **(fields.pop("metadata", None) or {})}
        fields.setdefault("pii_categories", [])
        fields.setdefault("pii_count", 0)
        fields.setdefault("input_hash", None)
        fields.setdefault("model_used", None)
        runtime.events.audit(AuditEntry(
            tenant_id=tenant_id, task_id=task_id, call_id=call_id, metadata=metadata, **fields,
        ))

    def journal(kind: str, event_type: str, forwarded: list[dict], output_texts: list[str] = (),
                oversight_id: Optional[str] = None, model: Optional[str] = None) -> None:
        # Treść wywołania — tylko dla ujść prowadzących lokalny dziennik treści (Local Gateway, D11);
        # bramka hostowana ją ignoruje. Nigdy nie może wywrócić odpowiedzi.
        sink = getattr(runtime.events, "content", None)
        if sink is None:
            return
        try:
            sink(ContentRecord(
                call_id=call_id, tenant_id=tenant_id, agent_id=agent.id, agent_name=agent.name, task_id=task_id,
                kind=kind, event_type=event_type, model=model, messages_original=messages,
                messages_forwarded=forwarded, output_texts=list(output_texts), oversight_id=oversight_id,
            ))
        except Exception:
            logger.exception("Zapis treści do lokalnego dziennika nie powiódł się (call_id=%s)", call_id)

    if agent is None:
        logger.warning("Nieznany agent: %s", agent_id)
        audit(
            agent_id=agent_id,
            agent_name=t("audit.unknownAgentName"),
            event_type="unknown_agent",
            policy_result="blocked",
            **_block_reason("unknown_agent", agent_id=agent_id),
        )
        raise GatewayError(403, t("errors.agentNotRegistered", agent_id=agent_id), code="agent_not_registered")

    if agent.status != "active":
        logger.warning("Agent %s ma status: %s", agent.name, agent.status)
        audit(
            agent_id=agent.id,
            agent_name=agent.name,
            event_type="agent_inactive",
            policy_result="blocked",
            model_used=agent.model_id,
            **_block_reason("agent_inactive", status=agent.status),
        )
        raise GatewayError(403, t("errors.agentInactive", agent=agent.name, status=agent.status),
                           code="agent_inactive")

    # Reguły funkcji agenta (E8.2/E8.7): jedna aplikacja, kilka funkcji, jeden klucz. Reguła nadaje etykietę funkcji
    # (o ile nagłówek/etykieta klucza jej nie podały) i może wskazać agenta docelowego tej samej organizacji
    # („wariant A”): od tego miejsca obowiązują jego tryb PII, polityki, nadzór, modele i budżet, a zdarzenia
    # audytu i dziennik treści lądują na nim. Klucz zostaje kluczem aplikacji (`client` z etykiety klucza).
    if agent.feature_rules:
        rule = match_rule(agent.feature_rules, messages, body)
        if rule:
            if not attribution.get("feature"):
                attribution["feature"] = rule["feature"]
                common_metadata["attribution"] = attribution
            target_id = rule.get("agent_id")
            if target_id and target_id != agent.id:
                target = await runtime.config.agent(tenant_id, target_id)
                if target is None or target.status != "active":
                    # Fail closed: cel reguły nieznany (inna organizacja / usunięty) albo nieaktywny → odmowa,
                    # bez cichego przejścia na zasady agenta klucza.
                    status = "missing" if target is None else target.status
                    logger.warning("Reguła funkcji agenta %s wskazuje agenta %s (%s) — odrzucono", agent.name, target_id, status)
                    audit(
                        agent_id=agent.id, agent_name=agent.name, event_type="agent_inactive", policy_result="blocked",
                        model_used=agent.model_id, **_block_reason("agent_inactive", status=status),
                        metadata={"routed_to_agent": target_id},
                    )
                    raise GatewayError(403, t("errors.agentInactive", agent=target.name if target else target_id, status=status),
                                       code="agent_inactive")
                common_metadata["routed_from_agent"] = agent.id
                agent = target

    # Cykl życia systemu AI (034): w organizacji z egzekwowaniem ruch przyjmują tylko etapy production i pilot
    # (pilot wyłącznie kluczem pilotażowym). Sprawdzane na agencie po regułach funkcji (E8.7) — jak budżet.
    lifecycle_reason = agent.lifecycle_blocks(bool(getattr(request.state, "auth_key_pilot", False)))
    if lifecycle_reason:
        logger.warning("Agent %s odrzucony przez cykl życia: etap %s (%s)", agent.name, agent.lifecycle_stage, lifecycle_reason)
        audit(
            agent_id=agent.id, agent_name=agent.name, event_type="agent_not_approved", policy_result="blocked",
            model_used=agent.model_id,
            **_block_reason("agent_not_approved", stage=agent.lifecycle_stage, reason=lifecycle_reason),
        )
        raise GatewayError(403, t("errors.agentNotApproved", agent=agent.name, stage=agent.lifecycle_stage,
                                  reason=lifecycle_reason), code="agent_not_approved")

    # Budżet agenta (030): w trybie block po przekroczeniu miesięcznego budżetu — 429 jak „insufficient_quota”
    # dostawcy, przed PII, politykami i wyborem dostawcy (nic nie trafia do modelu). Agent po regułach (E8.7).
    budget_check = getattr(runtime.config, "budget_exhausted", None)
    if budget_check is not None and await budget_check(tenant_id, agent):
        logger.warning("Agent %s przekroczył budżet %.2f EUR — wywołanie odrzucone", agent.name, agent.monthly_budget_eur)
        audit(
            agent_id=agent.id, agent_name=agent.name, event_type="budget_exceeded", policy_result="blocked",
            model_used=agent.model_id, **_block_reason("budget_exceeded", budget=f"{agent.monthly_budget_eur:.2f}"),
        )
        raise GatewayError(429, t("errors.budgetExceeded", agent=agent.name, budget=f"{agent.monthly_budget_eur:.2f}"),
                           code="budget_exceeded", type="insufficient_quota")

    pii_mode = agent.pii_mode if agent.pii_mode in PII_MODES else "mask"
    common_metadata["pii_mode"] = pii_mode
    # Profil PII (E1.4/E1.6): kategoria × źródło → akcja — z agents.pii_profile, a bez niego z pii_mode.
    # Tryb cienia: skan i audyt „co by się stało”, treść bez zmian i bez blokady (§8.4).
    pii_profile, pii_shadow = from_agent_config(agent.pii_profile, pii_mode)
    common_metadata["pii_profile"] = pii_profile.name
    if pii_shadow:
        common_metadata["pii_shadow"] = True

    # ── 1.5. Wybór modelu: pole "model" z listy dozwolonych agenta ─────────────
    # Brak pola (albo "default") = model agenta. Spoza listy → 400, bez cichej podmiany.
    allowed_models = agent.effective_allowed_models()
    if not requested_model or requested_model == "default":
        model_id = agent.model_id
    elif requested_model in allowed_models:
        model_id = requested_model
    elif (deployment is not None or route_model is not None) and len(allowed_models) == 1:
        # Dialekt Azure: nazwa deploymentu u klienta nie musi być nazwą modelu — przy jednym dozwolonym modelu
        # agenta mapujemy 1:1 (zero zmian w konfiguracji poza adresem i kluczem).
        model_id = allowed_models[0]
    else:
        audit(
            agent_id=agent.id,
            agent_name=agent.name,
            event_type="model_not_allowed",
            policy_result="blocked",
            model_used=requested_model[:100],
            **_block_reason("model_not_allowed", model=requested_model[:100]),
        )
        raise GatewayError(
            400,
            t("errors.modelNotAllowed", model=requested_model[:100], agent=agent.name,
              allowed=", ".join(allowed_models)),
            code="model_not_found", param="model",
            extra={"allowed_models": allowed_models},
        )

    # ── 1.6. Uprawnienia narzędzi (050) ────────────────────────────────────────
    # monitor (domyślnie): bez zmian w żądaniu, decyzje w metadanych; enforce: narzędzia deny usunięte przed modelem.
    tool_policy = ToolPolicy.from_agent(agent)
    tool_eval = evaluate_request(tool_policy, llm_params.get("tools"), llm_params.get("tool_choice"))
    tools_removed: list[str] = []
    if tool_policy.mode != "off" and tools_declared:
        common_metadata["tool_policy"] = tool_eval.metadata(tool_policy.mode)
    if tool_eval.error_code:
        audit(
            agent_id=agent.id, agent_name=agent.name, event_type="tool_not_allowed", policy_result="blocked",
            model_used=model_id, **_block_reason("tool_not_allowed", tool=tool_eval.forced),
        )
        raise GatewayError(403, t("errors.toolNotAllowed", tool=tool_eval.forced, agent=agent.name),
                           code="tool_not_allowed", param="tool_choice", extra={"tools_removed": tool_eval.removed})
    if tool_eval.removed:
        tools_removed = tool_eval.removed
        if tool_eval.tools:
            llm_params["tools"] = tool_eval.tools
        else:
            # żadne narzędzie nie zostało — bez tools nie wolno wysłać tool_choice ani parallel_tool_calls
            for name in ("tools", "tool_choice", "parallel_tool_calls"):
                llm_params.pop(name, None)

    # ── 2. Skan PII ────────────────────────────────────────────────────────────
    profile_scan = await _run_pii(_pii_scanner.scan_with_profile, messages, pii_profile)
    pii_result: PIIScanResult = profile_scan.as_scan_result()
    input_hash = _hash(str(messages), tenant_id)

    if pii_result.has_pii:
        logger.info(
            "PII wykryte dla agenta %s: %s (%d encji, profil %s, akcje %s)",
            agent.name, pii_result.pii_categories, pii_result.pii_count, pii_profile.name,
            profile_scan.actions,
        )

    # Treść po akcjach profilu (pseudonymize/mask); audit → bez zmian. Tryb cienia: oryginał.
    clean_messages = messages if pii_shadow else profile_scan.messages
    # PII bieżącej tury (bez historii rozmowy) — do Dziennika; pii_count/pii_categories = całe żądanie.
    common_metadata["pii_new"] = {"count": profile_scan.new_count, "categories": profile_scan.new_categories}
    pii_fields = {
        "pii_categories": pii_result.pii_categories,
        "pii_count": pii_result.pii_count,
        "input_hash": input_hash,
    }
    common_metadata["pii_actions"] = profile_scan.actions
    if pii_shadow and profile_scan.blocking:
        common_metadata["pii_shadow_would_block"] = profile_scan.blocking

    if profile_scan.blocking and not pii_shadow:
        categories = ", ".join(profile_scan.blocking)
        audit(
            agent_id=agent.id,
            agent_name=agent.name,
            event_type="blocked",
            policy_result="blocked",
            model_used=model_id,
            **pii_fields,
            **_block_reason("pii_blocked", categories=categories),
        )
        raise GatewayError(
            403, t("errors.piiBlocked", categories=categories), code="pii_detected",
            extra={"pii_categories": pii_result.pii_categories, "call_id": call_id},
        )

    # ── 3. Ocena polityk ────────────────────────────────────────────────────────
    try:
        await _policy_engine.ensure_loaded(tenant_id, runtime.config.active_policies)
    except Exception as exc:
        # Fail closed — bez reguł organizacji nie przepuszczamy wywołania.
        logger.error("Nie można załadować polityk organizacji %s: %s", tenant_id, exc)
        raise GatewayError(503, t("errors.policiesUnavailable"), code="policies_unavailable") from exc
    # Polityki na ORYGINALNYM tekście: po zamaskowaniu PII słowo kluczowe uznane za osobę/miejsce
    # (nazwisko klienta, nazwa projektu, miasto) znikało i reguła nie działała. Do modelu idzie nadal
    # clean_messages (zamaskowane w trybie mask).
    decision: PolicyDecision = _policy_engine.evaluate(agent, messages, pii_result)

    # ── 3.5. Klasyfikacja wrażliwości danych ────────────────────────────────────
    sensitivity = _sensitivity_classifier.classify(clean_messages)
    logger.info(
        "Wrażliwość danych dla agenta %s: %s (powody: %s)",
        agent.name, sensitivity.level,
        ', '.join(sensitivity.reasons[:3]) if sensitivity.reasons else 'brak',
    )

    # ── Obsługa zablokowania ─────────────────────────────────────────────────────
    # Sprawdzane PRZED wyborem providera (3.6) celowo: decyzja polityki musi zawsze
    # wygrywać z awarią routingu. Wcześniej wybór providera wykonywał się jako pierwszy
    # i przy braku providera dla danego poziomu wrażliwości rzucał 503 ZANIM w ogóle
    # sprawdzono decision.result — więc zapytanie, które powinno dostać 403 "Zablokowane",
    # czasem kończyło się myląco jako 503 "brak providera" (albo, dla zapytań które nie
    # trafiały w żadną regułę, w ogóle nie było zatrzymywane). Blokada/nadzór nie
    # potrzebują wybranego providera, więc provider_id w audycie zostaje puste — do
    # tego etapu bramka nawet nie próbowała szukać providera.
    if decision.result == "blocked":
        audit(
            agent_id=agent.id,
            agent_name=agent.name,
            event_type="blocked",
            policy_result="blocked",
            policy_id=decision.policy_id,
            model_used=model_id,
            **pii_fields,
            block_reason=decision.reason,
            block_reason_code=decision.reason_code,
            block_reason_params=decision.reason_params,
            data_sensitivity=sensitivity.level,
            provider_id=None,
        )
        legacy = {
            "error": "call_blocked",
            "reason": decision.reason,
            "policy_id": decision.policy_id,
            "agent": agent.name,
            "call_id": call_id,
        }
        raise GatewayError(
            403, decision.reason, code="call_blocked",
            extra={"policy_id": decision.policy_id, "agent": agent.name, "call_id": call_id},
            legacy_detail=legacy,
        )

    if decision.result == "oversight_required":
        oversight_id = await runtime.events.oversight(agent, clean_messages, task_id, input_hash)
        journal("oversight", "oversight_required", clean_messages, oversight_id=oversight_id, model=model_id)

        audit(
            agent_id=agent.id,
            agent_name=agent.name,
            event_type="oversight_required",
            policy_result="oversight_required",
            policy_id=decision.policy_id,
            model_used=model_id,
            **pii_fields,
            data_sensitivity=sensitivity.level,
            provider_id=None,
            metadata={"oversight_id": oversight_id},
        )

        # HTTP 202 — przyjęte, odpowiedź modelu dopiero po decyzji człowieka
        # (status: GET /oversight/{oversight_id} w API panelu). Zob. docs/gateway-api.md.
        pending = oversight_pending_body(
            oversight_id=oversight_id, call_id=call_id, task_id=task_id, model=model_id,
            message=t("oversight.awaitingMessage", agent=agent.name),
        )
        if dialect is not None:
            pending = dialect.oversight_pending(pending, body)
        return JSONResponse(
            status_code=202, content=pending,
            headers={"X-GovAI-Call-ID": call_id, "X-GovAI-Oversight-ID": oversight_id},
        )

    # ── 3.6. Wybór providera (tylko dla zapytań "allowed") ──────────────────────
    selected_provider: Optional[ProviderRecord] = None
    if not settings.demo_mode:
        selected_provider = await select_provider(tenant_id, model_id, sensitivity.level)
        if selected_provider is None:
            block = _block_reason(
                "no_eligible_provider", model=model_id, sensitivity=sensitivity.level,
            )
            reason = block["block_reason"]
            audit(
                agent_id=agent.id,
                agent_name=agent.name,
                event_type="no_eligible_provider",
                policy_result="error",
                model_used=model_id,
                **pii_fields,
                **block,
                data_sensitivity=sensitivity.level,
            )
            legacy = {
                "error": "no_eligible_provider",
                "sensitivity_level": sensitivity.level,
                "requested_model": model_id,
                "message": reason,
            }
            raise GatewayError(
                503, reason, code="no_eligible_provider",
                extra={"sensitivity_level": sensitivity.level, "requested_model": model_id},
                legacy_detail=legacy,
            )
        logger.info(
            "Wybrany provider: %s (max_sensitivity=%s, priority=%d)",
            selected_provider.name, selected_provider.max_data_sensitivity, selected_provider.priority,
        )
        # Odporność (2b): kolejność prób — wybrany dostawca, potem (gdy agent pozwala) kolejni z listy dla tego
        # poziomu wrażliwości; selektor już odfiltrował poziom i aktywność.
        try:
            candidates = await runtime.config.providers(tenant_id, sensitivity.level)
        except Exception:
            candidates = [selected_provider]
        plan = attempt_plan(agent, selected_provider, model_id, candidates)

    # Pole OpenAI "user" trafia do dostawcy tylko bez danych osobowych (inaczej
    # stabilny pseudonim) — w trybie audit bez zmian, jak reszta żądania.
    if "user" in llm_params and pii_mode != "audit":
        user_pii = await _run_pii(_pii_scanner.scan_text, llm_params["user"])
        if user_pii:
            llm_params["user"] = pseudonymize_user(llm_params["user"])

    temperature = body.get("temperature", app_settings.get_number("models.default_temperature", 0.7))
    max_tokens = body.get("max_tokens") or body.get("max_completion_tokens") \
        or app_settings.get_int("models.default_max_tokens", 1024)

    # ── 4. Wywołanie modelu LLM ─────────────────────────────────────────────────
    t0 = time.monotonic()
    response_headers = {"X-GovAI-Call-ID": call_id}
    if tools_removed:
        response_headers["X-GovAI-Tools-Removed"] = ",".join(tools_removed)[:500]

    if settings.demo_mode:
        response_text = _demo_response(agent.id, clean_messages)
        if wants_json(llm_params):
            # Tryb demo nie generuje treści wg schematu — poprawny JSON, żeby
            # klient z response_format mógł sparsować odpowiedź.
            response_text = json.dumps({"demo_response": response_text}, ensure_ascii=False)
        latency_ms = 120
        tokens_in  = sum(len(message_text(m)) // 4 for m in clean_messages)
        tokens_out = len(response_text) // 4
        cost_eur   = _estimate_cost(model_id, tokens_in, tokens_out)
        output_hash = _hash(response_text, tenant_id)

        audit(
            agent_id=agent.id,
            agent_name=agent.name,
            event_type="call_completed",
            policy_result="allowed",
            **pii_fields,
            output_hash=output_hash,
            model_used=model_id,
            latency_ms=latency_ms,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cost_eur=cost_eur,
            data_sensitivity=sensitivity.level,
            metadata={"demo_mode": True},
        )
        journal("call", "call_completed", clean_messages, [response_text], model=model_id)

        if stream_requested:
            demo_state = StreamState(f"demo-{call_id}", int(time.time()), f"{model_id}-demo")
            demo_state.usage = {"prompt_tokens": tokens_in, "completion_tokens": tokens_out}
            demo_renderer = (dialect or OPENAI_DIALECT).stream_renderer(demo_state, body)

            async def demo_events():
                for frame in demo_renderer.start():
                    yield frame
                for piece in split_for_demo(response_text):
                    demo_state.add_text(piece)
                    for frame in demo_renderer.text(piece):
                        yield frame
                demo_state.finish_reason = "stop"
                for frame in demo_renderer.end("stop", demo_state.usage):
                    yield frame

            return StreamingResponse(demo_events(), media_type="text/event-stream",
                                     headers={**response_headers, **_SSE_HEADERS})

        return JSONResponse(content=render({
            "id": f"demo-{call_id}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": f"{model_id}-demo",
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": response_text},
                "finish_reason": "stop",
            }],
            "usage": {
                "prompt_tokens": tokens_in,
                "completion_tokens": tokens_out,
                "total_tokens": tokens_in + tokens_out,
            },
        }), headers=response_headers)

    async def call_provider(provider: ProviderRecord, model_for_call: str) -> Any:
        """Jedno wywołanie LiteLLM u konkretnego dostawcy (plan prób z resilience)."""
        model_to_call_ = _build_litellm_model(provider, model_for_call)
        extra_kwargs = _provider_call_kwargs(provider)
        params = dict(llm_params)
        # Parametry "miękkie" (seed, user, parallel_tool_calls), których dostawca nie
        # obsługuje, pomijamy — LiteLLM odrzuciłby całe wywołanie. Pozostałe
        # (response_format, tools, ...) idą zawsze; odrzucenie przez dostawcę → 400.
        supported = _supported_params(_provider_model_name(provider, model_for_call), _litellm_provider(provider))
        if supported is not None:
            for name in [p for p in params if p in SOFT_PARAMS and p not in supported]:
                logger.info("Parametr '%s' pominięty — nieobsługiwany przez %s", name, provider.name)
                params.pop(name)
        msgs = clean_messages
        if provider.provider_type == "anthropic":
            msgs = _anthropic_json_object_as_instruction(params, msgs)
        return await litellm.acompletion(
            model=model_to_call_,
            messages=msgs,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout=settings.llm_timeout_seconds,
            **params,
            **extra_kwargs,
            **({"stream": True, "stream_options": {"include_usage": True}} if stream_requested else {}),
        )

    try:
        outcome = await call_with_resilience(plan, call_provider)
    except Exception as exc:
        status, code = _llm_error_status(exc)
        attempts = getattr(exc, "attempts", None) or []
        logger.exception("Błąd wywołania LLM dla agenta %s (provider: %s, prób: %d)", agent.name, selected_provider.name, len(attempts))
        audit(
            agent_id=agent.id,
            agent_name=agent.name,
            event_type="llm_error",
            policy_result="error",
            **pii_fields,
            model_used=_build_litellm_model(selected_provider, model_id)[:100],
            **_block_reason("llm_error", provider=selected_provider.name, error=_safe_error(exc, status)),
            data_sensitivity=sensitivity.level,
            provider_id=selected_provider.id,
            metadata={"http_status": status, "resilience": {"attempts": attempts}},
        )
        if status == 504:
            message = t("errors.llmTimeout", seconds=int(settings.llm_timeout_seconds))
        else:
            message = t("errors.llmError", error=exc)
        raise GatewayError(status, message, code=code, extra={"call_id": call_id}) from exc

    response = outcome.response
    # Dostawca/model, który faktycznie odpowiedział (po ponowieniach i przełączeniu)
    if outcome.provider.id != selected_provider.id or outcome.model != model_id:
        logger.warning("Przełączenie: agent %s, %s/%s → %s/%s", agent.name, selected_provider.name, model_id,
                       outcome.provider.name, outcome.model)
    failover_from = selected_provider if outcome.provider.id != selected_provider.id else None
    selected_provider = outcome.provider
    model_to_call = _build_litellm_model(selected_provider, outcome.model)
    response_headers["X-GovAI-Provider"] = selected_provider.name[:100]
    if outcome.retries or failover_from is not None:
        common_metadata["resilience"] = {"retries": outcome.retries, "attempts": outcome.attempts,
                                         "failover_from": failover_from.id if failover_from else None,
                                         "failover_from_name": failover_from.name if failover_from else None,
                                         "model_used": outcome.model}
        if failover_from is not None:
            # osobne zdarzenie — do KRI, osi czasu i zdarzeń z LGW (/edge/v1: provider_failover)
            audit(agent_id=agent.id, agent_name=agent.name, event_type="provider_failover", policy_result="allowed",
                  model_used=outcome.model, data_sensitivity=sensitivity.level, provider_id=selected_provider.id,
                  metadata={"from_provider_id": failover_from.id, "from_provider": failover_from.name,
                            "to_provider": selected_provider.name, "attempts": outcome.attempts})
    if outcome.model != model_id:
        common_metadata["model_requested"] = model_id

    if stream_requested:
        # ── 4a. Strumień (E8.3): fragmenty do klienta w kształcie dialektu; PII wyjścia, hash, audyt i dziennik
        # po ostatnim fragmencie, na pełnej treści. Błąd w trakcie → zdarzenie błędu (nagłówki 200 już wysłane).
        state = StreamState(f"chatcmpl-{call_id.replace('-', '')[:24]}", int(time.time()), model_id)
        renderer = (dialect or OPENAI_DIALECT).stream_renderer(state, body)
        restorer = (PseudonymRestorer(profile_scan.pseudonymizer)
                    if profile_scan.pseudonymizer.used and not pii_shadow else None)
        provider_name, provider_id_ = selected_provider.name, selected_provider.id

        async def events():
            try:
                for frame in renderer.start():
                    yield frame
                iterator = response.__aiter__()
                while True:
                    try:
                        chunk = await asyncio.wait_for(iterator.__anext__(), settings.llm_timeout_seconds)
                    except StopAsyncIteration:
                        break
                    state.set_usage(getattr(chunk, "usage", None))
                    for choice in getattr(chunk, "choices", None) or []:
                        if (getattr(choice, "index", 0) or 0) != 0:
                            continue
                        delta = getattr(choice, "delta", None)
                        content = getattr(delta, "content", None)
                        if content:
                            state.add_text(content)
                            out = restorer.feed(content) if restorer else content
                            if out:
                                for frame in renderer.text(out):
                                    yield frame
                        for tc in getattr(delta, "tool_calls", None) or []:
                            fn = getattr(tc, "function", None)
                            idx = getattr(tc, "index", 0) or 0
                            name, args = getattr(fn, "name", None), getattr(fn, "arguments", None) or ""
                            first = state.add_tool_call(idx, getattr(tc, "id", None), name, args)
                            if restorer is None:
                                for frame in renderer.tool_call(idx, getattr(tc, "id", None), name, args, first):
                                    yield frame
                        if getattr(choice, "finish_reason", None):
                            state.finish_reason = choice.finish_reason
                if restorer is not None:
                    # pseudonimy przywracane: wstrzymany ogon tekstu i argumenty narzędzi w całości
                    tail = restorer.flush()
                    if tail:
                        for frame in renderer.text(tail):
                            yield frame
                    for idx, tc in state.ordered_tool_calls():
                        for frame in renderer.tool_call(idx, tc["id"], tc["name"], restorer.restore(tc["arguments"]), True):
                            yield frame
            except Exception as exc:
                status, code = _llm_error_status(exc)
                logger.exception("Błąd strumienia LLM dla agenta %s (provider: %s)", agent.name, provider_name)
                audit(
                    agent_id=agent.id, agent_name=agent.name, event_type="llm_error", policy_result="error",
                    **pii_fields, model_used=model_to_call[:100],
                    **_block_reason("llm_error", provider=provider_name, error=_safe_error(exc, status)),
                    data_sensitivity=sensitivity.level, provider_id=provider_id_, metadata={"http_status": status},
                )
                message = (t("errors.llmTimeout", seconds=int(settings.llm_timeout_seconds)) if status == 504
                           else t("errors.llmError", error=exc))
                err = (dialect.error_body(status, message, code, None, {"call_id": call_id}) if dialect is not None
                       else _error_body(message, type=_error_type_for(status), code=code, extra={"call_id": call_id}))
                for frame in renderer.error(err):
                    yield frame
                return

            texts = state.texts()
            output_pii = await _run_pii(_pii_scanner.scan_texts, texts)
            if output_pii:
                logger.warning("PII wykryte w ODPOWIEDZI (strumień) agenta %s: %s", agent.name, output_pii)
            usage = state.usage or {}
            tokens_in, tokens_out = usage.get("prompt_tokens"), usage.get("completion_tokens")
            audit(
                agent_id=agent.id, agent_name=agent.name, event_type="call_completed", policy_result="allowed",
                **pii_fields, output_hash=_hash("\n".join(texts), tenant_id), model_used=model_id,
                latency_ms=int((time.monotonic() - t0) * 1000), tokens_in=tokens_in, tokens_out=tokens_out,
                cost_eur=_estimate_cost(model_id, tokens_in or 0, tokens_out or 0),
                data_sensitivity=sensitivity.level, provider_id=provider_id_,
                metadata={"output_pii": output_pii, **_tool_calls_meta([tc for _, tc in state.ordered_tool_calls()]),
                          **_tool_response_meta(tool_policy, [tc for _, tc in state.ordered_tool_calls()], stream=True)},
            )
            journal("call", "call_completed", clean_messages, texts, model=model_id)
            finish = state.finish_reason or ("tool_calls" if state.tool_calls else "stop")
            for frame in renderer.end(finish, state.usage):
                yield frame

        return StreamingResponse(events(), media_type="text/event-stream", headers={**response_headers, **_SSE_HEADERS})

    latency_ms = int((time.monotonic() - t0) * 1000)

    # ── 5. Skan PII w odpowiedzi (treść może być None przy tool_calls) ──────────
    choices = getattr(response, "choices", None) or []
    texts = response_texts(choices[0].message if choices else None)
    output_pii = await _run_pii(_pii_scanner.scan_texts, texts)
    output_hash = _hash("\n".join(texts), tenant_id)

    if output_pii:
        logger.warning(
            "PII wykryte w ODPOWIEDZI agenta %s: %s — odpowiedź wymaga przeglądu",
            agent.name, output_pii,
        )

    usage = getattr(response, "usage", None)
    tokens_in  = getattr(usage, "prompt_tokens", None)
    tokens_out = getattr(usage, "completion_tokens", None)
    cost_eur   = _estimate_cost(model_id, tokens_in or 0, tokens_out or 0)

    # ── 5.5. Wywołania narzędzi w odpowiedzi (050) — w enforce niedozwolone nie wracają do aplikacji ──────────
    resp_tool_calls = getattr(choices[0].message, "tool_calls", None) if choices else None
    tool_resp = evaluate_response(tool_policy, resp_tool_calls)
    if tool_resp.error_code:
        tool = (tool_resp.not_allowed or tool_resp.requires_approval)[0]
        audit(
            agent_id=agent.id, agent_name=agent.name, event_type="tool_call_not_allowed", policy_result="blocked",
            **pii_fields, model_used=model_id, latency_ms=latency_ms, tokens_in=tokens_in, tokens_out=tokens_out,
            cost_eur=cost_eur, data_sensitivity=sensitivity.level, provider_id=selected_provider.id,
            **_block_reason(tool_resp.error_code, tool=tool),
            metadata={**_tool_calls_meta(resp_tool_calls), **tool_resp.metadata()},
        )
        if tool_resp.error_code == "tool_call_requires_approval":
            raise GatewayError(403, t("errors.toolCallRequiresApproval", tool=tool, agent=agent.name),
                               code="tool_call_requires_approval", extra={"call_id": call_id})
        # 502: odpowiedź dostawcy (model) jest dla bramki nieprawidłowa — wywołuje narzędzie, którego agentowi
        # nie wolno używać; żądanie klienta było poprawne (to nie 4xx).
        raise GatewayError(502, t("errors.toolCallNotAllowed", tool=tool, agent=agent.name),
                           code="tool_call_not_allowed", extra={"call_id": call_id})

    # ── 6. Dziennik audytowy ────────────────────────────────────────────────────
    audit(
        agent_id=agent.id,
        agent_name=agent.name,
        event_type="call_completed",
        policy_result="allowed",
        **pii_fields,
        output_hash=output_hash,
        model_used=model_id,
        latency_ms=latency_ms,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cost_eur=cost_eur,
        data_sensitivity=sensitivity.level,
        provider_id=selected_provider.id,
        metadata={"output_pii": output_pii, **_tool_calls_meta(resp_tool_calls), **tool_resp.metadata()},
    )
    journal("call", "call_completed", clean_messages, texts, model=model_id)

    payload = jsonable_encoder(response.model_dump())
    # Pseudonimizacja odwracalna: aplikacja dostaje oryginalne wartości, model ich nie widział.
    if profile_scan.pseudonymizer.used and not pii_shadow:
        payload = _restore_pseudonyms(payload, profile_scan.pseudonymizer)
    return JSONResponse(content=render(payload), headers=response_headers)


_SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


def _restore_pseudonyms(payload: Any, pseudonymizer: Any) -> Any:
    """Przywraca wartości w polach tekstowych odpowiedzi (content, argumenty narzędzi)."""
    if isinstance(payload, str):
        return pseudonymizer.restore(payload)
    if isinstance(payload, list):
        return [_restore_pseudonyms(x, pseudonymizer) for x in payload]
    if isinstance(payload, dict):
        return {k: _restore_pseudonyms(v, pseudonymizer) for k, v in payload.items()}
    return payload


def _tool_names(body_tools: Any) -> list[str]:
    """Nazwy narzędzi zadeklarowanych w żądaniu (bez definicji i parametrów) — do audytu i osi czasu."""
    names: list[str] = []
    for tool in body_tools if isinstance(body_tools, list) else []:
        fn = tool.get("function") if isinstance(tool, dict) else None
        name = fn.get("name") if isinstance(fn, dict) else None
        if isinstance(name, str) and name and name not in names:
            names.append(name[:100])
    return names[:50]


def _tool_response_meta(policy: ToolPolicy, tool_calls: Any, stream: bool = False) -> dict[str, Any]:
    """Oznaczenie wywołań narzędzi w strumieniu: nagłówki 200 już poszły, więc tylko metadane (bez blokady)."""
    out = evaluate_response(policy, tool_calls, enforce_blocking=not stream).metadata()
    if out and stream:
        out["tool_calls_unenforced_stream"] = True
    return out


def _tool_calls_meta(tool_calls: Any) -> dict[str, Any]:
    """Nazwy narzędzi wywołanych przez model w odpowiedzi (bez argumentów — mogą zawierać dane). Wykonanie
    narzędzia dzieje się poza bramką, więc oś czasu oznacza je jako „obserwowane”."""
    names: list[str] = []
    for tc in tool_calls or []:
        fn = tc.get("function") if isinstance(tc, dict) else getattr(tc, "function", None)
        name = (fn.get("name") if isinstance(fn, dict) else getattr(fn, "name", None)) if fn is not None else (tc.get("name") if isinstance(tc, dict) else None)
        if isinstance(name, str) and name:
            names.append(name[:100])
    return {"tool_calls": names[:50]} if names else {}
