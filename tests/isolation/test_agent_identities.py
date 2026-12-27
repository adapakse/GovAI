"""
Tożsamości agentów (051): efektywne uprawnienia i ustalenia najmniejszych uprawnień, rozszerzenie dostępu agenta
produkcyjnego przez wniosek (maker–checker), zawężenie natychmiast, rotacja klucza z okresem nakładania
(bramka: credential_rotated), klucz czekający na akceptację (credential_pending_approval), poświadczenie w audycie,
historia dostępu, KRI i przypomnienie o rotacji, izolacja organizacji.
"""
from __future__ import annotations

import uuid
from contextlib import contextmanager

import pytest

from conftest import admin_val, auth, leaked, wait_for
from test_platform import super_org  # noqa: F401 — fixture super-admina (z MFA)


@pytest.fixture(scope="module", autouse=True)
def _lifecycle_enforced(org_a):
    """access.require_approval = production (domyślne) działa w organizacjach egzekwujących cykl życia — włączamy je
    organizacji A na czas modułu (agent fixture'u jest w produkcji, więc ruch przez bramkę działa jak dotąd)."""
    prev = admin_val("SELECT lifecycle_enforced FROM tenants WHERE id = $1", uuid.UUID(org_a.id))
    admin_val("UPDATE tenants SET lifecycle_enforced = true WHERE id = $1", uuid.UUID(org_a.id))
    yield
    admin_val("UPDATE tenants SET lifecycle_enforced = $2 WHERE id = $1", uuid.UUID(org_a.id), prev)


@contextmanager
def stage(org, value: str):
    """Etap systemu AI agenta organizacji (production wymaga akceptacji rozszerzeń) — przywracany po teście."""
    sid = admin_val("SELECT ai_system_id FROM agents WHERE id = $1", uuid.UUID(org.agent_id))
    prev = admin_val("SELECT lifecycle_stage FROM ai_systems WHERE id = $1", sid)
    admin_val("UPDATE ai_systems SET lifecycle_stage = $2 WHERE id = $1", sid, value)
    try:
        yield
    finally:
        admin_val("UPDATE ai_systems SET lifecycle_stage = $2 WHERE id = $1", sid, prev)


def production(org):
    return stage(org, "production")


def _call(gateway, key: str, agent_id: str):
    task = f"iso-ident-{uuid.uuid4().hex}"
    r = gateway.post("/v1/chat/completions", headers={"X-API-Key": key, "X-Agent-ID": agent_id, "X-Task-ID": task},
                     json={"max_tokens": 8, "messages": [{"role": "user", "content": "Dzień dobry"}]})
    return r, task


def test_access_structure_and_least_privilege_findings(api, org_a, org_b):
    h = auth(org_a.token)
    with stage(org_a, "assessment"):
        _access_findings(api, org_a, org_b, h)


def _access_findings(api, org_a, org_b, h):
    # klucz bez agenta (wspólny dla wszystkich agentów) i klucz agenta bez daty wygaśnięcia, nieużywany
    shared = api.post("/auth/api-keys", json={"name": f"{org_a.marker} wspólny"}, headers=h).json()
    own = api.post("/auth/api-keys", json={"name": f"{org_a.marker} agent", "agent_id": org_a.agent_id, "environment": "test"},
                   headers=h).json()
    assert not own.get("pending_approval")
    try:
        r = api.get(f"/agents/{org_a.agent_id}/access", headers=h)
        assert r.status_code == 200, r.text
        a = r.json()
        assert a["agent"]["id"] == org_a.agent_id
        assert {"models", "providers", "data", "tools", "budget", "credentials", "shared_keys", "findings"} <= set(a)
        assert a["tools"]["mode"] == "monitor" and a["requires_approval"] is False
        cred = next(c for c in a["credentials"] if c["id"] == own["id"])
        assert cred["type"] == "api_key" and cred["status"] == "active" and cred["environment"] == "test"
        assert cred["owner_user_id"] and "key" not in cred and "key_hash" not in cred
        codes = {(f["code"], f["params"].get("key_id")) for f in a["findings"]}
        assert ("key_no_expiry", own["id"]) in codes and ("key_unused", own["id"]) in codes
        assert ("key_shared_all_agents", shared["id"]) in codes
        assert org_a.api_key not in r.text and leaked(r.text, org_b) == []
        # widok zbiorczy CTO
        ov = api.get("/access/overview", headers=h).json()
        assert any(x["id"] == org_a.agent_id for x in ov["agents"]) and any(k["id"] == shared["id"] for k in ov["shared_keys"])
    finally:
        api.delete(f"/auth/api-keys/{shared['id']}", headers=h)
        api.delete(f"/auth/api-keys/{own['id']}", headers=h)


def test_production_key_requires_approval_and_gateway_codes(api, gateway, org_a):
    h, ha = auth(org_a.token), auth(org_a.admin_token)
    with production(org_a):
        r = api.post("/auth/api-keys", json={"name": f"{org_a.marker} prod", "agent_id": org_a.agent_id, "environment": "prod"}, headers=h)
        assert r.status_code == 201, r.text
        k = r.json()
        assert k["pending_approval"] is True and k["key"].startswith("gai_")
        # przed akceptacją bramka odrzuca z czytelnym kodem
        resp, _ = _call(gateway, k["key"], org_a.agent_id)
        assert resp.status_code == 401 and resp.json()["error"]["code"] == "credential_pending_approval"
        # autor nie zatwierdza; inna osoba tak
        assert api.post(f"/access/requests/{k['request_id']}/approve", json={}, headers=h).status_code == 403
        r = api.post(f"/access/requests/{k['request_id']}/approve", json={"note": "ok"}, headers=ha)
        assert r.status_code == 200 and r.json()["status"] == "approved"
        resp, task = _call(gateway, k["key"], org_a.agent_id)
        assert resp.status_code != 401, resp.text           # klucz przyjęty (odpowiedź modelu zależy od dostawcy testowego)
        # poświadczenie w audycie (id klucza, nie sekret) i filtr audytu po poświadczeniu
        rows = wait_for("SELECT metadata -> 'attribution' ->> 'api_key_id' AS kid FROM audit_log WHERE task_id = $1", task, timeout=10)
        assert rows and rows[0]["kid"] == k["id"]
        audit = api.get("/audit", params={"credential_id": k["id"], "days": 1}, headers=h).json()
        assert audit and all(e["agent_id"] == org_a.agent_id for e in audit)
        # rotacja: nowy klucz od razu, stary działa w okresie nakładania, potem 401 credential_rotated
        r = api.post(f"/auth/api-keys/{k['id']}/rotate", headers=h)
        assert r.status_code == 201, r.text
        new = r.json()
        assert new["key"] != k["key"] and new["old_key_id"] == k["id"]
        assert _call(gateway, k["key"], org_a.agent_id)[0].status_code != 401
        assert _call(gateway, new["key"], org_a.agent_id)[0].status_code != 401
        admin_val("UPDATE api_keys SET expires_at = NOW() - interval '1 second' WHERE id = $1", uuid.UUID(k["id"]))
        resp, _ = _call(gateway, k["key"], org_a.agent_id)
        assert resp.status_code == 401 and resp.json()["error"]["code"] == "credential_rotated"
        # zawężenie natychmiast: unieważnienie nowego klucza → ogólne invalid_api_key
        assert api.delete(f"/auth/api-keys/{new['id']}", headers=h).status_code == 200
        resp, _ = _call(gateway, new["key"], org_a.agent_id)
        assert resp.status_code == 401 and resp.json()["error"]["code"] == "invalid_api_key"
        # historia dostępu łączy dziennik dostępu i wnioski
        hist = api.get(f"/agents/{org_a.agent_id}/access/history", headers=h).json()
        kinds = {x["kind"] for x in hist}
        assert {"key_pending", "request_approved", "key_rotated", "key_revoked"} <= kinds
        act = api.get(f"/agents/{org_a.agent_id}/access/activity", headers=h).json()
        assert any(x["api_key_id"] == k["id"] and x["calls"] >= 1 for x in act)


def test_model_expansion_request_and_immediate_narrowing(api, org_a):
    h, ha = auth(org_a.token), auth(org_a.admin_token)
    before = admin_val("SELECT allowed_models FROM agents WHERE id = $1", uuid.UUID(org_a.agent_id)) or []
    default = admin_val("SELECT model_id FROM agents WHERE id = $1", uuid.UUID(org_a.agent_id))
    try:
        with production(org_a):
            r = api.patch(f"/agents/{org_a.agent_id}/registry", json={"allowed_models": list(before) + ["iso-new-model"]}, headers=h)
            assert r.status_code == 200, r.text
            reqs = r.json()["pending_access_requests"]
            assert len(reqs) == 1
            assert "iso-new-model" not in (admin_val("SELECT allowed_models FROM agents WHERE id = $1", uuid.UUID(org_a.agent_id)) or [])
            assert api.post(f"/access/requests/{reqs[0]}/approve", json={}, headers=ha).status_code == 200
            assert "iso-new-model" in admin_val("SELECT allowed_models FROM agents WHERE id = $1", uuid.UUID(org_a.agent_id))
            # zawężenie (usunięcie modelu) — od razu, bez wniosku
            r = api.patch(f"/agents/{org_a.agent_id}/registry", json={"allowed_models": [m for m in before if m != "iso-new-model"] or [default]},
                          headers=h)
            assert r.status_code == 200 and not r.json().get("pending_access_requests")
            assert "iso-new-model" not in (admin_val("SELECT allowed_models FROM agents WHERE id = $1", uuid.UUID(org_a.agent_id)) or [])
        # poza produkcją rozszerzenie działa od razu (domyślne access.require_approval = production)
        with stage(org_a, "pilot"):
            r = api.patch(f"/agents/{org_a.agent_id}/registry", json={"allowed_models": list(before) + ["iso-dev-model"]}, headers=h)
            assert r.status_code == 200 and not r.json().get("pending_access_requests")
            assert "iso-dev-model" in admin_val("SELECT allowed_models FROM agents WHERE id = $1", uuid.UUID(org_a.agent_id))
    finally:
        admin_val("UPDATE agents SET allowed_models = $2 WHERE id = $1", uuid.UUID(org_a.agent_id), list(before))


def test_credentials_registry_rotation_kri_and_isolation(api, org_a, org_b, super_org):
    h = auth(org_a.token)
    r = api.post(f"/agents/{org_a.agent_id}/credentials",
                 json={"kind": "workload_identity", "name": "Entra WI", "issuer": "https://login.microsoftonline.com/x/v2.0",
                       "subject": "app-123", "audience": "api://govai", "environment": "prod"}, headers=h)
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    assert api.post(f"/agents/{org_a.agent_id}/credentials", json={"kind": "client_certificate", "name": "c", "cert_thumbprint": "zz"},
                    headers=h).status_code == 422
    a = api.get(f"/agents/{org_a.agent_id}/access", headers=h).json()
    wi = next(c for c in a["credentials"] if c["id"] == cid)
    assert wi["type"] == "workload_identity" and wi["verified_by_gateway"] is False
    assert api.post(f"/agents/{org_a.agent_id}/credentials/{cid}/revoke", headers=h).status_code == 200
    # izolacja: organizacja B nie widzi agenta, poświadczeń ani kluczy A
    hb = auth(org_b.token)
    assert api.get(f"/agents/{org_a.agent_id}/access", headers=hb).status_code == 404
    assert api.post(f"/agents/{org_a.agent_id}/credentials/{cid}/revoke", headers=hb).status_code == 404
    assert api.post(f"/auth/api-keys/{org_a.api_key_id}/rotate", headers=hb).status_code == 404
    # KRI rotacji i przypomnienie dla właściciela technicznego (klucz „starszy” przez SQL)
    k = api.post("/auth/api-keys", json={"name": f"{org_a.marker} stary"}, headers=h).json()
    assert not k.get("pending_approval")
    try:
        admin_val("UPDATE api_keys SET created_at = NOW() - interval '400 days' WHERE id = $1", uuid.UUID(k["id"]))
        r = api.post("/platform/kris/run", headers=auth(super_org.token))
        assert r.status_code == 200, r.text
        assert admin_val("SELECT count(*) FROM kris WHERE tenant_id = $1 AND code = 'keys_overdue_rotation'", uuid.UUID(org_a.id)) == 1
        val = admin_val("""SELECT v.value FROM kri_values v JOIN kris k ON k.id = v.kri_id
                            WHERE k.tenant_id = $1 AND k.code = 'keys_overdue_rotation' ORDER BY v.computed_at DESC LIMIT 1""",
                        uuid.UUID(org_a.id))
        assert val is not None and float(val) >= 1
        notes = api.get("/notifications", headers=h).json()["items"]
        assert any(n["kind"] == "access.key_rotation" and n["object_id"] == k["id"] for n in notes)
    finally:
        api.delete(f"/auth/api-keys/{k['id']}", headers=h)
