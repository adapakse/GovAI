"""
Filtry Dziennika (2026-12-08): dowolny okres z godziną, agent, funkcja, kategoria PII, „PII w bieżącej
wiadomości” (metadata.pii_new) — tylko dane własnej organizacji.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone

from conftest import admin_fetch, auth, leaked


def _row(org, *, feature: str, categories: list[str], count: int, new: dict | None, minutes_ago: int) -> str:
    call_id = uuid.uuid4()
    meta = {"attribution": {"feature": feature}}
    if new is not None:
        meta["pii_new"] = new
    admin_fetch(
        """INSERT INTO audit_log (time, tenant_id, agent_id, agent_name, call_id, event_type, policy_result,
                                  pii_categories, pii_count, metadata)
           VALUES (NOW() - ($1 || ' minutes')::interval, $2, $3, 'filter-test', $4, 'call_completed', 'allowed',
                   $5, $6, $7::jsonb)""",
        str(minutes_ago), uuid.UUID(org.id), uuid.UUID(org.agent_own_model_id), call_id, categories, count,
        json.dumps(meta))
    return str(call_id)


def test_audit_filters_period_feature_category_and_new_pii(api, org_a, org_b):
    tag = uuid.uuid4().hex[:8]
    history_only = _row(org_a, feature=f"f-{tag}", categories=["LOCATION"], count=38,
                        new={"count": 0, "categories": []}, minutes_ago=5)
    current = _row(org_a, feature=f"f-{tag}", categories=["LOCATION", "PERSON"], count=40,
                   new={"count": 2, "categories": ["PERSON"]}, minutes_ago=4)
    old = _row(org_a, feature=f"f-{tag}", categories=["LOCATION"], count=1, new=None, minutes_ago=180)

    now = datetime.now(timezone.utc)
    period = {"from": (now - timedelta(minutes=30)).isoformat(), "to": (now + timedelta(minutes=1)).isoformat()}
    ids = lambda r: {e["call_id"] for e in r.json()}

    r = api.get("/audit", params={**period, "feature": f"f-{tag}"}, headers=auth(org_a.token))
    assert r.status_code == 200, r.text
    assert ids(r) == {history_only, current}                         # okres z godziną odcina wpis sprzed 3 h
    rows = {e["call_id"]: e for e in r.json()}
    assert rows[current]["pii_new_count"] == 2 and rows[current]["pii_new_categories"] == ["PERSON"]
    assert rows[history_only]["pii_new_count"] == 0 and rows[history_only]["pii_count"] == 38

    r = api.get("/audit", params={**period, "feature": f"f-{tag}", "has_pii": "new"}, headers=auth(org_a.token))
    assert ids(r) == {current}                                       # sama historia nie liczy się jako nowe PII
    r = api.get("/audit", params={**period, "feature": f"f-{tag}", "pii_category": "PERSON"}, headers=auth(org_a.token))
    assert ids(r) == {current}
    r = api.get("/audit", params={"from": (now - timedelta(hours=4)).isoformat(), "feature": f"f-{tag}",
                                  "agent_id": org_a.agent_own_model_id, "has_pii": "new"}, headers=auth(org_a.token))
    assert ids(r) == {current, old}                                  # wpis bez pii_new — liczba z całego żądania

    f = api.get("/audit/filters", params=period, headers=auth(org_a.token))
    assert f.status_code == 200 and f"f-{tag}" in f.json()["features"] and "PERSON" in f.json()["pii_categories"]

    # organizacja B: ani wpisów, ani wartości filtrów A
    r = api.get("/audit", params={**period, "feature": f"f-{tag}"}, headers=auth(org_b.token))
    assert r.status_code == 200 and r.json() == [] and leaked(r.text, org_a) == []
    f = api.get("/audit/filters", params=period, headers=auth(org_b.token))
    assert f"f-{tag}" not in f.json()["features"]
    r = api.get("/audit", params={"agent_id": org_a.agent_own_model_id}, headers=auth(org_b.token))
    assert r.status_code == 200 and r.json() == []

    assert api.get("/audit", params={"from": period["to"], "to": period["from"]}, headers=auth(org_a.token)).status_code == 422
    assert api.get("/audit", params={"has_pii": "maybe"}, headers=auth(org_a.token)).status_code == 422
