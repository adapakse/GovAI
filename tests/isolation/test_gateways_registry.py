"""
Rejestr bramek Local Gateway (E2.1): przynależność do organizacji, jednorazowe tokeny,
rejestracja z bramki (bez JWT), izolacja między organizacjami.
"""
from __future__ import annotations

import base64
import os
import uuid

import pytest

from conftest import admin_fetch, admin_val, auth, snapshot


def _pubkey() -> str:
    return base64.b64encode(os.urandom(32)).decode()


def _create(api, org, name):
    r = api.post("/gateways", headers=auth(org.admin_token), json={"name": name, "environment": "test"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "pending" and body["enrollment_token"].startswith("glt_")
    org.extra_ids.append(body["id"])
    return body


@pytest.fixture
def gateway_a(api, org_a):
    body = _create(api, org_a, f"lgw-{uuid.uuid4().hex[:6]}")
    yield body
    admin_fetch("DELETE FROM gateways WHERE id = $1", uuid.UUID(body["id"]))


def test_gateway_belongs_to_creator_and_token_is_hashed(api, org_a, gateway_a):
    assert admin_val("SELECT tenant_id::text FROM gateways WHERE id = $1", uuid.UUID(gateway_a["id"])) == org_a.id
    stored = admin_val("SELECT token_hash FROM gateway_enrollment_tokens WHERE gateway_id = $1",
                       uuid.UUID(gateway_a["id"]))
    assert stored and gateway_a["enrollment_token"] not in stored and len(stored) == 64
    listed = api.get("/gateways", headers=auth(org_a.token)).json()
    assert any(g["id"] == gateway_a["id"] for g in listed)
    assert all("enrollment_token" not in g and "signing_pubkey" not in g for g in listed)


def test_enroll_activates_gateway_and_burns_token(api, org_a, gateway_a):
    payload = {"token": gateway_a["enrollment_token"], "signing_pubkey": _pubkey(),
               "encryption_pubkey": _pubkey(), "deployment_kind": "k8s-helm", "gateway_version": "0.1.0"}
    r = api.post("/edge/v1/enroll", json=payload)
    assert r.status_code == 200, r.text
    assert r.json()["gateway_id"] == gateway_a["id"] and r.json()["tenant_id"] == org_a.id
    row = admin_fetch("SELECT status, signing_pubkey, deployment_kind FROM gateways WHERE id = $1",
                      uuid.UUID(gateway_a["id"]))[0]
    assert row["status"] == "active" and row["signing_pubkey"] == payload["signing_pubkey"]
    # token jednorazowy
    assert api.post("/edge/v1/enroll", json=payload).status_code == 401
    # zarejestrowanej bramce nie wydaje się nowego tokenu
    assert api.post(f"/gateways/{gateway_a['id']}/enrollment-token", headers=auth(org_a.admin_token)).status_code == 409


def test_enroll_rejects_bad_token_and_bad_key(api, gateway_a):
    good = {"signing_pubkey": _pubkey(), "encryption_pubkey": _pubkey()}
    assert api.post("/edge/v1/enroll", json={"token": "glt_" + "x" * 40, **good}).status_code == 401
    assert api.post("/edge/v1/enroll", json={"token": gateway_a["enrollment_token"],
                                             "signing_pubkey": "nie-klucz", "encryption_pubkey": _pubkey()}).status_code == 422
    # odrzucenia nie zużywają tokenu
    assert admin_val("SELECT used_at FROM gateway_enrollment_tokens WHERE gateway_id = $1",
                     uuid.UUID(gateway_a["id"])) is None


def test_renew_token_invalidates_previous(api, org_a, gateway_a):
    r = api.post(f"/gateways/{gateway_a['id']}/enrollment-token", headers=auth(org_a.admin_token))
    assert r.status_code == 201, r.text
    old = {"token": gateway_a["enrollment_token"], "signing_pubkey": _pubkey(), "encryption_pubkey": _pubkey()}
    assert api.post("/edge/v1/enroll", json=old).status_code == 401
    new = {**old, "token": r.json()["enrollment_token"]}
    assert api.post("/edge/v1/enroll", json=new).status_code == 200


def test_revoke_blocks_enrollment(api, org_a, gateway_a):
    r = api.post(f"/gateways/{gateway_a['id']}/revoke", headers=auth(org_a.admin_token))
    assert r.status_code == 200 and r.json()["status"] == "revoked"
    payload = {"token": gateway_a["enrollment_token"], "signing_pubkey": _pubkey(), "encryption_pubkey": _pubkey()}
    assert api.post("/edge/v1/enroll", json=payload).status_code == 401
    assert api.post(f"/gateways/{gateway_a['id']}/revoke", headers=auth(org_a.admin_token)).status_code == 409


def test_duplicate_name_in_same_org_is_409_but_ok_across_orgs(api, org_a, org_b, gateway_a):
    r = api.post("/gateways", headers=auth(org_a.admin_token), json={"name": gateway_a["name"], "environment": "test"})
    assert r.status_code == 409, r.text
    r = api.post("/gateways", headers=auth(org_b.admin_token), json={"name": gateway_a["name"], "environment": "test"})
    assert r.status_code == 201, r.text
    admin_fetch("DELETE FROM gateways WHERE id = $1", uuid.UUID(r.json()["id"]))


@pytest.mark.parametrize("method,path", [("POST", "/gateways/{id}/enrollment-token"), ("POST", "/gateways/{id}/revoke")])
def test_other_org_cannot_touch_gateway(api, org_a, org_b, gateway_a, method, path):
    before = snapshot(org_a.id)
    r = api.request(method, path.format(id=gateway_a["id"]), headers=auth(org_b.admin_token))
    assert r.status_code in (403, 404), r.text
    assert gateway_a["id"] not in [g["id"] for g in api.get("/gateways", headers=auth(org_b.token)).json()]
    assert snapshot(org_a.id) == before

