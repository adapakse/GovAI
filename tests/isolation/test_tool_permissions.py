"""
Uprawnienia narzędzi agenta (050): domyślny tryb monitor (zgodność wsteczna), zmiany wyłącznie przez wnioski
z akceptacją innej osoby (maker–checker), migawka polityki dla bramki, ruch przez bramkę w trybie monitor
(oznaczenie bez zmian) i enforce (usunięcie narzędzia, wymuszone usunięte → 403), narzędzia obserwowane,
widok zbiorczy, izolacja organizacji.
"""
from __future__ import annotations

import json
import uuid

from conftest import admin_fetch, admin_val, auth, leaked, wait_for

TOOLS = [{"type": "function", "function": {"name": n, "parameters": {"type": "object", "properties": {}}}}
         for n in ("read_crm", "send_email")]


def _audit_meta(task_id: str) -> dict:
    rows = wait_for("SELECT event_type, metadata FROM audit_log WHERE task_id = $1 ORDER BY time DESC", task_id, timeout=10)
    assert rows, "brak wpisu audytu"
    meta = rows[0]["metadata"]
    return {"event_type": rows[0]["event_type"], **(json.loads(meta) if isinstance(meta, str) else meta or {})}


def _call(gateway, org, body: dict):
    task = f"iso-tools-{uuid.uuid4().hex}"
    r = gateway.post("/v1/chat/completions", headers={"X-API-Key": org.api_key, "X-Agent-ID": org.agent_id, "X-Task-ID": task},
                     json={"max_tokens": 8, "messages": [{"role": "user", "content": "Przygotuj odpowiedź"}], **body})
    return r, task


def _request(api, org, token, **body):
    return api.post(f"/agents/{org.agent_id}/tools/changes", json=body, headers=auth(token))


def _approve(api, change_id, token):
    return api.post(f"/tools/changes/{change_id}/approve", json={"note": "ok"}, headers=auth(token))


def test_default_mode_monitor_for_existing_and_new_agents(api, org_a):
    assert admin_val("SELECT tool_policy_mode FROM agents WHERE id = $1", uuid.UUID(org_a.agent_id)) == "monitor"
    assert admin_val("SELECT column_default FROM information_schema.columns WHERE table_name = 'agents' "
                     "AND column_name = 'tool_policy_mode'").startswith("'monitor'")
    r = api.get(f"/agents/{org_a.agent_id}/tools", headers=auth(org_a.token))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["mode"] == "monitor" and body["default"] == "allow" and body["lgw_min_version"] == "0.4.0"
    assert body["can_manage"] is True and body["can_approve"] is True


def test_change_request_maker_checker_and_snapshot(api, org_a):
    r = _request(api, org_a, org_a.token, set=[{"tool_name": "read_crm", "access": "read", "decision": "allow"},
                                              {"tool_name": "send_email", "access": "write", "decision": "deny", "note": "tylko szkic"}],
                 note="polityka startowa")
    assert r.status_code == 201, r.text
    change = r.json()
    assert change["status"] == "pending" and change["requested_by_name"]
    # przed akceptacją nic się nie zmienia
    assert admin_val("SELECT tool_rules::text FROM agents WHERE id = $1", uuid.UUID(org_a.agent_id)) == "{}"
    # autor nie zatwierdza własnego wniosku (organizacja nie-demo)
    assert _approve(api, change["id"], org_a.token).status_code == 403
    r = _approve(api, change["id"], org_a.admin_token)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "approved" and r.json()["decided_by_name"]
    rules = json.loads(admin_val("SELECT tool_rules::text FROM agents WHERE id = $1", uuid.UUID(org_a.agent_id)))
    assert rules["send_email"] == {"access": "write", "decision": "deny"} and rules["read_crm"]["decision"] == "allow"
    tools = api.get(f"/agents/{org_a.agent_id}/tools", headers=auth(org_a.token)).json()
    assert {p["tool_name"] for p in tools["policies"]} >= {"read_crm", "send_email"}
    assert tools["history"][0]["id"] == change["id"] and tools["pending"] == []
    # drugi raz nie da się zatwierdzić; pusty wniosek → 422; duplikat → 422
    assert _approve(api, change["id"], org_a.admin_token).status_code == 409
    assert _request(api, org_a, org_a.token).status_code == 422
    assert _request(api, org_a, org_a.token, set=[{"tool_name": "x", "access": "read", "decision": "allow"},
                                                  {"tool_name": "x", "access": "write", "decision": "deny"}]).status_code == 422
    # wycofanie tylko przez autora; odrzucenie przez zatwierdzającego
    c2 = _request(api, org_a, org_a.token, mode="enforce").json()
    assert api.post(f"/tools/changes/{c2['id']}/cancel", headers=auth(org_a.admin_token)).status_code == 403
    r = api.post(f"/tools/changes/{c2['id']}/reject", json={"note": "najpierw obserwacja"}, headers=auth(org_a.admin_token))
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    assert admin_val("SELECT tool_policy_mode FROM agents WHERE id = $1", uuid.UUID(org_a.agent_id)) == "monitor"


def test_gateway_monitor_marks_and_enforce_removes(api, gateway, org_a):
    # polityka z poprzedniego testu może nie istnieć przy pojedynczym uruchomieniu — zapewniamy ją wnioskiem
    c = _request(api, org_a, org_a.token, set=[{"tool_name": "read_crm", "access": "read", "decision": "allow"},
                                               {"tool_name": "send_email", "access": "write", "decision": "deny"}]).json()
    if c.get("id"):
        _approve(api, c["id"], org_a.admin_token)

    # monitor: narzędzie zostaje w żądaniu, w audycie „byłoby zablokowane”
    r, task = _call(gateway, org_a, {"tools": TOOLS})
    assert "x-govai-tools-removed" not in r.headers
    meta = _audit_meta(task)
    assert meta["tool_policy"]["mode"] == "monitor" and meta["tool_policy"]["would_block"] == ["send_email"]
    assert meta["tool_policy"]["observed"] is True

    # enforce (przez wniosek)
    c = _request(api, org_a, org_a.token, mode="enforce").json()
    assert _approve(api, c["id"], org_a.admin_token).status_code == 200
    r, task = _call(gateway, org_a, {"tools": TOOLS})
    meta = _audit_meta(task)
    assert meta["tool_policy"]["mode"] == "enforce" and meta["tool_policy"]["removed"] == ["send_email"]
    if r.status_code == 200:
        assert r.headers["x-govai-tools-removed"] == "send_email"

    # tool_choice wymuszający usunięte narzędzie → 403 tool_not_allowed, wpis blokady
    r, task = _call(gateway, org_a, {"tools": TOOLS, "tool_choice": {"type": "function", "function": {"name": "send_email"}}})
    assert r.status_code == 403 and r.json()["error"]["code"] == "tool_not_allowed"
    rows = wait_for("SELECT event_type, policy_result::text AS pr FROM audit_log WHERE task_id = $1", task)
    assert rows[0]["event_type"] == "tool_not_allowed" and rows[0]["pr"] == "blocked"

    # narzędzia obserwowane z ruchu i „byłoby zablokowane”
    obs = api.get(f"/agents/{org_a.agent_id}/tools/observed", headers=auth(org_a.token)).json()
    names = {t["tool_name"]: t for t in obs["tools"]}
    assert names["send_email"]["declared"] >= 2 and names["send_email"]["in_policy"] is True
    kinds = {(w["tool_name"], w["kind"]) for w in obs["would_block"]}
    assert ("send_email", "would_block") in kinds and ("send_email", "removed") in kinds

    # powrót do monitor — żeby inne testy ruchu tej organizacji działały jak dotąd
    c = _request(api, org_a, org_a.token, mode="monitor").json()
    assert _approve(api, c["id"], org_a.admin_token).status_code == 200


def test_overview_and_isolation(api, org_a, org_b):
    ov = api.get("/tools/overview", headers=auth(org_a.token))
    assert ov.status_code == 200, ov.text
    body = ov.json()
    assert sum(body["by_mode"].values()) >= 1 and any(a["id"] == org_a.agent_id for a in body["agents"])
    assert leaked(ov.text, org_b) == []
    # B nie widzi agenta ani wniosków A
    assert api.get(f"/agents/{org_a.agent_id}/tools", headers=auth(org_b.token)).status_code == 404
    assert api.get(f"/agents/{org_a.agent_id}/tools/observed", headers=auth(org_b.token)).status_code == 404
    c = _request(api, org_a, org_a.token, set=[{"tool_name": "iso_probe", "access": "read", "decision": "allow"}]).json()
    assert api.post(f"/tools/changes/{c['id']}/approve", json={}, headers=auth(org_b.admin_token)).status_code == 404
    assert api.post(f"/agents/{org_a.agent_id}/tools/changes", json={"mode": "enforce"},
                    headers=auth(org_b.token)).status_code == 404
    api.post(f"/tools/changes/{c['id']}/cancel", headers=auth(org_a.token))
    assert not admin_fetch("SELECT 1 FROM tool_policy_changes WHERE tenant_id = $1 AND agent_id = $2",
                           uuid.UUID(org_b.id), uuid.UUID(org_a.agent_id))
