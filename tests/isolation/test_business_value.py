"""
Wartość biznesowa (054; CEO-02/03). Przypadek wartości: zapis wersji roboczej, złożenie, walidacja Finansów
(zasada dwóch osób — samowalidacja 403 do czasu allow_self_approval), zwalidowany przypadek → zmiana tworzy nową
wersję. Wskaźniki: koszt jednorazowy rozłożony na horyzont, ROI, zwrot. Wyniki kwartałów osobno od szacunków,
zwalidowany kwartał zamknięty. Portfel: limity ryzyka wygrywają z wartością (ryzyko ponad limit → „control”,
nie „accelerate”). Uprawnienia: it_admin bez uprawnień wartości → 403. Izolacja: organizacja B nie widzi
przypadku ani systemu (404), portfel B bez systemów A.
"""
from __future__ import annotations

import uuid

from conftest import auth, leaked
from test_platform import make_tenant, super_org  # noqa: F401 — fixtures platformy

BODY = {
    "summary": "Krótszy czas obsługi wniosków",
    "assumptions": "2000 h rocznie × 25 EUR",
    "horizon_years": 2,
    "benefits": [{"kind": "released_capacity", "description": "Czas analityków", "annual_amount": 50000, "hours_per_year": 2000},
                 {"kind": "cash_savings", "description": "Mniej zewnętrznych raportów", "annual_amount": 10000}],
    "costs": [{"kind": "licences", "description": "Licencja", "amount": 12000, "recurrence": "annual"},
              {"kind": "development", "description": "Wdrożenie", "amount": 16000, "recurrence": "one_off"}],
}


def _self_approval(api, token, allow: bool):
    r = api.patch("/ai-systems/lifecycle/settings", headers=auth(token), json={"allow_self_approval": allow})
    assert r.status_code == 200, r.text


def _new_system(api, org) -> str:
    r = api.post("/ai-systems", headers=auth(org.admin_token), json={"name": f"{org.marker} wartość {uuid.uuid4().hex[:6]}"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_value_case_validation_metrics_and_versions(api, org_a, org_b):
    hp, ha = auth(org_a.token), auth(org_a.admin_token)
    sid = _new_system(api, org_a)
    try:
        # it_admin nie ma uprawnień wartości: brak odczytu i zapisu
        assert api.get(f"/ai-systems/{sid}/value", headers=ha).status_code == 403
        assert api.put(f"/ai-systems/{sid}/value", headers=ha, json=BODY).status_code == 403
        assert api.get("/value/portfolio", headers=ha).status_code == 403

        # partner (value.manage + value.validate) zapisuje wersję roboczą
        bad = {**BODY, "benefits": [{"kind": "magic", "description": "x", "annual_amount": 1}]}
        assert api.put(f"/ai-systems/{sid}/value", headers=hp, json=bad).status_code == 422
        r = api.put(f"/ai-systems/{sid}/value", headers=hp, json=BODY)
        assert r.status_code == 200, r.text
        c = r.json()
        assert c["version"] == 1 and c["status"] == "draft"
        m = c["metrics"]
        # koszt roczny = 12000 + 16000/2 = 20000; netto 40000; ROI 200%; zwrot 16000 / ((60000-12000)/12) = 4 mies.
        assert m["annual_benefit"] == 60000 and m["annual_cost"] == 20000 and m["annual_net"] == 40000
        assert m["roi_pct"] == 200.0 and m["payback_months"] == 4.0
        assert m["benefit_by_kind"]["released_capacity"] == 50000

        # zapis drugi raz nadpisuje tę samą wersję roboczą
        r = api.put(f"/ai-systems/{sid}/value", headers=hp, json={**BODY, "summary": "Poprawione"})
        assert r.json()["version"] == 1 and r.json()["summary"] == "Poprawione"

        # złożenie: powiadomienie dla walidujących; zmiana w trakcie walidacji → 409
        r = api.post(f"/ai-systems/{sid}/value/submit", headers=hp)
        assert r.status_code == 200 and r.json()["status"] == "submitted", r.text
        assert api.put(f"/ai-systems/{sid}/value", headers=hp, json=BODY).status_code == 409
        case_id = r.json()["id"]
        assert any(x["id"] == case_id for x in api.get("/value/validations", headers=hp).json()["cases"])

        # zasada dwóch osób: składający nie waliduje — dopóki organizacja nie dopuści samoakceptacji
        assert api.post(f"/value/cases/{case_id}/decision", headers=hp, json={"outcome": "validated"}).status_code == 403
        assert api.post(f"/value/cases/{case_id}/decision", headers=hp, json={"outcome": "rejected"}).status_code == 422
        # organizacja B nie widzi przypadku ani systemu
        hb = auth(org_b.token)
        assert api.post(f"/value/cases/{case_id}/decision", headers=hb, json={"outcome": "validated"}).status_code == 404
        assert api.get(f"/ai-systems/{sid}/value", headers=hb).status_code == 404
        _self_approval(api, org_a.admin_token, True)
        try:
            r = api.post(f"/value/cases/{case_id}/decision", headers=hp, json={"outcome": "validated", "note": "Zgodne z budżetem"})
            assert r.status_code == 200 and r.json()["status"] == "validated", r.text
        finally:
            _self_approval(api, org_a.admin_token, False)

        # zmiana zwalidowanego → nowa wersja robocza; zwalidowana v1 nadal obowiązuje
        r = api.put(f"/ai-systems/{sid}/value", headers=hp, json={**BODY, "horizon_years": 4})
        assert r.status_code == 200 and r.json()["version"] == 2 and r.json()["status"] == "draft"
        v = api.get(f"/ai-systems/{sid}/value", headers=hp).json()
        assert v["current"]["version"] == 2 and v["validated"]["version"] == 1 and len(v["versions"]) == 2
        assert v["model_usage"]["annual"] >= 0 and v["currency"] == "EUR"
        assert api.delete(f"/ai-systems/{sid}/value/draft", headers=hp).status_code == 204
        assert api.get(f"/ai-systems/{sid}/value", headers=hp).json()["current"]["version"] == 1

        # wyniki kwartału: zły format 422; zapis → pending; walidacja przez drugą osobę (samoakceptacja) → zamknięty
        assert api.post(f"/ai-systems/{sid}/value/actuals", headers=hp,
                        json={"period": "2026Q4", "benefit_amount": 1, "cost_amount": 1}).status_code == 422
        r = api.post(f"/ai-systems/{sid}/value/actuals", headers=hp, json={"period": "2026-Q3", "benefit_amount": 14000, "cost_amount": 5000})
        assert r.status_code == 201 and r.json()["status"] == "pending", r.text
        aid = r.json()["id"]
        assert api.post(f"/value/actuals/{aid}/decision", headers=hp, json={"outcome": "validated"}).status_code == 403
        _self_approval(api, org_a.admin_token, True)
        try:
            assert api.post(f"/value/actuals/{aid}/decision", headers=hp, json={"outcome": "validated"}).status_code == 200
        finally:
            _self_approval(api, org_a.admin_token, False)
        assert api.post(f"/ai-systems/{sid}/value/actuals", headers=hp,
                        json={"period": "2026-Q3", "benefit_amount": 99999, "cost_amount": 0}).status_code == 409

        # portfel: system z wysoką wartością i bez ryzyka → accelerate; zrealizowane z kwartału
        item = next(i for i in api.get("/value/portfolio", headers=hp).json()["items"] if i["system_id"] == sid)
        assert item["value_level"] == "high" and item["recommendation"] == "accelerate" and not item["risk_override"]
        assert item["actuals"] == {"benefit": 14000.0, "cost": 5000.0, "quarters": 1}

        # limity ryzyka wygrywają z wartością: ryzyko 20 pkt (limit 15) → control z flagą override
        r = api.post(f"/ai-systems/{sid}/risks", headers=hp, json={"title": "Ryzyko ponad limit", "likelihood": 4, "impact": 5})
        assert r.status_code == 201, r.text
        item = next(i for i in api.get("/value/portfolio", headers=hp).json()["items"] if i["system_id"] == sid)
        assert item["recommendation"] == "control" and item["risk_override"] and "risk_over_limit" in item["reasons"]

        # portfel organizacji B nie zawiera systemów A
        rb = api.get("/value/portfolio", headers=hb)
        assert rb.status_code == 200
        assert all(i["system_id"] != sid for i in rb.json()["items"])
        assert not leaked(rb.text, org_a, "/value/portfolio")
    finally:
        api.delete(f"/ai-systems/{sid}", headers=ha)


def test_value_without_case_and_org_units(api, org_a):
    hp, ha = auth(org_a.token), auth(org_a.admin_token)
    sid = _new_system(api, org_a)
    try:
        item = next(i for i in api.get("/value/portfolio", headers=hp).json()["items"] if i["system_id"] == sid)
        assert item["metrics"] is None and item["value_level"] == "unknown" and item["recommendation"] == "reassess"
        assert api.post(f"/ai-systems/{sid}/value/submit", headers=hp).status_code == 409
        # pusty przypadek nie przejdzie do walidacji
        assert api.put(f"/ai-systems/{sid}/value", headers=hp, json={"horizon_years": 3, "benefits": [], "costs": []}).status_code == 200
        assert api.post(f"/ai-systems/{sid}/value/submit", headers=hp).status_code == 422

        code = f"u{uuid.uuid4().hex[:8]}"
        r = api.post("/value/org-units", headers=hp, json={"code": code, "name": "Jednostka testowa"})
        assert r.status_code == 201, r.text
        assert api.post("/value/org-units", headers=hp, json={"code": code, "name": "dubel"}).status_code == 409
        uid = r.json()["id"]
        r = api.put(f"/ai-systems/{sid}/value", headers=hp, json={**BODY, "org_unit_id": uid, "set_org_unit": True})
        assert r.status_code == 200, r.text
        assert api.put(f"/ai-systems/{sid}/value", headers=hp,
                       json={**BODY, "org_unit_id": str(uuid.uuid4()), "set_org_unit": True}).status_code == 422
        p = api.get("/value/portfolio", headers=hp).json()
        assert next(i for i in p["items"] if i["system_id"] == sid)["org_unit_name"] == "Jednostka testowa"
        assert any(g["org_unit_id"] == uid for g in p["by_org_unit"])
    finally:
        api.delete(f"/ai-systems/{sid}", headers=ha)


def test_bank_demo_value_portfolio(api, super_org, make_tenant):
    """Demo banku: ocena kredytowa — wysoka wartość, ale ryzyko ponad limit i incydent krytyczny → control;
    asystent klienta → accelerate; copilot bez przypadku → reassess; kwartał oceny kredytowej czeka na Finanse."""
    from test_demo_seed import _demo_org_token
    _tid, token = _demo_org_token(api, super_org, make_tenant)
    p = api.get("/value/portfolio", headers=auth(token)).json()
    by_name = {i["name"]: i for i in p["items"]}
    credit, assistant, copilot = by_name["Ocena zdolności kredytowej"], by_name["Asystent obsługi klienta"], by_name["Copilot pracowniczy"]
    assert credit["recommendation"] == "control" and credit["risk_override"] and credit["org_unit_name"] == "Bankowość detaliczna"
    assert credit["metrics"]["annual_benefit"] == 240000 and credit["actuals"]["quarters"] == 1
    assert assistant["recommendation"] == "accelerate"
    assert copilot["metrics"] is None and copilot["recommendation"] == "reassess"
    q = api.get("/value/validations", headers=auth(token)).json()
    assert len(q["actuals"]) == 1 and q["actuals"][0]["system_name"] == "Ocena zdolności kredytowej"
    ws = api.get("/workspace/ceo", headers=auth(token))
    assert ws.status_code == 200 and ws.json()["value"]["pending_validations"] == 1
    # pakiet zarządu (migawka 039): wskaźniki wartości i sekcja w PDF
    r = api.post("/workspace/ceo/snapshots", json={"title": "Zarząd — wartość"}, headers=auth(token))
    assert r.status_code == 201, r.text
    snap = r.json()
    assert snap["kpis"]["value_annual_net"] > 0 and snap["kpis"]["value_risk_overrides"] >= 1
    pdf = api.get(f"/workspace/ceo/snapshots/{snap['id']}/pdf", headers=auth(token))
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
