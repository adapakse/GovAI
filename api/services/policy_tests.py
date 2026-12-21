"""
Symulator polityk (2b, CTO-08 / CORE-10): wywołanie symulacji w bramce, przypadki testowe i ich automatyczne
uruchamianie po zmianie polityk lub profilu PII agenta.

Przypadek testowy = przykładowa rozmowa + oczekiwany wynik (allowed / blocked / oversight_required) i opcjonalnie
typy encji PII, które mają zostać wykryte. Przebieg nie wywołuje dostawcy i nie zapisuje audytu ruchu; użycie
symulatora trafia do policy_simulations (kto, kiedy, agent, wynik — bez treści rozmowy).
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from dependencies.auth import CurrentUser
from repositories import policy_tests_repository as repo
from repositories import regulatory_repository as regulatory_repo
from services import gateway_client

logger = logging.getLogger(__name__)

KIND_TESTS_FAILED = "policy.tests_failed"


def summarize(sim: dict[str, Any]) -> dict[str, Any]:
    """Kroki bez treści rozmowy — do dziennika i do wyniku przypadku."""
    steps = []
    for s in sim.get("steps", []):
        steps.append({k: v for k, v in s.items() if k not in ("entities",)} | (
            {"entities": [e.get("entity") for e in s.get("entities", [])]} if s.get("step") == "pii" else {}))
    return {"result": sim.get("result"), "steps": steps}


def detected_entities(sim: dict[str, Any]) -> list[str]:
    for s in sim.get("steps", []):
        if s.get("step") == "pii":
            return [e.get("entity") for e in s.get("entities", []) if e.get("entity")]
    return []


def evaluate(expected: str, expected_pii: list[str], sim: dict[str, Any]) -> tuple[str, str]:
    outcome = (sim.get("result") or {}).get("outcome") or "error"
    if outcome in ("invalid",):
        return "error", outcome
    ok = outcome == expected
    if ok and expected_pii:
        found = set(detected_entities(sim))
        ok = all(e in found for e in expected_pii)
    return ("pass" if ok else "fail"), outcome


async def simulate(user: CurrentUser, body: dict[str, Any], kind: str = "manual", log: bool = True) -> dict[str, Any]:
    sim = await gateway_client.post(user, "/internal/simulate", body)
    if log:
        overrides = sorted((body.get("overrides") or {}).keys()) if isinstance(body.get("overrides"), dict) else []
        try:
            await repo.log_simulation(body.get("agent_id"), user.id, kind, (sim.get("result") or {}).get("outcome"),
                                      overrides, summarize(sim))
        except Exception:
            logger.exception("Nie udało się zapisać użycia symulatora")
    return sim


async def run_cases(user: CurrentUser, agent_id: Optional[str] = None, kind: str = "test_case",
                    notify: bool = False) -> dict[str, Any]:
    """Uruchamia przypadki (jednego agenta albo wszystkie); zwraca zbiorczy wynik. Przy notify=True przypadki,
    które przestały przechodzić (pass → fail), idą jako powiadomienie do użytkowników z gateways.manage."""
    cases = await repo.list_cases(agent_id)
    out: dict[str, Any] = {"total": len(cases), "passed": 0, "failed": 0, "errors": 0, "cases": []}
    regressions: list[dict[str, Any]] = []
    for c in cases:
        body = {"agent_id": str(c["agent_id"]), "messages": c["messages"], "model": c["model"]}
        try:
            sim = await gateway_client.post(user, "/internal/simulate", body)
            result, outcome = evaluate(c["expected"], list(c["expected_pii"] or []), sim)
            detail = summarize(sim)
        except Exception as exc:   # bramka niedostępna / błąd — przypadek jako error, reszta dalej
            result, outcome, detail = "error", None, {"error": f"{type(exc).__name__}"}
        previous = c["last_result"]
        await repo.record_result(str(c["id"]), result, outcome, detail)
        out[{"pass": "passed", "fail": "failed", "error": "errors"}[result]] += 1
        row = {"id": str(c["id"]), "agent_id": str(c["agent_id"]), "agent_name": c["agent_name"], "name": c["name"],
               "expected": c["expected"], "result": result, "outcome": outcome, "previous": previous}
        out["cases"].append(row)
        if result == "fail" and previous == "pass":
            regressions.append(row)
    try:
        await repo.log_simulation(agent_id, user.id, kind, f"{out['passed']}/{out['total']}", [],
                                  {"passed": out["passed"], "failed": out["failed"], "errors": out["errors"]})
    except Exception:
        logger.exception("Nie udało się zapisać przebiegu przypadków testowych")
    out["regressions"] = regressions
    if notify and regressions:
        try:
            users = await regulatory_repo.users_with_permission("gateways.manage")
            payload = {"audience": "policy_tests", "failed": len(regressions), "total": out["total"],
                       "items": [{"agent_name": r["agent_name"], "name": r["name"], "expected": r["expected"], "outcome": r["outcome"]}
                                 for r in regressions[:20]], "changed_by": user.email}
            for u in users:
                await repo.upsert_notification(str(u["id"]), KIND_TESTS_FAILED, "agent", agent_id, payload)
        except Exception:
            logger.exception("Nie udało się wysłać powiadomienia o regresji przypadków testowych")
    return out


async def after_change(user: CurrentUser, agent_id: Optional[str] = None) -> Optional[dict[str, Any]]:
    """Hook po zmianie polityk (agent_id=None → wszystkie przypadki) albo profilu PII agenta. Nigdy nie wywraca
    zapisu, który go wywołał."""
    try:
        cases = await repo.list_cases(agent_id)
        if not cases:
            return None
        return await run_cases(user, agent_id, kind="auto", notify=True)
    except Exception:
        logger.exception("Automatyczny przebieg przypadków testowych nie powiódł się")
        return None
