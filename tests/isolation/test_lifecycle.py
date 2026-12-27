"""
Cykl życia systemu AI z akceptacjami (034): szablony z profilu, wniosek i bramki, maker–checker, zmiana etapu,
izolacja między organizacjami, egzekwowanie w bramce hostowanej (403 agent_not_approved, klucz pilotażowy),
cofnięcie do oceny po istotnej zmianie paszportu. Organizacja A: profil law_firm (bramka techniczna), bez
egzekwowania do czasu włączenia w teście (przywracane w finally).
"""
from __future__ import annotations

import uuid

from conftest import admin_fetch, auth, leaked
from test_gateway import _call as _gw_call


def _call(gateway, key, agent_id):
    return _gw_call(gateway, key=key, agent_id=agent_id)[0]


def _lifecycle(api, org, system_id: str, token=None) -> dict:
    r = api.get(f"/ai-systems/{system_id}/lifecycle", headers=auth(token or org.token))
    assert r.status_code == 200, r.text
    return r.json()


def _system_id(agent_id: str) -> str:
    return str(admin_fetch("SELECT ai_system_id FROM agents WHERE id = $1", uuid.UUID(agent_id))[0]["ai_system_id"])


def _settings(api, org, **body):
    r = api.patch("/ai-systems/lifecycle/settings", headers=auth(org.admin_token), json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_templates_seeded_from_profile(api, org_a):
    r = api.get("/ai-systems/lifecycle/templates", headers=auth(org_a.token))
    assert r.status_code == 200, r.text
    tpl = {(x["risk_level"], x["target_stage"]): x for x in r.json()}
    assert len(tpl) == 8
    assert [g["gate"] for g in tpl[("high", "production")]["gates"]] == ["technical"]   # law_firm: lekka ścieżka
    assert tpl[("unacceptable", "production")]["blocked"] is True


def test_request_and_approval_flow_with_maker_checker(api, org_a):
    """Partner składa wniosek, nie może sam zatwierdzić; it_admin (lifecycle.approve_technical) zatwierdza → pilot."""
    r = api.post("/ai-systems", headers=auth(org_a.token), json={"name": f"Lifecycle {uuid.uuid4().hex[:6]}"})
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    try:
        assert r.json()["lifecycle_stage"] == "proposed"
        lc = _lifecycle(api, org_a, sid)
        assert lc["can_request"]["pilot"] is True and lc["can_request"]["production"] is False
        r = api.post(f"/ai-systems/{sid}/lifecycle/requests", headers=auth(org_a.token), json={"target_stage": "pilot"})
        assert r.status_code == 201, r.text
        lc = r.json()
        assert lc["stage"] == "assessment" and lc["current"]["status"] == "pending"
        rid = lc["current"]["id"]
        # drugi wniosek równolegle → 409
        assert api.post(f"/ai-systems/{sid}/lifecycle/requests", headers=auth(org_a.token),
                        json={"target_stage": "pilot"}).status_code == 409
        # wnioskodawca (partner) nie zatwierdza własnego wniosku
        r = api.post(f"/ai-systems/{sid}/lifecycle/requests/{rid}/decisions", headers=auth(org_a.token),
                     json={"gate": "technical", "decision": "approve"})
        assert r.status_code == 403, r.text
        assert lc["current"]["self_approval_conflict"] is True
        # odrzucenie bez komentarza → 422; it_admin zatwierdza
        assert api.post(f"/ai-systems/{sid}/lifecycle/requests/{rid}/decisions", headers=auth(org_a.admin_token),
                        json={"gate": "technical", "decision": "reject"}).status_code == 422
        r = api.post(f"/ai-systems/{sid}/lifecycle/requests/{rid}/decisions", headers=auth(org_a.admin_token),
                     json={"gate": "technical", "decision": "approve", "comment": "ok"})
        assert r.status_code == 200, r.text
        lc = r.json()
        assert lc["stage"] == "pilot" and lc["current"] is None and lc["history"][0]["status"] == "approved"
        assert lc["history"][0]["decisions"][0]["decision"] == "approve"
        # z pilota można wnioskować o produkcję; zamknięta bramka → 409
        assert lc["can_request"]["production"] is True
        assert api.post(f"/ai-systems/{sid}/lifecycle/requests/{rid}/decisions", headers=auth(org_a.admin_token),
                        json={"gate": "technical", "decision": "approve"}).status_code == 409
        versions = api.get(f"/ai-systems/{sid}", headers=auth(org_a.token)).json()["versions"]
        assert any("lifecycle_stage" in v["changed_fields"] for v in versions)
    finally:
        admin_fetch("DELETE FROM ai_systems WHERE id = $1", uuid.UUID(sid))


def test_pending_list_and_isolation(api, org_a, org_b):
    r = api.post("/ai-systems", headers=auth(org_a.token), json={"name": f"Pending {uuid.uuid4().hex[:6]}"})
    sid = r.json()["id"]
    try:
        api.post(f"/ai-systems/{sid}/lifecycle/requests", headers=auth(org_a.token), json={"target_stage": "pilot"})
        mine = api.get("/ai-systems/lifecycle/pending", headers=auth(org_a.admin_token)).json()
        item = next(x for x in mine if x["system_id"] == sid)
        assert item["can_decide_gates"] == ["technical"]            # it_admin może; partner-wnioskodawca nie
        own = next(x for x in api.get("/ai-systems/lifecycle/pending", headers=auth(org_a.token)).json() if x["system_id"] == sid)
        assert own["can_decide_gates"] == []
        other = api.get("/ai-systems/lifecycle/pending", headers=auth(org_b.admin_token))
        assert other.status_code == 200 and sid not in other.text and leaked(other.text, org_a) == []
        assert api.get(f"/ai-systems/{sid}/lifecycle", headers=auth(org_b.token)).status_code == 404
        # wycofanie wniosku wraca do zgłoszenia
        lc = api.post(f"/ai-systems/{sid}/lifecycle/cancel", headers=auth(org_a.token)).json()
        assert lc["stage"] == "proposed" and lc["current"] is None
    finally:
        admin_fetch("DELETE FROM ai_systems WHERE id = $1", uuid.UUID(sid))


def test_gateway_enforces_stage_and_pilot_key(api, gateway, org_a):
    """Po włączeniu egzekwowania agent systemu w etapie proposed dostaje 403 agent_not_approved; w pilocie przechodzi
    tylko klucz pilotażowy; po produkcji — każdy klucz. Egzekwowanie wyłączane w finally."""
    sid = _system_id(org_a.agent_id)
    before = admin_fetch("SELECT lifecycle_stage, lifecycle_note FROM ai_systems WHERE id = $1", uuid.UUID(sid))[0]
    pilot_key = None
    try:
        _settings(api, org_a, lifecycle_enforced=True)
        admin_fetch("UPDATE ai_systems SET lifecycle_stage = 'proposed', lifecycle_note = NULL WHERE id = $1", uuid.UUID(sid))
        r = _call(gateway, org_a.api_key, org_a.agent_id)
        assert r.status_code == 403 and "agent_not_approved" in r.text, f"{r.status_code}: {r.text[:200]}"
        # pilot: zwykły klucz nadal odrzucony, klucz pilotażowy przechodzi
        admin_fetch("UPDATE ai_systems SET lifecycle_stage = 'pilot' WHERE id = $1", uuid.UUID(sid))
        r = _call(gateway, org_a.api_key, org_a.agent_id)
        assert r.status_code == 403 and "pilot_key_required" in r.text, f"{r.status_code}: {r.text[:200]}"
        created = api.post("/auth/api-keys", headers=auth(org_a.admin_token),
                           json={"name": "pilot", "agent_id": org_a.agent_id, "pilot": True})
        assert created.status_code in (200, 201), created.text
        pilot_key = created.json()
        r = _call(gateway, pilot_key["key"], org_a.agent_id)
        assert r.status_code not in (401, 403), f"{r.status_code}: {r.text[:200]}"
        # produkcja: zwykły klucz znów działa
        admin_fetch("UPDATE ai_systems SET lifecycle_stage = 'production' WHERE id = $1", uuid.UUID(sid))
        r = _call(gateway, org_a.api_key, org_a.agent_id)
        assert r.status_code not in (401, 403), f"{r.status_code}: {r.text[:200]}"
        # bez egzekwowania etap proposed nie blokuje
        _settings(api, org_a, lifecycle_enforced=False)
        admin_fetch("UPDATE ai_systems SET lifecycle_stage = 'proposed' WHERE id = $1", uuid.UUID(sid))
        r = _call(gateway, org_a.api_key, org_a.agent_id)
        assert r.status_code not in (401, 403), f"{r.status_code}: {r.text[:200]}"
    finally:
        _settings(api, org_a, lifecycle_enforced=False)
        admin_fetch("UPDATE ai_systems SET lifecycle_stage = $2, lifecycle_note = $3 WHERE id = $1",
                    uuid.UUID(sid), before["lifecycle_stage"], before["lifecycle_note"])
        if pilot_key:
            admin_fetch("DELETE FROM api_keys WHERE id = $1", uuid.UUID(pilot_key["id"]))


def test_material_change_returns_to_assessment_when_enforced(api, org_a):
    sid = _system_id(org_a.agent_own_model_id)
    before = admin_fetch("SELECT lifecycle_stage, lifecycle_note, autonomy FROM ai_systems WHERE id = $1", uuid.UUID(sid))[0]
    try:
        _settings(api, org_a, lifecycle_enforced=True)
        admin_fetch("UPDATE ai_systems SET lifecycle_stage = 'production' WHERE id = $1", uuid.UUID(sid))
        r = api.patch(f"/ai-systems/{sid}", headers=auth(org_a.admin_token), json={"autonomy": "act"})
        assert r.status_code == 200, r.text
        assert r.json()["lifecycle_stage"] == "assessment"
        # zmiana nieistotna nie cofa etapu
        admin_fetch("UPDATE ai_systems SET lifecycle_stage = 'production' WHERE id = $1", uuid.UUID(sid))
        r = api.patch(f"/ai-systems/{sid}", headers=auth(org_a.admin_token), json={"description": "opis"})
        assert r.json()["lifecycle_stage"] == "production"
    finally:
        _settings(api, org_a, lifecycle_enforced=False)
        admin_fetch("UPDATE ai_systems SET lifecycle_stage = $2, lifecycle_note = $3, autonomy = $4 WHERE id = $1",
                    uuid.UUID(sid), before["lifecycle_stage"], before["lifecycle_note"], before["autonomy"])
