from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Callable, Literal, Optional
from uuid import UUID

# Zmienne środowiskowe z kluczami platformy, do których może się odwołać provider
# (providers.api_key_env). Trzymaj w synchronizacji z api/routers/providers.py.
PLATFORM_KEY_ENVS = frozenset({
    "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY", "GOOGLE_API_KEY", "AZURE_OPENAI_API_KEY",
})

# Klucz platformy Azure OpenAI działa wyłącznie z endpointem platformy z env
# (AZURE_OPENAI_ENDPOINT) — nigdy z base_url providera (zob. api_key_from_env).
AZURE_PLATFORM_KEY_ENV = "AZURE_OPENAI_API_KEY"
AZURE_PLATFORM_ENDPOINT_ENV = "AZURE_OPENAI_ENDPOINT"

# Obsługa PII w wejściu agenta (agents.pii_mode, migracja 019).
PII_MODES = ("mask", "audit", "block")


@dataclass
class AgentRecord:
    id: str
    name: str
    status: str
    risk_level: str
    requires_oversight: bool
    model_id: str
    allowed_data_cats: list[str]
    owner_email: str
    team: str
    monthly_budget_eur: float
    annex_iii_cat: Optional[str] = None
    # Organizacja agenta (multitenancy) — None tylko w testach jednostkowych.
    tenant_id: Optional[str] = None
    # Modele do wyboru polem "model" żądania (model_id zawsze dozwolony).
    allowed_models: list[str] = field(default_factory=list)
    # mask (domyślnie) | audit | block
    pii_mode: str = "mask"
    # Profil PII (E1.6, agents.pii_profile JSONB) — None = profil z pii_mode.
    pii_profile: Optional[dict] = None
    # Reguły funkcji po komunikacie systemowym (E8.2, agents.feature_rules JSONB) — atrybucja bez nagłówków.
    feature_rules: list = field(default_factory=list)
    # Budżet (030): off | alert | block — w trybie block bramka odrzuca wywołania po przekroczeniu monthly_budget_eur
    budget_enforcement: str = "alert"
    # Cykl życia systemu AI (034): etap systemu, do którego należy agent, i czy organizacja go egzekwuje.
    # Ruch przyjmują tylko pilot (wyłącznie klucze pilotażowe) i production; reszta → 403 agent_not_approved.
    lifecycle_stage: str = "production"
    lifecycle_enforced: bool = False
    # Odporność (2b): czy przy awarii dostawcy bramka może przełączyć wywołanie na kolejnego dozwolonego
    # dostawcę / model agenta (resilience.attempt_plan). False = tylko ponowienia u wybranego dostawcy.
    failover_allowed: bool = True
    # Uprawnienia narzędzi (050): off | monitor (domyślnie — tylko oznaczanie) | enforce; decyzja dla narzędzia spoza
    # polityki (allow | deny); migawka polityki {nazwa: {access, decision}}. Ocena w tool_policy.py.
    tool_policy_mode: str = "monitor"
    tool_default: str = "allow"
    tool_rules: dict = field(default_factory=dict)

    def lifecycle_blocks(self, pilot_key: bool) -> Optional[str]:
        """Powód odrzucenia przez cykl życia albo None, gdy agent może przyjmować ruch."""
        if not self.lifecycle_enforced:
            return None
        if self.lifecycle_stage == "production":
            return None
        if self.lifecycle_stage == "pilot":
            return None if pilot_key else "pilot_key_required"
        return "not_approved"

    def effective_allowed_models(self) -> list[str]:
        """Modele, które aplikacja może wskazać polem "model": model_id + allowed_models."""
        result = [self.model_id]
        for m in self.allowed_models:
            if m and m not in result:
                result.append(m)
        return result


@dataclass
class PIIScanResult:
    has_pii: bool
    pii_categories: list[str] = field(default_factory=list)
    pii_count: int = 0
    redacted_messages: list[dict] = field(default_factory=list)


@dataclass
class PolicyDecision:
    result: Literal["allowed", "blocked", "oversight_required"]
    reason: str
    policy_id: Optional[str] = None
    # Kod i parametry powodu (blockReasons.<code>) — do tłumaczenia w API.
    reason_code: Optional[str] = None
    reason_params: dict[str, Any] = field(default_factory=dict)


@dataclass
class ProviderRecord:
    id: str
    name: str
    provider_type: str
    model_ids: list[str]
    max_data_sensitivity: str
    priority: int
    base_url: Optional[str] = None
    api_key_env: Optional[str] = None
    # Organizacja właściciela (None = provider platformy) i odszyfrowany własny
    # klucz organizacji (providers.api_key_encrypted) — nigdy nie logowany (repr=False).
    tenant_id: Optional[str] = None
    own_api_key: Optional[str] = field(default=None, repr=False)
    # api-version Azure OpenAI (provider_type 'azure'); None = settings.azure_api_version.
    api_version: Optional[str] = None
    # Azure OpenAI bez klucza (Local Gateway, E3.5): funkcja zwracająca token Entra ID
    # (tożsamość zarządzana VM / workload identity AKS) — LiteLLM: azure_ad_token_provider.
    azure_ad_token_provider: Optional[Callable[[], str]] = field(default=None, repr=False, compare=False)

    def resolve_api_key(self) -> Optional[str]:
        """Klucz do wywołania: własny klucz organizacji (także z base_url — należy
        do organizacji), inaczej klucz platformy z env (biała lista, bez base_url)."""
        if self.tenant_id and self.own_api_key:
            return self.own_api_key
        return self.api_key_from_env()

    def api_key_from_env(self) -> Optional[str]:
        """Klucz platformy z env — tylko zmienna z białej listy i tylko dla
        providera bez własnego base_url (API waliduje to samo przy zapisie;
        tu druga linia obrony dla wierszy sprzed walidacji)."""
        if not self.api_key_env or self.base_url:
            return None
        if self.api_key_env not in PLATFORM_KEY_ENVS:
            return None
        return os.environ.get(self.api_key_env)


@dataclass
class AuditEntry:
    agent_id: str
    agent_name: str
    task_id: str
    call_id: str
    event_type: str
    policy_result: str
    pii_categories: list[str]
    pii_count: int
    input_hash: str
    model_used: str
    latency_ms: Optional[int] = None
    tokens_in: Optional[int] = None
    tokens_out: Optional[int] = None
    cost_eur: Optional[float] = None
    output_hash: Optional[str] = None
    block_reason: Optional[str] = None
    # Kod powodu (blockReasons.<code>) + parametry — zapisywane w metadata
    # (block_reason_code / block_reason_params), API tłumaczy z nich block_reason.
    block_reason_code: Optional[str] = None
    block_reason_params: dict[str, Any] = field(default_factory=dict)
    policy_id: Optional[str] = None
    data_sensitivity: Optional[str] = None
    provider_id: Optional[str] = None
    metadata: dict = field(default_factory=dict)
    # Organizacja, do której należy wpis — wymagana (bez niej wpis nie jest zapisywany).
    tenant_id: Optional[str] = None


@dataclass
class ContentRecord:
    """Treść wywołania dla lokalnego dziennika treści Local Gateway (projekt §7, D11): oryginalne
    wiadomości, wiadomości przekazane modelowi (po akcjach profilu PII) i odpowiedź. Bramka hostowana
    tej treści nie zapisuje (DbEventSink.content jest pusty) — do platformy idą wyłącznie metadane."""
    call_id: str
    tenant_id: str
    agent_id: str
    agent_name: str
    task_id: str
    kind: str                       # call | oversight
    event_type: str
    model: Optional[str]
    messages_original: list[dict]
    messages_forwarded: list[dict]
    output_texts: list[str] = field(default_factory=list)
    oversight_id: Optional[str] = None
