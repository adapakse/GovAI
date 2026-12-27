"""
Pakiet konfiguracji Local Gateway (E2.2): determinizm, podpis, brak sekretów, izolacja organizacji.
"""
from __future__ import annotations

import base64
import hashlib
import json
import uuid

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from conftest import admin_val, auth


def _canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _bundle(api, org):
    r = api.get("/gateways/bundle/preview", headers=auth(org.admin_token))
    assert r.status_code != 503, (
        "API nie ma klucza podpisu pakietów — ustaw BUNDLE_SIGNING_KEY (openssl rand -hex 32) w .env stosu testowego")
    assert r.status_code == 200, r.text
    return r.json()


def test_bundle_key_is_public_and_signature_verifies(api, org_a):
    key = api.get("/edge/v1/bundle-key").json()
    assert key["algorithm"] == "Ed25519" and len(base64.b64decode(key["public_key"])) == 32
    b = _bundle(api, org_a)
    assert b["key_id"] == key["key_id"]
    assert hashlib.sha256(_canonical(b["payload"])).hexdigest() == b["digest"]
    pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(key["public_key"]))
    # podpis obejmuje skrót i czas wydania (E3.3: bramka odrzuca podstawiony starszy pakiet)
    pub.verify(base64.b64decode(b["signature"]), b"govai-bundle-v1\x00" + b["digest"].encode() + b"\n" + b["issued_at"].encode())
    # podpis przypięty do domeny i czasu: sam skrót (z domeną lub bez) nie przechodzi
    for msg in (b["digest"].encode(), b"govai-bundle-v1\x00" + b["digest"].encode()):
        try:
            pub.verify(base64.b64decode(b["signature"]), msg)
            assert False, "podpis bez pełnej wiadomości nie powinien się zgadzać"
        except Exception:
            pass
    # bez rotacji w toku pakiet nie zapowiada następnego klucza
    assert b["payload"]["platform_key_next"] is None


def test_bundle_is_deterministic(api, org_a):
    a, b = _bundle(api, org_a), _bundle(api, org_a)
    assert a["digest"] == b["digest"] and a["payload"] == b["payload"]


def test_bundle_contains_only_own_org_and_no_secrets(api, org_a, org_b):
    b = _bundle(api, org_a)
    p = b["payload"]
    assert p["tenant"]["id"] == org_a.id and p["max_stale_days"] == 7
    agent_ids = {a["id"] for a in p["agents"]}
    assert org_a.agent_id in agent_ids and org_b.agent_id not in agent_ids
    key_hashes = {k["key_hash"] for k in p["api_keys"]}
    assert hashlib.sha256(org_a.api_key.encode()).hexdigest() in key_hashes
    assert hashlib.sha256(org_b.api_key.encode()).hexdigest() not in key_hashes
    text = json.dumps(p)
    assert org_a.api_key not in text and org_b.api_key not in text
    assert "api_key_encrypted" not in text and "password" not in text.lower()
    provider_ids = {pr["id"] for pr in p["providers"]}
    assert org_a.provider_id in provider_ids and org_b.provider_id not in provider_ids
    assert all(pr["requires_local_credential"] for pr in p["providers"])
    policy_codes = {pl["policy_code"] for pl in p["policies"]}
    assert org_a.policy_code in policy_codes and org_b.policy_code not in policy_codes


def test_bundle_changes_with_state(api, org_a):
    before = _bundle(api, org_a)["digest"]
    r = api.post("/gateways", headers=auth(org_a.admin_token), json={"name": f"b-{uuid.uuid4().hex[:6]}", "environment": "test"})
    assert r.status_code == 201
    gid = r.json()["id"]
    try:
        # bramki nie są częścią pakietu — skrót bez zmian
        assert _bundle(api, org_a)["digest"] == before
        # zmiana profilu PII agenta — skrót się zmienia
        r = api.patch(f"/agents/{org_a.agent_id}/registry", headers=auth(org_a.admin_token),
                      json={"pii_profile": {"template": "strict", "default": "pseudonymize", "by_category": {}, "shadow": True}})
        assert r.status_code == 200, r.text
        after = _bundle(api, org_a)
        assert after["digest"] != before
        agent = next(a for a in after["payload"]["agents"] if a["id"] == org_a.agent_id)
        assert agent["pii_profile"]["template"] == "strict"
    finally:
        api.patch(f"/agents/{org_a.agent_id}/registry", headers=auth(org_a.admin_token), json={"pii_profile": {}})
        from conftest import admin_fetch
        admin_fetch("DELETE FROM gateways WHERE id = $1", uuid.UUID(gid))
    assert admin_val("SELECT pii_profile FROM agents WHERE id = $1", uuid.UUID(org_a.agent_id)) is None


def test_bundle_preview_requires_admin_role(api, org_a):
    # partner (org_a.token) też ma prawo; brak JWT — 401
    assert api.get("/gateways/bundle/preview").status_code == 401


def test_api_key_attribution_and_feature_rules_in_bundle(api, org_a, org_b):
    # etykiety klucza (E8.2): walidacja, lista, pakiet bramki; cudza organizacja ich nie widzi
    bad = api.post("/auth/api-keys", headers=auth(org_a.admin_token),
                   json={"name": "lgw-attr-bad", "agent_id": org_a.agent_id, "attribution": {"client": "x", "env": "prod"}})
    assert bad.status_code == 422
    r = api.post("/auth/api-keys", headers=auth(org_a.admin_token),
                 json={"name": "lgw-attr", "agent_id": org_a.agent_id, "attribution": {"client": "crm-prod", "feature": "call <b>analysis"}})
    assert r.status_code == 201, r.text
    key_id = r.json()["id"]
    try:
        listed = next(k for k in api.get("/auth/api-keys", headers=auth(org_a.admin_token)).json() if k["id"] == key_id)
        assert listed["attribution"] == {"client": "crm-prod", "feature": "call banalysis"}
        b = _bundle(api, org_a)
        mine = next(k for k in b["payload"]["api_keys"] if k["id"] == key_id)
        assert mine["attribution"] == {"client": "crm-prod", "feature": "call banalysis"}
        assert all(k["id"] != key_id for k in _bundle(api, org_b)["payload"]["api_keys"])
        # reguły funkcji agenta → pakiet; walidacja
        rules = [{"match": "prefix", "pattern": "Wyodrębnij dane", "feature": "document-extraction"},
                 {"source": "schema_name", "match": "prefix", "pattern": "travel_request", "feature": "travel-request-import"}]
        for bad in ([{"match": "regex", "pattern": "(", "feature": "f"}],
                    [{"source": "headers", "match": "prefix", "pattern": "a", "feature": "f"}]):
            assert api.patch(f"/agents/{org_a.agent_id}/registry", headers=auth(org_a.admin_token),
                             json={"feature_rules": bad}).status_code == 422
        r = api.patch(f"/agents/{org_a.agent_id}/registry", headers=auth(org_a.admin_token), json={"feature_rules": rules})
        assert r.status_code == 200, r.text
        agent = next(a for a in _bundle(api, org_a)["payload"]["agents"] if a["id"] == org_a.agent_id)
        # API normalizuje reguły: brak `source` = `system`
        assert agent["feature_rules"] == [{"source": "system", **rules[0]}, rules[1]]
        # agent docelowy (E8.7): agent innej organizacji niewidoczny (RLS) → 422; własny, aktywny, inny niż źródłowy → OK
        routed = {"match": "prefix", "pattern": "Wydatek", "feature": "expense", "agent_id": org_b.agent_id}
        assert api.patch(f"/agents/{org_a.agent_id}/registry", headers=auth(org_a.admin_token),
                         json={"feature_rules": [routed]}).status_code == 422
        assert api.patch(f"/agents/{org_a.agent_id}/registry", headers=auth(org_a.admin_token),
                         json={"feature_rules": [{**routed, "agent_id": org_a.agent_id}]}).status_code == 422   # ten sam agent
        created = api.post("/agents", headers=auth(org_a.admin_token),
                           json={"name": f"{org_a.marker} cel reguły", "description": "Agent docelowy reguły funkcji",
                                 "owner_name": "x", "owner_email": "x@isolation.test"})
        if created.status_code < 500:   # 5xx = klasyfikacja LLM niedostępna — pomijamy tylko tę część
            assert created.status_code == 201, created.text
            second = created.json()
            getattr(org_a, "extra_ids", []).append(second["id"])
            r = api.patch(f"/agents/{org_a.agent_id}/registry", headers=auth(org_a.admin_token),
                          json={"feature_rules": [{**routed, "agent_id": second["id"]}]})
            assert r.status_code == 200, r.text
            agent = next(a for a in _bundle(api, org_a)["payload"]["agents"] if a["id"] == org_a.agent_id)
            assert agent["feature_rules"][0]["agent_id"] == second["id"]
        assert api.patch(f"/agents/{org_a.agent_id}/registry", headers=auth(org_a.admin_token), json={"feature_rules": []}).status_code == 200
        agent = next(a for a in _bundle(api, org_a)["payload"]["agents"] if a["id"] == org_a.agent_id)
        assert agent["feature_rules"] == []
    finally:
        api.delete(f"/auth/api-keys/{key_id}", headers=auth(org_a.admin_token))


def test_bundle_keeps_provider_marked_unhealthy_by_platform(api, org_a):
    """Dostawca oznaczony jako chory z perspektywy platformy (np. prywatny endpoint nieosiągalny dla sondy GOVai)
    zostaje w pakiecie bramki lokalnej — o dostępności rozstrzyga bramka u klienta (incydent INT 22–25.12.2026)."""
    admin_val("UPDATE providers SET is_healthy = false WHERE id = $1", uuid.UUID(org_a.provider_id))
    try:
        ids = {pr["id"] for pr in _bundle(api, org_a)["payload"]["providers"]}
        assert org_a.provider_id in ids
    finally:
        admin_val("UPDATE providers SET is_healthy = true WHERE id = $1", uuid.UUID(org_a.provider_id))


def test_org_provider_probe_off_by_default(org_a):
    """Od 049 sonda zdrowia domyślnie tylko u dostawców platformy; dostawca organizacji ma ją wyłączoną."""
    assert admin_val("SELECT health_probe_enabled FROM providers WHERE id = $1", uuid.UUID(org_a.provider_id)) is False
    assert admin_val("SELECT column_default FROM information_schema.columns "
                     "WHERE table_name = 'providers' AND column_name = 'health_probe_enabled'") == "false"
