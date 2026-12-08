"""
Ochrona przed wycofaniem używanego agenta (incydent Worktrips 2026-12-07/08): API odmawia wycofania agenta
z aktywnym kluczem API albo wskazanego w regule funkcji innego agenta; POST /agents/{id}/transfer przenosi
klucze, odwołania w regułach i własne reguły na innego agenta tej samej organizacji (nigdy obcej).
"""
from __future__ import annotations

import uuid

import pytest

from conftest import admin_val, auth


def _create_agent(api, org, label: str) -> str:
    r = api.post("/agents", headers=auth(org.admin_token), json={
        "name": f"{org.marker} {label}", "description": "Agent testu ochrony przed wycofaniem",
        "owner_name": "x", "owner_email": "x@isolation.test"})
    if r.status_code >= 500:
        pytest.skip(f"POST /agents → {r.status_code} (klasyfikacja LLM niedostępna?)")
    assert r.status_code == 201, r.text
    org.extra_ids.append(r.json()["id"])
    return r.json()["id"]


def test_retire_guard_and_transfer(api, org_a, org_b):
    h = auth(org_a.admin_token)
    old, new = _create_agent(api, org_a, "guard old"), _create_agent(api, org_a, "guard new")
    key = api.post("/auth/api-keys", headers=h, json={"name": f"{org_a.marker} guard key", "agent_id": old})
    assert key.status_code == 201, key.text
    key_id = key.json()["id"]
    own_rules = [{"match": "prefix", "pattern": "Guard", "feature": "guard-feature"}]
    assert api.patch(f"/agents/{old}/registry", headers=h, json={"feature_rules": own_rules}).status_code == 200
    routing = [{"match": "prefix", "pattern": "Do starego", "feature": "to-old", "agent_id": old}]
    assert api.patch(f"/agents/{org_a.agent_own_model_id}/registry", headers=h, json={"feature_rules": routing}).status_code == 200
    try:
        # wycofanie agenta z kluczem i regułą wskazującą go — odmowa z nazwami powiązań
        r = api.patch(f"/agents/{old}/status", headers=h, json={"status": "retired"})
        assert r.status_code == 409, r.text
        assert "guard key" in r.json()["detail"]
        # zawieszenie (świadome zatrzymanie) nadal dozwolone
        assert api.patch(f"/agents/{old}/status", headers=h, json={"status": "suspended"}).status_code == 200
        assert api.patch(f"/agents/{old}/status", headers=h, json={"status": "active"}).status_code == 200

        # przeniesienie na agenta innej organizacji / na siebie / na nie-UUID — odmowa, nic się nie zmienia
        for target in (org_b.agent_id, old, "nie-uuid"):
            r = api.post(f"/agents/{old}/transfer", headers=h, json={"target_agent_id": target})
            assert r.status_code == 422, (target, r.text)
        assert str(admin_val("SELECT agent_id FROM api_keys WHERE id = $1", uuid.UUID(key_id))) == old
        # organizacja B nie może przenosić agenta A
        r = api.post(f"/agents/{old}/transfer", headers=auth(org_b.admin_token), json={"target_agent_id": org_b.agent_id})
        assert r.status_code == 404

        r = api.post(f"/agents/{old}/transfer", headers=h, json={"target_agent_id": new})
        assert r.status_code == 200, r.text
        assert r.json()["api_keys_moved"] == 1 and r.json()["rule_references_rewritten"] == 1
        assert r.json()["feature_rules_copied"] == 1
        assert str(admin_val("SELECT agent_id FROM api_keys WHERE id = $1", uuid.UUID(key_id))) == new
        assert admin_val("SELECT feature_rules->0->>'agent_id' FROM agents WHERE id = $1",
                         uuid.UUID(org_a.agent_own_model_id)) == new
        assert admin_val("SELECT feature_rules->0->>'feature' FROM agents WHERE id = $1", uuid.UUID(new)) == "guard-feature"

        # teraz wycofanie przechodzi; nowy agent jest chroniony
        assert api.patch(f"/agents/{old}/status", headers=h, json={"status": "retired"}).status_code == 200
        assert api.patch(f"/agents/{new}/status", headers=h, json={"status": "retired"}).status_code == 409
    finally:
        api.delete(f"/auth/api-keys/{key_id}", headers=h)
        api.patch(f"/agents/{org_a.agent_own_model_id}/registry", headers=h, json={"feature_rules": []})
        # sprzątanie: wycofani agenci bez historii są usuwani (inne testy liczą agentów organizacji)
        for a in (old, new):
            api.patch(f"/agents/{a}/status", headers=h, json={"status": "retired"})
            assert api.delete(f"/agents/{a}", headers=h).status_code == 200, a
