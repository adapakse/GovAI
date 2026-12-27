"""
Wdrożenie wydań katalogu w organizacjach (041): przebieg zadania tła tworzy migawkę bazową, po publikacji wydania
z pozycjami new/changed/date_shift liczy różnice per system, zakłada zadanie naprawcze z terminem effective_from dla
właściciela systemu, zapisuje powiadomienia dla Compliance (uprawnienie) i właściciela (bez dublowania), przesuwa
terminy przy date_shift; okno zapowiedzi (ustawienie organizacji) daje najpierw status announced i tylko zapowiedź;
drugi przebieg nic nie dubluje; organizacja B nie widzi różnic ani powiadomień A; panel platformy widzi stan wdrożeń.
Jurysdykcja testowa jak w test_catalog (dwuliterowa), nadana organizacji A na czas testu i zdjęta na końcu.
"""
from __future__ import annotations

import uuid

from conftest import auth, leaked
from test_catalog import _publish, _release
from test_platform import super_org  # noqa: F401 — fixture platformy

ANNOUNCED, APPLIED = "catalog.release_announced", "catalog.release_applied"


def _set_days(api, token, days: int):
    """Ustawienie organizacji (settings.edit — it_admin)."""
    r = api.put("/settings/catalog.announce_days", headers=auth(token), json={"value": days})
    assert r.status_code == 200, r.text


def _run(api, su):
    r = api.post("/platform/catalog/rollouts/run", headers=auth(su))
    assert r.status_code == 200, r.text
    return r.json()


def _notifs(api, token, kind=None, release_id=None):
    items = api.get("/notifications?limit=200", headers=auth(token)).json()["items"]
    return [n for n in items if (kind is None or n["kind"] == kind) and (release_id is None or n["object_id"] == release_id)]


def test_rollout_deltas_notifications_and_isolation(api, super_org, org_a, org_b):
    su, h, ha, hb = super_org.token, auth(org_a.token), auth(org_a.admin_token), auth(org_b.token)
    jur, v = "ZT", f"r{uuid.uuid4().hex[:6]}"
    k1, k2, k3 = f"zt.art_{v}_1", f"zt.art_{v}_2", f"zt.art_{v}_3"
    admin_id = api.get("/auth/me", headers=ha).json()["id"]
    assert api.patch(f"/platform/tenants/{org_a.id}", headers=auth(su), json={"jurisdictions": ["EU", jur]}).status_code == 200
    sid = None
    try:
        _set_days(api, org_a.admin_token, 0)
        r = api.post("/ai-systems", headers=h, json={"name": f"Rollout {v}", "owner_user_id": admin_id})
        assert r.status_code == 201, r.text
        sid = r.json()["id"]

        # przebieg przed publikacją: migawka bazowa systemu (katalog obowiązujący dziś); różnice co najwyżej z wcześniej
        # opublikowanych wydań testowej jurysdykcji (organizacja właśnie ją dostała), na pewno nie z kluczy tego testu
        counts = _run(api, su)
        assert counts["failed"] == 0
        ch = api.get(f"/ai-systems/{sid}/compliance/changes", headers=h).json()
        assert all(d["requirement_key"] not in (k1, k2, k3) for d in ch["items"])
        assert len(ch["snapshots"]) >= 1 and ch["snapshots"][0]["overall"] in ("compliant", "gaps", "upcoming_gaps", "unknown")

        # wydanie 1: dwie nowe pozycje (jedna krytyczna) → po przebiegu dwie luki z zadaniami dla właściciela
        rel1, items1 = _release(api, su, jur, v, [
            {"risk_level": "minimal", "article_ref": f"Art. R{v}-1", "requirement_title": "Rollout 1", "requirement_text": "T1",
             "requirement_key": k1, "change_kind": "new", "default_severity": "critical", "effective_from": "2031-03-01"},
            {"risk_level": "minimal", "article_ref": f"Art. R{v}-2", "requirement_title": "Rollout 2", "requirement_text": "T2",
             "requirement_key": k2, "change_kind": "new"},
        ])
        _publish(api, su, rel1["id"])
        counts = _run(api, su)
        assert counts["failed"] == 0 and counts["applied"] >= 1
        ch = api.get(f"/ai-systems/{sid}/compliance/changes", headers=h).json()
        kinds = sorted((d["kind"], d["requirement_key"]) for d in ch["items"] if d["to_release_id"] == rel1["id"])
        assert kinds == sorted([("new_gap", k1), ("new_gap", k2)])
        d1 = next(d for d in ch["items"] if d["requirement_key"] == k1)
        assert d1["action_id"] and d1["action_status"] == "open" and d1["action_due_date"] == "2031-03-01" and d1["severity"] == "critical"
        acts = {a["requirement_id"]: a for a in api.get(f"/ai-systems/{sid}/actions", headers=h).json()}
        ids1 = {i["requirement_key"]: i["id"] for i in items1}
        assert acts[ids1[k1]]["owner_user_id"] == admin_id and acts[ids1[k1]]["source"] == "gap" and acts[ids1[k2]]["due_date"]
        snaps = ch["snapshots"]
        assert any(s["release_version"] == v for s in snaps)

        # powiadomienia: partner (compliance.validate) — pełna lista; właściciel (it_admin) — tylko jego systemy; po jednym
        n_part = _notifs(api, org_a.token, APPLIED, rel1["id"])
        # wydanie dotyczy wszystkich systemów organizacji (także z innych testów) — liczymy co najmniej nasz system
        assert len(n_part) == 1 and n_part[0]["payload"]["audience"] == "compliance" and n_part[0]["payload"]["total"] >= 2
        assert any(s["system_id"] == sid for s in n_part[0]["payload"]["systems"])
        n_own = _notifs(api, org_a.admin_token, APPLIED, rel1["id"])
        assert len(n_own) == 1 and n_own[0]["payload"]["audience"] == "owner" and n_own[0]["payload"]["total"] == 2
        assert n_part[0]["read_at"] is None and n_part[0]["sent_email_at"] is None       # SMTP nieskonfigurowany: tylko skrzynka
        unread = api.get("/notifications/unread-count", headers=h).json()["unread"]
        assert unread >= 1
        assert api.post(f"/notifications/{n_part[0]['id']}/read", headers=h).status_code == 200
        assert api.get("/notifications/unread-count", headers=h).json()["unread"] == unread - 1
        assert api.post(f"/notifications/{n_part[0]['id']}/read", headers=ha).status_code == 404     # cudze powiadomienie
        assert api.post("/notifications/read-all", headers=h).status_code == 200
        assert api.get("/notifications/unread-count", headers=h).json()["unread"] == 0

        # idempotentność: drugi przebieg nie dubluje różnic, zadań ani powiadomień
        _run(api, su)
        assert len([d for d in api.get(f"/ai-systems/{sid}/compliance/changes", headers=h).json()["items"] if d["to_release_id"] == rel1["id"]]) == 2
        assert len([a for a in api.get(f"/ai-systems/{sid}/actions", headers=h).json() if a["requirement_id"] in ids1.values()]) == 2
        assert len(_notifs(api, org_a.token, APPLIED, rel1["id"])) == 1

        # wydanie 2 z oknem zapowiedzi 14 dni: tylko status announced + zapowiedź do Compliance
        assert api.put(f"/ai-systems/{sid}/obligations/{ids1[k2]}", headers=h, json={"status": "yes"}).status_code == 200
        _set_days(api, org_a.admin_token, 14)
        rel2, items2 = _release(api, su, jur, f"{v}b", [
            {"risk_level": "minimal", "article_ref": f"Art. R{v}-1", "requirement_title": "Rollout 1", "requirement_text": "T1",
             "requirement_key": k1, "change_kind": "date_shift", "effective_from": "2032-06-01"},
            {"risk_level": "minimal", "article_ref": f"Art. R{v}-2", "requirement_title": "Rollout 2 (zmienione)", "requirement_text": "T2b",
             "requirement_key": k2, "change_kind": "changed"},
            {"risk_level": "minimal", "article_ref": f"Art. R{v}-3", "requirement_title": "Rollout 3", "requirement_text": "T3",
             "requirement_key": k3, "change_kind": "new", "effective_from": "2031-09-01"},
        ])
        _publish(api, su, rel2["id"])
        counts = _run(api, su)
        assert counts["failed"] == 0 and counts["announced"] >= 1
        rollouts = api.get(f"/platform/catalog/releases/{rel2['id']}/rollouts", headers=auth(su)).json()
        mine = next(r for r in rollouts if r["tenant_id"] == org_a.id)
        assert mine["status"] == "announced" and mine["announced_at"]
        assert len(_notifs(api, org_a.token, ANNOUNCED, rel2["id"])) == 1
        assert _notifs(api, org_a.token, APPLIED, rel2["id"]) == []
        rels = api.get("/compliance/changes", headers=h).json()["releases"]
        assert next(r for r in rels if r["id"] == rel2["id"])["rollout_status"] == "announced"

        # koniec okna (0 dni) → wdrożenie: date_shift przesuwa termin zadania k1, changed → do ponownej walidacji, k3 nowa luka
        _set_days(api, org_a.admin_token, 0)
        counts = _run(api, su)
        assert counts["failed"] == 0
        ch = api.get(f"/ai-systems/{sid}/compliance/changes", headers=h).json()
        by = {(d["kind"], d["requirement_key"]): d for d in ch["items"] if d["to_release_id"] == rel2["id"]}
        assert set(by) == {("date_shift", k1), ("changed_revalidate", k2), ("new_gap", k3)}
        assert by[("new_gap", k3)]["action_due_date"] == "2031-09-01"
        ids2 = {i["requirement_key"]: i["id"] for i in items2}
        acts = {a["requirement_id"]: a for a in api.get(f"/ai-systems/{sid}/actions", headers=h).json()}
        assert acts[ids2[k1]]["due_date"] == "2032-06-01"                      # zadanie przeniesione na nowy wiersz i przesunięte
        obl = {o["requirement_id"]: o for o in api.get(f"/ai-systems/{sid}/obligations", headers=h).json()["items"]}
        assert obl[ids2[k2]]["needs_revalidation"] is True
        n2 = _notifs(api, org_a.token, APPLIED, rel2["id"])
        assert len(n2) == 1 and set(n2[0]["payload"]["by_kind"]) == {"date_shift", "changed_revalidate", "new_gap"}
        assert all(v >= 1 for v in n2[0]["payload"]["by_kind"].values())
        mine = next(r for r in api.get(f"/platform/catalog/releases/{rel2['id']}/rollouts", headers=auth(su)).json() if r["tenant_id"] == org_a.id)
        assert mine["status"] == "applied" and mine["deltas_total"] >= 3 and mine["systems_total"] >= 1
        assert api.post(f"/platform/catalog/releases/{rel2['id']}/rollouts/{org_a.id}/retry", headers=auth(su)).status_code == 404  # applied nie cofamy
        assert api.get(f"/platform/catalog/releases/{rel2['id']}/rollouts", headers=h).status_code == 403

        # izolacja: organizacja B bez jurysdykcji ZT — brak wdrożenia, różnic i powiadomień; cudzy system 404
        assert api.get(f"/ai-systems/{sid}/compliance/changes", headers=hb).status_code == 404
        chb = api.get("/compliance/changes", headers=hb).json()
        assert all(r["id"] not in (rel1["id"], rel2["id"]) for r in chb["releases"]) and all(d["system_id"] != sid for d in chb["items"])
        assert _notifs(api, org_b.token, None, rel1["id"]) == [] and _notifs(api, org_b.token, None, rel2["id"]) == []
        assert all(r["tenant_id"] != org_b.id for r in rollouts)
        assert leaked(api.get("/compliance/changes", headers=h).text, org_b) == []
        assert leaked(api.get("/notifications", headers=h).text, org_b) == []
    finally:   # sprzątanie niezależne od wyniku: ustawienie, jurysdykcje organizacji, system testowy
        api.put("/settings/catalog.announce_days", headers=ha, json={"value": 14})
        api.patch(f"/platform/tenants/{org_a.id}", headers=auth(su), json={"jurisdictions": ["EU"]})
        if sid:
            api.delete(f"/ai-systems/{sid}", headers=h)
