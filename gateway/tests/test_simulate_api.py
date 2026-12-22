"""Symulator (2b) i odporność na ścieżce HTTP bramki: symulacja bez dostawcy i audytu, tylko tokenem panelu;
przełączenie na drugiego dostawcę po awarii pierwszego z wpisem audytu i nagłówkiem X-GovAI-Provider."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import time

from jose import jwt

import app_settings
import auth_middleware
import resilience
import runtime
from config import settings
from models import ProviderRecord
from test_openai_api import AGENT_ID, GOOD_KEY, TENANT, client, env, scanner, _response  # noqa: F401 — fixtures

USER_ID = "77777777-7777-7777-7777-777777777777"


def _jwt() -> str:
    return jwt.encode({"type": "access", "sub": USER_ID, "tenant_id": TENANT, "role": "partner", "exp": int(time.time()) + 600},
                      settings.jwt_secret, algorithm=settings.jwt_algorithm)


def _panel(monkeypatch):
    async def ok(user_id, token_tenant_id, act_tenant_id):
        return None
    monkeypatch.setattr(auth_middleware, "_check_user", ok)
    monkeypatch.setattr(app_settings, "_get", lambda key, default: default)
    resilience.breaker.reset()
    return {"Authorization": f"Bearer {_jwt()}"}


def test_simulate_requires_panel_token(client, env):
    r = client.post("/internal/simulate", json={"agent_id": AGENT_ID, "messages": [{"role": "user", "content": "hi"}]},
                    headers={"X-API-Key": GOOD_KEY})
    assert r.status_code == 403 and r.json()["error"]["code"] == "simulate_requires_panel"


def test_simulate_allowed_no_provider_call_no_audit(client, env, monkeypatch):
    headers = _panel(monkeypatch)
    r = client.post("/internal/simulate", json={"agent_id": AGENT_ID, "messages": [
        {"role": "user", "content": "Klient Jan Kowalski, e-mail jan.kowalski@example.com, prosi o ofertę"}]}, headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["result"]["outcome"] == "allowed"
    steps = {s["step"]: s for s in body["steps"]}
    assert steps["agent"]["status"] == "ok" and steps["model"]["model"] == "gpt-4o"
    assert steps["pii"]["count"] >= 1 and any(e["entity"] == "EMAIL_ADDRESS" for e in steps["pii"]["entities"])
    assert steps["policies"]["decision"] == "allowed" and steps["routing"]["provider"]["name"] == "OpenAI"
    assert "cost_eur_estimate" in steps["cost"]
    assert env.llm_calls == [] and env.audits == []          # bez dostawcy, bez audytu


def test_simulate_blocked_by_draft_rules(client, env, monkeypatch):
    headers = _panel(monkeypatch)
    draft = [{"policy_code": "DRAFT-1", "rule_type": "deny", "condition_json": {"keywords": ["tajne"]}, "action_json": {}, "priority": 1}]
    r = client.post("/internal/simulate", json={"agent_id": AGENT_ID, "messages": [{"role": "user", "content": "to są tajne dane"}],
                                                "overrides": {"policies": draft}}, headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["result"]["outcome"] == "blocked" and body["result"]["policy_id"] == "DRAFT-1"
    assert [s["step"] for s in body["steps"]][-1] == "policies" and body["steps"][-1]["source"] == "draft"
    assert env.audits == []


def test_failover_to_second_provider(client, env, monkeypatch):
    _panel(monkeypatch)
    p2 = ProviderRecord(id="88888888-8888-8888-8888-888888888888", name="Backup", provider_type="openai", base_url="http://p2",
                        model_ids=["gpt-4o"], max_data_sensitivity="privileged", priority=2)

    async def providers(tenant_id, sensitivity):
        return [env.provider, p2]
    monkeypatch.setattr(runtime.config, "providers", providers)

    class Boom(Exception):
        status_code = 503

    calls = []

    async def acompletion(**kwargs):
        calls.append(kwargs.get("api_base"))
        if kwargs.get("api_base") != "http://p2":
            raise Boom("down")
        return _response("from backup")

    async def no_sleep(_):
        return None
    import proxy
    monkeypatch.setattr(proxy.litellm, "acompletion", acompletion)
    monkeypatch.setattr(resilience.asyncio, "sleep", no_sleep)

    r = client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hello"}]},
                    headers={"X-API-Key": GOOD_KEY, "X-Agent-ID": AGENT_ID})
    assert r.status_code == 200, r.text
    assert r.json()["choices"][0]["message"]["content"] == "from backup"
    assert r.headers["x-govai-provider"] == "Backup"
    assert calls == [None, None, None, "http://p2"]            # 1 + 2 ponowienia u pierwszego, potem przełączenie
    types = [a.event_type for a in env.audits]
    assert "provider_failover" in types and "call_completed" in types
    done = next(a for a in env.audits if a.event_type == "call_completed")
    assert done.provider_id == p2.id and done.metadata["resilience"]["failover_from"] == env.provider.id
    assert done.metadata["resilience"]["retries"] == 2


def test_no_failover_when_agent_forbids(client, env, monkeypatch):
    _panel(monkeypatch)
    env.agent.failover_allowed = False
    p2 = ProviderRecord(id="88888888-8888-8888-8888-888888888888", name="Backup", provider_type="openai", base_url="http://p2",
                        model_ids=["gpt-4o"], max_data_sensitivity="privileged", priority=2)

    async def providers(tenant_id, sensitivity):
        return [env.provider, p2]
    monkeypatch.setattr(runtime.config, "providers", providers)

    class Boom(Exception):
        status_code = 503
    env.llm_error = Boom("down")

    async def no_sleep(_):
        return None
    monkeypatch.setattr(resilience.asyncio, "sleep", no_sleep)
    r = client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hello"}]},
                    headers={"X-API-Key": GOOD_KEY, "X-Agent-ID": AGENT_ID})
    assert r.status_code == 502
    assert len(env.llm_calls) == 3                               # tylko ponowienia, bez przełączenia
    err = next(a for a in env.audits if a.event_type == "llm_error")
    assert len(err.metadata["resilience"]["attempts"]) == 3


def test_tools_recorded_in_audit(client, env):
    tool_calls = [{"id": "c1", "type": "function", "function": {"name": "get_weather", "arguments": "{\"city\":\"Krakow\"}"}}]
    env.llm_response = _response(None, tool_calls)
    r = client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "pogoda"}],
                                                  "tools": [{"type": "function", "function": {"name": "get_weather", "parameters": {}}}]},
                    headers={"X-API-Key": GOOD_KEY, "X-Agent-ID": AGENT_ID})
    assert r.status_code == 200, r.text
    done = next(a for a in env.audits if a.event_type == "call_completed")
    assert done.metadata["tools_declared"] == ["get_weather"] and done.metadata["tool_calls"] == ["get_weather"]


def test_failover_plan(client, env, monkeypatch):
    headers = _panel(monkeypatch)
    p2 = ProviderRecord(id="88888888-8888-8888-8888-888888888888", name="Backup", provider_type="openai", base_url="http://p2",
                        model_ids=["gpt-4o-mini", "solo-model"], max_data_sensitivity="privileged", priority=2)

    async def providers(tenant_id, sensitivity):
        return [env.provider, p2]
    monkeypatch.setattr(runtime.config, "providers", providers)
    agents = [{"id": "a1", "name": "A1", "model_id": "gpt-4o", "allowed_models": ["gpt-4o-mini"], "failover_allowed": True},
              {"id": "a2", "name": "A2", "model_id": "gpt-4o", "allowed_models": [], "failover_allowed": True},
              # model tylko u dostawcy zapasowego → awaria pierwszego go nie dotyczy
              {"id": "a3", "name": "A3", "model_id": "solo-model", "allowed_models": [], "failover_allowed": True}]
    r = client.post("/internal/failover-plan", json={"provider_id": env.provider.id, "agents": agents}, headers=headers)
    assert r.status_code == 200, r.text
    by = {a["agent_id"]: a for a in r.json()["agents"]}
    assert by["a1"]["status"] == "covered" and by["a1"]["fallback"]["model"] == "gpt-4o-mini"
    assert by["a2"]["status"] == "uncovered" and by["a2"]["reason"] == "no_alternative"
    assert by["a3"]["status"] == "unaffected"
    assert r.json()["summary"] == {"covered": 1, "uncovered": 1, "unaffected": 1, "no_provider": 0}
