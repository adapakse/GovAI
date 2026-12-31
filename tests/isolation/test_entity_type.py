"""
Profil prawny organizacji (055): typ podmiotu, instytucja finansowa, wielkość.

  - organizacja odczytuje i zmienia własny profil (settings.edit), zmiana trafia do historii ustawień i nie dotyka
    drugiej organizacji; wartość spoza słownika = 422; null czyści wartość;
  - super-admin ustawia profil dowolnej organizacji (PATCH /platform/tenants/{id}), wpis w platform_audit_log;
  - reguły applies_when: entity_types, financial_institution, org_sizes — wymaganie „nie dotyczy” znika z listy,
    przy nieustalonym typie/wielkości jest widoczne z flagą org_profile_unknown („może dotyczyć”);
  - literówka w regule wydania = 400 (invalid_org_rule).
Test używa jurysdykcji testowej ZE, żeby nie dotykać wydań EU.
"""
from __future__ import annotations

import uuid

from conftest import admin_fetch, admin_val, auth
from test_catalog import _publish, _release
from test_platform import make_tenant, super_org  # noqa: F401 — fixtures platformy


def _profile(api, token):
    r = api.get("/organization/profile", headers=auth(token))
    assert r.status_code == 200, r.text
    return r.json()


def _reset(org_id):
    admin_fetch("UPDATE tenants SET entity_type = NULL, financial_institution = false, org_size = NULL WHERE id = $1",
                uuid.UUID(org_id))


def _legal(org_id):
    return admin_fetch("SELECT entity_type, financial_institution, org_size FROM tenants WHERE id = $1", uuid.UUID(org_id))


def test_org_edits_own_legal_profile(api, org_a, org_b):
    try:
        p = _profile(api, org_a.admin_token)
        assert p["entity_type"] is None and p["financial_institution"] is False and p["org_size"] is None
        before_b = _legal(org_b.id)

        r = api.patch("/organization/profile", headers=auth(org_a.admin_token),
                      json={"entity_type": "body_governed_by_public_law", "financial_institution": True, "org_size": "sme"})
        assert r.status_code == 200, r.text
        assert r.json()["entity_type"] == "body_governed_by_public_law" and r.json()["financial_institution"] is True
        assert r.json()["org_size"] == "sme"
        # pole pominięte = bez zmian; null = wyczyszczenie
        r = api.patch("/organization/profile", headers=auth(org_a.admin_token), json={"org_size": None})
        assert r.status_code == 200 and r.json()["org_size"] is None and r.json()["entity_type"] == "body_governed_by_public_law"
        # wartości spoza słownika
        assert api.patch("/organization/profile", headers=auth(org_a.admin_token), json={"entity_type": "bank"}).status_code == 422
        assert api.patch("/organization/profile", headers=auth(org_a.admin_token), json={"org_size": "huge"}).status_code == 422
        # bez settings.edit (partner) — 403
        assert api.patch("/organization/profile", headers=auth(org_a.token), json={"entity_type": "private"}).status_code == 403

        # historia ustawień organizacji A, nic w B
        keys = [r["key"] for r in admin_fetch(
            "SELECT key FROM app_settings_audit WHERE tenant_id = $1 AND key LIKE 'organization.%' ORDER BY id", uuid.UUID(org_a.id))]
        assert "organization.entity_type" in keys and "organization.financial_institution" in keys
        assert keys.count("organization.org_size") == 2
        assert admin_val("SELECT count(*) FROM app_settings_audit WHERE tenant_id = $1 AND key LIKE 'organization.%'",
                         uuid.UUID(org_b.id)) == 0
        assert _legal(org_b.id) == before_b
        assert _profile(api, org_b.admin_token)["entity_type"] == before_b[0]["entity_type"]
    finally:
        _reset(org_a.id)


def test_platform_sets_legal_profile(api, super_org, make_tenant, org_a):
    tid = make_tenant()["tenant"]["id"]
    su = super_org.token
    r = api.patch(f"/platform/tenants/{tid}", headers=auth(su),
                  json={"entity_type": "public_authority", "financial_institution": False, "org_size": "large"})
    assert r.status_code == 200, r.text
    assert r.json()["entity_type"] == "public_authority" and r.json()["org_size"] == "large"
    assert api.patch(f"/platform/tenants/{tid}", headers=auth(su), json={"entity_type": None}).json()["entity_type"] is None
    assert api.patch(f"/platform/tenants/{tid}", headers=auth(su), json={"entity_type": "x"}).status_code == 422
    assert api.patch(f"/platform/tenants/{tid}", headers=auth(org_a.admin_token), json={"entity_type": "private"}).status_code == 403
    actions = [r["action"] for r in admin_fetch(
        "SELECT action FROM platform_audit_log WHERE tenant_id = $1 ORDER BY time", uuid.UUID(tid))]
    assert actions.count("tenant.legal_profile") == 2
    listed = next(x for x in api.get("/platform/tenants", headers=auth(su)).json() if x["id"] == tid)
    assert listed["entity_type"] is None and listed["org_size"] == "large" and listed["financial_institution"] is False


def test_applies_when_org_rules(api, super_org, org_a):
    su = super_org.token
    jur = "ZE"
    v = f"t{uuid.uuid4().hex[:6]}"
    k = {n: f"ze.art_{v}_{n}" for n in ("fria", "reg", "fin", "sme", "all")}
    base = {"risk_level": "minimal", "requirement_text": "Treść", "change_kind": "new"}
    rel, _ = _release(api, su, jur, v, [])
    # literówka w regule — odrzucona
    bad = api.post(f"/platform/catalog/releases/{rel['id']}/items", headers=auth(su),
                   json={**base, "article_ref": "Art. X", "requirement_title": "x", "requirement_key": f"ze.bad_{v}",
                         "applies_when": {"entity_types": ["privat"]}})
    assert bad.status_code == 400, bad.text
    for name, rule in (("fria", {"entity_types": ["public_authority", "body_governed_by_public_law", "private_public_service"]}),
                       ("reg", {"entity_types": ["public_authority", "union_body"]}),
                       ("fin", {"financial_institution": True}),
                       ("sme", {"org_sizes": ["sme", "small_mid_cap"]}),
                       ("all", None)):
        r = api.post(f"/platform/catalog/releases/{rel['id']}/items", headers=auth(su),
                     json={**base, "article_ref": f"Art. Z{v}-{name}", "requirement_title": f"Wymaganie {name}",
                           "requirement_key": k[name], "applies_when": rule})
        assert r.status_code == 201, r.text
    api.patch(f"/platform/catalog/releases/{rel['id']}", headers=auth(su), json={"status": "in_review"})
    _publish(api, su, rel["id"])

    prev_jur = admin_val("SELECT jurisdictions FROM tenants WHERE id = $1", uuid.UUID(org_a.id))
    admin_fetch("UPDATE tenants SET jurisdictions = ARRAY['EU','ZE'] WHERE id = $1", uuid.UUID(org_a.id))

    def visible():
        r = api.get("/compliance?risk_level=minimal&active_only=true", headers=auth(org_a.admin_token))
        assert r.status_code == 200, r.text
        return {x["requirement_key"]: x for x in r.json() if (x.get("requirement_key") or "").startswith(f"ze.art_{v}")}

    def set_profile(**body):
        r = api.patch("/organization/profile", headers=auth(org_a.admin_token), json=body)
        assert r.status_code == 200, r.text

    try:
        # profil nieustalony: typ i wielkość „może dotyczyć”, instytucja finansowa = false (nie dotyczy)
        vis = visible()
        assert set(vis) == {k["fria"], k["reg"], k["sme"], k["all"]}
        assert vis[k["fria"]]["org_profile_unknown"] and vis[k["sme"]]["org_profile_unknown"]
        assert not vis[k["all"]]["org_profile_unknown"]

        # bank: prywatny, instytucja finansowa, duży — ani FRIA z art. 27, ani rejestracja z art. 26 ust. 8, ani MŚP
        set_profile(entity_type="private", financial_institution=True, org_size="large")
        vis = visible()
        assert set(vis) == {k["fin"], k["all"]} and not any(x["org_profile_unknown"] for x in vis.values())

        # podmiot prawa publicznego (MŚP): FRIA tak, rejestracja nie
        set_profile(entity_type="body_governed_by_public_law", financial_institution=False, org_size="sme")
        assert set(visible()) == {k["fria"], k["sme"], k["all"]}

        # organ publiczny (small mid-cap): FRIA i rejestracja
        set_profile(entity_type="public_authority", org_size="small_mid_cap")
        assert set(visible()) == {k["fria"], k["reg"], k["sme"], k["all"]}

        # obowiązki systemu: ta sama ocena (flaga „może dotyczyć” po wyczyszczeniu typu)
        set_profile(entity_type=None)
        r = api.post("/ai-systems", headers=auth(org_a.admin_token), json={"name": f"Profil ZE {v}", "jurisdictions": ["ZE"]})
        assert r.status_code == 201, r.text
        sid = r.json()["id"]
        try:
            items = api.get(f"/ai-systems/{sid}/obligations", headers=auth(org_a.admin_token)).json()["items"]
            ours = {i["title"]: i for i in items if i["article_ref"].startswith(f"Art. Z{v}")}
            assert set(ours) == {"Wymaganie fria", "Wymaganie reg", "Wymaganie sme", "Wymaganie all"}
            assert ours["Wymaganie fria"]["org_profile_unknown"] and not ours["Wymaganie sme"]["org_profile_unknown"]
        finally:
            admin_fetch("DELETE FROM ai_systems WHERE id = $1", uuid.UUID(sid))
    finally:
        admin_fetch("UPDATE tenants SET jurisdictions = $2 WHERE id = $1", uuid.UUID(org_a.id), prev_jur)
        _reset(org_a.id)
