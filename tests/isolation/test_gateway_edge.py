"""
API brzegowe Local Gateway (E2.3): podpis żądań Ed25519, okno czasu, nonce, pakiet z ETag,
polecenia, import zdarzeń (tylko metadane, idempotencja, sekwencja), heartbeat, izolacja organizacji.
"""
from __future__ import annotations

import base64
import hashlib
import json
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from conftest import admin_fetch, admin_val, auth

API_PREFIX = ""   # testy wołają API bezpośrednio (api:8000); podpis obejmuje ścieżkę, którą widzi API


class Lgw:
    """Minimalny klient bramki: klucz Ed25519 + podpisywanie żądań jak w services/edge_auth.py."""

    def __init__(self, api, org, gateway_id: str):
        self.api, self.org, self.gateway_id = api, org, gateway_id
        self.key = Ed25519PrivateKey.generate()

    def pubkey_b64(self) -> str:
        return base64.b64encode(self.key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()

    def headers(self, method: str, path: str, body: bytes = b"", ts: int | None = None, nonce: str | None = None):
        ts = ts or int(time.time())
        nonce = nonce or uuid.uuid4().hex
        payload = (b"govai-edge-v1\n" + f"{method}\n{path}\n{ts}\n{nonce}\n{hashlib.sha256(body).hexdigest()}".encode())
        sig = base64.b64encode(self.key.sign(payload)).decode()
        return {"X-GovAI-Gateway": self.gateway_id, "X-GovAI-Timestamp": str(ts),
                "X-GovAI-Nonce": nonce, "X-GovAI-Signature": sig}

    def request(self, method: str, path: str, body: dict | None = None, extra: dict | None = None, **kw):
        raw = json.dumps(body).encode() if body is not None else b""
        h = self.headers(method, API_PREFIX + path, raw, **kw)
        if body is not None:
            h["Content-Type"] = "application/json"
        return self.api.request(method, path, headers={**h, **(extra or {})}, content=raw if body is not None else None)


@pytest.fixture
def lgw(api, org_a):
    r = api.post("/gateways", headers=auth(org_a.admin_token), json={"name": f"edge-{uuid.uuid4().hex[:6]}", "environment": "test"})
    assert r.status_code == 201, r.text
    g = Lgw(api, org_a, r.json()["id"])
    e = api.post("/edge/v1/enroll", json={"token": r.json()["enrollment_token"], "signing_pubkey": g.pubkey_b64(),
                                          "encryption_pubkey": g.pubkey_b64(), "deployment_kind": "k8s-helm"})
    assert e.status_code == 200, e.text
    yield g
    admin_fetch("DELETE FROM gateways WHERE id = $1", uuid.UUID(g.gateway_id))


def test_bundle_requires_valid_signature(api, lgw):
    r = lgw.request("GET", "/edge/v1/bundle")
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["payload"]["tenant"]["id"] == lgw.org.id and b["payload"]["gateway_id"] == lgw.gateway_id
    assert r.headers["ETag"] == f'"{b["digest"]}"'
    # ETag → 304
    r2 = lgw.request("GET", "/edge/v1/bundle", extra={"If-None-Match": r.headers["ETag"]})
    assert r2.status_code == 304
    # bramka widzi w rejestrze wersję pakietu i heartbeat
    row = admin_fetch("SELECT bundle_version, last_seen_at FROM gateways WHERE id = $1", uuid.UUID(lgw.gateway_id))[0]
    assert row["bundle_version"] and row["last_seen_at"]


def test_rejects_bad_signature_replay_and_skew(api, lgw):
    other = Ed25519PrivateKey.generate()
    good = lgw.headers("GET", API_PREFIX + "/edge/v1/bundle")
    bad = dict(good, **{"X-GovAI-Signature": base64.b64encode(other.sign(b"x")).decode()})
    assert api.get("/edge/v1/bundle", headers=bad).status_code == 401
    # powtórzony nonce
    assert api.get("/edge/v1/bundle", headers=good).status_code == 200
    assert api.get("/edge/v1/bundle", headers=good).status_code == 401
    # stary znacznik czasu
    old = lgw.headers("GET", API_PREFIX + "/edge/v1/bundle", ts=int(time.time()) - 3600)
    assert api.get("/edge/v1/bundle", headers=old).status_code == 401
    # bez nagłówków
    assert api.get("/edge/v1/bundle").status_code == 401


def test_revoked_gateway_is_rejected(api, org_a, lgw):
    assert api.post(f"/gateways/{lgw.gateway_id}/revoke", headers=auth(org_a.admin_token)).status_code == 200
    assert lgw.request("GET", "/edge/v1/bundle").status_code == 401


def test_commands_roundtrip(api, org_a, lgw):
    r = api.post(f"/gateways/{lgw.gateway_id}/commands", headers=auth(org_a.admin_token),
                 json={"command": "set_log_level", "params": {"level": "debug", "evil": "x"}})
    assert r.status_code == 201, r.text
    cmd_id = r.json()["id"]
    assert r.json()["params"] == {"level": "DEBUG"}
    bad = api.post(f"/gateways/{lgw.gateway_id}/commands", headers=auth(org_a.admin_token), json={"command": "rm -rf"})
    assert bad.status_code == 422
    got = lgw.request("GET", "/edge/v1/commands").json()["commands"]
    assert [c["id"] for c in got] == [cmd_id]
    ack = lgw.request("POST", f"/edge/v1/commands/{cmd_id}/ack", {"ok": True, "result": {"applied": "DEBUG"}})
    assert ack.status_code == 200 and ack.json()["status"] == "acked"
    assert lgw.request("GET", "/edge/v1/commands").json()["commands"] == []
    listed = api.get(f"/gateways/{lgw.gateway_id}/commands", headers=auth(org_a.token)).json()
    assert listed[0]["status"] == "acked"


def _event(agent_id: str, seq: int, **over):
    base = {"event_id": str(uuid.uuid4()), "seq": seq, "time": datetime.now(timezone.utc).isoformat(),
            "agent_id": agent_id, "agent_name": "lgw-agent", "event_type": "call_completed", "policy_result": "allowed",
            "pii_categories": ["PERSON"], "pii_count": 1, "input_hash": "a" * 32, "model_used": "gpt-4.1-mini",
            "tokens_in": 10, "tokens_out": 5, "cost_eur": 0.0001,
            "metadata": {"attribution": {"feature": "x", "end_user": "p:abc"}, "pii_profile": "legacy:mask",
                         "prompt": "TAJNA TREŚĆ", "attribution_extra": "nie"}}
    base.update(over)
    return base


def test_events_import_metadata_only_idempotent_with_gaps(api, org_a, org_b, lgw):
    e1, e2, e4 = _event(org_a.agent_id, 1), _event(org_a.agent_id, 2), _event(org_a.agent_id, 4)
    r = lgw.request("POST", "/edge/v1/events", {"events": [e1, e2, e4]})
    assert r.status_code == 200, r.text
    assert r.json() == {"imported": 3, "skipped_duplicates": 0, "gaps": 1, "last_seq": 4}
    rows = admin_fetch("SELECT tenant_id::text, metadata::text AS m, agent_id::text FROM audit_log WHERE call_id = $1", uuid.UUID(e1["event_id"]))
    assert rows and rows[0]["tenant_id"] == org_a.id and rows[0]["agent_id"] == org_a.agent_id
    assert "TAJNA" not in rows[0]["m"] and "attribution_extra" not in rows[0]["m"]
    assert json.loads(rows[0]["m"])["gateway_id"] == lgw.gateway_id
    # ponowna wysyłka tej samej partii — nic nie dubluje
    r = lgw.request("POST", "/edge/v1/events", {"events": [e1, e2]})
    assert r.json()["imported"] == 0 and r.json()["skipped_duplicates"] == 2
    assert admin_val("SELECT count(*) FROM audit_log WHERE call_id = $1", uuid.UUID(e1["event_id"])) == 1
    assert admin_val("SELECT event_gaps FROM gateways WHERE id = $1", uuid.UUID(lgw.gateway_id)) == 1
    # zdarzenie o nieznanym typie / nadmiarowe pole treści na górze — odrzucone całą partią
    assert lgw.request("POST", "/edge/v1/events", {"events": [_event(org_a.agent_id, 5, event_type="exfil")]}).status_code == 422
    # agent innej organizacji w zdarzeniu — audit_log.agent_id nie ma FK, więc API musi to sprawdzić samo:
    # cała partia odrzucona, nic nie zapisane, sekwencja bez zmian
    foreign = _event(org_b.agent_id, 6)
    r = lgw.request("POST", "/edge/v1/events", {"events": [foreign]})
    assert r.status_code == 422, r.text
    # (inne testy celowo tworzą w audycie A wpisy unknown_agent z agentem B przez bramkę hostowaną —
    # sprawdzamy więc konkretnie nasze zdarzenie, nie wszystkie wiersze)
    assert admin_val("SELECT count(*) FROM audit_log WHERE call_id = $1", uuid.UUID(foreign["event_id"])) == 0
    assert admin_val("SELECT last_event_seq FROM gateways WHERE id = $1", uuid.UUID(lgw.gateway_id)) == 4
    # LGW ≥ 0.2.0 raportuje odmowę cyklu życia (034) — platforma musi ją przyjąć
    r = lgw.request("POST", "/edge/v1/events", {"events": [_event(org_a.agent_id, 7, event_type="agent_not_approved", policy_result="blocked",
                                                                 block_reason_code="agent_not_approved", block_reason_params={"stage": "proposed", "reason": "not_approved"})]})
    assert r.status_code == 200, r.text
    assert admin_val("SELECT last_event_seq FROM gateways WHERE id = $1", uuid.UUID(lgw.gateway_id)) == 7


def test_oversight_event_creates_case_without_content(api, org_a, lgw):
    oid = str(uuid.uuid4())
    ev = _event(org_a.agent_id, 10, kind="oversight", event_type="oversight_pending", policy_result="oversight_required",
                oversight_id=oid, decision_type="llm_call",
                ttl_expires_at=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat())
    r = lgw.request("POST", "/edge/v1/events", {"events": [ev]})
    assert r.status_code == 200, r.text
    row = admin_fetch("SELECT tenant_id::text, status::text, agent_decision FROM oversight_queue WHERE id = $1", uuid.UUID(oid))[0]
    assert row["tenant_id"] == org_a.id and row["status"] == "pending"
    assert "TAJNA" not in row["agent_decision"] and lgw.gateway_id in row["agent_decision"]
    admin_fetch("DELETE FROM oversight_queue WHERE id = $1", uuid.UUID(oid))


def test_rotate_key_requires_old_signature_and_new_proof(api, lgw):
    new_key = Ed25519PrivateKey.generate()
    new_pub = base64.b64encode(new_key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
    proof = base64.b64encode(new_key.sign(b"govai-edge-rotate-v1\n" + f"{lgw.gateway_id}\n{lgw.pubkey_b64()}".encode())).decode()
    # zły dowód (podpis innym kluczem niż zgłaszany) → 401, klucz bez zmian
    other = Ed25519PrivateKey.generate()
    bad_proof = base64.b64encode(other.sign(b"govai-edge-rotate-v1\n" + f"{lgw.gateway_id}\n{lgw.pubkey_b64()}".encode())).decode()
    r = lgw.request("POST", "/edge/v1/rotate-key", {"signing_pubkey": new_pub, "encryption_pubkey": new_pub, "proof": bad_proof})
    assert r.status_code == 401
    assert lgw.request("GET", "/edge/v1/commands").status_code == 200
    # poprawna rotacja: stary klucz przestaje działać, nowy działa
    r = lgw.request("POST", "/edge/v1/rotate-key", {"signing_pubkey": new_pub, "encryption_pubkey": new_pub, "proof": proof})
    assert r.status_code == 200, r.text
    assert lgw.request("GET", "/edge/v1/commands").status_code == 401
    lgw.key = new_key
    assert lgw.request("GET", "/edge/v1/commands").status_code == 200
    assert admin_fetch("SELECT signing_pubkey FROM gateways WHERE id = $1", uuid.UUID(lgw.gateway_id))[0]["signing_pubkey"] == new_pub


def test_heartbeat_updates_state(api, lgw):
    r = lgw.request("POST", "/edge/v1/heartbeat", {"gateway_version": "0.1.0", "outbox_pending": 3, "bundle_digest": "f" * 64})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True and r.json()["bundle_current"] is False
    row = admin_fetch("SELECT gateway_version, outbox_pending FROM gateways WHERE id = $1", uuid.UUID(lgw.gateway_id))[0]
    assert row["gateway_version"] == "0.1.0" and row["outbox_pending"] == 3


def test_heartbeat_reports_budget_blocked_agents(api, org_a, lgw):
    """Budżet (030): platforma zwraca bramce agentów w trybie block z wydatkiem >= budżet (ze zdarzeń importowanych)."""
    agent = org_a.agent_own_model_id
    patch = lambda body: api.patch(f"/agents/{agent}/registry", headers=auth(org_a.admin_token), json=body)
    try:
        assert patch({"monthly_budget_eur": 0.01, "budget_enforcement": "block"}).status_code == 200
        r = lgw.request("POST", "/edge/v1/events", {"events": [_event(agent, 1, cost_eur=0.05)]})
        assert r.status_code == 200, r.text
        hb = lgw.request("POST", "/edge/v1/heartbeat", {"gateway_version": "0.1.4"})
        assert hb.status_code == 200, hb.text
        assert agent in hb.json()["budget_blocked"] and org_a.agent_id not in hb.json()["budget_blocked"]
        # pakiet niesie tryb budżetu (bramka lokalna sprawdza go przed listą z heartbeatu)
        b = lgw.request("GET", "/edge/v1/bundle")
        assert next(a for a in b.json()["payload"]["agents"] if a["id"] == agent)["budget_enforcement"] == "block"
        # zdarzenie budget_exceeded z bramki lokalnej jest importowane
        r = lgw.request("POST", "/edge/v1/events", {"events": [_event(agent, 2, event_type="budget_exceeded",
                                                                       policy_result="blocked", cost_eur=None)]})
        assert r.status_code == 200 and r.json()["imported"] == 1, r.text
        assert patch({"budget_enforcement": "alert"}).status_code == 200
        hb = lgw.request("POST", "/edge/v1/heartbeat", {"gateway_version": "0.1.4"})
        assert agent not in hb.json()["budget_blocked"]
    finally:
        patch({"monthly_budget_eur": 0, "budget_enforcement": "alert"})


def test_journal_anchors_recorded_and_isolated(api, org_a, org_b, lgw):
    h1, h2, h1b = "a" * 64, "b" * 64, "c" * 64
    hb = lambda seq, head: lgw.request("POST", "/edge/v1/heartbeat", {"gateway_version": "0.1.0", "journal_head": {"seq": seq, "head": head}})
    assert hb(1, h1).json()["journal_anchor"] == "new"
    assert hb(1, h1).json()["journal_anchor"] == "same"
    assert hb(1, h1b).json()["journal_anchor"] == "conflict"      # ten sam seq, inny skrót → dziennik przepisany
    assert hb(2, h2).json()["journal_anchor"] == "new"
    # kotwica wstecz (dziennik skrócony) — nie nadpisuje, zgłaszana
    assert hb(1, h1).json()["journal_anchor"] == "same"
    r = lgw.request("POST", "/edge/v1/heartbeat", {"journal_head": {"seq": 0, "head": h1}})
    assert r.status_code == 422
    # bramka pobiera swoje kotwice (verify-journal); zapisane są wyłącznie oryginalne
    got = lgw.request("GET", "/edge/v1/journal-anchors").json()["anchors"]
    assert [(a["seq"], a["head"]) for a in got] == [(1, h1), (2, h2)]
    assert lgw.request("GET", "/edge/v1/journal-anchors", extra=None).status_code == 200
    # panel: administrator własnej organizacji widzi kotwice; inna organizacja — 404 (RLS)
    assert len(api.get(f"/gateways/{lgw.gateway_id}/journal-anchors", headers=auth(org_a.token)).json()) == 2
    assert api.get(f"/gateways/{lgw.gateway_id}/journal-anchors", headers=auth(org_b.admin_token)).status_code == 404
    assert admin_fetch("SELECT count(*) AS n FROM gateway_journal_anchors WHERE gateway_id = $1", uuid.UUID(lgw.gateway_id))[0]["n"] == 2


def test_oversight_content_token_and_decision_command(api, org_a, org_b, lgw):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    # sprawa nadzoru z bramki → gateway_id w kolejce; bez content_url → 409
    oid = str(uuid.uuid4())
    ev = _event(org_a.agent_id, 1, kind="oversight", event_type="oversight_pending", policy_result="oversight_required",
                oversight_id=oid, decision_type="Wywołanie agenta HIGH",
                ttl_expires_at=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat())
    assert lgw.request("POST", "/edge/v1/events", {"events": [ev]}).status_code == 200
    row = admin_fetch("SELECT gateway_id FROM oversight_queue WHERE id = $1", uuid.UUID(oid))[0]
    assert str(row["gateway_id"]) == lgw.gateway_id
    assert api.post(f"/oversight/{oid}/content-token", headers=auth(org_a.token)).status_code == 409
    # adres podglądu: walidacja (https albo http dla hostów lokalnych/bez kropki), inna organizacja nie widzi bramki
    bad = api.patch(f"/gateways/{lgw.gateway_id}", headers=auth(org_a.admin_token), json={"content_url": "http://lgw.firma.pl:8001"})
    assert bad.status_code == 422
    assert api.patch(f"/gateways/{lgw.gateway_id}", headers=auth(org_b.admin_token), json={"content_url": "https://x.y"}).status_code == 404
    ok = api.patch(f"/gateways/{lgw.gateway_id}", headers=auth(org_a.admin_token), json={"content_url": "http://lgw-test:8001/"})
    assert ok.status_code == 200 and ok.json()["content_url"] == "http://lgw-test:8001"
    pending = api.get("/oversight/pending", headers=auth(org_a.token)).json()
    mine = next(t for t in pending if t["id"] == oid)
    assert mine["gateway_id"] == lgw.gateway_id and mine["gateway_content_url"] == "http://lgw-test:8001"
    # token podglądu: EdDSA kluczem platformy, aud = bramka, sub = sprawa, link z tokenem we fragmencie
    r = api.post(f"/oversight/{oid}/content-token", headers=auth(org_a.token))
    assert r.status_code == 200, r.text
    url = r.json()["url"]
    assert url.startswith(f"http://lgw-test:8001/oversight/{oid}#token=")
    token = url.split("#token=")[1]
    h, p, s = token.split(".")
    pad = lambda x: x + "=" * (-len(x) % 4)
    payload = json.loads(base64.urlsafe_b64decode(pad(p)))
    assert payload["aud"] == lgw.gateway_id and payload["sub"] == oid and payload["exp"] - payload["iat"] == 300
    key = api.get("/edge/v1/bundle-key").json()["public_key"]
    Ed25519PublicKey.from_public_bytes(base64.b64decode(key)).verify(base64.urlsafe_b64decode(pad(s)), f"{h}.{p}".encode())
    # inna organizacja: sprawa niewidoczna
    assert api.post(f"/oversight/{oid}/content-token", headers=auth(org_b.token)).status_code == 404
    # decyzja w Core → polecenie oversight_decision dla bramki (bez komentarza)
    api.post(f"/oversight/{oid}/start-review", headers=auth(org_a.token))
    r = api.post(f"/oversight/{oid}/review", headers=auth(org_a.token), json={"action": "rejected", "comment": "treść poufna"})
    assert r.status_code == 200, r.text
    cmds = lgw.request("GET", "/edge/v1/commands").json()["commands"]
    dec = [c for c in cmds if c["command"] == "oversight_decision"]
    assert len(dec) == 1 and dec[0]["params"] == {"oversight_id": oid, "action": "rejected"}
    assert "poufna" not in json.dumps(cmds)
