"""
Etap 2b (045): symulator polityk (bez audytu ruchu, przypadki testowe), zdrowie dostawców (sonda z histerezą,
ocena z ruchu, powiadomienia), test przełączenia, oś czasu wywołań, flaga failover_allowed — z izolacją organizacji.
Bramka testowa: GOVAI_GATEWAY_URL (run.sh), API testowe woła ją przez GATEWAY_URL.
"""
from __future__ import annotations

import uuid

from conftest import admin_val, auth, leaked
from test_platform import super_org  # noqa: F401 — fixture super-admina (z MFA)

MSG = [{"role": "user", "content": "Dzień dobry, klient Jan Kowalski (jan.kowalski@example.com) prosi o ofertę."}]


def _audit_count(tenant_id: str) -> int:
    return int(admin_val("SELECT count(*) FROM audit_log WHERE tenant_id = $1", uuid.UUID(tenant_id)))


def test_simulate_returns_steps_without_audit(api, org_a, org_b):
    before = _audit_count(org_a.id)
    r = api.post("/policies/simulate", json={"agent_id": org_a.agent_own_model_id, "messages": MSG}, headers=auth(org_a.token))
    assert r.status_code == 200, r.text
    body = r.json()
    steps = {s["step"]: s for s in body["steps"]}
    assert steps["agent"]["status"] == "ok" and steps["model"]["status"] == "ok"
    assert steps["pii"]["count"] >= 1 and any(e["entity"] == "EMAIL_ADDRESS" for e in steps["pii"]["entities"])
    assert steps["policies"]["source"] == "active" and body["result"]["outcome"] in ("allowed", "no_provider")
    assert _audit_count(org_a.id) == before                      # symulacja nie zostawia śladu w audycie ruchu
    assert leaked(r.text, org_b) == []
    # użycie symulatora odnotowane w dzienniku symulacji
    sims = api.get("/policies/simulations", headers=auth(org_a.token)).json()
    assert sims and sims[0]["agent_id"] == org_a.agent_own_model_id and sims[0]["kind"] == "manual"
    # słowo kluczowe polityki organizacji blokuje; robocza reguła zastępuje aktywne
    r = api.post("/policies/simulate", json={"agent_id": org_a.agent_own_model_id,
                                               "messages": [{"role": "user", "content": f"to jest {org_a.keyword} w treści"}]},
                 headers=auth(org_a.token))
    assert r.status_code == 200 and r.json()["result"]["outcome"] == "blocked", r.text
    draft = {"policies": [{"policy_code": "DRAFT", "rule_type": "deny", "condition_json": {"keywords": ["zakazane"]}, "action_json": {}}]}
    r = api.post("/policies/simulate", json={"agent_id": org_a.agent_own_model_id, "messages": [{"role": "user", "content": "zakazane słowo"}],
                                               "overrides": draft}, headers=auth(org_a.token))
    assert r.status_code == 200 and r.json()["result"]["outcome"] == "blocked" and r.json()["result"]["policy_id"] == "DRAFT"
    # agent innej organizacji: symulacja nie przechodzi (nieznany agent → zablokowane)
    r = api.post("/policies/simulate", json={"agent_id": org_b.agent_id, "messages": MSG}, headers=auth(org_a.token))
    assert r.status_code == 200 and r.json()["steps"][0]["reason"] == "unknown_agent"


def test_test_cases_crud_run_and_isolation(api, org_a, org_b):
    h = auth(org_a.token)
    r = api.post("/policies/test-cases", json={"agent_id": org_a.agent_own_model_id, "name": "oferta", "messages": MSG,
                                                 "expected": "allowed", "expected_pii": ["EMAIL_ADDRESS"]}, headers=h)
    assert r.status_code == 201, r.text
    case = r.json()
    r = api.post("/policies/test-cases", json={"agent_id": org_a.agent_own_model_id, "name": "blokada", "expected": "blocked",
                                                 "messages": [{"role": "user", "content": f"{org_a.keyword} tu"}]}, headers=h)
    assert r.status_code == 201
    blocked_case = r.json()
    assert api.post("/policies/test-cases", json={"agent_id": org_a.agent_own_model_id, "name": "x", "messages": MSG, "expected": "nope"},
                    headers=h).status_code == 422
    assert api.post("/policies/test-cases", json={"agent_id": org_b.agent_id, "name": "x", "messages": MSG, "expected": "allowed"},
                    headers=h).status_code == 404                      # agent innej organizacji niewidoczny

    run = api.post("/policies/test-cases/run", headers=h)
    assert run.status_code == 200, run.text
    by = {c["id"]: c for c in run.json()["cases"]}
    assert by[blocked_case["id"]]["result"] == "pass"
    # przypadek „allowed” zależy od dostępności dostawcy w stosie testowym — wynik pass albo fail z outcome no_provider
    assert by[case["id"]]["result"] in ("pass", "fail") and by[case["id"]]["outcome"] in ("allowed", "no_provider")
    listed = api.get("/policies/test-cases", headers=h).json()
    assert {c["id"] for c in listed} >= {case["id"], blocked_case["id"]} and all(c["last_run_at"] for c in listed)

    # izolacja: B nie widzi i nie usuwa przypadków A
    assert api.get("/policies/test-cases", headers=auth(org_b.token)).json() == []
    assert api.delete(f"/policies/test-cases/{case['id']}", headers=auth(org_b.token)).status_code == 404
    assert api.delete(f"/policies/test-cases/{case['id']}", headers=h).status_code == 200
    assert api.delete(f"/policies/test-cases/{blocked_case['id']}", headers=h).status_code == 200


def test_provider_probe_hysteresis_notifications_and_recovery(api, org_a, org_b):
    h = auth(org_a.token)
    r = api.post("/providers", json={"name": f"{org_a.marker} probe", "provider_type": "vllm", "model_ids": ["iso-probe-model"],
                                      "base_url": "http://127.0.0.1:9/v1", "max_data_sensitivity": "internal", "priority": 200}, headers=h)
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    r = api.patch(f"/providers/{pid}/probe", json={"health_probe_enabled": True, "health_probe_interval_s": 60}, headers=h)
    assert r.status_code == 200 and r.json()["health_probe_enabled"] is True
    assert api.patch(f"/providers/{pid}/probe", json={"health_probe_interval_s": 5}, headers=h).status_code == 422
    for i in range(3):
        r = api.post(f"/providers/{pid}/probe", headers=h)
        assert r.status_code == 200, r.text
        assert r.json()["source"] == "probe"
    prov = r.json()["provider"]
    assert prov["is_healthy"] is False and prov["consecutive_failures"] == 3 and r.json()["changed"] is False
    hist = api.get(f"/providers/{pid}/health-history", headers=h).json()
    assert len(hist["checks"]) == 3 and all(not c["ok"] and c["source"] == "probe" for c in hist["checks"])
    # powiadomienie dla providers.manage / gateways.manage
    notes = api.get("/notifications", headers=h).json()["items"]
    mine = [n for n in notes if n["kind"] == "provider.health" and n["object_id"] == pid]
    assert mine and mine[0]["payload"]["healthy"] is False
    # izolacja: B nie widzi dostawcy, historii ani powiadomień
    assert api.get(f"/providers/{pid}/health-history", headers=auth(org_b.token)).status_code == 404
    assert api.post(f"/providers/{pid}/probe", headers=auth(org_b.token)).status_code == 404
    assert [n for n in api.get("/notifications", headers=auth(org_b.token)).json()["items"] if n["object_id"] == pid] == []

    # powrót do zdrowia z ruchu: sonda wyłączona, 5 udanych wywołań w audycie → 2 oceny → healthy
    api.patch(f"/providers/{pid}/probe", json={"health_probe_enabled": False}, headers=h)
    for _ in range(5):
        admin_val("""INSERT INTO audit_log (tenant_id, agent_id, agent_name, task_id, event_type, policy_result, provider_id, latency_ms)
                     VALUES ($1, $2, 'iso', 'iso-traffic', 'call_completed', 'allowed', $3, 120)""",
                  uuid.UUID(org_a.id), uuid.UUID(org_a.agent_id), uuid.UUID(pid))
    r1 = api.post(f"/providers/{pid}/probe", headers=h).json()
    r2 = api.post(f"/providers/{pid}/probe", headers=h).json()
    assert r1["source"] == "traffic" and r2["changed"] is True and r2["provider"]["is_healthy"] is True
    recovered = [n for n in api.get("/notifications", headers=h).json()["items"] if n["kind"] == "provider.health" and n["object_id"] == pid]
    assert recovered and recovered[0]["payload"]["healthy"] is True   # to samo powiadomienie odnowione nową treścią
    # audit_log jest niezmienny i wskazuje dostawcę (FK) — dostawcy testowego nie da się usunąć; wyłączamy go
    assert api.patch(f"/providers/{pid}", json={"active": False}, headers=h).status_code == 200


def test_failover_test_and_agent_flag(api, org_a, org_b):
    h = auth(org_a.token)
    r = api.post(f"/providers/{org_a.provider_id}/failover-test", headers=h)
    assert r.status_code == 200, r.text
    plan = r.json()
    by = {a["agent_id"]: a for a in plan["agents"]}
    assert org_a.agent_own_model_id in by and by[org_a.agent_own_model_id]["status"] in ("covered", "uncovered")
    assert set(plan["summary"]) == {"covered", "uncovered", "unaffected", "no_provider"}
    assert leaked(r.text, org_b) == []
    hist = api.get(f"/providers/{org_a.provider_id}/health-history", headers=h).json()
    assert hist["last_failover_test"] and hist["last_failover_test"]["id"] == plan["id"]
    assert api.post(f"/providers/{org_a.provider_id}/failover-test", headers=auth(org_b.token)).status_code == 404

    # flaga failover_allowed agenta (ustawienia bramki)
    r = api.patch(f"/agents/{org_a.agent_own_model_id}/registry", json={"failover_allowed": False}, headers=h)
    assert r.status_code == 200 and r.json()["failover_allowed"] is False
    plan2 = api.post(f"/providers/{org_a.provider_id}/failover-test", headers=h).json()
    a = {x["agent_id"]: x for x in plan2["agents"]}[org_a.agent_own_model_id]
    assert a["status"] in ("uncovered", "unaffected") and (a["status"] != "uncovered" or a["reason"] == "failover_disabled")
    api.patch(f"/agents/{org_a.agent_own_model_id}/registry", json={"failover_allowed": True}, headers=h)


def test_call_trace_by_call_and_task(api, gateway, org_a, org_b):
    task_id = f"iso-trace-{uuid.uuid4().hex}"
    # klucz API organizacji jest przypisany do agenta org_a.agent_id (model platformy) — tylko on przyjmie ten klucz
    r = gateway.post("/v1/chat/completions", headers={"X-API-Key": org_a.api_key, "X-Agent-ID": org_a.agent_id, "X-Task-ID": task_id},
                     json={"max_tokens": 8, "messages": MSG, "tools": [{"type": "function", "function": {"name": "lookup_client", "parameters": {}}}]})
    assert r.status_code in (200, 502, 503, 504), r.text
    call_id = r.headers.get("X-GovAI-Call-ID") or (r.json().get("error") or {}).get("call_id")
    import time
    rows = None
    for _ in range(40):
        rows = admin_val("SELECT count(*) FROM audit_log WHERE task_id = $1", task_id)
        if int(rows) > 0:
            break
        time.sleep(0.25)
    assert int(rows) > 0
    tr = api.get(f"/audit/trace?task_id={task_id}", headers=auth(org_a.token))
    assert tr.status_code == 200, tr.text
    kinds = [s["kind"] for s in tr.json()["steps"]]
    assert "event" in kinds and "pii" in kinds and "tools_declared" in kinds
    assert all(s.get("verified") is False for s in tr.json()["steps"] if s["kind"] == "tools_declared")
    if call_id:
        tc = api.get(f"/audit/trace/{call_id}", headers=auth(org_a.token))
        assert tc.status_code == 200 and tc.json()["calls"] == [call_id]
        assert api.get(f"/audit/trace/{call_id}", headers=auth(org_b.token)).status_code == 404
    assert api.get(f"/audit/trace?task_id={task_id}", headers=auth(org_b.token)).status_code == 404


def test_platform_providers_health_run_without_rls_error(api, super_org):
    """Przebieg pętli zdrowia obejmuje dostawców platformy (tenant_id NULL): bez zapisu historii organizacji,
    bez błędu RLS (INT 22.12: „new row violates row-level security policy for table provider_health_checks”)."""
    admin_val("UPDATE providers SET health_probe_enabled = true, last_probe_at = NULL WHERE tenant_id IS NULL AND active")
    r = api.post("/providers/platform/health/run", headers=auth(super_org.token))
    assert r.status_code == 200, r.text
    assert r.json()["failed"] == 0, r.json()
    probed = admin_val("SELECT count(*) FROM providers WHERE tenant_id IS NULL AND active AND last_probe_at IS NOT NULL")
    assert int(probed) >= 1


def test_provider_without_probe_target_is_not_marked_unhealthy(api, org_a):
    """Dostawca z włączoną sondą, dla którego nie da się jej zbudować (Azure bez endpointu), nie jest liczony jako
    porażka — przechodzi na ocenę z ruchu (bez ruchu: pominięty) i nie zostaje oznaczony jako chory."""
    h = auth(org_a.token)
    # API nie pozwala utworzyć takiego dostawcy organizacji (walidacja base_url) — w praktyce dotyczy to dostawców
    # platformy z adresem z env; tu podstawiamy wiersz bezpośrednio w bazie.
    pid = str(admin_val(
        """INSERT INTO providers (tenant_id, name, provider_type, model_ids, max_data_sensitivity, active,
                                  health_probe_enabled, is_healthy)
           VALUES ($1, $2, 'custom', ARRAY['m'], 'internal', true, true, true) RETURNING id""",
        uuid.UUID(org_a.id), f"{org_a.marker} custom bez adresu"))
    for _ in range(4):
        api.post(f"/providers/{pid}/probe", headers=h)
    row = admin_val("SELECT (is_healthy, consecutive_failures)::text FROM providers WHERE id = $1", uuid.UUID(pid))
    assert row == "(t,0)", row
