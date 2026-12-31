"""
„Zasil 30 dni danych” (/demo/seed) w organizacji demo bez stałych agentów A1–A3 (np. demo banku): dane powstają na
własnych aktywnych agentach organizacji (wcześniej 500 z klucza obcego, INT 29.12.2026), reset usuwa tylko wpisy
z seedu — prawdziwy ruch agentów zostaje. Bez aktywnych agentów: 409.
"""
from __future__ import annotations

import secrets
import uuid

from conftest import admin_val, auth
from test_platform import make_tenant, super_org  # noqa: F401 — fixtures platformy


def _demo_org_token(api, super_org, make_tenant) -> tuple[str, str]:
    """Nowa organizacja demo (profil bank) z posianym zestawem banku; token pierwszego admina (partner — ma demo.manage)
    po zmianie hasła tymczasowego."""
    su = super_org.token
    t = make_tenant()
    tid = t["tenant"]["id"]
    r = api.patch(f"/platform/tenants/{tid}", json={"profile": "bank", "is_demo": True}, headers=auth(su))
    assert r.status_code == 200, r.text
    r = api.post(f"/platform/tenants/{tid}/demo/bank", headers=auth(su))
    assert r.status_code == 201, r.text
    # 055: bank demo — podmiot prywatny, instytucja finansowa, duża organizacja
    row = next(x for x in api.get("/platform/tenants", headers=auth(su)).json() if x["id"] == tid)
    assert (row["entity_type"], row["financial_institution"], row["org_size"]) == ("private", True, "large")
    r = api.post("/auth/login", json={"email": t["admin"]["email"], "password": t["temporary_password"]})
    assert r.status_code == 200, r.text
    token = r.json()["access_token"]
    r = api.post("/auth/me/password", headers=auth(token), json={"new_password": "Nowe-Haslo-" + secrets.token_hex(6)})
    assert r.status_code == 200, r.text
    return tid, token


def test_seed_on_own_agents_and_reset_keeps_real_traffic(api, super_org, make_tenant):
    tid, token = _demo_org_token(api, super_org, make_tenant)
    h = auth(token)
    agent_id = admin_val("SELECT id::text FROM agents WHERE tenant_id = $1 AND status = 'active' ORDER BY created_at LIMIT 1",
                         uuid.UUID(tid))
    # prawdziwy wpis ruchu — reset nie może go usunąć
    admin_val("""INSERT INTO audit_log (tenant_id, agent_id, agent_name, task_id, event_type, policy_result)
                 VALUES ($1, $2, 'real', 'real-call', 'call_completed', 'allowed')""", uuid.UUID(tid), uuid.UUID(agent_id))

    r = api.post("/demo/seed", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["seeded_audit_entries"] > 50
    n = admin_val("SELECT count(*) FROM audit_log WHERE tenant_id = $1 AND metadata::text LIKE '%seeded%'", uuid.UUID(tid))
    assert int(n) > 50
    st = api.get("/demo/seed/status", headers=h).json()
    assert st["seeded"] is True

    r = api.delete("/demo/seed", headers=h)
    assert r.status_code == 200, r.text
    assert int(admin_val("SELECT count(*) FROM audit_log WHERE tenant_id = $1 AND metadata::text LIKE '%seeded%'",
                         uuid.UUID(tid))) == 0
    assert int(admin_val("SELECT count(*) FROM audit_log WHERE tenant_id = $1 AND task_id = 'real-call'", uuid.UUID(tid))) == 1
