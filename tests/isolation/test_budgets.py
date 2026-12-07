"""
Budżety agentów (030): ustawienia w rejestrze, ekran „Wykorzystanie” tylko z danymi własnej organizacji,
powiadomienia (pętla tła API) — jedno na agenta/miesiąc/poziom, bez wycieku do innej organizacji,
blokada w bramce hostowanej (429 budget_exceeded) w trybie block.
Agent testowy: agent_own_model_id organizacji A (nie agent klucza — inne testy bramki go nie używają).
"""
from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone

from conftest import admin_fetch, admin_val, auth, leaked, wait_for
from test_gateway import _call


def _patch(api, org, agent_id, body):
    return api.patch(f"/agents/{agent_id}/registry", headers=auth(org.admin_token), json=body)


def _reset(api, org):
    r = _patch(api, org, org.agent_own_model_id, {"monthly_budget_eur": 0, "cost_alert_threshold_eur": 0,
                                                  "budget_enforcement": "alert", "budget_notify_emails": []})
    assert r.status_code == 200, r.text


def _spend(org, agent_id, cost: float) -> None:
    """Koszt w bieżącym miesiącu (zdarzenie call_completed) — bez wołania modelu."""
    admin_fetch(
        """INSERT INTO audit_log (tenant_id, agent_id, agent_name, event_type, policy_result, cost_eur,
                                  model_used, tokens_in, tokens_out, metadata)
           VALUES ($1, $2, 'budget-test', 'call_completed', 'allowed', $3, 'test-model', 100, 50,
                   '{"attribution": {"feature": "budget-test", "client": "iso-client"}}'::jsonb)""",
        uuid.UUID(org.id), uuid.UUID(agent_id), cost)


def test_registry_budget_fields_and_validation(api, org_a):
    try:
        r = _patch(api, org_a, org_a.agent_own_model_id, {
            "monthly_budget_eur": 50, "cost_alert_threshold_eur": 20, "budget_enforcement": "alert",
            "budget_notify_emails": ["fin@isolation.test", "FIN@isolation.test", " ops@isolation.test "]})
        assert r.status_code == 200, r.text
        row = admin_fetch("SELECT monthly_budget_eur::float AS b, budget_enforcement, budget_notify_emails FROM agents WHERE id = $1",
                          uuid.UUID(org_a.agent_own_model_id))[0]
        assert row["b"] == 50 and row["budget_enforcement"] == "alert"
        assert row["budget_notify_emails"] == ["fin@isolation.test", "ops@isolation.test"]   # bez duplikatów, przycięte
        assert _patch(api, org_a, org_a.agent_own_model_id, {"budget_enforcement": "panic"}).status_code == 422
        assert _patch(api, org_a, org_a.agent_own_model_id, {"budget_notify_emails": ["nie-email"]}).status_code == 422
        assert _patch(api, org_a, org_a.agent_own_model_id, {"monthly_budget_eur": -1}).status_code == 422
    finally:
        _reset(api, org_a)


def test_usage_is_scoped_to_own_org(api, org_a, org_b):
    _spend(org_a, org_a.agent_own_model_id, 0.5)
    today = datetime.now(timezone.utc).date().isoformat()
    r = api.get(f"/usage?from={today}&to={today}", headers=auth(org_b.token))
    assert r.status_code == 200, r.text
    assert leaked(r.text, org_a) == []
    r = api.get(f"/usage?from={today}&to={today}&feature=budget-test", headers=auth(org_a.token))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["totals"]["cost_eur"] >= 0.5 and body["period"]["bucket"] == "hour"
    assert any(a["id"] == org_a.agent_own_model_id for a in body["filters"]["agents"])
    assert "budget-test" in body["filters"]["features"] and "iso-client" in body["filters"]["clients"]
    assert any(b["agent_id"] == org_a.agent_own_model_id for b in body["budgets"])
    # filtr agentem innej organizacji — puste wyniki, bez wycieku
    r = api.get(f"/usage?agent_id={org_a.agent_own_model_id}", headers=auth(org_b.token))
    assert r.status_code == 200 and r.json()["totals"]["calls"] == 0 and leaked(r.text, org_a) == []
    assert api.get("/usage?from=2026-02-01&to=2026-01-01", headers=auth(org_a.token)).status_code == 422
    assert api.get("/usage?agent_id=nie-uuid", headers=auth(org_a.token)).status_code == 422


def test_budget_alert_once_per_level_and_isolated(api, org_a, org_b):
    agent = org_a.agent_own_model_id
    period = datetime.now(timezone.utc).strftime("%Y-%m")
    try:
        _spend(org_a, agent, 3.0)
        r = _patch(api, org_a, agent, {"monthly_budget_eur": 1, "budget_enforcement": "alert",
                                       "budget_notify_emails": ["finanse@isolation.test"]})
        assert r.status_code == 200, r.text
        rows = wait_for("""SELECT level, delivery, recipients, tenant_id::text AS t FROM budget_alerts
                            WHERE agent_id = $1 AND period = $2 AND level = 'exceeded' AND delivery <> 'pending'""",
                        uuid.UUID(agent), period, timeout=45)
        assert rows and rows[0]["t"] == org_a.id
        # bez SMTP (CI/lokalnie) — zapis tylko w panelu; odbiorcy: administratorzy + adres dodatkowy
        assert rows[0]["delivery"] in ("not_configured", "sent", "partial", "failed")
        assert "finanse@isolation.test" in rows[0]["recipients"] and org_a.admin_email in rows[0]["recipients"]
        # ostrzeżenie zapisane jako zastąpione (bez spóźnionego maila) — po jednym wierszu na poziom
        assert admin_val("SELECT count(*) FROM budget_alerts WHERE agent_id = $1 AND period = $2",
                         uuid.UUID(agent), period) == 2
        time.sleep(8)   # kolejny przebieg pętli nie dubluje
        assert admin_val("SELECT count(*) FROM budget_alerts WHERE agent_id = $1 AND period = $2",
                         uuid.UUID(agent), period) == 2
        # historia w panelu: A widzi, B nie
        today = datetime.now(timezone.utc).date().isoformat()
        a = api.get(f"/usage/alerts?from={today}&to={today}", headers=auth(org_a.token))
        assert a.status_code == 200 and any(x["agent_id"] == agent and x["level"] == "exceeded" for x in a.json())
        b = api.get(f"/usage/alerts?from={today}&to={today}", headers=auth(org_b.token))
        assert b.status_code == 200 and all(x["agent_id"] != agent for x in b.json()) and leaked(b.text, org_a) == []
    finally:
        _reset(api, org_a)


def test_hosted_gateway_blocks_agent_over_budget(api, gateway, org_a):
    agent = org_a.agent_own_model_id
    try:
        _spend(org_a, agent, 2.0)
        assert _patch(api, org_a, agent, {"monthly_budget_eur": 1, "budget_enforcement": "block"}).status_code == 200
        r, task_id = _call(gateway, token=org_a.token, agent_id=agent)
        assert r.status_code == 429, r.text
        assert r.json()["error"]["code"] == "budget_exceeded" and r.json()["error"]["type"] == "insufficient_quota"
        row = wait_for("SELECT event_type, policy_result::text AS p FROM audit_log WHERE task_id = $1", task_id)[0]
        assert row["event_type"] == "budget_exceeded" and row["p"] == "blocked"
        # tryb alert — ten sam wydatek nie blokuje (wywołanie idzie dalej: wynik zależy od dostawcy, ale nie 429)
        assert _patch(api, org_a, agent, {"budget_enforcement": "alert"}).status_code == 200
        r, _ = _call(gateway, token=org_a.token, agent_id=agent)
        assert r.status_code != 429 or r.json()["error"]["code"] != "budget_exceeded"
    finally:
        _reset(api, org_a)
