"""
Wersjonowany katalog wymagań (040): wydanie w przeglądzie niewidoczne dla organizacji; publikacja przez super-admina
(z recenzentem) udostępnia pozycje, zastępuje poprzednie wydanie i przenosi deklaracje (bez zmian → 1:1,
zmienione → do ponownej walidacji, nowe → luka); jurysdykcje: organizacja ['EU'] nie widzi katalogu krajowego,
system z własną jurysdykcją widzi EU + krajowy; nadchodzące wymagania z flagą; dokument źródła wgrywany i pobierany;
endpointy platformy zamknięte dla administratorów organizacji. Test używa jurysdykcji testowej (dwuliterowy kod),
żeby nie dotykać wydań EU/1.0 i EU/2.0 w bazie.
"""
from __future__ import annotations

import uuid

from conftest import admin_fetch, auth, leaked
from test_platform import make_tenant, super_org  # noqa: F401 — fixtures platformy


def _release(api, su, jur, version, items):
    r = api.post("/platform/catalog/releases", headers=auth(su), json={"jurisdiction": jur, "version": version, "title": f"Test {jur}/{version}"})
    assert r.status_code == 201, r.text
    rel = r.json()
    assert rel["status"] == "draft" and rel["jurisdiction"] == jur
    out = []
    for it in items:
        r = api.post(f"/platform/catalog/releases/{rel['id']}/items", headers=auth(su), json=it)
        assert r.status_code == 201, (it, r.text)
        out.append(r.json())
    return rel, out


def _publish(api, su, release_id, reviewer="r.pr. Test Recenzent"):
    r = api.post(f"/platform/catalog/releases/{release_id}/publish", headers=auth(su), json={"reviewed_by": reviewer})
    assert r.status_code == 200, r.text
    return r.json()


def _visible_keys(api, token, risk="minimal"):
    r = api.get(f"/compliance?risk_level={risk}&active_only=true", headers=auth(token))
    assert r.status_code == 200, r.text
    return {x.get("requirement_key"): x for x in r.json() if x.get("requirement_key")}


def test_platform_catalog_forbidden_for_tenant_admins(api, org_a):
    for token in (org_a.token, org_a.admin_token):
        assert api.get("/platform/catalog/releases", headers=auth(token)).status_code == 403
        assert api.post("/platform/catalog/releases", headers=auth(token), json={"jurisdiction": "EU", "version": "9.9", "title": "x"}).status_code == 403
        assert api.get("/platform/catalog/sources", headers=auth(token)).status_code == 403
    assert api.get("/platform/catalog/releases").status_code == 401


def test_seeded_releases_and_visibility(api, super_org, org_a):
    rels = api.get("/platform/catalog/releases?jurisdiction=EU", headers=auth(super_org.token)).json()
    by_version = {r["version"]: r for r in rels}
    assert by_version["1.0"]["status"] in ("published", "superseded") and by_version["1.0"]["items_count"] >= 18
    assert by_version["2.0"]["status"] == "in_review" and by_version["2.0"]["items_count"] >= 20
    detail = api.get(f"/platform/catalog/releases/{by_version['2.0']['id']}", headers=auth(super_org.token)).json()
    kinds = {i["change_kind"] for i in detail["items"]}
    assert {"date_shift", "new", "relaxed"} <= kinds
    art9 = next(i for i in detail["items"] if i["requirement_key"] == "eu.art_9")
    assert art9["effective_from"] == "2027-12-02" and art9["supersedes_article_ref"] == "Art. 9" and art9["active"] is False
    # organizacja: wydanie w przeglądzie niewidoczne — wymagania wysokiego ryzyka wciąż z EU/1.0, bez dat Omnibusu
    high = _visible_keys(api, org_a.token, "high")
    assert "eu.art_9" in high and high["eu.art_9"]["release_version"] == "1.0" and high["eu.art_9"]["upcoming"] is False
    assert "eu.art_4a" not in high and "eu.art_63" not in high


def test_release_publish_moves_obligations_and_jurisdictions(api, super_org, org_a, org_b):
    su = super_org.token
    jur = "ZT"                                                    # jurysdykcja testowa (dwuliterowa)
    v1 = f"t{uuid.uuid4().hex[:6]}"
    k1, k2 = f"zt.art_{v1}_1", f"zt.art_{v1}_2"
    rel1, items1 = _release(api, su, jur, v1, [
        {"risk_level": "minimal", "article_ref": f"Art. T{v1}-1", "requirement_title": "Testowe wymaganie 1", "requirement_text": "Treść 1",
         "requirement_key": k1, "change_kind": "new", "quote": "cytat 1"},
        {"risk_level": "minimal", "article_ref": f"Art. T{v1}-2", "requirement_title": "Testowe wymaganie 2", "requirement_text": "Treść 2",
         "requirement_key": k2, "change_kind": "new"},
    ])
    # draft: nikt w organizacji nie widzi; szkic → przegląd → publikacja
    assert k1 not in _visible_keys(api, org_a.token)
    assert api.patch(f"/platform/catalog/releases/{rel1['id']}", headers=auth(su), json={"status": "in_review"}).json()["status"] == "in_review"
    pub = _publish(api, su, rel1["id"])
    assert pub["status"] == "published" and pub["reviewed_by"] == "r.pr. Test Recenzent" and pub["moved_obligations"] == 0
    assert api.post(f"/platform/catalog/releases/{rel1['id']}/items", headers=auth(su), json=items1[0]).status_code == 409   # zamknięte
    assert api.post("/platform/catalog/releases", headers=auth(su), json={"jurisdiction": jur, "version": v1, "title": "dup"}).status_code == 409

    # jurysdykcje: organizacja ['EU'] nie widzi katalogu ZT; system z jurysdykcją ZT widzi EU + ZT
    assert k1 not in _visible_keys(api, org_a.token)
    r = api.post("/ai-systems", headers=auth(org_a.token), json={"name": f"Katalog ZT {v1}", "jurisdictions": [jur]})
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    try:
        obl = api.get(f"/ai-systems/{sid}/obligations", headers=auth(org_a.token)).json()
        keys = {i["requirement_id"]: i for i in obl["items"]}
        ids = {i["requirement_key"]: i["id"] for i in items1}
        assert ids[k1] in keys and ids[k2] in keys and keys[ids[k1]]["release_version"] == v1
        assert any(i["jurisdiction"] == "EU" for i in obl["items"])
        # deklaracje: k1 zadeklarowane i zwalidowane (przez super-admina w kontekście? — nie: walidator = inny użytkownik org_a)
        assert api.put(f"/ai-systems/{sid}/obligations/{ids[k1]}", headers=auth(org_a.token), json={"status": "yes"}).status_code == 200
        assert api.put(f"/ai-systems/{sid}/obligations/{ids[k2]}", headers=auth(org_a.token), json={"status": "yes"}).status_code == 200
        # walidacja k1 przez compliance (osobne konto) — żeby sprawdzić przeniesienie statusu 1:1
        from test_assessment import _compliance_user
        compl = _compliance_user(api, org_a)
        assert api.post(f"/ai-systems/{sid}/obligations/{ids[k1]}/validate", headers=auth(compl), json={"status": "validated", "note": "ok"}).status_code == 200

        # wydanie 2: k1 przesunięty termin (nadchodzący), k2 zmienione, k3 nowe
        v2 = f"{v1}b"
        k3 = f"zt.art_{v1}_3"
        rel2, items2 = _release(api, su, jur, v2, [
            {"risk_level": "minimal", "article_ref": f"Art. T{v1}-1", "requirement_title": "Testowe wymaganie 1", "requirement_text": "Treść 1",
             "requirement_key": k1, "change_kind": "date_shift", "effective_from": "2031-01-01"},
            {"risk_level": "minimal", "article_ref": f"Art. T{v1}-2", "requirement_title": "Testowe wymaganie 2 (zmienione)", "requirement_text": "Treść 2 po zmianie",
             "requirement_key": k2, "change_kind": "changed"},
            {"risk_level": "minimal", "article_ref": f"Art. T{v1}-3", "requirement_title": "Testowe wymaganie 3", "requirement_text": "Treść 3",
             "requirement_key": k3, "change_kind": "new"},
        ])
        by_key2 = {i["requirement_key"]: i for i in items2}
        assert by_key2[k1]["supersedes_id"] == ids[k1] and by_key2[k2]["supersedes_id"] == ids[k2] and by_key2[k3]["supersedes_id"] is None
        # błędne: zastępowanie nieistniejącego klucza
        assert api.post(f"/platform/catalog/releases/{rel2['id']}/items", headers=auth(su), json={
            "risk_level": "minimal", "article_ref": "Art. X", "requirement_title": "x", "requirement_text": "x",
            "requirement_key": f"zt.nope_{v1}", "change_kind": "changed"}).status_code == 422
        # przed publikacją organizacja nadal widzi wydanie 1
        obl = api.get(f"/ai-systems/{sid}/obligations", headers=auth(org_a.token)).json()
        assert {i["requirement_id"] for i in obl["items"]} >= {ids[k1], ids[k2]} and by_key2[k3]["id"] not in {i["requirement_id"] for i in obl["items"]}

        pub2 = _publish(api, su, rel2["id"])
        assert pub2["moved_obligations"] == 2 and pub2["revalidation"] == 1
        assert api.get(f"/platform/catalog/releases/{rel1['id']}", headers=auth(su)).json()["status"] == "superseded"
        old_rows = admin_fetch("SELECT id, active, effective_to FROM ai_act_requirements WHERE id = ANY($1::uuid[])",
                               [uuid.UUID(ids[k1]), uuid.UUID(ids[k2])])
        assert all(r["active"] is False and r["effective_to"] is not None for r in old_rows)

        obl = api.get(f"/ai-systems/{sid}/obligations", headers=auth(org_a.token)).json()
        items = {i["requirement_id"]: i for i in obl["items"]}
        assert ids[k1] not in items and ids[k2] not in items                     # stare wiersze zniknęły
        n1, n2, n3 = items[by_key2[k1]["id"]], items[by_key2[k2]["id"]], items[by_key2[k3]["id"]]
        assert n1["declared_status"] == "yes" and n1["validation_status"] == "validated" and n1["needs_revalidation"] is False
        assert n1["upcoming"] is True and n1["effective_from"] == "2031-01-01" and n1["release_version"] == v2
        assert n2["declared_status"] == "yes" and n2["validation_status"] == "pending" and n2["needs_revalidation"] is True
        assert n3["declared_status"] is None and n3["needs_revalidation"] is False
        assert obl["summary"]["needs_revalidation"] == 1 and obl["summary"]["upcoming"] >= 1
        # ponowna deklaracja kasuje flagę
        r = api.put(f"/ai-systems/{sid}/obligations/{by_key2[k2]['id']}", headers=auth(org_a.token), json={"status": "yes", "note": "po zmianie"})
        assert next(i for i in r.json()["items"] if i["requirement_id"] == by_key2[k2]["id"])["needs_revalidation"] is False

        # izolacja: organizacja B nic z tego nie widzi (jurysdykcja EU), a lista wymagań A nie przecieka
        assert k1 not in _visible_keys(api, org_b.token)
        assert leaked(api.get(f"/ai-systems/{sid}/obligations", headers=auth(org_a.token)).text, org_b) == []
    finally:
        api.delete(f"/ai-systems/{sid}", headers=auth(org_a.token))


def test_tenant_jurisdictions_and_source_documents(api, super_org, make_tenant):
    su = super_org.token
    tid = make_tenant()["tenant"]["id"]
    r = api.patch(f"/platform/tenants/{tid}", headers=auth(su), json={"jurisdictions": ["pl", "EU", "pl"]})
    assert r.status_code == 200, r.text
    assert r.json()["jurisdictions"] == ["PL", "EU"]
    assert api.patch(f"/platform/tenants/{tid}", headers=auth(su), json={"jurisdictions": ["Polska"]}).status_code == 400

    key = f"test-src-{uuid.uuid4().hex[:8]}"
    r = api.post("/platform/catalog/sources", headers=auth(su), json={
        "key": key, "jurisdiction": "pl", "kind": "authority_notice", "title": "Komunikat testowy", "url": "https://example.test/komunikat"})
    assert r.status_code == 201, r.text
    src = r.json()
    assert src["jurisdiction"] == "PL" and src["documents_count"] == 0
    assert api.post("/platform/catalog/sources", headers=auth(su), json={**src, "key": key}).status_code == 409
    body = "Tekst aktu — wersja testowa ąęś".encode()
    r = api.post(f"/platform/catalog/sources/{src['id']}/documents", headers=auth(su),
                 files={"file": ("akt.txt", body, "text/plain")}, data={"version_date": "2026-07-27", "note": "test"})
    assert r.status_code == 201, r.text
    doc = r.json()
    docs = api.get(f"/platform/catalog/sources/{src['id']}/documents", headers=auth(su)).json()
    assert [d["id"] for d in docs] == [doc["id"]] and docs[0]["version_date"] == "2026-07-27"
    dl = api.get(f"/platform/catalog/documents/{doc['id']}/download", headers=auth(su))
    assert dl.status_code == 200 and dl.content == body
    assert api.post(f"/platform/catalog/sources/{src['id']}/documents", headers=auth(su),
                    files={"file": ("x.exe", b"MZ", "application/x-msdownload")}).status_code == 415
    # źródło widoczne dla organizacji w katalogu źródeł (odczyt), bez dokumentów
    assert any(s["key"] == key for s in api.get("/legal-sources", headers=auth(super_org.token)).json())
