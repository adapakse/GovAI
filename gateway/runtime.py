"""
Źródło konfiguracji i ujście zdarzeń bramki (plan local-gateway, etap E1.2).

Logika bramki (uwierzytelnianie, PII, polityki, wybór dostawcy, audyt, nadzór) nie sięga
bezpośrednio do bazy ani Redisa — wyłącznie przez dwa interfejsy:

  ConfigSource — skąd bramka bierze stan: klucze API, organizacje, użytkowników, agentów,
                 polityki, dostawców, parametry;
  EventSink    — dokąd oddaje zdarzenia: wpisy audytu, sprawy nadzoru.

Bramka hostowana: implementacje bazodanowe (DbConfigSource, DbEventSink) — zachowanie bez zmian.
Local Gateway (etap E3): pakiet konfiguracji z dysku i lokalny bufor zdarzeń (outbox).
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional, Protocol

from models import AgentRecord, AuditEntry, ContentRecord, ProviderRecord

logger = logging.getLogger(__name__)


class ConfigSource(Protocol):
    async def start(self) -> None: ...
    async def stop(self) -> None: ...

    async def verify_api_key(self, key_hash: str) -> Optional[dict]:
        """{key_id, agent_id, tenant_id, name} dla aktywnego, ważnego klucza albo None."""

    async def tenant_status(self, tenant_id: str) -> Optional[dict]: ...
    async def user_auth(self, user_id: str) -> Optional[dict]: ...
    async def agent(self, tenant_id: str, agent_id: str) -> Optional[AgentRecord]: ...
    async def active_policies(self, tenant_id: str) -> list[dict]: ...
    async def providers(self, tenant_id: str, sensitivity_level: str) -> list[ProviderRecord]: ...

    async def settings_snapshot(self) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
        """(wartości domyślne, nadpisania per organizacja) parametrów bramki."""

    async def health(self) -> dict[str, str]:
        """Stan zależności źródła konfiguracji ({nazwa: "ok" | "error: …"})."""

    async def budget_exhausted(self, tenant_id: str, agent: AgentRecord) -> bool:
        """Czy agent przekroczył budżet w trybie block (030) — bramka odrzuca wtedy wywołanie (429)."""
        ...

    async def unavailable(self) -> Optional[str]:
        """Powód, dla którego konfiguracja jest niedostępna i wywołania mają być odrzucane 503
        (np. Local Gateway bez pakietu albo z pakietem po max_stale przy STALE_BEHAVIOUR=reject);
        None = działamy. Sprawdzane przed uwierzytelnieniem (auth_middleware)."""


class EventSink(Protocol):
    async def start(self) -> None: ...
    async def stop(self) -> None: ...

    def audit(self, entry: AuditEntry) -> None:
        """Zapis wpisu audytu — nie może blokować ani wywracać ścieżki odpowiedzi."""

    async def oversight(self, agent: AgentRecord, messages: list[dict], task_id: str, input_hash: str) -> str:
        """Nowa sprawa nadzoru; zwraca oversight_id."""

    def content(self, record: ContentRecord) -> None:
        """Treść wywołania do lokalnego dziennika treści (Local Gateway, D11). Bramka hostowana: nic —
        treść nigdy nie trafia do platformy. Nie może blokować ani wywracać ścieżki odpowiedzi."""

    async def health(self) -> dict[str, str]: ...


# ── Implementacje bazodanowe (bramka hostowana) ───────────────────────────────

class DbConfigSource:
    async def start(self) -> None:
        from database import init_pool
        await init_pool()

    async def stop(self) -> None:
        from database import close_pool
        await close_pool()

    async def verify_api_key(self, key_hash: str) -> Optional[dict]:
        from database import find_active_api_key
        return await find_active_api_key(key_hash)

    async def tenant_status(self, tenant_id: str) -> Optional[dict]:
        from database import fetch_tenant_status
        return await fetch_tenant_status(tenant_id)

    async def user_auth(self, user_id: str) -> Optional[dict]:
        from database import fetch_user_auth
        return await fetch_user_auth(user_id)

    async def agent(self, tenant_id: str, agent_id: str) -> Optional[AgentRecord]:
        from database import get_agent
        return await get_agent(tenant_id, agent_id)

    async def active_policies(self, tenant_id: str) -> list[dict]:
        from database import fetch_active_policies
        return await fetch_active_policies(tenant_id)

    async def providers(self, tenant_id: str, sensitivity_level: str) -> list[ProviderRecord]:
        from database import get_providers_for_sensitivity
        return await get_providers_for_sensitivity(tenant_id, sensitivity_level)

    async def settings_snapshot(self) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
        from database import fetch_settings_snapshot
        return await fetch_settings_snapshot()

    async def unavailable(self) -> Optional[str]:
        return None   # bramka hostowana: brak bazy objawia się błędami per zapytanie (fail closed w auth)

    async def budget_exhausted(self, tenant_id: str, agent: AgentRecord) -> bool:
        """Budżet (030): agent w trybie block z wydatkiem w bieżącym miesiącu UTC >= monthly_budget_eur.
        Wydatek z audit_log organizacji (bramka hostowana + importy z bramek lokalnych), w pamięci podręcznej 30 s.
        Błąd bazy → False (budżet to kontrola kosztów, nie bezpieczeństwa — nie zatrzymujemy ruchu awarią)."""
        if agent.budget_enforcement != "block" or (agent.monthly_budget_eur or 0) <= 0:
            return False
        from database import agent_month_spend
        try:
            spend = await agent_month_spend(tenant_id, agent.id)
        except Exception:
            logging.getLogger(__name__).exception("Budżet agenta %s: nie udało się policzyć wydatku", agent.id)
            return False
        return spend >= float(agent.monthly_budget_eur)

    async def health(self) -> dict[str, str]:
        from database import raw_pool
        try:
            await raw_pool().fetchval("SELECT 1")
            return {"postgres": "ok"}
        except Exception as exc:
            return {"postgres": f"error: {exc}"}


class DbEventSink:
    """Audyt i nadzór w bazie platformy + zdarzenia live feed w Redis. Eskalację przeterminowanych
    spraw nadzoru (TTL) robi API (api/services/oversight_ttl.py, E2.4) — jedna instancja, także dla
    spraw z Local Gateway; bramka już jej nie uruchamia."""

    async def start(self) -> None:
        from oversight import init_redis
        await init_redis()

    async def stop(self) -> None:
        from oversight import close_redis
        await close_redis()

    def audit(self, entry: AuditEntry) -> None:
        from audit_logger import write_audit_fire_and_forget
        write_audit_fire_and_forget(entry)

    async def oversight(self, agent: AgentRecord, messages: list[dict], task_id: str, input_hash: str) -> str:
        from oversight import push_oversight_task
        return await push_oversight_task(agent, messages, task_id, input_hash)

    def content(self, record: ContentRecord) -> None:
        return None   # platforma nie przechowuje treści wywołań (D1)

    async def health(self) -> dict[str, str]:
        from oversight import get_redis
        try:
            await get_redis().ping()
            return {"redis": "ok"}
        except Exception as exc:
            return {"redis": f"error: {exc}"}


# ── Bieżące implementacje ─────────────────────────────────────────────────────

config: ConfigSource = DbConfigSource()
events: EventSink = DbEventSink()


def use(config_source: ConfigSource, event_sink: EventSink) -> None:
    """Podmiana implementacji (Local Gateway, testy)."""
    global config, events
    config, events = config_source, event_sink
