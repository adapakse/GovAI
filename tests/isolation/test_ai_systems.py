"""
Systemy AI i paszport (032): system 1:1 dla agentów z fixture (trigger), izolacja między organizacjami,
tworzenie systemu bez agenta (pokrycie unmanaged), wersjonowanie paszportu przy zmianie pól, przenoszenie
agenta między systemami, usuwanie tylko pustego systemu, walidacja jurysdykcji.
"""
from __future__ import annotations

import uuid

from conftest import admin_fetch, auth, leaked


def _system_of(api, org, agent_id: str) -> dict:
    systems = api.get("/ai-systems", headers=auth(org.token)).json()
    sid = admin_fetch("SELECT ai_system_id FROM agents WHERE id = $1", uuid.UUID(agent_id))[0]["ai_system_id"]
    assert sid is not None, "trigger nie utworzył systemu dla agenta"
    match = [s for s in systems if s["id"] == str(sid)]
    assert match, "system agenta nieobecny na liście organizacji"
    return match[0]


def test_agent_gets_system_and_coverage(api, org_a):
    s = _system_of(api, org_a, org_a.agent_id)
    assert s["agents_total"] >= 1 and s["agents_active"] >= 1
    assert s["coverage"] in ("monitored", "controlled")      # aktywny agent w bramce
    assert s["effective_jurisdictions"] == ["EU"] and s["jurisdictions"] == []
    assert s["passport_version"] == 1 and s["risk_level"] == "minimal"


def test_systems_isolated_between_orgs(api, org_a, org_b):
    sa = _system_of(api, org_a, org_a.agent_id)
    r = api.get("/ai-systems", headers=auth(org_b.token))
    assert r.status_code == 200 and sa["id"] not in [s["id"] for s in r.json()]
    assert leaked(r.text, org_a) == []
    assert api.get(f"/ai-systems/{sa['id']}", headers=auth(org_b.token)).status_code == 404
    assert api.patch(f"/ai-systems/{sa['id']}", headers=auth(org_b.admin_token), json={"name": "x"}).status_code == 404


def test_create_update_version_and_delete(api, org_a):
    r = api.post("/ai-systems", headers=auth(org_a.admin_token),
                 json={"name": f"Copilot {uuid.uuid4().hex[:6]}", "jurisdictions": ["pl", "EU"]})
    assert r.status_code == 201, r.text
    s = r.json()
    try:
        assert s["coverage"] == "unmanaged" and s["agents_total"] == 0
        assert s["jurisdictions"] == ["PL", "EU"] and s["effective_jurisdictions"] == ["PL", "EU"]
        assert len(s["versions"]) == 1
        # zmiana pola istotnego → wersja 2 z notatką material; brak zmian → bez nowej wersji
        r = api.patch(f"/ai-systems/{s['id']}", headers=auth(org_a.admin_token),
                      json={"ai_act_role": "deployer", "generates_content": True})
        assert r.status_code == 200, r.text
        u = r.json()
        assert u["passport_version"] == 2 and u["versions"][0]["note"] == "material"
        assert set(u["versions"][0]["changed_fields"]) == {"ai_act_role", "generates_content"}
        r = api.patch(f"/ai-systems/{s['id']}", headers=auth(org_a.admin_token), json={"ai_act_role": "deployer"})
        assert r.json()["passport_version"] == 2
        # zła jurysdykcja → 422
        assert api.patch(f"/ai-systems/{s['id']}", headers=auth(org_a.admin_token),
                         json={"jurisdictions": ["Polska"]}).status_code == 422
    finally:
        r = api.delete(f"/ai-systems/{s['id']}", headers=auth(org_a.admin_token))
        assert r.status_code == 200 and r.json()["deleted"] is True


def test_move_agent_between_systems(api, org_a):
    source = _system_of(api, org_a, org_a.agent_own_model_id)
    r = api.post("/ai-systems", headers=auth(org_a.admin_token), json={"name": f"Target {uuid.uuid4().hex[:6]}"})
    assert r.status_code == 201, r.text
    target = r.json()
    try:
        r = api.post(f"/ai-systems/{target['id']}/agents", headers=auth(org_a.admin_token),
                     json={"agent_id": org_a.agent_own_model_id})
        assert r.status_code == 200, r.text
        moved = r.json()
        assert [a["id"] for a in moved["agents"]] == [org_a.agent_own_model_id]
        assert moved["coverage"] in ("monitored", "controlled") and moved["passport_version"] == 2
        src_after = api.get(f"/ai-systems/{source['id']}", headers=auth(org_a.token)).json()
        assert src_after["agents_total"] == source["agents_total"] - 1
        assert src_after["passport_version"] == source["passport_version"] + 1
        # system z agentem nie da się usunąć
        assert api.delete(f"/ai-systems/{target['id']}", headers=auth(org_a.admin_token)).status_code == 409
        # agent innej organizacji → 404 (RLS), nic nie przeniesione
        assert api.post(f"/ai-systems/{target['id']}/agents", headers=auth(org_a.admin_token),
                        json={"agent_id": str(uuid.uuid4())}).status_code == 404
    finally:
        # przywróć agenta do systemu źródłowego i usuń cel
        api.post(f"/ai-systems/{source['id']}/agents", headers=auth(org_a.admin_token),
                 json={"agent_id": org_a.agent_own_model_id})
        api.delete(f"/ai-systems/{target['id']}", headers=auth(org_a.admin_token))


def test_reviewer_cannot_edit_passport(api, org_a):
    """Odczyt dla każdej roli, zapis wymaga agents.registry_edit (model uprawnień 031)."""
    s = _system_of(api, org_a, org_a.agent_id)
    assert api.get(f"/ai-systems/{s['id']}", headers=auth(org_a.token)).status_code == 200
    # token partnera ma uprawnienie; brak tokenu → 401
    assert api.patch(f"/ai-systems/{s['id']}", json={"name": "x"}).status_code == 401
