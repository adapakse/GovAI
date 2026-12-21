"""
Widoki ról (038): dostęp z uprawnień (partner widzi wszystko, it_admin tylko CTO, nieznany widok 404), dane widoku
liczone wyłącznie w organizacji użytkownika; /auth/me zwraca role i dostępne widoki. Demo banku: zmiana profilu
organizacji na bank przebudowuje szablony bramek; posiew przez super-admina tworzy 5 systemów, konta ról bankowych,
deklaracje, dowody, działania, ryzyka i wniosek; reset usuwa to, co posiał.
"""
from __future__ import annotations

import uuid

from conftest import admin_val, auth, leaked
from test_platform import make_tenant, super_org  # noqa: F401 — fixtures platformy (super-admin, fabryka organizacji)


def test_me_exposes_roles_and_workspaces(api, org_a):
    me = api.get("/auth/me", headers=auth(org_a.token)).json()
    assert me["roles"] == ["partner"]
    assert me["workspaces"] == ["cro", "compliance", "cto", "ceo"]          # partner kancelarii: komplet poza radą
    me_admin = api.get("/auth/me", headers=auth(org_a.admin_token)).json()
    assert me_admin["roles"] == ["it_admin"] and me_admin["workspaces"] == ["cto"]
    assert api.get("/workspace", headers=auth(org_a.admin_token)).json() == {"available": ["cto"]}


def test_workspace_access_and_isolation(api, org_a, org_b):
    for kind in ("cro", "compliance", "cto", "ceo"):
        r = api.get(f"/workspace/{kind}", headers=auth(org_a.token))
        assert r.status_code == 200, (kind, r.text)
        assert r.json()["kind"] == kind and r.json()["systems"]["total"] >= 1
        assert leaked(r.text, org_b) == []
    assert api.get("/workspace/board", headers=auth(org_a.token)).status_code == 403
    assert api.get("/workspace/cro", headers=auth(org_a.admin_token)).status_code == 403
    assert api.get("/workspace/nope", headers=auth(org_a.token)).status_code == 404
    cto = api.get("/workspace/cto", headers=auth(org_a.admin_token)).json()
    assert "gateway" in cto and "approvals" in cto and "risks" not in cto


def test_profile_change_reseeds_templates_and_bank_demo_seed_reset(api, org_a, super_org, make_tenant):
    """Super-admin zakłada organizację (law_firm), przestawia profil na bank + demo, sieje i resetuje zestaw banku."""
    su = super_org.token
    tid = make_tenant()["tenant"]["id"]
    assert admin_val("SELECT COUNT(*) FROM approval_templates WHERE tenant_id = $1 AND gates::text LIKE '%production%'", uuid.UUID(tid)) == 0
    # bez is_demo/bank → 409
    assert api.post(f"/platform/tenants/{tid}/demo/bank", headers=auth(su)).status_code == 409
    r = api.patch(f"/platform/tenants/{tid}", headers=auth(su), json={"profile": "bank", "is_demo": True})
    assert r.status_code == 200, r.text
    assert r.json()["profile"] == "bank" and r.json()["is_demo"] is True
    assert admin_val("SELECT COUNT(*) FROM approval_templates WHERE tenant_id = $1 AND gates::text LIKE '%production%'", uuid.UUID(tid)) >= 1
    assert admin_val("SELECT COUNT(*) FROM roles WHERE tenant_id = $1 AND code = 'cro'", uuid.UUID(tid)) == 1
    # posiew
    r = api.post(f"/platform/tenants/{tid}/demo/bank", headers=auth(su))
    assert r.status_code == 201, r.text
    seeded = r.json()
    assert len(seeded["accounts"]) == 8 and seeded["systems"] == 5 and len(seeded["system_ids"]) == 5
    assert api.post(f"/platform/tenants/{tid}/demo/bank", headers=auth(su)).status_code == 409   # już posiane
    # konto CRO loguje się i widzi widok ryzyka z pięcioma systemami, bez danych organizacji A
    cro = next(a for a in seeded["accounts"] if a["role"] == "cro")
    tok = api.post("/auth/login", json={"email": cro["email"], "password": cro["password"]}).json()["access_token"]
    me = api.get("/auth/me", headers=auth(tok)).json()
    assert "cro" in me["roles"] and "cro" in me["workspaces"]
    ws = api.get("/workspace/cro", headers=auth(tok))
    assert ws.status_code == 200, ws.text
    body = ws.json()
    assert body["risks"]["open"] >= 5 and body["systems"]["total"] == 5 and len(body["approvals"]) == 1
    assert leaked(ws.text, org_a) == []
    # rada: tylko agregaty, bez dostępu do widoku CRO
    board = next(a for a in seeded["accounts"] if a["role"] == "board")
    btok = api.post("/auth/login", json={"email": board["email"], "password": board["password"]}).json()["access_token"]
    bws = api.get("/workspace/board", headers=auth(btok)).json()
    assert "items" not in bws["risks"] and "systems" not in bws["obligations"] and bws["approvals_pending"] == 1
    assert api.get("/workspace/cro", headers=auth(btok)).status_code == 403
    # dowody posiane (jeden do recenzji) i działanie po terminie
    assert admin_val("SELECT COUNT(*) FROM evidence WHERE tenant_id = $1", uuid.UUID(tid)) == 4   # 3 z oceny + raport po incydencie (044)
    assert admin_val("SELECT COUNT(*) FROM remediation_actions WHERE tenant_id = $1 AND due_date < CURRENT_DATE AND status IN ('open','in_progress')", uuid.UUID(tid)) == 1
    # reset: kaskada po systemach usuwa dowody mimo braku DELETE dla roli aplikacji
    r = api.delete(f"/platform/tenants/{tid}/demo/bank", headers=auth(su))
    assert r.status_code == 200, r.text
    assert r.json()["systems"] == 5 and r.json()["users"] == 8
    assert admin_val("SELECT COUNT(*) FROM evidence WHERE tenant_id = $1", uuid.UUID(tid)) == 0
    assert admin_val("SELECT demo_dataset FROM tenants WHERE id = $1", uuid.UUID(tid)) is None
    assert api.delete(f"/platform/tenants/{tid}/demo/bank", headers=auth(su)).status_code == 409
