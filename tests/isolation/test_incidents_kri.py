"""
Incydenty i KRI (044). Cykl incydentu: create → investigating → contained (zawieszenie agenta) → closed z dowodem;
critical bez dowodu 422; samozamknięcie krytycznego przez właściciela/zgłaszającego 403 do czasu włączenia
allow_self_approval; odwieszenie agenta; eskalacja i powiadomienie dla risk.assess; działanie z incydentu.
KRI: przebieg zadania tła sieje domyślny zestaw, naruszenie przy wymuszonej wartości (actions_overdue po zaległym
działaniu) → breach + powiadomienie + auto-incydent bez duplikatu w drugim przebiegu, acknowledge/resolve.
Izolacja: organizacja B nic nie widzi (404 / pusta lista), it_admin bez kri.manage nie zmienia progów.
"""
from __future__ import annotations

import io
import uuid
from datetime import date, timedelta

from conftest import auth, leaked
from test_platform import super_org  # noqa: F401 — fixture platformy (super-admin)


def _system_id(api, token) -> str:
    systems = api.get("/ai-systems", headers=auth(token)).json()
    assert systems, "organizacja testowa ma system AI z agenta (032)"
    return systems[0]["id"]


def _notifs(api, token, kind):
    return [n for n in api.get("/notifications?limit=200", headers=auth(token)).json()["items"] if n["kind"] == kind]


def _self_approval(api, token, allow: bool):
    r = api.patch("/ai-systems/lifecycle/settings", headers=auth(token), json={"allow_self_approval": allow})
    assert r.status_code == 200, r.text


def test_incident_lifecycle_containment_closure_and_isolation(api, org_a, org_b):
    hp, ha = auth(org_a.token), auth(org_a.admin_token)
    sid = _system_id(api, org_a.token)
    before = len(_notifs(api, org_a.token, "incident.opened"))

    # partner (incidents.manage) zgłasza krytyczny incydent; właścicielem it_admin
    r = api.post("/incidents", headers=hp, json={"title": "Wyciek PII w odpowiedziach asystenta", "severity": "critical", "kind": "pii",
                                                 "system_id": sid, "agent_id": org_a.agent_id, "owner_user_id": org_a.admin_id,
                                                 "impact": "Dane 3 klientów w logach", "affected_count": 3})
    assert r.status_code == 201, r.text
    inc = r.json()
    iid = inc["id"]
    assert inc["number"].startswith("INC-") and inc["status"] == "open" and inc["events"][0]["kind"] == "created"
    assert len(_notifs(api, org_a.token, "incident.opened")) == before + 1      # partner ma compliance.validate
    assert api.post("/incidents", headers=hp, json={"title": "x", "severity": "huge"}).status_code == 422

    # właściciel (it_admin: incidents.manage) prowadzi analizę i opanowuje incydent zawieszając agenta
    assert api.post(f"/incidents/{iid}/transition", headers=ha, json={"status": "investigating"}).status_code == 200
    r = api.post(f"/incidents/{iid}/contain", headers=ha, json={"agent_id": org_a.agent_id, "note": "Zawieszony na czas analizy"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "contained" and r.json()["containment"]["new_status"] == "suspended"
    assert api.get(f"/agents/{org_a.agent_id}", headers=hp).json()["status"] == "suspended"
    assert [e["kind"] for e in r.json()["events"]] == ["created", "status", "contained"]

    # działanie naprawcze z incydentu
    r = api.post(f"/incidents/{iid}/actions", headers=ha, json={"title": "Włączyć maskowanie PII w profilu agenta", "severity": "major",
                                                                 "due_date": (date.today() + timedelta(days=7)).isoformat()})
    assert r.status_code == 201, r.text
    assert r.json()["actions_total"] == 1 and r.json()["actions"][0]["title"].startswith("Włączyć")

    # zamknięcie: it_admin nie ma incidents.close → 403; partner bez dowodu → 422
    assert api.post(f"/incidents/{iid}/transition", headers=ha, json={"status": "closed"}).status_code == 403
    assert api.post(f"/incidents/{iid}/transition", headers=hp, json={"status": "closed", "note": "ok"}).status_code == 422

    files = {"file": ("raport-incydentu.txt", io.BytesIO(b"Raport po incydencie: maskowanie wlaczone, logi wyczyszczone."), "text/plain")}
    r = api.post(f"/ai-systems/{sid}/evidence", headers=ha, files=files, data={"title": "Raport po incydencie", "kind": "test_result"})
    assert r.status_code == 201, r.text
    evidence_id = r.json()["id"]
    assert api.post(f"/incidents/{iid}/transition", headers=hp,
                    json={"status": "closed", "closure_evidence_id": str(uuid.uuid4())}).status_code == 404

    # maker–checker: partner zgłosił incydent, więc nie zamyka krytycznego — dopóki organizacja nie dopuści samoakceptacji
    r = api.post(f"/incidents/{iid}/transition", headers=hp, json={"status": "closed", "closure_evidence_id": evidence_id, "note": "Zamknięte"})
    assert r.status_code == 403, r.text
    _self_approval(api, org_a.admin_token, True)
    try:
        # odwieszenie agenta z incydentu
        r = api.post(f"/incidents/{iid}/release", headers=ha, json={"note": "Maskowanie włączone"})
        assert r.status_code == 200, r.text
        assert api.get(f"/agents/{org_a.agent_id}", headers=hp).json()["status"] == "active"
        r = api.post(f"/incidents/{iid}/transition", headers=hp, json={"status": "closed", "closure_evidence_id": evidence_id, "note": "Zamknięte"})
        assert r.status_code == 200, r.text
        closed = r.json()
        assert closed["status"] == "closed" and closed["closure_evidence_title"] == "Raport po incydencie" and closed["closed_at"]
        assert api.post(f"/incidents/{iid}/transition", headers=hp, json={"status": "investigating"}).status_code == 409
        assert api.patch(f"/incidents/{iid}", headers=hp, json={"title": "zmiana po zamknięciu"}).status_code == 409
    finally:
        _self_approval(api, org_a.admin_token, False)

    # eskalacja drugiego incydentu do CRO → powiadomienie dla risk.assess (partner)
    r = api.post("/incidents", headers=ha, json={"title": "Skok kosztów modelu", "severity": "major", "kind": "cost"})
    assert r.status_code == 201, r.text
    iid2 = r.json()["id"]
    assert r.json()["seq"] == inc["seq"] + 1
    r = api.post(f"/incidents/{iid2}/escalate", headers=ha, json={"to": "cro", "note": "Przekracza budżet kwartału"})
    assert r.status_code == 200 and r.json()["escalated_to"] == "cro"
    assert any(n["object_id"] == iid2 for n in _notifs(api, org_a.token, "incident.escalated"))
    assert api.post(f"/incidents/{iid2}/escalate", headers=ha, json={"to": "board"}).status_code == 422
    r = api.post(f"/incidents/{iid2}/transition", headers=hp, json={"status": "rejected", "note": "Duplikat"})
    assert r.status_code == 200 and r.json()["status"] == "rejected"

    # lista i filtry
    lst = api.get("/incidents", headers=hp).json()
    assert lst["can_manage"] and lst["can_close"]
    assert {i["id"] for i in lst["items"]} >= {iid, iid2}
    assert all(i["status"] in ("open", "investigating", "contained") for i in api.get("/incidents?open=true", headers=hp).json()["items"])
    assert api.get("/incidents", headers=ha).json()["can_close"] is False

    # izolacja: organizacja B nie widzi incydentów A
    hb = auth(org_b.token)
    assert api.get(f"/incidents/{iid}", headers=hb).status_code == 404
    assert api.post(f"/incidents/{iid}/transition", headers=hb, json={"status": "investigating"}).status_code == 404
    assert iid not in {i["id"] for i in api.get("/incidents", headers=hb).json()["items"]}
    assert leaked(api.get("/incidents", headers=hp).text, org_b) == []


def test_kri_defaults_breach_auto_incident_and_triage(api, org_a, org_b, super_org):
    hp, ha, su = auth(org_a.token), auth(org_a.admin_token), auth(super_org.token)
    sid = _system_id(api, org_a.token)

    r = api.post("/platform/kris/run", headers=su)
    assert r.status_code == 200, r.text
    assert r.json()["tenants"] >= 2
    assert api.post("/platform/kris/run", headers=hp).status_code == 403

    kris = api.get("/kris", headers=hp).json()
    assert kris["can_manage"] is True
    by_code = {k["code"]: k for k in kris["items"] if k["is_default"]}
    assert set(by_code) == {"blocked_ratio", "pii_detections", "cost_eur", "error_ratio", "oversight_pending_age_h", "actions_overdue",
                            "evidence_expired", "high_risk_without_validation",
                            "providers_without_failover",            # 045: agenci bez planu awaryjnego
                            "commitments_overdue",                   # 047: zaległe zobowiązania zarządu
                            "tools_unreviewed_write_execute",        # 050: narzędzia agentów bez przeglądu
                            "keys_overdue_rotation",
                            "unmanaged_ai_resources"}             # 052: niezarządzane zasoby AI z odkrywania                 # 051: klucze API do rotacji
    assert all(k["last_status"] in ("ok", "warn", "critical") for k in by_code.values())
    overdue = by_code["actions_overdue"]
    assert overdue["last_status"] == "ok", overdue

    # it_admin czyta (gateways.manage), ale nie zmienia progów (brak kri.manage)
    assert api.get("/kris", headers=ha).json()["can_manage"] is False
    assert api.patch(f"/kris/{overdue['id']}", headers=ha, json={"warn_threshold": 1}).status_code == 403
    assert api.delete(f"/kris/{overdue['id']}", headers=hp).status_code == 409        # domyślnego nie usuwamy

    # zaległe działanie → actions_overdue = 1 ≥ próg krytyczny → naruszenie, powiadomienie, auto-incydent
    r = api.patch(f"/kris/{overdue['id']}", headers=hp, json={"warn_threshold": 1, "critical_threshold": 1, "auto_incident": True})
    assert r.status_code == 200 and r.json()["auto_incident"] is True
    r = api.post(f"/ai-systems/{sid}/actions", headers=ha, json={"title": "Zaległe działanie KRI", "severity": "major",
                                                                  "due_date": (date.today() - timedelta(days=3)).isoformat()})
    assert r.status_code == 201, r.text
    action_id = r.json()["id"] if "id" in r.json() else None
    before_notifs = len(_notifs(api, org_a.token, "kri.breach"))
    incidents_before = [i for i in api.get("/incidents", headers=hp).json()["items"] if i["source"] == "kri_breach"]

    api.post("/platform/kris/run", headers=su)
    breaches = api.get("/kris/breaches?status=open", headers=hp).json()
    mine = [b for b in breaches["items"] if b["kri_id"] == overdue["id"] and b["kind"] == "threshold"]
    assert len(mine) == 1 and mine[0]["level"] == "critical" and mine[0]["peak_value"] >= 1, breaches
    breach = mine[0]
    assert breach["incident_id"], "auto_incident tworzy incydent z naruszenia critical"
    assert len(_notifs(api, org_a.token, "kri.breach")) == before_notifs + 1
    incidents_after = [i for i in api.get("/incidents", headers=hp).json()["items"] if i["source"] == "kri_breach"]
    assert len(incidents_after) == len(incidents_before) + 1
    auto = next(i for i in incidents_after if i["id"] == breach["incident_id"])
    assert auto["severity"] == "critical" and auto["kind"] == "compliance" and auto["source_ref"] == breach["id"]

    # drugi przebieg: trwające naruszenie nie dubluje incydentu ani powiadomienia
    api.post("/platform/kris/run", headers=su)
    assert len([i for i in api.get("/incidents", headers=hp).json()["items"] if i["source"] == "kri_breach"]) == len(incidents_after)
    assert len(_notifs(api, org_a.token, "kri.breach")) == before_notifs + 1
    assert len([b for b in api.get("/kris/breaches?status=open", headers=hp).json()["items"] if b["kri_id"] == overdue["id"]]) == 1

    # triaż: acknowledge → resolve; incydent z naruszenia już istnieje → 409
    r = api.post(f"/kris/breaches/{breach['id']}/acknowledge", headers=hp, json={"note": "Właściciel powiadomiony"})
    assert r.status_code == 200 and r.json()["status"] == "acknowledged"
    assert api.post(f"/kris/breaches/{breach['id']}/incident", headers=hp, json={}).status_code == 409
    r = api.post(f"/kris/breaches/{breach['id']}/resolve", headers=hp, json={"note": "Działanie zamknięte"})
    assert r.status_code == 200 and r.json()["status"] == "resolved" and r.json()["ended_at"]

    hist = api.get(f"/kris/{overdue['id']}/history", headers=hp).json()
    assert len(hist["values"]) >= 3 and hist["values"][-1]["status"] == "critical"
    ov = api.get("/kris/overview", headers=hp).json()
    assert any(k["id"] == overdue["id"] and len(k["trend"]) >= 3 for k in ov["items"])

    # własny KRI dla systemu, potem usunięcie
    r = api.post("/kris", headers=hp, json={"code": "cost_eur", "name": "Koszt systemu testowego", "scope": "system", "scope_id": sid,
                                            "time_window": "7d", "warn_threshold": 10, "critical_threshold": 50})
    assert r.status_code == 201, r.text
    custom = r.json()
    assert custom["scope_name"] and custom["is_default"] is False
    assert api.post("/kris", headers=hp, json={"code": "nope", "name": "x", "warn_threshold": 1}).status_code == 422
    assert api.delete(f"/kris/{custom['id']}", headers=hp).status_code == 204

    # izolacja: organizacja B ma własny zestaw i nie widzi KRI/naruszeń A
    kb = api.get("/kris", headers=auth(org_b.token)).json()["items"]
    assert overdue["id"] not in {k["id"] for k in kb} and len(kb) >= 8
    assert api.get(f"/kris/{overdue['id']}/history", headers=auth(org_b.token)).status_code == 404
    assert api.post(f"/kris/breaches/{breach['id']}/acknowledge", headers=auth(org_b.token), json={}).status_code == 404
    assert leaked(api.get("/kris/breaches?days=365", headers=hp).text, org_b) == []

    # sprzątanie progu, żeby nie zaśmiecać kolejnych przebiegów (działanie zostaje — test_assessment je tworzy podobnie)
    api.patch(f"/kris/{overdue['id']}", headers=hp, json={"warn_threshold": 1, "critical_threshold": 5, "auto_incident": False})
    if action_id:
        api.patch(f"/ai-systems/{sid}/actions/{action_id}", headers=ha, json={"status": "cancelled"})


def test_workspaces_and_snapshots_include_incidents_and_kris(api, org_a):
    hp = auth(org_a.token)
    cro = api.get("/workspace/cro", headers=hp).json()
    assert "incidents" in cro and "kris" in cro and "items" in cro["incidents"] and "breaches_open" in cro["kris"]
    cto = api.get("/workspace/cto", headers=hp).json()
    assert all(i["kind"] in ("security", "availability", "cost", "model_behaviour") for i in cto["incidents"]["items"])
    r = api.post("/workspace/ceo/snapshots", headers=hp, json={"title": "KRI test"})
    assert r.status_code == 201, r.text
    assert "incidents_open" in r.json()["kpis"] and "kri_breaches_open" in r.json()["kpis"]
    assert api.get(f"/workspace/ceo/snapshots/{r.json()['id']}/pdf", headers=hp).content.startswith(b"%PDF")
