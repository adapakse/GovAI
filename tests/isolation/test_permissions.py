"""
Model uprawnień (031): role systemowe z szablonu, synchronizacja users.role → user_roles, suma uprawnień
w /auth/me, kontrola require_permission w routerach, izolacja ról między organizacjami, zakres dat przypisania.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone


from conftest import admin_fetch, admin_val, auth


def _perms(api, token) -> set[str]:
    r = api.get("/auth/me", headers=auth(token))
    assert r.status_code == 200, r.text
    return set(r.json()["permissions"])


def test_legacy_roles_map_to_permissions(api, org_a):
    """Partner i it_admin tworzeni po staremu (users.role) dostają uprawnienia równe dotychczasowym kontrolom."""
    partner = _perms(api, org_a.token)
    admin = _perms(api, org_a.admin_token)
    assert {"users.manage", "users.manage_admins", "api_keys.manage", "oversight.decide", "audit.read"} <= partner
    assert "settings.edit" not in partner                     # jak dotąd: ustawienia edytuje tylko it_admin
    assert {"users.manage", "settings.edit", "api_keys.manage", "audit.read"} <= admin
    assert "users.manage_admins" not in admin and "oversight.decide" not in admin


def test_system_roles_seeded_per_tenant_and_isolated(org_a, org_b):
    codes = {r["code"] for r in admin_fetch("SELECT code FROM roles WHERE tenant_id = $1 AND is_system", uuid.UUID(org_a.id))}
    assert {"partner", "it_admin", "compliance_officer", "associate", "reviewer"} <= codes
    # role organizacji B niewidoczne w kontekście A (RLS) — sprawdzone przez test_rls (INSERT_FOREIGN) i tu po id
    rid_b = admin_val("SELECT id FROM roles WHERE tenant_id = $1 AND code = 'partner'", uuid.UUID(org_b.id))
    rid_a = admin_val("SELECT id FROM roles WHERE tenant_id = $1 AND code = 'partner'", uuid.UUID(org_a.id))
    assert rid_a != rid_b


def test_role_change_resyncs_assignment(api, org_a):
    """Zmiana users.role przez API przestawia przypisanie roli systemowej i uprawnienia od razu."""
    r = api.post("/auth/users", headers=auth(org_a.admin_token), json={
        "email": f"perm-{uuid.uuid4().hex[:8]}@isolation.test", "full_name": "Perm Test", "role": "reviewer"})
    assert r.status_code in (200, 201), r.text
    uid = r.json()["id"]
    try:
        codes = lambda: {x["code"] for x in admin_fetch(
            "SELECT r.code FROM user_roles ur JOIN roles r ON r.id = ur.role_id WHERE ur.user_id = $1", uuid.UUID(uid))}
        assert codes() == {"reviewer"}
        r = api.patch(f"/auth/users/{uid}", headers=auth(org_a.admin_token), json={"role": "associate"})
        assert r.status_code == 200, r.text
        assert codes() == {"associate"}
    finally:
        admin_fetch("DELETE FROM users WHERE id = $1", uuid.UUID(uid))


def test_expired_assignment_grants_nothing(org_a):
    """Przypisanie z valid_to w przeszłości (delegacja, która wygasła) nie daje uprawnień."""
    uid = uuid.UUID(org_a.admin_id)
    rid = admin_val("SELECT id FROM roles WHERE tenant_id = $1 AND code = 'partner'", uuid.UUID(org_a.id))
    admin_fetch("""INSERT INTO user_roles (tenant_id, user_id, role_id, valid_from, valid_to)
                   VALUES ($1, $2, $3, $4, $5) ON CONFLICT DO NOTHING""",
                uuid.UUID(org_a.id), uid, rid,
                datetime.now(timezone.utc) - timedelta(days=2), datetime.now(timezone.utc) - timedelta(days=1))
    try:
        perms = {x["permission_code"] for x in admin_fetch("SELECT permission_code FROM user_permissions($1)", uid)}
        assert "users.manage_admins" not in perms                # z wygasłej roli partnera nic nie przechodzi
        assert "settings.edit" in perms                          # własna rola it_admin dalej działa
    finally:
        admin_fetch("DELETE FROM user_roles WHERE user_id = $1 AND role_id = $2 AND valid_to IS NOT NULL", uid, rid)


def test_router_checks_use_permissions(api, org_a):
    """Reviewer (tylko oversight.decide) dostaje 403 z nowym komunikatem na operacjach administracyjnych."""
    email, password = f"rev-{uuid.uuid4().hex[:8]}@isolation.test", f"Rev-{uuid.uuid4().hex}"
    # hasło jawne — konto z hasłem tymczasowym ma wymuszoną zmianę i każdy endpoint poza /auth/me zwraca 403
    r = api.post("/auth/users", headers=auth(org_a.admin_token), json={
        "email": email, "full_name": "Rev Test", "role": "reviewer", "password": password})
    assert r.status_code in (200, 201), r.text
    uid = r.json()["id"]
    try:
        login = api.post("/auth/login", json={"email": email, "password": password})
        assert login.status_code == 200, login.text
        tok = login.json()["access_token"]
        perms = _perms(api, tok)
        assert perms == {"oversight.decide"}
        denied = api.get("/auth/api-keys", headers=auth(tok))
        assert denied.status_code == 403 and "api_keys.manage" in denied.text
    finally:
        admin_fetch("DELETE FROM users WHERE id = $1", uuid.UUID(uid))
