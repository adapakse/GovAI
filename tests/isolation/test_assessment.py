"""
Ocena i dowody (037): obowiązki w trzech kolumnach (deklaracja → walidacja z maker–checker), biblioteka dowodów
(upload multipart, limit typu, wersje, recenzja, pobranie), działania naprawcze (zamknięcie z uzasadnieniem, overdue),
rejestr ryzyk (score, akceptacja tylko z risk.accept), izolacja między organizacjami. Organizacja A: profil law_firm
(partner ma komplet uprawnień assess.*, it_admin tylko dowody i działania).
"""
from __future__ import annotations

import io
import uuid

import httpx

from conftest import API_URL, admin_fetch, admin_val, auth, leaked


def _system_id(agent_id: str) -> str:
    return str(admin_fetch("SELECT ai_system_id FROM agents WHERE id = $1", uuid.UUID(agent_id))[0]["ai_system_id"])


def _compliance_user(api, org) -> str:
    """Konto compliance_officer z jawnym hasłem (bez wymuszonej zmiany) — walidator inny niż deklarujący partner."""
    email = f"compl-{uuid.uuid4().hex[:8]}@isolation.test"
    pw = f"Compl-{uuid.uuid4().hex[:10]}!"
    r = api.post("/auth/users", headers=auth(org.admin_token),
                 json={"email": email, "full_name": "Compliance Test", "role": "compliance_officer", "password": pw})
    assert r.status_code in (200, 201), r.text
    r = api.post("/auth/login", json={"email": email, "password": pw})
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def test_obligations_declare_validate_maker_checker(api, org_a):
    sid = _system_id(org_a.agent_id)
    r = api.get(f"/ai-systems/{sid}/obligations", headers=auth(org_a.token))
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["summary"]["total"] == len(data["items"]) > 0
    req = data["items"][0]["requirement_id"]
    try:
        # partner deklaruje
        r = api.put(f"/ai-systems/{sid}/obligations/{req}", headers=auth(org_a.token), json={"status": "partial", "note": "w toku"})
        assert r.status_code == 200, r.text
        item = next(i for i in r.json()["items"] if i["requirement_id"] == req)
        assert item["declared_status"] == "partial" and item["declared_source"] == "system" and item["validation_status"] == "pending"
        # autor nie waliduje sam; odrzucenie bez uzasadnienia → 422; it_admin bez compliance.validate → 403
        assert api.post(f"/ai-systems/{sid}/obligations/{req}/validate", headers=auth(org_a.token),
                        json={"status": "validated"}).status_code == 403
        assert api.post(f"/ai-systems/{sid}/obligations/{req}/validate", headers=auth(org_a.admin_token),
                        json={"status": "validated"}).status_code == 403
        compl = _compliance_user(api, org_a)
        assert api.post(f"/ai-systems/{sid}/obligations/{req}/validate", headers=auth(compl),
                        json={"status": "rejected"}).status_code == 422
        r = api.post(f"/ai-systems/{sid}/obligations/{req}/validate", headers=auth(compl), json={"status": "validated", "note": "ok"})
        assert r.status_code == 200, r.text
        item = next(i for i in r.json()["items"] if i["requirement_id"] == req)
        assert item["validation_status"] == "validated" and item["validated_by_name"] == "Compliance Test"
        # nowa deklaracja cofa walidację
        r = api.put(f"/ai-systems/{sid}/obligations/{req}", headers=auth(org_a.token), json={"status": "yes"})
        item = next(i for i in r.json()["items"] if i["requirement_id"] == req)
        assert item["validation_status"] == "pending"
        # wymaganie spoza katalogu → 404
        assert api.put(f"/ai-systems/{sid}/obligations/{uuid.uuid4()}", headers=auth(org_a.token), json={"status": "yes"}).status_code == 404
    finally:
        admin_fetch("DELETE FROM system_obligations WHERE system_id = $1", uuid.UUID(sid))


def test_evidence_upload_version_review_download_and_isolation(api, org_a, org_b):
    sid = _system_id(org_a.agent_id)
    req = api.get(f"/ai-systems/{sid}/obligations", headers=auth(org_a.token)).json()["items"][0]["requirement_id"]
    # stan początkowy: inne testy (np. incydenty 2a) mogą wcześniej dodać dowody do tego samego systemu
    before_ids = {e["id"] for e in api.get(f"/ai-systems/{sid}/evidence?history=true", headers=auth(org_a.token)).json()}
    before_count = next(i for i in api.get(f"/ai-systems/{sid}/obligations", headers=auth(org_a.token)).json()["items"]
                        if i["requirement_id"] == req)["evidence_count"]
    try:
        files = {"file": ("polityka.pdf", io.BytesIO(b"%PDF-1.4 test"), "application/pdf")}
        data = {"title": "Polityka nadzoru", "kind": "policy", "requirement_ids": req, "valid_until": "2027-06-30"}
        with httpx.Client(base_url=API_URL, timeout=30) as c:
            r = c.post(f"/ai-systems/{sid}/evidence", headers=auth(org_a.admin_token), files=files, data=data)
            assert r.status_code == 201, r.text
            ev = r.json()
            assert ev["version"] == 1 and ev["requirement_ids"] == [req] and ev["sha256"] and ev["review_status"] == "pending"
            # typ niedozwolony → 415
            bad = c.post(f"/ai-systems/{sid}/evidence", headers=auth(org_a.admin_token),
                         files={"file": ("x.exe", io.BytesIO(b"MZ"), "application/x-msdownload")}, data={"title": "x"})
            assert bad.status_code == 415, bad.text
            # nowa wersja przejmuje mapowania, poprzednia superseded
            r = c.post(f"/ai-systems/{sid}/evidence", headers=auth(org_a.admin_token),
                       files={"file": ("polityka-v2.pdf", io.BytesIO(b"%PDF-1.4 v2"), "application/pdf")},
                       data={"title": "Polityka nadzoru", "kind": "policy", "supersedes_id": ev["id"]})
            assert r.status_code == 201, r.text
            ev2 = r.json()
            assert ev2["version"] == 2 and ev2["requirement_ids"] == [req]
            current = api.get(f"/ai-systems/{sid}/evidence", headers=auth(org_a.token)).json()
            assert [e["id"] for e in current if e["id"] not in before_ids] == [ev2["id"]]
            history = api.get(f"/ai-systems/{sid}/evidence?history=true", headers=auth(org_a.token)).json()
            assert {e["status"] for e in history if e["id"] not in before_ids} == {"current", "superseded"}
            # obowiązek widzi dowód
            ob = next(i for i in api.get(f"/ai-systems/{sid}/obligations", headers=auth(org_a.token)).json()["items"] if i["requirement_id"] == req)
            assert ob["evidence_count"] == before_count + 1
            # recenzja: autor (it_admin) nie ma compliance.validate; partner akceptuje
            assert api.post(f"/ai-systems/{sid}/evidence/{ev2['id']}/review", headers=auth(org_a.admin_token), json={"status": "accepted"}).status_code == 403
            r = api.post(f"/ai-systems/{sid}/evidence/{ev2['id']}/review", headers=auth(org_a.token), json={"status": "accepted"})
            assert r.status_code == 200 and r.json()["review_status"] == "accepted"
            # pobranie
            d = c.get(f"/ai-systems/{sid}/evidence/{ev2['id']}/download", headers=auth(org_a.token))
            assert d.status_code == 200 and d.content == b"%PDF-1.4 v2" and "polityka-v2.pdf" in d.headers["content-disposition"]
            # izolacja: organizacja B nie widzi systemu ani dowodu
            assert api.get(f"/ai-systems/{sid}/evidence", headers=auth(org_b.token)).status_code == 404
            assert c.get(f"/ai-systems/{sid}/evidence/{ev2['id']}/download", headers=auth(org_b.token)).status_code == 404
            other = api.get("/assessment/actions", headers=auth(org_b.token))
            assert other.status_code == 200 and leaked(other.text, org_a) == []
            # wycofanie zamiast kasowania; rola aplikacji nie ma DELETE
            r = api.post(f"/ai-systems/{sid}/evidence/{ev2['id']}/withdraw", headers=auth(org_a.admin_token))
            assert r.status_code == 200 and r.json()["status"] == "withdrawn"
            assert admin_val("SELECT has_table_privilege('govai_app', 'evidence', 'DELETE')") is False
    finally:
        admin_fetch("DELETE FROM evidence WHERE system_id = $1", uuid.UUID(sid))


def test_actions_and_risks(api, org_a, org_b):
    sid = _system_id(org_a.agent_id)
    try:
        # ryzyko: partner (risk.assess + risk.accept); it_admin bez risk.assess → 403
        assert api.post(f"/ai-systems/{sid}/risks", headers=auth(org_a.admin_token),
                        json={"title": "x", "likelihood": 1, "impact": 1}).status_code == 403
        r = api.post(f"/ai-systems/{sid}/risks", headers=auth(org_a.token),
                     json={"title": "Dyskryminacja w ocenie", "category": "ethical", "likelihood": 4, "impact": 5})
        assert r.status_code == 201, r.text
        risk = r.json()
        assert risk["score"] == 20 and risk["status"] == "open"
        # akceptacja bez uzasadnienia → 422; z uzasadnieniem → accepted
        assert api.patch(f"/ai-systems/{sid}/risks/{risk['id']}", headers=auth(org_a.token), json={"status": "accepted"}).status_code == 422
        r = api.patch(f"/ai-systems/{sid}/risks/{risk['id']}", headers=auth(org_a.token),
                      json={"status": "accepted", "acceptance_note": "ryzyko akceptowane do czasu wdrożenia FRIA"})
        assert r.status_code == 200 and r.json()["status"] == "accepted" and r.json()["accepted_by_name"]
        # działanie z ryzyka (it_admin ma remediation.manage)
        r = api.post(f"/ai-systems/{sid}/actions", headers=auth(org_a.admin_token),
                     json={"title": "Przeprowadzić FRIA", "severity": "critical", "risk_id": risk["id"], "due_date": "2020-01-01", "source": "risk"})
        assert r.status_code == 201, r.text
        act = r.json()
        assert act["overdue"] is True and act["status"] == "open"
        # zamknięcie bez uzasadnienia → 422; z uzasadnieniem → done
        assert api.patch(f"/ai-systems/{sid}/actions/{act['id']}", headers=auth(org_a.admin_token), json={"status": "done"}).status_code == 422
        r = api.patch(f"/ai-systems/{sid}/actions/{act['id']}", headers=auth(org_a.admin_token),
                      json={"status": "done", "closure_note": "FRIA zatwierdzona 2026-12"})
        assert r.status_code == 200 and r.json()["status"] == "done" and r.json()["closed_by_name"]
        # listy organizacji i izolacja
        mine = api.get("/assessment/risks", headers=auth(org_a.token)).json()
        assert any(x["id"] == risk["id"] for x in mine)
        assert all(x["id"] != risk["id"] for x in api.get("/assessment/risks", headers=auth(org_b.token)).json())
        assert api.patch(f"/ai-systems/{sid}/risks/{risk['id']}", headers=auth(org_b.token), json={"status": "closed"}).status_code == 404
        summary = api.get(f"/ai-systems/{sid}/obligations", headers=auth(org_a.token)).json()["summary"]
        assert summary["risks_open"] >= 1 and summary["risk_max_score"] == 20
    finally:
        admin_fetch("DELETE FROM remediation_actions WHERE system_id = $1", uuid.UUID(sid))
        admin_fetch("DELETE FROM risks WHERE system_id = $1", uuid.UUID(sid))
