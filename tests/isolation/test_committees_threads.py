"""
Ład (047): wątki opinii i pytań, rejestr decyzji i zobowiązania, komitety.

Organizacja A (kancelaria, partner z kompletem uprawnień): wątek przy systemie (create/post/close), posty niezmienne
(UPDATE/DELETE roli aplikacji odrzucone), opinia niezależna bez zmiany oceny systemu, izolacja od organizacji B.
Organizacja demo banku (super-admin zakłada i sieje): pytanie rady → powiadomienie zarządu → odpowiedź → zamyka
tylko rada; rada nie zapisuje niczego poza pytaniami; decyzja z supersedes_id; zaległe zobowiązanie → naruszenie KRI;
komitety posiane przy profilu bank, widok ograniczony do mandatu, pakiet z różnicą do poprzedniego pakietu tego
komitetu, PDF; członek komitetu bez innych uprawnień widzi tylko swój komitet.
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import date, timedelta

import asyncpg
import pytest

from conftest import admin_val, app_dsn, auth, leaked
from test_platform import make_tenant, super_org  # noqa: F401 — fixtures platformy


def _system_id(api, token) -> str:
    systems = api.get("/ai-systems", headers=auth(token)).json()
    assert systems
    return systems[0]["id"]


def _notifs(api, token, kind):
    return [n for n in api.get("/notifications?limit=200", headers=auth(token)).json()["items"] if n["kind"] == kind]


def _as_app(tenant_id: str, sql: str, *args):
    """Zapytanie jako govai_app w kontekście organizacji (transakcja wycofywana)."""
    async def run():
        conn = await asyncpg.connect(app_dsn())
        try:
            tx = conn.transaction()
            await tx.start()
            try:
                await conn.execute("SELECT set_config('app.tenant_id', $1, true)", tenant_id)
                return await conn.execute(sql, *args)
            finally:
                await tx.rollback()
        finally:
            await conn.close()
    return asyncio.run(run())


def test_thread_on_system_immutable_posts_opinion_and_isolation(api, org_a, org_b):
    h = auth(org_a.token)
    sid = _system_id(api, org_a.token)
    before = api.get(f"/ai-systems/{sid}", headers=h).json()

    r = api.post("/threads", headers=h, json={"object_type": "ai_system", "object_id": sid, "kind": "challenge",
                                              "title": "Czy klasyfikacja ryzyka jest aktualna?", "body": "Proszę o uzasadnienie.",
                                              "addressed_to": "compliance.validate",
                                              "due_date": (date.today() + timedelta(days=7)).isoformat()})
    assert r.status_code == 201, r.text
    th = r.json()
    tid = th["id"]
    assert th["status"] == "open" and th["system_id"] == sid and len(th["posts"]) == 1
    assert th["posts"][0]["author_role_snapshot"]

    # odpowiedź it_admina (threads.post) → „z odpowiedzią”; zamyka autor
    r = api.post(f"/threads/{tid}/posts", headers=auth(org_a.admin_token), json={"body": "Klasyfikacja z 12.2026 jest aktualna."})
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "answered" and len(r.json()["posts"]) == 2
    assert _notifs(api, org_a.token, "thread.reply"), "autor dostaje powiadomienie o odpowiedzi"
    listed = api.get(f"/threads?object_type=ai_system&object_id={sid}", headers=h).json()
    assert any(x["id"] == tid for x in listed["items"]) and listed["can_post"] is True
    assert api.post(f"/threads/{tid}/close", headers=h).status_code == 200
    assert api.post(f"/threads/{tid}/posts", headers=h, json={"body": "po zamknięciu"}).status_code == 409

    # posty niezmienne: rola aplikacji nie ma UPDATE/DELETE; wątku nie da się usunąć
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        _as_app(org_a.id, "UPDATE thread_posts SET body = 'zmiana' WHERE thread_id = $1", uuid.UUID(tid))
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        _as_app(org_a.id, "DELETE FROM thread_posts WHERE thread_id = $1", uuid.UUID(tid))
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        _as_app(org_a.id, "DELETE FROM threads WHERE id = $1", uuid.UUID(tid))

    # opinia niezależna: wymaga stanowiska; nie zmienia systemu (poziom ryzyka, etap, wersja paszportu)
    assert api.post("/threads", headers=h, json={"object_type": "ai_system", "object_id": sid, "kind": "independent_opinion",
                                                 "title": "Opinia", "body": "x"}).status_code == 422
    r = api.post("/threads", headers=h, json={"object_type": "ai_system", "object_id": sid, "kind": "independent_opinion",
                                              "stance": "dissent", "title": "Opinia niezależna: nadzór niewystarczający",
                                              "body": "Brak próby kontrolnej decyzji."})
    assert r.status_code == 201, r.text
    after = api.get(f"/ai-systems/{sid}", headers=h).json()
    for key in ("lifecycle_stage", "passport_version", "risk_level", "status"):
        assert after.get(key) == before.get(key), key
    # it_admin nie ma threads.independent_opinion
    assert api.post("/threads", headers=auth(org_a.admin_token), json={
        "object_type": "ai_system", "object_id": sid, "kind": "independent_opinion", "stance": "concur",
        "title": "x" * 5, "body": "x"}).status_code == 403

    # izolacja
    hb = auth(org_b.token)
    assert api.get(f"/threads/{tid}", headers=hb).status_code == 404
    assert api.get(f"/threads?object_type=ai_system&object_id={sid}", headers=hb).json()["items"] == []
    assert api.post("/threads", headers=hb, json={"object_type": "ai_system", "object_id": sid, "kind": "comment",
                                                  "title": "obce", "body": "x"}).status_code == 404
    assert api.post(f"/threads/{tid}/posts", headers=hb, json={"body": "x"}).status_code == 404
    assert leaked(api.get("/threads/mine", headers=h).text, org_b) == []
    assert api.get("/threads/nie-uuid", headers=h).status_code == 404


def _bank(api, super_org, make_tenant):
    su = auth(super_org.token)
    tid = make_tenant()["tenant"]["id"]
    assert api.patch(f"/platform/tenants/{tid}", headers=su, json={"profile": "bank", "is_demo": True}).status_code == 200
    r = api.post(f"/platform/tenants/{tid}/demo/bank", headers=su)
    assert r.status_code == 201, r.text
    seeded = r.json()
    toks = {}
    for a in seeded["accounts"]:
        toks[a["role"]] = api.post("/auth/login", json={"email": a["email"], "password": a["password"]}).json()["access_token"]
    return tid, seeded, toks


def test_board_question_decisions_commitments_and_committees(api, org_a, super_org, make_tenant):
    tid, seeded, tok = _bank(api, super_org, make_tenant)
    board, ceo, audit, cro, owner = (auth(tok[k]) for k in ("board", "ceo", "internal_audit", "cro", "business_owner"))
    credit = seeded["system_ids"]["credit"]

    # posiew: pytanie rady z odpowiedzią i zobowiązaniem, opinia audytu, decyzja zarządu, 3 komitety
    bview = api.get("/workspace/board", headers=board).json()
    gov = bview["governance"]
    assert gov["questions"] and gov["questions"][0]["is_board_question"] and gov["questions"][0]["status"] == "answered"
    assert any(o["stance"] == "qualified" for o in gov["opinions"])
    assert gov["decisions"] and gov["commitments_summary"]["open"] >= 2
    assert {c["mandate"] for c in gov["committees"]} == {"risk", "audit", "board"}

    # pytanie rady → powiadomienie zarządu → odpowiedź → zamyka tylko rada
    n0 = len(_notifs(api, tok["ceo"], "thread.new"))
    r = api.post("/threads", headers=board, json={"object_type": "ai_system", "object_id": credit, "kind": "question",
                                                  "title": "Jaki jest plan ograniczenia odmów?", "body": "Prosimy o odpowiedź zarządu."})
    assert r.status_code == 201, r.text
    q = r.json()
    assert q["is_board_question"] and q["addressed_to"] == "decisions.record"
    assert len(_notifs(api, tok["ceo"], "thread.new")) == n0 + 1
    assert api.post(f"/threads/{q['id']}/close", headers=board).status_code == 409          # bez odpowiedzi
    assert api.post(f"/threads/{q['id']}/posts", headers=ceo, json={"body": "Plan: kalibracja i test co miesiąc."}).status_code == 201
    assert api.post(f"/threads/{q['id']}/close", headers=ceo).status_code == 403            # zarząd nie zamyka pytania rady
    r = api.post(f"/threads/{q['id']}/close", headers=board)
    assert r.status_code == 200 and r.json()["status"] == "closed"

    # rada nie zapisuje niczego poza pytaniami
    assert api.post("/threads", headers=board, json={"object_type": "ai_system", "object_id": credit, "kind": "comment",
                                                     "title": "komentarz", "body": "x"}).status_code == 403
    assert api.post("/decisions", headers=board, json={"title": "Decyzja rady", "body": "board", "outcome": "approved"}).status_code == 403
    assert api.post("/incidents", headers=board, json={"title": "Incydent rady", "severity": "minor"}).status_code == 403
    assert api.post(f"/ai-systems/{credit}/risks", headers=board, json={"title": "Ryzyko", "likelihood": 1, "impact": 1}).status_code in (403, 422)
    assert api.post("/committees", headers=board, json={"name": "Nowy", "mandate": "custom"}).status_code == 403

    # decyzja i korekta przez nową decyzję (bez edycji)
    r = api.post("/decisions", headers=ceo, json={"title": "Wstrzymanie produkcji modelu kredytowego v2", "body": "management",
                                                 "outcome": "deferred", "system_id": credit,
                                                 "alternatives": [{"title": "Wdrożyć od razu"}],
                                                 "related": [{"object_type": "ai_system", "object_id": credit}]})
    assert r.status_code == 201, r.text
    d1 = r.json()
    assert d1["number"].startswith("DEC-")
    r = api.post("/decisions", headers=ceo, json={"title": "Wdrożenie v2 po teście sprawiedliwości", "body": "management",
                                                 "outcome": "approved", "supersedes_id": d1["id"]})
    assert r.status_code == 201, r.text
    assert api.get(f"/decisions/{d1['id']}", headers=ceo).json()["superseded_by"] == r.json()["id"]
    assert api.post("/decisions", headers=ceo, json={"title": "Druga korekta", "body": "management", "outcome": "approved",
                                                    "supersedes_id": d1["id"]}).status_code == 409
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        _as_app(tid, "UPDATE decisions SET title = 'zmiana' WHERE id = $1", uuid.UUID(d1["id"]))
    reg = api.get("/decisions", headers=board).json()
    assert reg["can_record"] is False and len(reg["items"]) >= 3 and isinstance(reg["lifecycle"], list)

    # zobowiązanie po terminie → KRI commitments_overdue po przebiegu
    r = api.post("/commitments", headers=ceo, json={"title": "Raport z testu sprawiedliwości", "decision_id": d1["id"],
                                                   "owner_user_id": None, "due_date": (date.today() - timedelta(days=3)).isoformat()})
    assert r.status_code == 201, r.text
    assert r.json()["overdue"] is True
    run = api.post("/platform/kris/run", headers=auth(super_org.token))
    assert run.status_code == 200, run.text
    breaches = api.get("/kris/breaches", headers=cro).json()["items"]
    assert any(b["code"] == "commitments_overdue" for b in breaches), breaches
    assert _notifs(api, tok["ceo"], "commitment.overdue")
    c_id = r.json()["id"]
    assert api.patch(f"/commitments/{c_id}", headers=owner, json={"status": "done"}).status_code == 403
    r = api.patch(f"/commitments/{c_id}", headers=ceo, json={"status": "done", "closure_note": "Raport przyjęty"})
    assert r.status_code == 200 and r.json()["status"] == "done" and r.json()["overdue"] is False

    # komitety: członek CRO widzi komitet ryzyka z blokami mandatu; właściciel biznesowy nic, dopóki nie zostanie członkiem
    committees = api.get("/committees", headers=cro).json()["items"]
    risk = next(c for c in committees if c["mandate"] == "risk")
    view = api.get(f"/committees/{risk['id']}/view", headers=cro).json()
    assert "risks" in view and "incidents" in view and "obligations" not in view and "governance" in view
    assert api.get("/committees", headers=owner).json()["items"] == []
    assert api.get(f"/committees/{risk['id']}/view", headers=owner).status_code == 404
    owner_id = admin_val("SELECT id FROM users WHERE tenant_id = $1 AND email LIKE 'anna.kowalczyk@%'", uuid.UUID(tid))
    members = [*risk["member_ids"], str(owner_id)]
    assert api.patch(f"/committees/{risk['id']}", headers=ceo, json={"member_ids": members}).status_code == 200
    assert [c["id"] for c in api.get("/committees", headers=owner).json()["items"]] == [risk["id"]]

    # pakiet komitetu: drugi pakiet porównuje się z poprzednim pakietem TEGO komitetu
    p1 = api.post(f"/committees/{risk['id']}/snapshots", headers=ceo, json={})
    assert p1.status_code == 201, p1.text
    p2 = api.post(f"/committees/{risk['id']}/snapshots", headers=ceo, json={"title": "Komitet Ryzyka — styczeń"}).json()
    assert p2["previous_id"] == p1.json()["id"] and p2["diff"] is not None and p2["kind"] == "committee"
    audit_c = next(c for c in api.get("/committees", headers=ceo).json()["items"] if c["mandate"] == "audit")
    assert all(c["mandate"] == "risk" for c in committees)          # CRO widzi tylko komitet, którego jest członkiem
    p3 = api.post(f"/committees/{audit_c['id']}/snapshots", headers=ceo, json={}).json()
    assert p3["previous_id"] is None
    pdf = api.get(f"/committees/{risk['id']}/snapshots/{p2['id']}/pdf", headers=cro)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert api.get(f"/committees/{audit_c['id']}/snapshots/{p2['id']}", headers=ceo).status_code == 404
    assert api.post(f"/committees/{risk['id']}/snapshots", headers=owner, json={}).status_code == 403

    # izolacja: organizacja A nie widzi komitetów, decyzji ani wątków banku
    ha = auth(org_a.token)
    assert api.get(f"/committees/{risk['id']}/view", headers=ha).status_code == 404
    assert api.get(f"/decisions/{d1['id']}", headers=ha).status_code == 404
    assert api.get(f"/threads/{q['id']}", headers=ha).status_code == 404
    assert all(c["mandate"] == "board" for c in api.get("/committees", headers=ha).json()["items"])   # kancelaria: zarząd

    # reset demo usuwa wątki, decyzje i zobowiązania (niezmienne poza resetem)
    r = api.delete(f"/platform/tenants/{tid}/demo/bank", headers=auth(super_org.token))
    assert r.status_code == 200, r.text
    for table in ("threads", "decisions", "commitments"):
        assert admin_val(f"SELECT COUNT(*) FROM {table} WHERE tenant_id = $1", uuid.UUID(tid)) == 0, table
    assert admin_val("SELECT COUNT(*) FROM committees WHERE tenant_id = $1", uuid.UUID(tid)) == 3


def test_default_committee_names_follow_org_locale_and_obligation_threads(api, org_a, super_org, make_tenant):
    """Domyślne komitety w języku domyślnym organizacji (zmiana profilu przemianowuje niezmienione nazwy domyślne);
    wątek przy zadeklarowanym obowiązku przez obligation_id z API obowiązków."""
    su = auth(super_org.token)
    tid = make_tenant()["tenant"]["id"]
    admin_val("""INSERT INTO app_settings_values (tenant_id, key, value) VALUES ($1, 'i18n.default_locale', '"en"')
                 ON CONFLICT (tenant_id, key) DO UPDATE SET value = EXCLUDED.value RETURNING key""", uuid.UUID(tid))
    assert api.patch(f"/platform/tenants/{tid}", headers=su, json={"profile": "bank"}).status_code == 200
    names = {r: admin_val("SELECT name FROM committees WHERE tenant_id = $1 AND mandate = $2 AND is_default", uuid.UUID(tid), r)
             for r in ("risk", "audit", "board")}
    assert names == {"risk": "Risk Committee", "audit": "Audit Committee", "board": "Supervisory Board"}, names
    assert admin_val("SELECT cadence FROM committees WHERE tenant_id = $1 AND mandate = 'risk'", uuid.UUID(tid)) == "monthly"

    # obowiązek: po deklaracji API zwraca obligation_id, wątek przy nim działa; bez deklaracji — brak identyfikatora
    h = auth(org_a.token)
    sid = _system_id(api, org_a.token)
    items = api.get(f"/ai-systems/{sid}/obligations", headers=h).json()["items"]
    target = items[0]
    assert "obligation_id" in target
    assert api.put(f"/ai-systems/{sid}/obligations/{target['requirement_id']}", headers=h,
                   json={"status": "partial", "note": "w toku"}).status_code == 200
    ob = next(i for i in api.get(f"/ai-systems/{sid}/obligations", headers=h).json()["items"]
              if i["requirement_id"] == target["requirement_id"])
    assert ob["obligation_id"]
    r = api.post("/threads", headers=h, json={"object_type": "obligation", "object_id": ob["obligation_id"], "kind": "challenge",
                                              "title": "Deklaracja bez dowodu", "body": "Proszę o dowód."})
    assert r.status_code == 201 and r.json()["system_id"] == sid, r.text


def test_backfilled_default_kris_for_existing_orgs(api, org_a):
    """Organizacje z posianym zestawem domyślnym mają też KRI dodane później (045, 047) — bez duplikatów."""
    for code in ("providers_without_failover", "commitments_overdue"):
        n = admin_val("SELECT COUNT(*) FROM kris WHERE tenant_id = $1 AND code = $2 AND is_default", uuid.UUID(org_a.id), code)
        assert n <= 1, code
    missing = admin_val("""SELECT COUNT(*) FROM (SELECT DISTINCT tenant_id FROM kris WHERE is_default) t
                           WHERE NOT EXISTS (SELECT 1 FROM kris k WHERE k.tenant_id = t.tenant_id AND k.code = 'providers_without_failover')""")
    assert missing == 0
