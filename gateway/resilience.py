"""
Odporność bramki (etap 2b): ponowienia, wyłącznik obwodu per dostawca i przełączenie na kolejnego dostawcę.

Wspólny kod bramki hostowanej i Local Gateway — nie sięga do bazy; parametry z app_settings (migawka
parametrów platformy / organizacji, odświeżana przez bramkę):

  gateway.retry_max          liczba ponowień tego samego dostawcy przy 429 / 5xx / timeout (domyślnie 2)
  gateway.retry_base_ms      pierwsze odczekanie; kolejne ×2 (domyślnie 300 ms)
  gateway.breaker_failures   porażki w oknie otwierające wyłącznik (domyślnie 5)
  gateway.breaker_window_s   okno liczenia porażek (domyślnie 60 s)
  gateway.breaker_open_s     czas otwarcia; potem jedna próba (half-open) (domyślnie 30 s)

Plan prób: najpierw wybrany dostawca (z ponowieniami), potem — jeśli agent na to pozwala (failover_allowed) —
kolejni dostawcy z listy dozwolonej dla poziomu wrażliwości (już przefiltrowanej i posortowanej po priorytecie):
ten sam model u innego dostawcy, a dopiero potem inny model z listy dozwolonych agenta. Nigdy model spoza listy
agenta i nigdy dostawca spoza poziomu wrażliwości (filtr robi selektor). Wyłącznik otwarty = dostawca pomijany
w planie (gdy jest alternatywa) albo jedna próba (gdy to jedyny dostawca — half-open).

Błędy, które nie są przejściowe (400/401/403/404/422 — zły klucz, odrzucone parametry), kończą próbę bez
ponowień i bez przełączenia: inny dostawca dostałby to samo żądanie i ten sam błąd, a próba maskowałaby błąd
konfiguracji.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

import app_settings
from models import AgentRecord, ProviderRecord

logger = logging.getLogger(__name__)

TRANSIENT_STATUSES = {408, 409, 425, 429, 500, 502, 503, 504}
PERMANENT_STATUSES = {400, 401, 403, 404, 413, 422}


def retry_max() -> int:
    return max(0, app_settings.get_int("gateway.retry_max", 2))


def retry_base_seconds() -> float:
    return max(0.0, app_settings.get_number("gateway.retry_base_ms", 300)) / 1000.0


# ── Wyłącznik obwodu ──────────────────────────────────────────────────────────

@dataclass
class _BreakerState:
    failures: list[float] = field(default_factory=list)   # chwile porażek w oknie
    opened_at: Optional[float] = None                      # None = zamknięty
    half_open_probe: bool = False                          # trwa próba half-open


class CircuitBreaker:
    """Stan per dostawca (id) w pamięci procesu. Parametry czytane przy każdej decyzji — zmiana ustawień
    działa bez restartu."""

    def __init__(self) -> None:
        self._states: dict[str, _BreakerState] = {}

    def _state(self, provider_id: str) -> _BreakerState:
        return self._states.setdefault(provider_id, _BreakerState())

    @staticmethod
    def _params() -> tuple[int, float, float]:
        return (max(1, app_settings.get_int("gateway.breaker_failures", 5)),
                max(1.0, app_settings.get_number("gateway.breaker_window_s", 60)),
                max(1.0, app_settings.get_number("gateway.breaker_open_s", 30)))

    def status(self, provider_id: str, now: Optional[float] = None) -> str:
        """closed | open | half_open"""
        now = time.monotonic() if now is None else now
        st = self._state(provider_id)
        if st.opened_at is None:
            return "closed"
        _, _, open_s = self._params()
        if now - st.opened_at >= open_s:
            return "half_open"
        return "open"

    def allows(self, provider_id: str, now: Optional[float] = None) -> bool:
        """Czy można spróbować: zamknięty — tak; otwarty — nie; half-open — jedna próba naraz."""
        now = time.monotonic() if now is None else now
        status = self.status(provider_id, now)
        if status == "closed":
            return True
        st = self._state(provider_id)
        if status == "half_open" and not st.half_open_probe:
            st.half_open_probe = True
            return True
        return False

    def record_success(self, provider_id: str) -> None:
        st = self._state(provider_id)
        if st.opened_at is not None:
            logger.info("Wyłącznik dostawcy %s zamknięty po udanej próbie", provider_id)
        st.failures.clear()
        st.opened_at = None
        st.half_open_probe = False

    def record_failure(self, provider_id: str, now: Optional[float] = None) -> bool:
        """Zwraca True, gdy ta porażka otworzyła (albo ponownie otworzyła) wyłącznik."""
        now = time.monotonic() if now is None else now
        failures, window_s, _ = self._params()
        st = self._state(provider_id)
        if st.opened_at is not None:
            # porażka w half-open → ponownie otwarty
            st.opened_at = now
            st.half_open_probe = False
            return True
        st.failures = [t for t in st.failures if now - t <= window_s] + [now]
        if len(st.failures) >= failures:
            st.opened_at = now
            st.failures.clear()
            st.half_open_probe = False
            logger.warning("Wyłącznik dostawcy %s otwarty (%d porażek w %.0f s)", provider_id, failures, window_s)
            return True
        return False

    def snapshot(self) -> dict[str, str]:
        now = time.monotonic()
        return {pid: self.status(pid, now) for pid in self._states}

    def reset(self) -> None:
        self._states.clear()


breaker = CircuitBreaker()


# ── Klasyfikacja błędów i plan prób ───────────────────────────────────────────

def error_class(exc: BaseException) -> str:
    """transient | permanent — od tego zależą ponowienia i przełączenie."""
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "transient"
    name = type(exc).__name__
    if name in ("Timeout", "APIConnectionError", "ServiceUnavailableError", "RateLimitError", "InternalServerError"):
        return "transient"
    status = getattr(exc, "status_code", None)
    if status in PERMANENT_STATUSES:
        return "permanent"
    if status in TRANSIENT_STATUSES or status is None:
        return "transient"
    return "transient" if int(status) >= 500 else "permanent"


@dataclass
class Attempt:
    provider: ProviderRecord
    model: str
    kind: str          # primary | retry | failover


def attempt_plan(agent: AgentRecord, primary: ProviderRecord, model_id: str,
                 candidates: list[ProviderRecord]) -> list[tuple[ProviderRecord, str]]:
    """Kolejność (dostawca, model): wybrany dostawca; przy failover_allowed — inni dostawcy z tym samym modelem,
    potem inne dozwolone modele agenta (w kolejności allowed_models) u dowolnym dostawcy z listy.
    Dostawcy z otwartym wyłącznikiem lądują na końcu (half-open: jedna próba), nie znikają."""
    plan: list[tuple[ProviderRecord, str]] = [(primary, model_id)]
    if not getattr(agent, "failover_allowed", True):
        return plan
    seen = {(primary.id, model_id)}
    others = [p for p in candidates if p.id != primary.id]
    for p in others:
        if model_id in p.model_ids and (p.id, model_id) not in seen:
            plan.append((p, model_id)); seen.add((p.id, model_id))
    for alt in agent.effective_allowed_models():
        if alt == model_id:
            continue
        for p in [primary, *others]:
            if alt in p.model_ids and (p.id, alt) not in seen:
                plan.append((p, alt)); seen.add((p.id, alt))
    ok = [pm for pm in plan if breaker.status(pm[0].id) != "open"]
    tripped = [pm for pm in plan if breaker.status(pm[0].id) == "open"]
    return ok + tripped


@dataclass
class CallOutcome:
    response: Any
    provider: ProviderRecord
    model: str
    attempts: list[dict[str, Any]]     # [{provider, model, kind, result, error?}]

    @property
    def retries(self) -> int:
        return sum(1 for a in self.attempts if a["kind"] == "retry")

    @property
    def failover_from(self) -> Optional[str]:
        """id pierwszego dostawcy, jeśli odpowiedź przyszła od innego."""
        first = self.attempts[0]["provider_id"] if self.attempts else None
        return first if first and first != self.provider.id else None


async def call_with_resilience(
    plan: list[tuple[ProviderRecord, str]],
    call: Callable[[ProviderRecord, str], Awaitable[Any]],
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> CallOutcome:
    """Wykonuje `call(provider, model)` wg planu: ponowienia dla błędów przejściowych, przełączenie na kolejną
    pozycję planu po wyczerpaniu ponowień albo przy otwartym wyłączniku. Błąd trwały przerywa od razu.
    Rzuca ostatni wyjątek, gdy nic się nie udało (z atrybutem .attempts do audytu)."""
    attempts: list[dict[str, Any]] = []
    last_exc: Optional[BaseException] = None
    max_retries, base = retry_max(), retry_base_seconds()
    for idx, (provider, model) in enumerate(plan):
        if not breaker.allows(provider.id):
            # Otwarty wyłącznik pomijamy tylko, gdy dalej w planie jest dostawca, który przyjmie ruch;
            # ostatnia deska ratunku dostaje jedną próbę (jak half-open) — lepiej spróbować niż odmówić bez próby.
            later_ok = any(breaker.status(p.id) != "open" for p, _ in plan[idx + 1:])
            if later_ok:
                attempts.append({"provider_id": provider.id, "provider": provider.name, "model": model,
                                 "kind": "failover" if idx else "primary", "result": "skipped_open_circuit"})
                continue
        for n in range(max_retries + 1):
            kind = "primary" if idx == 0 and n == 0 else ("retry" if n else "failover")
            record = {"provider_id": provider.id, "provider": provider.name, "model": model, "kind": kind}
            try:
                response = await call(provider, model)
            except BaseException as exc:   # noqa: BLE001 — klasyfikujemy niżej
                last_exc = exc
                cls = error_class(exc)
                record.update(result="error", error_class=cls, error=type(exc).__name__,
                              http_status=getattr(exc, "status_code", None))
                attempts.append(record)
                if cls == "permanent":
                    setattr(exc, "attempts", attempts)
                    raise
                opened = breaker.record_failure(provider.id)
                if opened:
                    break            # dostawca właśnie wyłączony — kolejna pozycja planu
                if n < max_retries:
                    await sleep(base * (2 ** n))
                continue
            record["result"] = "ok"
            attempts.append(record)
            breaker.record_success(provider.id)
            return CallOutcome(response=response, provider=provider, model=model, attempts=attempts)
    if last_exc is None:
        last_exc = RuntimeError("no provider attempted")
    setattr(last_exc, "attempts", attempts)
    raise last_exc
