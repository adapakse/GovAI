"""
Aktualizacja przepisów, część 3 (042) z modelem zastępczym (LLM_FAKE=1 — odpowiedź czytana z wejścia promptu):
Prompt A: ekstrakcja z dokumentu tekstowego — pozycje z cytatem zweryfikowanym w tekście przyjęte, pozycja z cytatem spoza
tekstu odrzucona (rejected_no_quote), zmiana „istniejącego” wymagania bez klucza w wydaniu bazowym odrzucona (schema);
przegląd prawny: przyjęcie tworzy pozycję wydania, odrzucenie zostawia ślad, druga decyzja 409; partner 403.
Test „złoty”: wydanie EU/2.0 (in_review) jako cel, EU/1.0 jako baza — klucze EU/1.0 przechodzą, klucz spoza bazy pada.
Prompt B: po wdrożeniu wydania w organizacji z włączonym catalog.llm_remap powstaje propozycja; model nie nadpisuje części
deterministycznej (pozycja „nie dotyczy” wbrew regule → overridden), brak pozycji = unknown; przyjęcie tworzy zadania
i propozycję przeglądu klasyfikacji; it_admin bez compliance.validate 403; organizacja B nic nie widzi; wyłączone ustawienie =
remap_status skipped i brak propozycji. Raport wpływu PDF: 200 %PDF po wdrożeniu, 404 przed wdrożeniem i dla organizacji B.
"""
from __future__ import annotations

import json
import uuid

from conftest import auth, leaked
from test_catalog import _publish, _release
from test_platform import super_org  # noqa: F401 — fixture platformy

ACT_TEXT = """USTAWA TESTOWA (dane techniczne testu, nie akt prawny)

Artykuł 1
Podmiot stosujący system wysokiego ryzyka prowadzi rejestr zdarzeń przez okres co najmniej dwunastu miesięcy.

Artykuł 2
Dostawca zapewnia dokumentację techniczną przed wprowadzeniem systemu do obrotu.
Podmiot stosujący informuje osoby fizyczne o wykorzystaniu systemu w procesie decyzyjnym.
"""


def _fake(items) -> str:
    return "\n\nFAKE_LLM_RESPONSE: " + json.dumps(items, ensure_ascii=False) + " END_FAKE_LLM_RESPONSE\n"


def _set(api, token, key, value):
    r = api.put(f"/settings/{key}", headers=auth(token), json={"value": value})
    assert r.status_code == 200, r.text


def _source(api, su, jur):
    key = f"{jur.lower()}-test-{uuid.uuid4().hex[:8]}"
    r = api.post("/platform/catalog/sources", headers=auth(su), json={"key": key, "jurisdiction": jur, "kind": "national_act",
                                                                      "title": f"Źródło testowe {key}", "url": "https://example.test/akt"})
    assert r.status_code == 201, r.text
    return r.json()


def _upload(api, su, source_id, text: str):
    r = api.post(f"/platform/catalog/sources/{source_id}/documents", headers=auth(su),
                 files={"file": ("akt.txt", text.encode("utf-8"), "text/plain")})
    assert r.status_code == 201, r.text
    return r.json()


def test_prompt_a_extraction_validation_and_review(api, super_org, org_a):
    su, h = super_org.token, auth(org_a.token)
    jur, v = "ZT", f"x{uuid.uuid4().hex[:6]}"
    target, _ = _release(api, su, jur, v, [])
    src = _source(api, su, jur)
    good_quote = "Dostawca zapewnia dokumentację techniczną przed wprowadzeniem systemu do obrotu."
    good_quote_2 = "Podmiot stosujący informuje osoby fizyczne o wykorzystaniu systemu w procesie decyzyjnym."
    doc = _upload(api, su, src["id"], ACT_TEXT + _fake([
        {"requirement_key": None, "change_kind": "new", "article_ref": "Art. 2", "quote": good_quote, "addressee": "provider",
         "applies_when": {"risk_levels": ["high"]}, "effective_from": "2027-12-02", "confidence": "high", "note": None,
         "requirement_title": "Dokumentacja techniczna przed wprowadzeniem", "requirement_text": "Dostawca przygotowuje dokumentację techniczną.", "risk_level": "high"},
        {"requirement_key": f"zt.art_2_{v}_info", "change_kind": "new", "article_ref": "Art. 2", "quote": good_quote_2, "addressee": "deployer",
         "applies_when": {}, "confidence": "medium", "requirement_title": "Informowanie osób", "requirement_text": "Podmiot stosujący informuje osoby.", "risk_level": "limited"},
        {"requirement_key": None, "change_kind": "new", "article_ref": "Art. 2", "quote": "Tego zdania nie ma w tekście aktu.", "addressee": "both",
         "confidence": "high", "requirement_title": "Zmyślone", "requirement_text": "Bez cytatu.", "risk_level": "minimal"},
        {"requirement_key": "zt.art_999_nie_ma", "change_kind": "changed", "article_ref": "Art. 2", "quote": good_quote, "addressee": "both", "confidence": "low"},
    ]))

    # partner organizacji nie ma dostępu do ekstrakcji
    assert api.post(f"/platform/catalog/sources/{src['id']}/documents/{doc['id']}/extract", headers=h, json={"release_id": target["id"]}).status_code == 403

    r = api.post(f"/platform/catalog/sources/{src['id']}/documents/{doc['id']}/extract", headers=auth(su), json={"release_id": target["id"]})
    assert r.status_code == 201, r.text
    ext = r.json()
    assert ext["status"] == "done" and ext["model"] == "fake-llm"
    st = ext["stats"]
    assert st["proposed"] >= 4 and st["rejected_no_quote"] >= 1 and st["rejected_schema"] >= 1
    items = ext["items"]
    assert [i["article_ref"] for i in items] == ["Art. 2", "Art. 2"]
    assert all(i["quote_verified"] and i["review_status"] == "proposed" for i in items)
    first, second = items
    assert first["requirement_key"] is None and first["effective_from"] == "2027-12-02" and first["applies_when"] == {"risk_levels": ["high"]}

    # lista i szczegół ekstrakcji
    lst = api.get(f"/platform/catalog/releases/{target['id']}/extractions", headers=auth(su)).json()
    assert [e["id"] for e in lst] == [ext["id"]] and lst[0]["items_count"] == 2
    assert api.get(f"/platform/catalog/extractions/{ext['id']}", headers=h).status_code == 403

    # przyjęcie pierwszej → pozycja wydania z kluczem z artykułu; odrzucenie drugiej z powodem
    r = api.post(f"/platform/catalog/extractions/{ext['id']}/items/{first['id']}/review", headers=auth(su), json={"status": "accepted"})
    assert r.status_code == 200, r.text
    assert r.json()["review_status"] == "accepted" and r.json()["requirement_id"]
    rel = api.get(f"/platform/catalog/releases/{target['id']}", headers=auth(su)).json()
    created = [i for i in rel["items"] if i["id"] == r.json()["requirement_id"]]
    assert len(created) == 1 and created[0]["requirement_key"] == "zt.art_2" and created[0]["quote"] == good_quote
    assert created[0]["change_kind"] == "new" and created[0]["risk_level"] == "high" and created[0]["effective_from"] == "2027-12-02"
    r = api.post(f"/platform/catalog/extractions/{ext['id']}/items/{second['id']}/review", headers=auth(su),
                 json={"status": "rejected", "note": "Pozycja informacyjna, nie obowiązek."})
    assert r.status_code == 200 and r.json()["review_status"] == "rejected" and r.json()["requirement_id"] is None
    assert api.post(f"/platform/catalog/extractions/{ext['id']}/items/{second['id']}/review", headers=auth(su), json={"status": "accepted"}).status_code == 409
    e = api.get(f"/platform/catalog/extractions/{ext['id']}", headers=auth(su)).json()
    assert e["stats"]["accepted"] == 1 and e["stats"]["rejected"] == 1 and e["items_count"] == 2

    # przyjęcie z poprawką: ten sam klucz co już utworzony → 409 (brak duplikatów w wydaniu)
    ext2 = api.post(f"/platform/catalog/sources/{src['id']}/documents/{doc['id']}/extract", headers=auth(su), json={"release_id": target["id"]}).json()
    dup = ext2["items"][0]
    assert api.post(f"/platform/catalog/extractions/{ext2['id']}/items/{dup['id']}/review", headers=auth(su),
                    json={"status": "edited", "requirement_title": "Poprawiony tytuł"}).status_code == 409
    edited = api.post(f"/platform/catalog/extractions/{ext2['id']}/items/{ext2['items'][1]['id']}/review", headers=auth(su),
                      json={"status": "edited", "requirement_title": "Informowanie osób (poprawione)", "risk_level": "minimal", "note": "doprecyzowanie"})
    assert edited.status_code == 200, edited.text
    assert edited.json()["review_status"] == "edited" and edited.json()["requirement_title"] == "Informowanie osób (poprawione)"
    rel = api.get(f"/platform/catalog/releases/{target['id']}", headers=auth(su)).json()
    assert any(i["requirement_key"] == f"zt.art_2_{v}_info" and i["risk_level"] == "minimal" for i in rel["items"])


def test_prompt_a_golden_eu_release_keys(api, super_org):
    """Klucze z EU/1.0 (baza) przechodzą walidację, klucz spoza bazy pada; cel = EU/2.0 w przeglądzie, bez przyjmowania pozycji."""
    su = super_org.token
    eu = api.get("/platform/catalog/releases?jurisdiction=EU", headers=auth(su)).json()
    base = next(r for r in eu if r["version"] == "1.0" and r["status"] == "published")
    target = next(r for r in eu if r["version"] == "2.0" and r["status"] == "in_review")
    base_items = api.get(f"/platform/catalog/releases/{base['id']}", headers=auth(su)).json()["items"]
    keys = [i["requirement_key"] for i in base_items if i["requirement_key"]][:3]
    assert len(keys) == 3
    sentence = "Obowiązki dla systemów wysokiego ryzyka z załącznika III stosuje się od dnia 2 grudnia 2027 r."
    text = "Artykuł 113 (fragment techniczny testu)\n" + sentence + "\n"
    src = _source(api, su, "ZT")
    doc = _upload(api, su, src["id"], text + _fake(
        [{"requirement_key": k, "change_kind": "date_shift", "article_ref": "Art. 113", "quote": sentence, "addressee": "both",
          "effective_from": "2027-12-02", "confidence": "high"} for k in keys]
        + [{"requirement_key": "eu.art_999_brak", "change_kind": "date_shift", "article_ref": "Art. 113", "quote": sentence, "addressee": "both", "confidence": "high"}]))
    r = api.post(f"/platform/catalog/sources/{src['id']}/documents/{doc['id']}/extract", headers=auth(su),
                 json={"release_id": target["id"], "base_release_id": base["id"]})
    assert r.status_code == 201, r.text
    ext = r.json()
    assert sorted(i["requirement_key"] for i in ext["items"]) == sorted(keys)
    assert ext["stats"]["rejected_schema"] == 1 and ext["stats"]["rejected_no_quote"] == 0
    assert all(i["change_kind"] == "date_shift" and i["effective_from"] == "2027-12-02" for i in ext["items"])
    # EU/2.0 pozostaje w przeglądzie i bez nowych pozycji (nic nie przyjęliśmy)
    t2 = api.get(f"/platform/catalog/releases/{target['id']}", headers=auth(su)).json()
    assert t2["status"] == "in_review" and t2["items_count"] == target["items_count"]


def test_prompt_b_remap_review_and_impact_report(api, super_org, org_a, org_b):
    su, h, ha, hb = super_org.token, auth(org_a.token), auth(org_a.admin_token), auth(org_b.token)
    jur, v = "ZT", f"b{uuid.uuid4().hex[:6]}"
    k1, k2, k3 = f"zt.art_{v}_1", f"zt.art_{v}_2", f"zt.art_{v}_3"
    admin_id = api.get("/auth/me", headers=ha).json()["id"]
    assert api.patch(f"/platform/tenants/{org_a.id}", headers=auth(su), json={"jurisdictions": ["EU", jur]}).status_code == 200
    sid = None
    try:
        _set(api, org_a.admin_token, "catalog.announce_days", 0)
        _set(api, org_a.admin_token, "catalog.llm_remap", True)
        description = "System testowy do oceny kredytowej." + _fake([
            {"requirement_key": k1, "applies": False, "reason": "model twierdzi, że nie dotyczy", "declaration_action": "keep", "confidence": "high", "actions": []},
            {"requirement_key": k2, "applies": True, "reason": "cytat z paszportu: System testowy do oceny kredytowej.", "declaration_action": "new_gap",
             "risk_review_suggested": True, "risk_review_reason": "zawężenie zakresu klasyfikacji", "confidence": "high",
             "actions": [{"owner_role": "it", "title": "Włączyć logowanie zdarzeń w bramce", "due_date": None}, {"owner_role": "compliance", "title": "Zaktualizować deklarację", "due_date": "2027-01-31"}]},
        ])
        r = api.post("/ai-systems", headers=h, json={"name": f"Remap {v}", "owner_user_id": admin_id, "description": description})
        assert r.status_code == 201, r.text
        sid = r.json()["id"]
        # wydanie: dwie pozycje dla ryzyka minimalnego (dotyczą systemu bez klasyfikacji) i jedna dla wysokiego (nie dotyczy)
        rel, items = _release(api, su, jur, v, [
            {"risk_level": "minimal", "article_ref": f"Art. B{v}-1", "requirement_title": "Remap 1", "requirement_text": "T1", "change_kind": "new", "requirement_key": k1},
            {"risk_level": "minimal", "article_ref": f"Art. B{v}-2", "requirement_title": "Remap 2", "requirement_text": "T2", "change_kind": "new", "requirement_key": k2, "effective_from": "2027-06-01"},
            {"risk_level": "high", "article_ref": f"Art. B{v}-3", "requirement_title": "Remap 3", "requirement_text": "T3", "change_kind": "new", "requirement_key": k3},
        ])
        # raport przed wdrożeniem: 404
        assert api.get(f"/compliance/changes/releases/{rel['id']}/report.pdf", headers=h).status_code == 404
        _publish(api, su, rel["id"])
        counts = api.post("/platform/catalog/rollouts/run", headers=auth(su)).json()
        assert counts["failed"] == 0 and counts.get("remapped", 0) >= 1, counts

        # propozycja: reguła „dotyczy” nienaruszalna, brak pozycji od modelu = unknown
        lst = api.get("/compliance/remap", headers=h).json()
        assert lst["can_review"] is True
        sug = next(s for s in lst["items"] if s["system_id"] == sid and s["release_id"] == rel["id"])
        assert sug["status"] == "pending_review" and sug["model"] == "fake-llm" and sug["error"] is None
        by_key = {i["requirement_key"]: i for i in sug["items"]}
        assert by_key[k1]["deterministic"] and by_key[k1]["applies"] is True and by_key[k1]["overridden"] is True
        assert by_key[k2]["applies"] is True and by_key[k2]["risk_review_suggested"] and len(by_key[k2]["actions"]) == 2
        assert by_key[k2]["actions"][0]["due_date"] == "2027-06-01"          # termin z effective_from pozycji, gdy model nie podał
        assert by_key[k3]["deterministic"] is False and by_key[k3]["applies"] == "unknown" and by_key[k3]["confidence"] == "low"
        assert sug["stats"]["overridden"] == 1 and sug["stats"]["unknown"] == 1
        # widok systemu: propozycja tego wydania jest na liście (inne wydania testowej jurysdykcji mogą mieć własne)
        sys_view = api.get(f"/ai-systems/{sid}/compliance/remap", headers=h).json()
        assert [s["id"] for s in sys_view["items"] if s["release_id"] == rel["id"]] == [sug["id"]]
        assert all(s["system_id"] == sid for s in sys_view["items"])
        rollouts = api.get(f"/platform/catalog/releases/{rel['id']}/rollouts", headers=auth(su)).json()
        assert next(r for r in rollouts if r["tenant_id"] == org_a.id)["remap_status"] == "done"

        # izolacja i uprawnienia
        assert all(s["system_id"] != sid for s in api.get("/compliance/remap", headers=hb).json()["items"])
        assert api.post(f"/compliance/remap/{sug['id']}/apply", headers=hb, json={}).status_code in (403, 404)
        assert api.post(f"/compliance/remap/{sug['id']}/apply", headers=ha, json={}).status_code == 403
        assert leaked(api.get("/compliance/remap", headers=h).text, org_b) == []

        # przyjęcie pozycji o wysokiej pewności: zadania z działań modelu + propozycja przeglądu klasyfikacji
        actions_before = len(api.get(f"/ai-systems/{sid}/actions", headers=h).json())
        r = api.post(f"/compliance/remap/{sug['id']}/apply", headers=h, json={"min_confidence": "high", "note": "OK"})
        assert r.status_code == 200, r.text
        applied = r.json()
        assert applied["status"] == "applied" and applied["stats"]["accepted"] == 2 and applied["stats"]["changed_by_human"] == 1
        assert applied["stats"]["actions_created"] == 2 and applied["stats"]["classification_reviews"] == 1
        actions = api.get(f"/ai-systems/{sid}/actions", headers=h).json()
        assert len(actions) == actions_before + 2
        assert any(a["title"].startswith("Włączyć logowanie") for a in actions)
        changes = api.get(f"/ai-systems/{sid}/compliance/changes", headers=h).json()["items"]
        assert any(d["kind"] == "classification_review" and d["requirement_key"] == k2 for d in changes)
        assert api.post(f"/compliance/remap/{sug['id']}/apply", headers=h, json={}).status_code == 409

        # raport wpływu po wdrożeniu
        pdf = api.get(f"/compliance/changes/releases/{rel['id']}/report.pdf", headers=h)
        assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF") and pdf.headers["content-type"] == "application/pdf"
        assert api.get(f"/compliance/changes/releases/{rel['id']}/report.pdf", headers=hb).status_code == 404
        pending_now = [s for s in api.get("/compliance/remap", headers=h).json()["items"] if s["status"] == "pending_review"]
        assert api.get("/compliance/changes", headers=h).json()["pending_suggestions"] == len(pending_now)
        assert all(s["id"] != sug["id"] for s in pending_now)

        # wyłączone ustawienie: kolejne wydanie wdraża się bez przemapowania
        _set(api, org_a.admin_token, "catalog.llm_remap", False)
        rel2, _ = _release(api, su, jur, v + "b", [
            {"risk_level": "minimal", "article_ref": f"Art. B{v}-4", "requirement_title": "Remap 4", "requirement_text": "T4", "change_kind": "new", "requirement_key": f"zt.art_{v}_4"}])
        _publish(api, su, rel2["id"])
        api.post("/platform/catalog/rollouts/run", headers=auth(su))
        rollouts = api.get(f"/platform/catalog/releases/{rel2['id']}/rollouts", headers=auth(su)).json()
        assert next(r for r in rollouts if r["tenant_id"] == org_a.id)["remap_status"] == "skipped"
        assert all(s["release_id"] != rel2["id"] for s in api.get("/compliance/remap", headers=h).json()["items"])

        # widok Compliance i migawka pakietu niosą blok „przepisy”
        ws = api.get("/workspace/compliance", headers=h).json()
        assert ws["regulatory"]["latest"]["release_id"] in (rel["id"], rel2["id"])
        snap = api.post("/workspace/compliance/snapshots", headers=h, json={"title": "po zmianie przepisów"}).json()
        assert "regulatory_systems_affected" in snap["kpis"]
        assert api.get(f"/workspace/compliance/snapshots/{snap['id']}/pdf", headers=h).content.startswith(b"%PDF")
    finally:
        _set(api, org_a.admin_token, "catalog.llm_remap", False)
        api.patch(f"/platform/tenants/{org_a.id}", headers=auth(su), json={"jurisdictions": ["EU"]})
