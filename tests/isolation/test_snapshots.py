"""
Migawki pakietów (039): zapis zamraża stan widoku roli, druga migawka ma różnicę i wskazuje poprzednią, PDF liczony
z migawki; dostęp — kto otwiera widok albo sporządza pakiet (rada: zarząd/compliance/CRO bez widoku rady też może);
izolacja — migawki innej organizacji niewidoczne (404), lista pusta; tabela tylko dopisywana.
"""
from __future__ import annotations

import uuid

from conftest import auth, leaked


def test_snapshot_create_diff_pdf_and_isolation(api, org_a, org_b):
    h = auth(org_a.token)
    r = api.post("/workspace/cro/snapshots", json={"title": "Komitet Ryzyka — test"}, headers=h)
    assert r.status_code == 201, r.text
    first = r.json()
    assert first["kind"] == "cro" and first["title"] == "Komitet Ryzyka — test"
    assert first["previous_id"] is None and first["diff"] is None
    assert first["kpis"]["systems_total"] >= 1 and "risks_open" in first["kpis"]
    assert first["payload"]["kind"] == "cro" and "risks" in first["payload"]

    lst = api.get("/workspace/cro/snapshots", headers=h).json()
    assert lst["can_create"] is True
    assert [s["id"] for s in lst["items"]] == [first["id"]]
    assert "payload" not in lst["items"][0]

    r = api.post("/workspace/cro/snapshots", json={}, headers=h)
    assert r.status_code == 201, r.text
    second = r.json()
    assert second["previous_id"] == first["id"]
    assert second["diff"]["systems_total"] == {"previous": first["kpis"]["systems_total"],
                                               "current": second["kpis"]["systems_total"], "delta": 0}
    assert second["title"]                                   # tytuł domyślny z i18n

    full = api.get(f"/workspace/cro/snapshots/{first['id']}", headers=h).json()
    assert full["payload"] == first["payload"]

    pdf = api.get(f"/workspace/cro/snapshots/{second['id']}/pdf", headers=h)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert pdf.headers["content-type"] == "application/pdf"
    assert "govai-cro-pack-" in pdf.headers["content-disposition"]

    # inny rodzaj nie widzi migawki tego rodzaju
    assert api.get(f"/workspace/ceo/snapshots/{first['id']}", headers=h).status_code == 404

    # izolacja: organizacja B nie widzi migawek A
    hb = auth(org_b.token)
    assert api.get("/workspace/cro/snapshots", headers=hb).json()["items"] == []
    assert api.get(f"/workspace/cro/snapshots/{first['id']}", headers=hb).status_code == 404
    assert api.get(f"/workspace/cro/snapshots/{first['id']}/pdf", headers=hb).status_code == 404
    assert leaked(api.get("/workspace/cro/snapshots", headers=h).text, org_b) == []


def test_snapshot_access_rules(api, org_a):
    """it_admin otwiera tylko CTO: może sporządzić migawkę CTO, nie CRO; pakiet rady — partner (decisions.record,
    risk.accept) sporządza mimo braku widoku rady; nieznany widok 404."""
    ha = auth(org_a.admin_token)
    assert api.get("/workspace/cro/snapshots", headers=ha).status_code == 403
    assert api.post("/workspace/cro/snapshots", json={}, headers=ha).status_code == 403
    r = api.post("/workspace/cto/snapshots", json={"period_days": 30}, headers=ha)
    assert r.status_code == 201, r.text
    assert r.json()["period_days"] == 30 and "calls_total" in r.json()["kpis"]
    assert api.post("/workspace/board/snapshots", json={}, headers=ha).status_code == 403

    h = auth(org_a.token)
    assert api.get("/workspace/board", headers=h).status_code == 403          # widoku rady partner nie ma…
    r = api.post("/workspace/board/snapshots", json={"title": "Board pack"}, headers=h)
    assert r.status_code == 201, r.text                                        # …ale pakiet rady sporządza
    board = r.json()
    assert "items" not in board["payload"]["risks"] and "approvals_pending" in board["kpis"]
    assert api.get("/workspace/board/snapshots", headers=h).json()["can_create"] is True
    pdf = api.get(f"/workspace/board/snapshots/{board['id']}/pdf", headers=h)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")

    assert api.get("/workspace/nope/snapshots", headers=h).status_code == 404
    assert api.get(f"/workspace/cro/snapshots/{uuid.uuid4()}", headers=h).status_code == 404
    assert api.post("/workspace/cro/snapshots", json={"period_days": 1}, headers=h).status_code == 422
