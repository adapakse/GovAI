"""
Integracja aplikacji z bramką (OpenAI-compatible): klucz w Authorization: Bearer,
atrybucja wywołań, tryb PII i dozwolone modele agenta — ustawienia jednej
organizacji nie działają w drugiej, a atrybucja trafia wyłącznie do audytu
organizacji klucza.

Lokalny dostawca LLM jest niedostępny (zaślepka klucza) — liczy się kod odpowiedzi
bramki przed wywołaniem modelu i wpisy audytu.
"""
from __future__ import annotations

import json
import time
import uuid

import pytest

from conftest import admin_fetch, auth, snapshot, wait_for

AUDIT_BY_TASK = (
    "SELECT tenant_id::text AS tenant_id, agent_id::text AS agent_id, event_type, "
    "policy_result::text AS policy_result, metadata::text AS metadata "
    "FROM audit_log WHERE task_id = $1"
)
PII_TEXT = "Klient Jan Kowalski, PESEL 90010112345, prosi o kontakt."


def _call(gateway, key, *, agent_id=None, text="Dzień dobry", model=None, headers=None):
    task_id = f"iso-int-{uuid.uuid4().hex}"
    h = {"Authorization": f"Bearer {key}", "X-Task-ID": task_id}
    if agent_id:
        h["X-Agent-ID"] = agent_id
    h.update(headers or {})
    body = {"max_tokens": 8, "messages": [{"role": "user", "content": text}]}
    if model:
        body["model"] = model
    return gateway.post("/v1/chat/completions", headers=h, json=body), task_id


def _set_agent(api, org, **fields):
    r = api.patch(f"/agents/{org.agent_id}/registry", headers=auth(org.token), json=fields)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture
def restore_gateway_settings(api, orgs):
    yield
    for org in orgs:
        _set_agent(api, org, pii_mode="mask", allowed_models=[])


def test_bearer_key_and_attribution_stay_in_own_org(gateway, org_a, org_b):
    before_b = snapshot(org_b.id)
    r, task = _call(gateway, org_a.api_key, headers={
        "X-GovAI-Feature": "lead-scoring", "X-GovAI-End-User": "u-1", "X-GovAI-Client": "crm/1.0",
    })
    assert r.status_code not in (401, 403), f"{r.status_code}: {r.text[:300]}"
    rows = wait_for(AUDIT_BY_TASK, task)
    assert rows and all(row["tenant_id"] == org_a.id for row in rows), rows
    attribution = json.loads(rows[0]["metadata"]).get("attribution", {})
    assert attribution.get("api_key_id") == org_a.api_key_id
    assert attribution.get("feature") == "lead-scoring" and attribution.get("client") == "crm/1.0"
    time.sleep(0.5)
    assert snapshot(org_b.id)["audit_log"] == before_b["audit_log"]


@pytest.mark.parametrize("direction", ["A->B", "B->A"])
def test_bearer_key_with_foreign_agent_forbidden(gateway, orgs, direction):
    actor, other = orgs if direction == "A->B" else orgs[::-1]
    r, task = _call(gateway, actor.api_key, agent_id=other.agent_id)
    assert r.status_code == 403, f"{r.status_code}: {r.text[:300]}"
    assert "error" in r.json()
    time.sleep(1)
    assert {row["tenant_id"] for row in admin_fetch(AUDIT_BY_TASK, task)} <= {actor.id}


def test_pii_mode_is_per_agent(api, gateway, org_a, org_b, restore_gateway_settings):
    _set_agent(api, org_a, pii_mode="block")
    r, task = _call(gateway, org_a.api_key, text=PII_TEXT)
    assert r.status_code == 403, f"{r.status_code}: {r.text[:300]}"
    assert r.json()["error"]["code"] == "pii_detected"
    rows = wait_for(AUDIT_BY_TASK, task)
    assert rows and rows[0]["tenant_id"] == org_a.id and rows[0]["policy_result"] == "blocked"

    # B (mask) z tym samym tekstem nie jest blokowany trybem agenta A.
    r, _ = _call(gateway, org_b.api_key, text=PII_TEXT)
    assert r.status_code != 403 or r.json()["error"]["code"] != "pii_detected", r.text[:300]


def test_allowed_models_are_per_agent(api, gateway, org_a, org_b, restore_gateway_settings):
    extra_model = f"iso-model-{uuid.uuid4().hex[:8]}"
    agent = _set_agent(api, org_a, allowed_models=[extra_model])
    assert extra_model in agent["allowed_models"]

    # A: model z listy przechodzi kontrolę modelu (brak providera → 503, nie 400).
    r, _ = _call(gateway, org_a.api_key, model=extra_model)
    assert r.status_code == 503, f"{r.status_code}: {r.text[:300]}"
    assert r.json()["error"]["code"] == "no_eligible_provider"

    # B: ten sam model jest spoza listy agenta B.
    r, task = _call(gateway, org_b.api_key, model=extra_model)
    assert r.status_code == 400, f"{r.status_code}: {r.text[:300]}"
    assert r.json()["error"]["code"] == "model_not_found"
    rows = wait_for(AUDIT_BY_TASK, task)
    assert rows and rows[0]["tenant_id"] == org_b.id and rows[0]["event_type"] == "model_not_allowed"


@pytest.mark.parametrize("direction", ["A->B", "B->A"])
def test_foreign_gateway_settings_not_writable(api, orgs, direction):
    actor, other = orgs if direction == "A->B" else orgs[::-1]
    before = snapshot(other.id)
    r = api.patch(f"/agents/{other.agent_id}/registry", headers=auth(actor.token),
                  json={"pii_mode": "audit", "allowed_models": ["x"]})
    assert r.status_code in (403, 404), f"{r.status_code}: {r.text[:300]}"
    assert snapshot(other.id)["agents"] == before["agents"]
