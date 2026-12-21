"""Odporność bramki (2b): plan prób, ponowienia, wyłącznik obwodu, przełączenie; symulator bez dostawcy i audytu."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import asyncio

import pytest

import app_settings
import resilience
from models import AgentRecord, ProviderRecord
from resilience import CircuitBreaker, attempt_plan, call_with_resilience, error_class

BASE = dict(id="a", name="A", status="active", risk_level="limited", requires_oversight=False, model_id="m1",
            allowed_data_cats=[], owner_email="o@x.test", team="t", monthly_budget_eur=0.0)


def _p(pid: str, models: list[str], priority: int = 100) -> ProviderRecord:
    return ProviderRecord(id=pid, name=pid.upper(), provider_type="openai", model_ids=models,
                          max_data_sensitivity="privileged", priority=priority)


class _Err(Exception):
    def __init__(self, status: int):
        super().__init__(f"HTTP {status}")
        self.status_code = status


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    resilience.breaker.reset()
    monkeypatch.setattr(app_settings, "_get", lambda key, default: default)   # parametry domyślne, bez bazy
    yield
    resilience.breaker.reset()


def test_error_class():
    assert error_class(_Err(429)) == "transient"
    assert error_class(_Err(503)) == "transient"
    assert error_class(asyncio.TimeoutError()) == "transient"
    assert error_class(_Err(400)) == "permanent"
    assert error_class(_Err(401)) == "permanent"


def test_plan_same_model_first_then_other_allowed_models():
    agent = AgentRecord(**BASE, allowed_models=["m2"])
    p1, p2, p3 = _p("p1", ["m1"], 1), _p("p2", ["m1", "m2"], 2), _p("p3", ["m2"], 3)
    plan = attempt_plan(agent, p1, "m1", [p1, p2, p3])
    assert [(p.id, m) for p, m in plan] == [("p1", "m1"), ("p2", "m1"), ("p2", "m2"), ("p3", "m2")]


def test_plan_respects_failover_allowed_false():
    agent = AgentRecord(**BASE, allowed_models=["m2"], failover_allowed=False)
    p1, p2 = _p("p1", ["m1"]), _p("p2", ["m1", "m2"])
    assert [(p.id, m) for p, m in attempt_plan(agent, p1, "m1", [p1, p2])] == [("p1", "m1")]


def test_plan_moves_open_circuit_to_end():
    agent = AgentRecord(**BASE)
    p1, p2 = _p("p1", ["m1"]), _p("p2", ["m1"])
    for _ in range(5):
        resilience.breaker.record_failure("p1")
    assert resilience.breaker.status("p1") == "open"
    assert [p.id for p, _ in attempt_plan(agent, p1, "m1", [p1, p2])] == ["p2", "p1"]


def test_breaker_opens_half_open_and_closes():
    b = CircuitBreaker()
    now = 1000.0
    for i in range(4):
        assert b.record_failure("x", now + i) is False
    assert b.record_failure("x", now + 4) is True
    assert b.status("x", now + 5) == "open" and not b.allows("x", now + 5)
    assert b.status("x", now + 40) == "half_open"
    assert b.allows("x", now + 40) is True          # jedna próba
    assert b.allows("x", now + 41) is False         # druga równoległa — nie
    b.record_success("x")
    assert b.status("x", now + 42) == "closed"


def _run(coro):
    return asyncio.run(coro)


def test_retry_then_success_same_provider():
    p1 = _p("p1", ["m1"])
    calls = []

    async def call(provider, model):
        calls.append(provider.id)
        if len(calls) < 3:
            raise _Err(503)
        return "ok"

    async def no_sleep(_):
        return None

    out = _run(call_with_resilience([(p1, "m1")], call, sleep=no_sleep))
    assert out.response == "ok" and out.retries == 2 and out.failover_from is None
    assert [a["kind"] for a in out.attempts] == ["primary", "retry", "retry"]


def test_failover_after_retries_exhausted():
    p1, p2 = _p("p1", ["m1"]), _p("p2", ["m1"])
    calls = []

    async def call(provider, model):
        calls.append(provider.id)
        if provider.id == "p1":
            raise _Err(502)
        return "from-p2"

    async def no_sleep(_):
        return None

    out = _run(call_with_resilience([(p1, "m1"), (p2, "m1")], call, sleep=no_sleep))
    assert out.response == "from-p2" and out.provider.id == "p2" and out.failover_from == "p1"
    assert calls == ["p1", "p1", "p1", "p2"]        # 1 + 2 ponowienia, potem przełączenie


def test_permanent_error_stops_immediately():
    p1, p2 = _p("p1", ["m1"]), _p("p2", ["m1"])
    calls = []

    async def call(provider, model):
        calls.append(provider.id)
        raise _Err(400)

    with pytest.raises(_Err) as exc:
        _run(call_with_resilience([(p1, "m1"), (p2, "m1")], call))
    assert calls == ["p1"] and exc.value.attempts[0]["error_class"] == "permanent"


def test_all_fail_raises_last_with_attempts():
    p1, p2 = _p("p1", ["m1"]), _p("p2", ["m1"])

    async def call(provider, model):
        raise _Err(503)

    async def no_sleep(_):
        return None

    with pytest.raises(_Err) as exc:
        _run(call_with_resilience([(p1, "m1"), (p2, "m1")], call, sleep=no_sleep))
    assert len(exc.value.attempts) == 6


def test_open_circuit_is_skipped_when_alternative_exists():
    p1, p2 = _p("p1", ["m1"]), _p("p2", ["m1"])
    for _ in range(5):
        resilience.breaker.record_failure("p1")
    calls = []

    async def call(provider, model):
        calls.append(provider.id)
        return "ok"

    out = _run(call_with_resilience([(p1, "m1"), (p2, "m1")], call))
    assert calls == ["p2"] and out.attempts[0]["result"] == "skipped_open_circuit"
