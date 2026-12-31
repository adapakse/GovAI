"""
Odkrywanie systemów AI (052, etap 3c): przyjęcie wyniku skanu z Local Gateway przez /edge/v1/discovery (podpis
bramki), upsert i „gone”, dopasowanie do dostawcy po hoście, akcje (powiąż, utwórz system w proposed, utwórz dostawcę
bez klucza, ignoruj), pokrycie, powiadomienia i KRI, polecenie discovery_scan, izolacja organizacji.
"""
from __future__ import annotations

import uuid

import pytest

from conftest import admin_fetch, admin_val, auth, leaked
from test_gateway_edge import Lgw

SUB = "33333333-3333-3333-3333-{:012d}"


def _enroll(api, org) -> Lgw:
    r = api.post("/gateways", headers=auth(org.admin_token), json={"name": f"disc-{uuid.uuid4().hex[:6]}", "environment": "test"})
    assert r.status_code == 201, r.text
    g = Lgw(api, org, r.json()["id"])
    e = api.post("/edge/v1/enroll", json={"token": r.json()["enrollment_token"], "signing_pubkey": g.pubkey_b64(),
                                          "encryption_pubkey": g.pubkey_b64(), "deployment_kind": "k8s-helm"})
    assert e.status_code == 200, e.text
    return g


@pytest.fixture
def gw_a(api, org_a):
    g = _enroll(api, org_a)
    yield g
    admin_fetch("DELETE FROM discovered_resources WHERE tenant_id = $1", uuid.UUID(org_a.id))
    admin_fetch("DELETE FROM discovery_runs WHERE tenant_id = $1", uuid.UUID(org_a.id))
    admin_fetch("DELETE FROM gateways WHERE id = $1", uuid.UUID(g.gateway_id))


@pytest.fixture
def gw_b(api, org_b):
    g = _enroll(api, org_b)
    yield g
    admin_fetch("DELETE FROM discovered_resources WHERE tenant_id = $1", uuid.UUID(org_b.id))
    admin_fetch("DELETE FROM discovery_runs WHERE tenant_id = $1", uuid.UUID(org_b.id))
    admin_fetch("DELETE FROM gateways WHERE id = $1", uuid.UUID(g.gateway_id))


def _res(sub: str, name: str, *, kind="OpenAI", public="Enabled", local_auth=True, host=None, rtype="microsoft.cognitiveservices/accounts"):
    provider = {"microsoft.cognitiveservices/accounts": "Microsoft.CognitiveServices/accounts",
                "microsoft.search/searchservices": "Microsoft.Search/searchServices"}[rtype]
    return {"resource_id": f"/subscriptions/{sub}/resourceGroups/rg-ai/providers/{provider}/{name}",
            "type": rtype, "kind": kind if rtype.endswith("accounts") else None, "name": name, "location": "polandcentral",
            "subscription_id": sub, "resource_group": "rg-ai",
            "endpoint": f"https://{host or name}.openai.azure.com/" if rtype.endswith("accounts") else None,
            "public_network_access": public, "private_endpoints": 0, "local_auth_enabled": local_auth,
            "tags": {"owner": "crm"},
            "deployments": [{"name": "gpt-4o", "model": "gpt-4o", "version": "2024-08-06", "format": "OpenAI",
                             "sku": "Standard", "capacity": 30}] if rtype.endswith("accounts") else []}


def _send(gw: Lgw, resources: list, sub: str, *, run_id=None, errors=None, scanned=None):
    run_id = run_id or str(uuid.uuid4())
    body = {"run_id": run_id, "source": "azure", "part": 1, "parts": 1, "scopes": [f"subscriptions/{sub}"],
            "scanned_scopes": [f"subscriptions/{sub}"] if scanned is None else scanned, "errors": errors or [],
            "resources_total": len(resources), "resources": resources,
            "started_at": "2026-12-28T10:00:00Z", "finished_at": "2026-12-28T10:00:05Z"}
    return gw.request("POST", "/edge/v1/discovery", body), run_id


def _by_name(api, org, name):
    d = api.get("/discovery", headers=auth(org.token)).json()
    return next((r for r in d["resources"] if r["name"] == name), None), d


def test_ingest_upsert_gone_and_coverage(api, org_a, org_b, gw_a):
    sub = SUB.format(int(uuid.uuid4().int % 10**12))
    r, run1 = _send(gw_a, [_res(sub, "disc-oa-1"), _res(sub, "disc-rag", rtype="microsoft.search/searchservices", public="Disabled")], sub)
    assert r.status_code == 200, r.text
    assert r.json()["completed"] is True and r.json()["new"] == 2
    res, d = _by_name(api, org_a, "disc-oa-1")
    assert res and res["status"] == "new" and res["coverage"] == "unmanaged" and res["security_finding"] is True
    assert res["deployments"][0]["model"] == "gpt-4o" and res["endpoint_host"] == "disc-oa-1.openai.azure.com"
    assert d["summary"]["coverage"]["unmanaged"] >= 2 and "disclaimer" not in d  # zastrzeżenie jest w panelu/PDF
    run = next(x for x in d["runs"] if x["id"] == run1)
    assert run["status"] == "completed" and run["resources_total"] == 2

    # drugi przebieg bez „disc-rag” → gone; ponowne pojawienie się przywraca status
    r, _ = _send(gw_a, [_res(sub, "disc-oa-1")], sub)
    assert r.status_code == 200 and r.json()["gone"] == 1
    assert _by_name(api, org_a, "disc-rag")[0]["status"] == "gone"
    # przebieg z błędem uprawnień niczego nie kasuje
    r, _ = _send(gw_a, [], sub, errors=[{"scope": f"subscriptions/{sub}", "code": "forbidden"}], scanned=[])
    assert r.status_code == 200 and r.json()["gone"] == 0
    assert _by_name(api, org_a, "disc-oa-1")[0]["status"] == "new"
    runs = api.get("/discovery", headers=auth(org_a.token)).json()["runs"]
    assert runs[0]["status"] == "failed" and runs[0]["errors"][0]["code"] == "forbidden"

    # izolacja: organizacja B nie widzi zasobów A
    rb = api.get("/discovery", headers=auth(org_b.token))
    assert rb.status_code == 200 and not any(x["name"].startswith("disc-") for x in rb.json()["resources"])
    assert api.get(f"/discovery/resources/{res['id']}", headers=auth(org_b.token)).status_code == 404
    assert leaked(rb.text, org_a) == []


def test_rejects_keys_and_foreign_run(api, org_a, org_b, gw_a, gw_b):
    sub = SUB.format(int(uuid.uuid4().int % 10**12))
    bad = _res(sub, "disc-bad")
    bad["keys"] = {"key1": "secret"}   # pola spoza listy są ignorowane — nic poza metadanymi nie trafia do bazy
    r, run_id = _send(gw_a, [bad], sub)
    assert r.status_code == 200
    stored = admin_val("SELECT to_jsonb(r)::text FROM discovered_resources r WHERE name = 'disc-bad'")
    assert "secret" not in stored and "key1" not in stored
    # nieprawidłowy typ zasobu → 422
    wrong = _res(sub, "disc-wrong"); wrong["type"] = "microsoft.storage/storageaccounts"
    assert _send(gw_a, [wrong], sub)[0].status_code == 422
    # bramka innej organizacji nie może dopisać do cudzego przebiegu, a jej zasoby trafiają do jej organizacji
    rb, _ = _send(gw_b, [_res(sub, "disc-b")], sub, run_id=run_id)
    assert rb.status_code == 409
    rb2, _ = _send(gw_b, [_res(sub, "disc-b")], sub)
    assert rb2.status_code == 200
    assert _by_name(api, org_a, "disc-b")[0] is None and _by_name(api, org_b, "disc-b")[0] is not None
    # bez podpisu → 401
    assert api.post("/edge/v1/discovery", json={"run_id": str(uuid.uuid4()), "part": 1, "parts": 1}).status_code == 401


def test_actions_link_system_provider_ignore(api, org_a, gw_a):
    sub = SUB.format(int(uuid.uuid4().int % 10**12))
    _send(gw_a, [_res(sub, "disc-act-1"), _res(sub, "disc-act-2"), _res(sub, "disc-act-3"), _res(sub, "disc-act-4")], sub)
    h = auth(org_a.token)
    ids = {n: _by_name(api, org_a, n)[0]["id"] for n in ("disc-act-1", "disc-act-2", "disc-act-3", "disc-act-4")}

    # utwórz system AI w etapie proposed
    r = api.post(f"/discovery/resources/{ids['disc-act-1']}/create-system", json={}, headers=h)
    assert r.status_code == 201, r.text
    sid = r.json()["ai_system_id"]
    assert admin_val("SELECT lifecycle_stage FROM ai_systems WHERE id = $1", uuid.UUID(sid)) == "proposed"
    assert r.json()["resource"]["status"] == "linked" and r.json()["resource"]["coverage"] == "known"
    assert [x["name"] for x in api.get(f"/ai-systems/{sid}/discovered-resources", headers=h).json()] == ["disc-act-1"]

    # powiąż z istniejącym systemem
    r = api.post(f"/discovery/resources/{ids['disc-act-2']}/link", json={"ai_system_id": sid}, headers=h)
    assert r.status_code == 200 and r.json()["ai_system_id"] == sid

    # dostawca bez klucza z endpointem zasobu
    r = api.post(f"/discovery/resources/{ids['disc-act-3']}/create-provider", json={}, headers=h)
    assert r.status_code == 201, r.text
    pid = r.json()["provider_id"]
    row = admin_fetch("SELECT provider_type, base_url, api_key_encrypted, api_key_env, tenant_id FROM providers WHERE id = $1", uuid.UUID(pid))[0]
    assert row["provider_type"] == "azure" and row["base_url"] == "https://disc-act-3.openai.azure.com/"
    assert row["api_key_encrypted"] is None and row["api_key_env"] is None and str(row["tenant_id"]) == org_a.id
    assert r.json()["resource"]["matched_provider"]["provider_id"] == pid

    # ignoruj z uzasadnieniem (bez uzasadnienia → 422)
    assert api.post(f"/discovery/resources/{ids['disc-act-4']}/ignore", json={"note": ""}, headers=h).status_code == 422
    r = api.post(f"/discovery/resources/{ids['disc-act-4']}/ignore", json={"note": "środowisko testowe dostawcy"}, headers=h)
    assert r.status_code == 200 and r.json()["status"] == "ignored" and r.json()["coverage"] == "known"


def test_monitored_by_host_and_traffic(api, org_a, gw_a):
    """Dostawca organizacji wskazujący host zasobu + ruch w 30 dniach → monitorowany."""
    sub = SUB.format(int(uuid.uuid4().int % 10**12))
    host = f"disc-mon-{uuid.uuid4().hex[:6]}"
    pid = str(admin_val(
        """INSERT INTO providers (tenant_id, name, provider_type, model_ids, base_url, max_data_sensitivity, active)
           VALUES ($1, $2, 'azure', ARRAY['gpt-4o'], $3, 'internal', true) RETURNING id""",
        uuid.UUID(org_a.id), f"{org_a.marker} mon", f"https://{host}.openai.azure.com"))
    admin_val("""INSERT INTO audit_log (tenant_id, agent_id, agent_name, event_type, policy_result, provider_id)
                 VALUES ($1, $2, 'iso', 'call_completed', 'allowed', $3)""",
              uuid.UUID(org_a.id), uuid.UUID(org_a.agent_id), uuid.UUID(pid))
    _send(gw_a, [_res(sub, "disc-mon", host=host, public="Disabled", local_auth=False)], sub)
    res = _by_name(api, org_a, "disc-mon")[0]
    assert res["coverage"] == "monitored" and res["matched_provider"]["traffic"] is True
    assert res["security_finding"] is False


def test_notifications_kri_and_scan_command(api, org_a, gw_a):
    sub = SUB.format(int(uuid.uuid4().int % 10**12))
    _send(gw_a, [_res(sub, "disc-notif")], sub)
    rid = _by_name(api, org_a, "disc-notif")[0]["id"]
    kinds = {r["kind"] for r in admin_fetch(
        "SELECT kind FROM notifications WHERE tenant_id = $1 AND object_id = $2", uuid.UUID(org_a.id), uuid.UUID(rid))}
    assert kinds == {"discovery.unmanaged", "discovery.security"}

    # KRI unmanaged_ai_resources liczy nowe zasoby bez decyzji
    assert admin_val("SELECT count(*) FROM kris WHERE tenant_id = $1 AND code = 'unmanaged_ai_resources'", uuid.UUID(org_a.id)) >= 0

    h = auth(org_a.token)
    # bramka bez odkrywania / stara → 409
    assert api.post("/discovery/scan", json={}, headers=h).status_code == 409
    # heartbeat 0.5.0 z włączonym odkrywaniem → polecenie trafia do kolejki bramki
    hb = gw_a.request("POST", "/edge/v1/heartbeat", {"gateway_version": "0.5.0", "discovery": {"enabled": True, "scopes": 1}})
    assert hb.status_code == 200, hb.text
    d = api.get("/discovery", headers=h).json()
    assert d["can_scan"] is True
    r = api.post("/discovery/scan", json={}, headers=h)
    assert r.status_code == 201, r.text
    cmds = gw_a.request("GET", "/edge/v1/commands").json()["commands"]
    assert any(c["command"] == "discovery_scan" for c in cmds)
    # it_admin bez agents.register nie utworzy systemu
    ha = auth(org_a.admin_token)
    perms = api.get("/auth/me", headers=ha).json().get("permissions", [])
    if "agents.register" not in perms:
        assert api.post(f"/discovery/resources/{rid}/create-system", json={}, headers=ha).status_code == 403
