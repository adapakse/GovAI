"""
Adaptery runtime dla Local Gateway: konfiguracja z pakietu (BundleConfigSource) i zdarzenia do outboxu
(OutboxEventSink). Spełniają kontrakty runtime.ConfigSource / runtime.EventSink — logika bramki
(proxy, auth, polityki) nie wie, w którym trybie działa.
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import urlparse
from uuid import uuid4

import app_settings
from config import settings as gw_settings
from i18n import t
from lgw.bundle_store import BundleStore, LoadedBundle
from lgw.journal import Journal
from lgw.outbox import Outbox
from lgw.settings import LgwSettings
from models import AgentRecord, AuditEntry, ContentRecord, ProviderRecord
from openai_compat import GatewayError

logger = logging.getLogger(__name__)

_SENSITIVITY_ORDER = {"public": 0, "internal": 1, "confidential": 2, "privileged": 3}


def _env_token(value: str, limit: Optional[int] = 8) -> str:
    """Nazwa zmiennej środowiskowej z id/typu dostawcy: tylko [A-Z0-9]; id skracane do 8 znaków, typ w całości.
    Np. id '060f3b0f-…' → GOVAI_LGW_PROVIDER_KEY_060F3B0F; typ 'anthropic' → …_ANTHROPIC."""
    token = "".join(ch for ch in value.upper() if ch.isalnum())
    return token[:limit] if limit else token


def provider_key_env_names(provider_id: str, provider_type: str) -> tuple[str, str]:
    """(zmienna per dostawca, zmienna per typ) — jedna definicja dla adaptera i CLI."""
    return (f"GOVAI_LGW_PROVIDER_KEY_{_env_token(provider_id)}",
            f"GOVAI_LGW_PROVIDER_KEY_{_env_token(provider_type, None)}")


AZURE_COGNITIVE_SCOPE = "https://cognitiveservices.azure.com/.default"
_azure_token_provider = None


def azure_identity_enabled() -> bool:
    """GOVAI_LGW_AZURE_MANAGED_IDENTITY=1 — Azure OpenAI bez klucza: tożsamość zarządzana VM, workload identity
    AKS albo inne źródło DefaultAzureCredential (E3.5). Klucz dostawcy, jeśli podany, ma pierwszeństwo."""
    return os.environ.get("GOVAI_LGW_AZURE_MANAGED_IDENTITY", "").lower() in ("1", "true", "yes")


def azure_token_provider():
    """Funkcja zwracająca token Entra ID dla Azure OpenAI (LiteLLM: azure_ad_token_provider); jedna na proces,
    azure-identity odświeża token sam. Import leniwy — bramka hostowana nie potrzebuje azure-identity."""
    global _azure_token_provider
    if _azure_token_provider is None:
        from azure.identity import DefaultAzureCredential, get_bearer_token_provider
        _azure_token_provider = get_bearer_token_provider(DefaultAzureCredential(), AZURE_COGNITIVE_SCOPE)
        logger.info("Azure OpenAI: uwierzytelnianie tożsamością Entra ID (DefaultAzureCredential)")
    return _azure_token_provider


class BundleConfigSource:
    """Stan organizacji z podpisanego pakietu. Jedna organizacja na bramkę: tenant_id z pakietu."""

    def __init__(self, store: BundleStore, cfg: LgwSettings, identity_tenant_id: Optional[str]):
        self.store, self.cfg = store, cfg
        self.identity_tenant_id = identity_tenant_id
        self._allowed_hosts: Optional[set[str]] = None
        self._allowed_mtime: Optional[float] = None
        self._last_stale_warning = 0.0
        # Budżety (030): agenci zablokowani budżetem — lista z heartbeatu platformy (platforma liczy wydatek ze
        # wszystkich bramek organizacji). Zapisywana obok pakietu, żeby przetrwała restart; nowy miesiąc ją zeruje.
        self._budget_path = cfg.bundle_path.parent / "budget_state.json"
        self._budget_blocked, self._budget_month = self._load_budget_state()

    async def start(self) -> None:
        self._allowed_hosts = self._load_allowed_hosts()
        b = self.store.current()
        if b:
            logger.info("Local Gateway: pakiet %s… (wiek %.1f dnia, limit %d)", b.digest[:12], b.age_days(), b.max_stale_days)
        else:
            logger.warning("Local Gateway: brak pakietu konfiguracji — wywołania będą odrzucane do czasu pobrania")

    async def stop(self) -> None: ...

    # ── pakiet / stan offline ───────────────────────────────────────────────────

    def _bundle(self) -> Optional[LoadedBundle]:
        b = self.store.current()
        if not b:
            return None
        if b.is_stale() and self.cfg.stale_behaviour == "reject":
            return None
        self._warn_if_aging(b)
        return b

    def _warn_if_aging(self, b: LoadedBundle) -> None:
        """Ostrzeżenie w logu (raz na godzinę), gdy pakiet zbliża się do limitu albo go przekroczył
        w trybie continue — administrator klienta ma czas przywrócić łączność."""
        age, limit = b.age_days(), b.max_stale_days
        if age <= 0.8 * limit or time.time() - self._last_stale_warning < 3600:
            return
        self._last_stale_warning = time.time()
        if age > limit:
            logger.error("Pakiet konfiguracji ma %.1f dnia (limit %d) — działam dalej (STALE_BEHAVIOUR=continue); "
                         "sprawdź łączność z platformą", age, limit)
        else:
            logger.warning("Pakiet konfiguracji ma %.1f dnia (limit %d) — brak nowego pakietu z platformy", age, limit)

    @staticmethod
    def _month() -> str:
        import datetime as _dt
        return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m")

    def _load_budget_state(self) -> tuple[set[str], str]:
        try:
            data = json.loads(self._budget_path.read_text(encoding="utf-8"))
            return set(data.get("blocked") or []), str(data.get("month") or "")
        except Exception:
            return set(), ""

    def update_budget_state(self, blocked: Optional[list]) -> None:
        """Wywoływane po każdym heartbeacie (Connector.on_heartbeat)."""
        if blocked is None:
            return   # starsza platforma — bez zmian
        new = {str(x) for x in blocked}
        month = self._month()
        if new == self._budget_blocked and month == self._budget_month:
            return
        if new - self._budget_blocked:
            logger.warning("Budżet: agenci zablokowani do końca miesiąca: %s", ", ".join(sorted(new - self._budget_blocked)))
        self._budget_blocked, self._budget_month = new, month
        try:
            self._budget_path.write_text(json.dumps({"blocked": sorted(new), "month": month}), encoding="utf-8")
        except Exception:
            logger.exception("Budżet: nie udało się zapisać stanu %s", self._budget_path)

    async def budget_exhausted(self, tenant_id: str, agent: AgentRecord) -> bool:
        if agent.budget_enforcement != "block":
            return False
        if self._budget_month != self._month():
            return False   # nowy miesiąc — blokady z poprzedniego nie obowiązują do pierwszego heartbeatu
        return agent.id in self._budget_blocked

    async def unavailable(self) -> Optional[str]:
        b = self.store.current()
        if not b:
            return "brak pakietu konfiguracji (bramka niezarejestrowana albo pakiet nie został jeszcze pobrany)"
        if b.is_stale() and self.cfg.stale_behaviour == "reject":
            return f"pakiet starszy niż {b.max_stale_days} dni (STALE_BEHAVIOUR=reject)"
        return None

    def _load_allowed_hosts(self) -> Optional[set[str]]:
        """Przypięta lista hostów dostawców (plik klienta). Brak pliku = bez ograniczeń; pusty plik =
        żaden dostawca (fail closed). Przeładowanie po zmianie mtime — bez restartu."""
        p = self.cfg.allowed_providers_file
        try:
            mtime = p.stat().st_mtime
        except FileNotFoundError:
            if self._allowed_mtime is not None:
                logger.warning("Przypięta lista dostawców %s zniknęła — bez ograniczeń hostów", p)
            self._allowed_mtime = None
            return None
        if mtime == self._allowed_mtime and self._allowed_hosts is not None:
            return self._allowed_hosts
        try:
            hosts = {line.strip().lower() for line in p.read_text(encoding="utf-8").splitlines()
                     if line.strip() and not line.strip().startswith("#")}
        except (OSError, UnicodeDecodeError) as exc:
            # Np. Docker podstawił katalog zamiast brakującego pliku bind-mount — lista istnieje, ale jest
            # nieczytelna: fail closed (żaden dostawca), bramka działa i zgłasza błąd zamiast padać.
            logger.error("Przypięta lista dostawców %s nieczytelna (%s) — żaden dostawca nie jest dozwolony", p, exc)
            hosts = set()
        self._allowed_mtime = mtime
        logger.info("Przypięta lista dostawców: %d hostów", len(hosts))
        return hosts

    # ── ConfigSource ───────────────────────────────────────────────────────────

    async def verify_api_key(self, key_hash: str) -> Optional[dict]:
        b = self._bundle()
        if not b:
            return None
        now = datetime.now(timezone.utc)
        for k in b.payload.get("api_keys", []):
            if k["key_hash"] != key_hash:
                continue
            exp = k.get("expires_at")
            if exp and datetime.fromisoformat(exp) <= now:
                return None
            return {"key_id": k["id"], "agent_id": k.get("agent_id"), "tenant_id": b.tenant_id, "name": "lgw",
                    "attribution": k.get("attribution") or {}, "pilot": bool(k.get("pilot"))}
        return None

    async def tenant_status(self, tenant_id: str) -> Optional[dict]:
        b = self._bundle()
        if not b or b.tenant_id != tenant_id:
            return None
        return {"status": b.payload["tenant"]["status"], "deleted": False}

    async def user_auth(self, user_id: str) -> Optional[dict]:
        # JWT panelu nie jest obsługiwany w LGW (brak wspólnego sekretu z platformą — projekt §5).
        return None

    async def agent(self, tenant_id: str, agent_id: str) -> Optional[AgentRecord]:
        b = self._bundle()
        if not b or b.tenant_id != tenant_id:
            return None
        for a in b.payload.get("agents", []):
            if a["id"] == agent_id:
                # Cykl życia (034): starsza bramka widzi agenta niezatwierdzonego jako suspended (status_source =
                # lifecycle); nowa odtwarza prawdziwy status i egzekwuje etap sama — dokładniejszy powód odmowy.
                status = a["status"]
                if a.get("status_source") == "lifecycle":
                    status = a.get("real_status") or "active"
                return AgentRecord(
                    id=a["id"], name=a["name"], status=status, risk_level=a["risk_level"],
                    lifecycle_stage=a.get("lifecycle_stage") or "production",
                    lifecycle_enforced=bool(b.payload.get("tenant", {}).get("lifecycle_enforced")),
                    requires_oversight=bool(a["requires_oversight"]), model_id=a["model_id"],
                    allowed_data_cats=list(a.get("allowed_data_cats") or []), owner_email=a.get("owner_email") or "",
                    team=a.get("team") or "", monthly_budget_eur=float(a.get("monthly_budget_eur") or 0),
                    annex_iii_cat=a.get("annex_iii_cat"), tenant_id=b.tenant_id,
                    allowed_models=list(a.get("allowed_models") or []), pii_mode=a.get("pii_mode") or "mask",
                    pii_profile=a.get("pii_profile"), feature_rules=list(a.get("feature_rules") or []),
                    budget_enforcement=a.get("budget_enforcement") or "alert",
                    failover_allowed=bool(a.get("failover_allowed", True)),
                    # uprawnienia narzędzi (050, LGW ≥ 0.4.0); starszy pakiet bez pól = monitor bez polityki
                    tool_policy_mode=a.get("tool_policy_mode") or "monitor",
                    tool_default=a.get("tool_default") or "allow",
                    tool_rules=a.get("tool_rules") if isinstance(a.get("tool_rules"), dict) else {},
                )
        return None

    async def active_policies(self, tenant_id: str) -> list[dict]:
        b = self._bundle()
        if not b or b.tenant_id != tenant_id:
            return []
        return [{"policy_code": p["policy_code"], "rule_type": p["rule_type"], "condition_json": p.get("condition") or {},
                 "action_json": p.get("action") or {}, "priority": p["priority"], "name": p["name"]}
                for p in b.payload.get("policies", [])]

    async def providers(self, tenant_id: str, sensitivity_level: str) -> list[ProviderRecord]:
        """Dostawcy z pakietu + poświadczenia WYŁĄCZNIE lokalne (D14): zmienna GOVAI_LGW_PROVIDER_KEY_<ID>
        (ID = pierwsze 8 znaków id dostawcy, wielkimi) albo ..._<provider_type>. Bez poświadczenia dostawca
        jest pomijany (chyba że to Azure z tożsamością zarządzaną — E3.5). Host dostawcy musi być na
        przypiętej liście, jeśli lista istnieje."""
        b = self._bundle()
        if not b or b.tenant_id != tenant_id:
            return []
        required = _SENSITIVITY_ORDER.get(sensitivity_level, 0)
        out = []
        for p in b.payload.get("providers", []):
            if _SENSITIVITY_ORDER.get(p["max_data_sensitivity"], -1) < required:
                continue
            # Dostawca Azure bez endpointu w panelu (np. dostawca platformy w organizacji demo) — endpoint lokalny
            # bramki: GOVAI_LGW_AZURE_ENDPOINT (zasób, do którego klient/VM ma dostęp).
            base_url = p.get("base_url") or (os.environ.get("GOVAI_LGW_AZURE_ENDPOINT", "").rstrip("/") or None
                                             if p["provider_type"] == "azure" else None)
            if p["provider_type"] == "azure" and not base_url:
                logger.warning("Dostawca %s: brak endpointu Azure (base_url w panelu albo GOVAI_LGW_AZURE_ENDPOINT) — pominięty", p["name"])
                continue
            # Przypięta lista sprawdzana po ROZWIĄZANYM endpoincie (na demo dostawca platformy miał base_url null,
            # więc sprawdzany był typ „azure”, a na liście był host endpointu).
            if not self._host_allowed(p["provider_type"], base_url):
                logger.warning("Dostawca %s poza przypiętą listą hostów — pominięty", p["name"])
                continue
            by_id, by_type = provider_key_env_names(p["id"], p["provider_type"])
            key = os.environ.get(by_id) or os.environ.get(by_type)
            token_provider = None
            if not key and p["provider_type"] == "azure" and azure_identity_enabled():
                token_provider = azure_token_provider()
            if not key and token_provider is None:
                logger.warning("Dostawca %s bez lokalnego poświadczenia — pominięty", p["name"])
                continue
            out.append(ProviderRecord(
                id=p["id"], name=p["name"], provider_type=p["provider_type"], model_ids=list(p["model_ids"]),
                max_data_sensitivity=p["max_data_sensitivity"], priority=p["priority"], base_url=base_url,
                api_key_env=None, tenant_id=b.tenant_id, own_api_key=key, api_version=p.get("api_version"),
                azure_ad_token_provider=token_provider,
            ))
        return sorted(out, key=lambda r: r.priority)

    def _host_allowed(self, provider_type: str, base_url: Optional[str]) -> bool:
        """Host endpointu albo — dla dostawców bez własnego endpointu (oficjalne API) — typ; wpis typu
        na liście dopuszcza też dostawców tego typu z endpointem (np. `azure` dla każdego zasobu Azure OpenAI)."""
        self._allowed_hosts = self._load_allowed_hosts()
        if self._allowed_hosts is None:
            return True
        if provider_type in self._allowed_hosts:
            return True
        host = urlparse(base_url or "").hostname
        return bool(host) and host.lower() in self._allowed_hosts

    async def settings_snapshot(self) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
        b = self._bundle()
        if not b:
            return {}, {}
        return dict(b.payload.get("settings") or {}), {}

    async def health(self) -> dict[str, str]:
        b = self.store.current()
        if not b:
            return {"bundle": "error: brak pakietu"}
        if b.is_stale():
            mode = "wywołania odrzucane" if self.cfg.stale_behaviour == "reject" else "działam na ostatnim pakiecie"
            return {"bundle": f"error: pakiet starszy niż {b.max_stale_days} dni — {mode}"}
        if b.age_days() > 0.8 * b.max_stale_days:
            return {"bundle": f"warning: pakiet ma {b.age_days():.1f} dnia (limit {b.max_stale_days})"}
        return {"bundle": "ok"}


class OutboxEventSink:
    """Audyt i nadzór → outbox (metadane). Treść wywołań i spraw nadzoru → lokalny dziennik treści
    (journal.py, D11), jeśli włączony; podgląd sprawy w sieci klienta — E4.1."""

    def __init__(self, outbox: Outbox, cfg: LgwSettings, journal: Optional[Journal] = None):
        self.outbox, self.cfg, self.journal = outbox, cfg, journal
        # Ustawiane przez boot: czy platforma odpowiadała niedawno (decyzje nadzoru zapadają w Core).
        self.platform_reachable = lambda: True

    async def start(self) -> None:
        logger.info("Local Gateway: outbox %s (oczekujących: %d)", self.outbox.path, self.outbox.pending())
        if self.journal:
            seq, _ = self.journal.head()
            logger.info("Local Gateway: dziennik treści %s (wpisów: %d, głowa seq %d)", self.journal.path,
                        self.journal.count(), seq)
        else:
            logger.warning("Local Gateway: dziennik treści WYŁĄCZONY (GOVAI_LGW_JOURNAL=0) — treść wywołań nie jest zapisywana")

    async def stop(self) -> None:
        self.outbox.close()
        if self.journal:
            self.journal.close()

    def content(self, rec: ContentRecord) -> None:
        if not self.journal:
            return
        try:
            self.journal.append(rec.call_id, rec.kind, {
                "event_type": rec.event_type, "agent_name": rec.agent_name, "task_id": rec.task_id, "model": rec.model,
                "messages_original": rec.messages_original, "messages_forwarded": rec.messages_forwarded,
                "output_texts": rec.output_texts, "oversight_id": rec.oversight_id,
            }, agent_id=rec.agent_id, ref=rec.oversight_id)
        except Exception:
            logger.exception("Dziennik treści: zapis nie powiódł się (call_id=%s)", rec.call_id)
        if self.journal.size_bytes() > 0.8 * self.cfg.journal_max_bytes:
            logger.warning("Dziennik treści %d B przekracza 80%% limitu %d B — skróć retencję", self.journal.size_bytes(),
                           self.cfg.journal_max_bytes)

    def audit(self, entry: AuditEntry) -> None:
        try:
            self.outbox.put(_entry_to_event(entry))
        except Exception:
            logger.exception("Nie udało się zapisać zdarzenia do outboxu (call_id=%s)", entry.call_id)
        self._check_size()

    async def oversight(self, agent: AgentRecord, messages: list[dict], task_id: str, input_hash: str) -> str:
        if not self.platform_reachable():
            # E4.2: bez platformy nie ma kto zdecydować — jawne 503 zamiast sprawy, która przeterminuje się w kolejce.
            logger.error("Nadzór dla agenta %s niemożliwy — brak łączności z platformą", agent.name)
            raise GatewayError(503, t("errors.oversightUnavailable"), code="oversight_unavailable",
                               headers={"Retry-After": "60"})
        oversight_id = str(uuid4())
        ttl = app_settings.get_int("oversight.ttl_seconds", gw_settings.oversight_ttl_seconds)
        ttl_expires = datetime.now(timezone.utc) + timedelta(seconds=ttl)
        self.outbox.put({
            "event_id": str(uuid4()), "kind": "oversight", "time": datetime.now(timezone.utc).isoformat(),
            "agent_id": agent.id, "agent_name": agent.name, "task_id": task_id,
            "event_type": "oversight_pending", "policy_result": "oversight_required",
            "pii_categories": [], "pii_count": 0, "input_hash": input_hash,
            "oversight_id": oversight_id, "decision_type": t("oversight.decisionType", risk=agent.risk_level.upper()),
            "ttl_expires_at": ttl_expires.isoformat(), "metadata": {"oversight_id": oversight_id},
        })
        # Treść sprawy trafia do lokalnego dziennika treści przez content() (proxy wywołuje je po oversight()).
        return oversight_id

    async def health(self) -> dict[str, str]:
        size = self.outbox.size_bytes()
        out = {"outbox": "ok"}
        if size > self.cfg.outbox_max_bytes:
            out["outbox"] = f"error: {size} B > limit"
        elif size > 0.8 * self.cfg.outbox_max_bytes:
            out["outbox"] = f"warning: {size} B (>80% limitu)"
        if self.journal:
            jsize = self.journal.size_bytes()
            out["journal"] = (f"warning: {jsize} B (>80% limitu)" if jsize > 0.8 * self.cfg.journal_max_bytes else "ok")
        else:
            out["journal"] = "disabled"
        return out

    def _check_size(self) -> None:
        size = self.outbox.size_bytes()
        if size > 0.8 * self.cfg.outbox_max_bytes:
            logger.warning("Outbox %d B przekracza 80%% limitu %d B — sprawdź łączność z platformą", size, self.cfg.outbox_max_bytes)


def _entry_to_event(e: AuditEntry) -> dict[str, Any]:
    meta = dict(e.metadata or {})
    if e.block_reason_code:
        meta["block_reason_code"] = e.block_reason_code
        meta["block_reason_params"] = {k: str(v)[:200] for k, v in (e.block_reason_params or {}).items()}
    return {
        "event_id": e.call_id, "kind": "audit", "time": datetime.now(timezone.utc).isoformat(),
        "agent_id": e.agent_id, "agent_name": e.agent_name, "task_id": e.task_id, "event_type": e.event_type,
        "policy_result": e.policy_result, "policy_id": e.policy_id, "pii_categories": list(e.pii_categories or []),
        "pii_count": e.pii_count, "input_hash": e.input_hash, "output_hash": e.output_hash, "model_used": e.model_used,
        "latency_ms": e.latency_ms, "tokens_in": e.tokens_in, "tokens_out": e.tokens_out, "cost_eur": e.cost_eur,
        "block_reason_code": e.block_reason_code, "block_reason_params": meta.get("block_reason_params"),
        "data_sensitivity": e.data_sensitivity, "provider_id": e.provider_id, "metadata": meta,
    }

