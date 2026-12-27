"""
Integracje (053): webhooki zdarzeń (podpis HMAC, idempotencja, ponowienia, wyłączenie po porażkach i po 410, filtr typów
i wagi, rotacja sekretu, zdarzenie testowe, ochrona SSRF) i eksport do Microsoft Sentinel (token Entra + Logs Ingestion
na podstawionym serwerze, kursor bez dziur po porażce), izolacja organizacji i brak sekretów / treści w odpowiedziach.

Odbiorca testowy to serwer HTTP w wątku kontenera testów — API łączy się z nim po adresie IP w sieci dockera, więc
organizacja testowa dostaje nadpisanie integrations.allow_private_targets = true (w SaaS ustawia je tylko platforma);
domyślne odrzucenie adresu prywatnego sprawdza organizacja B. Pętla integracji jest wołana jawnie przez
POST /platform/integrations/run (super-admin), a źródła zdarzeń mają 3 s opóźnienia — stąd krótkie pauzy.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import socket
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import admin_fetch, admin_val, auth
from test_platform import super_org  # noqa: F401 — fixture super-admina (z MFA)

LAG = 4.0


class _Receiver:
    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.ingest_status = 204
        recv = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):  # cisza w logu testów
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                recv.requests.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()},
                                      "body": body})
                if self.path.endswith("/oauth2/v2.0/token"):
                    out = json.dumps({"access_token": "test-token", "expires_in": 3600}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(out)
                    return
                if self.path.startswith("/dataCollectionRules/"):
                    self.send_response(recv.ingest_status)
                    self.end_headers()
                    return
                code = {"/ok": 200, "/fail": 500, "/gone": 410}.get(self.path.split("?")[0], 404)
                self.send_response(code)
                self.end_headers()
                self.wfile.write(b"ok" if code == 200 else b"nope")

        self.server = ThreadingHTTPServer(("0.0.0.0", 0), H)
        self.port = self.server.server_address[1]
        self.ip = socket.gethostbyname(socket.gethostname())
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def url(self, path: str) -> str:
        return f"http://{self.ip}:{self.port}{path}"

    def hooks(self, path: str) -> list[dict]:
        return [r for r in self.requests if r["path"] == path]

    def ingests(self) -> list[dict]:
        return [r for r in self.requests if r["path"].startswith("/dataCollectionRules/")]


@pytest.fixture(scope="module")
def receiver():
    r = _Receiver()
    yield r
    r.server.shutdown()


@pytest.fixture(scope="module")
def private_ok(org_a):
    """Organizacja A może kierować integracje na adres w sieci dockera (nadpisanie ustawienia tylko na czas modułu)."""
    tid = uuid.UUID(org_a.id)
    for key, val in (("integrations.allow_private_targets", "true"), ("integrations.webhook_max_failures", "2")):
        admin_val("""INSERT INTO app_settings_values (tenant_id, key, value) VALUES ($1, $2, $3::jsonb)
                     ON CONFLICT (tenant_id, key) DO UPDATE SET value = EXCLUDED.value""", tid, key, val)
    yield
    admin_val("DELETE FROM app_settings_values WHERE tenant_id = $1 AND key LIKE 'integrations.%'", tid)
    # porządek: bez aktywnych integracji pętla w CI nie zbiera zdarzeń organizacji A
    admin_val("DELETE FROM webhook_endpoints WHERE tenant_id = $1", tid)
    admin_val("UPDATE siem_connectors SET enabled = false WHERE tenant_id = $1", tid)


def _run(api, super_org):
    r = api.post("/platform/integrations/run", headers=auth(super_org.token))
    assert r.status_code == 200, r.text
    return r.json()


def _incident(api, org, title: str, severity: str = "critical") -> str:
    r = api.post("/incidents", headers=auth(org.token), json={"title": title, "severity": severity, "kind": "security"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _verify(secret: str, req: dict) -> bool:
    parts = dict(p.split("=", 1) for p in req["headers"]["x-govai-signature"].split(",") if p.startswith("t="))
    ts = parts["t"]
    sigs = [p.split("=", 1)[1] for p in req["headers"]["x-govai-signature"].split(",") if p.startswith("v1=")]
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + req["body"], hashlib.sha256).hexdigest()
    return expected in sigs


def test_ssrf_default_rejects_private_targets(api, org_b):
    h = auth(org_b.token)
    for url in ("https://127.0.0.1/hook", "https://169.254.169.254/latest", "https://10.1.2.3/x", "http://example.com/x",
                "https://localhost:8443/x"):
        r = api.post("/integrations/webhooks", headers=h,
                     json={"name": "x", "url": url, "event_types": ["incident.opened"]})
        assert r.status_code == 422, (url, r.text)
    r = api.post("/integrations/webhooks", headers=h, json={"name": "x", "url": "https://example.com/x",
                                                            "event_types": ["nope.unknown"]})
    assert r.status_code == 422


def test_webhooks_signature_filter_idempotency_retry_disable(api, org_a, org_b, super_org, receiver, private_ok):
    h = auth(org_a.token)
    _run(api, super_org)                                    # nic jeszcze nie ma — kursory i tak nie istnieją
    r = api.post("/integrations/webhooks", headers=h, json={
        "name": "SIEM-hook", "url": receiver.url("/ok"),
        "event_types": ["incident.opened", "call.blocked", "call.pii_detected", "provider.health_changed"],
        "min_severity": "low"})
    assert r.status_code == 201, r.text
    ok = r.json()
    secret = ok.pop("secret")
    assert secret.startswith("whsec_") and ok["secret_last4"] == secret[-4:]
    got = api.get(f"/integrations/webhooks/{ok['id']}", headers=h)
    assert got.status_code == 200 and secret not in got.text and "secret" not in got.json()
    high = api.post("/integrations/webhooks", headers=h, json={
        "name": "high-only", "url": receiver.url("/ok?high"), "event_types": ["*"], "min_severity": "high"}).json()

    _run(api, super_org)                                    # pierwszy przebieg z integracją: kursory = teraz
    marker = f"PROMPT-{uuid.uuid4().hex[:8]}"
    inc_title = f"{org_a.marker} incydent integracji"
    _incident(api, org_a, inc_title)
    admin_val("""INSERT INTO audit_log (tenant_id, agent_id, agent_name, call_id, event_type, policy_result, block_reason,
                                        pii_categories, pii_count, model_used)
                 VALUES ($1, $2, 'iso', gen_random_uuid(), 'blocked', 'blocked', $3, ARRAY['PERSON'], 1, 'm')""",
              uuid.UUID(org_a.id), uuid.UUID(org_a.agent_id), marker)
    admin_val("UPDATE providers SET is_healthy = false WHERE id = $1", uuid.UUID(org_a.provider_id))
    time.sleep(LAG)
    _run(api, super_org)
    admin_val("UPDATE providers SET is_healthy = true WHERE id = $1", uuid.UUID(org_a.provider_id))

    hooks = receiver.hooks("/ok")
    types = sorted(json.loads(x["body"])["type"] for x in hooks)
    assert "incident.opened" in types and "call.blocked" in types, types
    for x in hooks:
        assert _verify(secret, x), "podpis HMAC niezgodny"
        env = json.loads(x["body"])
        assert x["headers"]["x-govai-event-id"] == env["id"] and env["schema"] == "govai.event.v1"
        assert env["tenant"]["id"] == org_a.id
        assert marker not in x["body"].decode(), "treść (block_reason) nie może trafić do webhooka"
    opened = next(json.loads(x["body"]) for x in hooks if json.loads(x["body"])["type"] == "incident.opened")
    assert opened["subject"]["name"] == inc_title and opened["severity"] == "critical"
    # zdrowie dostawcy: pierwsza obserwacja tylko zapisuje stan — zmiana zdarzeniem dopiero w kolejnym przebiegu
    _run(api, super_org)

    # filtr wagi: odbiorca „high” dostał incydent krytyczny, ale nie blokadę (medium)
    high_types = [json.loads(x["body"])["type"] for x in receiver.hooks("/ok?high")]
    assert "incident.opened" in high_types and "call.blocked" not in high_types

    # idempotencja: kolejny przebieg nie dubluje
    n = len(receiver.hooks("/ok"))
    time.sleep(LAG)
    _run(api, super_org)
    assert len(receiver.hooks("/ok")) == n
    ids = [x["headers"]["x-govai-event-id"] for x in receiver.hooks("/ok")]
    assert len(ids) == len(set(ids))

    # zdarzenie testowe + rotacja sekretu (dwa podpisy v1 przez okres nakładania)
    t1 = api.post(f"/integrations/webhooks/{ok['id']}/test", headers=h).json()
    assert t1["ok"] is True and t1["status_code"] == 200
    rot = api.post(f"/integrations/webhooks/{ok['id']}/rotate-secret", headers=h).json()
    new_secret = rot["secret"]
    assert new_secret != secret and rot["rotation_overlap_until"]
    api.post(f"/integrations/webhooks/{ok['id']}/test", headers=h)
    last = receiver.hooks("/ok")[-1]
    assert _verify(new_secret, last) and _verify(secret, last)

    # ponowienia i wyłączenie po N porażkach (nadpisanie: 2) + powiadomienie
    fail = api.post("/integrations/webhooks", headers=h, json={
        "name": "fails", "url": receiver.url("/fail"), "event_types": ["incident.opened"]}).json()
    _incident(api, org_a, f"{org_a.marker} drugi incydent")
    time.sleep(LAG)
    _run(api, super_org)
    d = api.get(f"/integrations/webhooks/{fail['id']}/deliveries", headers=h).json()
    assert d and d[0]["status"] == "pending" and d[0]["attempts"] == 1 and d[0]["status_code"] == 500
    admin_val("UPDATE webhook_deliveries SET next_attempt_at = NOW() WHERE endpoint_id = $1", uuid.UUID(fail["id"]))
    _run(api, super_org)
    ep = api.get(f"/integrations/webhooks/{fail['id']}", headers=h).json()
    assert ep["enabled"] is False and ep["disabled_reason"] == "too_many_failures"
    notes = api.get("/notifications", headers=h).json()["items"]
    assert any(n["kind"] == "integration.disabled" and n["object_id"] == fail["id"] for n in notes)
    # ręczne ponowienie wraca do kolejki
    assert api.post(f"/integrations/webhooks/{fail['id']}/deliveries/{d[0]['id']}/retry", headers=h).status_code == 200

    # 410 Gone wyłącza od razu
    gone = api.post("/integrations/webhooks", headers=h, json={
        "name": "gone", "url": receiver.url("/gone"), "event_types": ["incident.opened"]}).json()
    _incident(api, org_a, f"{org_a.marker} trzeci incydent")
    time.sleep(LAG)
    _run(api, super_org)
    assert api.get(f"/integrations/webhooks/{gone['id']}", headers=h).json()["disabled_reason"] == "gone"

    # izolacja: B nie widzi odbiorców A, nie ma ich na liście, cudze zdarzenia nie trafiają do B
    hb = auth(org_b.token)
    assert api.get(f"/integrations/webhooks/{ok['id']}", headers=hb).status_code == 404
    assert api.get(f"/integrations/webhooks/{ok['id']}/deliveries", headers=hb).status_code == 404
    assert api.post(f"/integrations/webhooks/{ok['id']}/test", headers=hb).status_code == 404
    assert api.get("/integrations/webhooks", headers=hb).json() == []
    assert all(json.loads(x["body"])["tenant"]["id"] == org_a.id for x in receiver.requests if x["path"].startswith("/ok"))

    # dziennik zmian konfiguracji
    audit = api.get("/integrations/overview", headers=h).json()["audit"]
    assert {"webhook.created", "webhook.secret_rotated"} <= {a["action"] for a in audit}
    assert secret not in json.dumps(audit) and new_secret not in json.dumps(audit)

    for e in (ok, high, fail, gone):
        assert api.delete(f"/integrations/webhooks/{e['id']}", headers=h).status_code == 200


def test_sentinel_export_cursor_and_secrets(api, org_a, org_b, super_org, receiver, private_ok):
    h = auth(org_a.token)
    client_secret = f"cs-{uuid.uuid4().hex}"
    body = {"dce_url": receiver.url(""), "dcr_immutable_id": "dcr-0123abcd", "entra_tenant_id": "contoso-test",
            "client_id": "app-123", "client_secret": client_secret, "authority_host": receiver.url(""),
            "event_types": ["incident.opened", "integration.test"], "min_severity": "info"}
    assert api.put("/integrations/sentinel", headers=h, json={**body, "client_secret": None}).status_code == 422
    r = api.put("/integrations/sentinel", headers=h, json=body)
    assert r.status_code == 200, r.text
    conn = r.json()["connector"]
    assert conn["secret_set"] and conn["secret_last4"] == client_secret[-4:] and client_secret not in r.text
    for path in ("/integrations/sentinel", "/integrations/overview"):
        assert client_secret not in api.get(path, headers=h).text

    t = api.post("/integrations/sentinel/test", headers=h).json()
    assert t["ok"] is True, t
    tok = [x for x in receiver.requests if x["path"].endswith("/contoso-test/oauth2/v2.0/token")]
    assert tok and b"client_credentials" in tok[-1]["body"]
    rows = json.loads(receiver.ingests()[-1]["body"])
    assert rows[0]["EventType"] == "integration.test" and rows[0]["SchemaVersion"] == "govai.event.v1"
    assert receiver.ingests()[-1]["headers"]["authorization"] == "Bearer test-token"
    assert "/streams/Custom-GovAIEvents_CL" in receiver.ingests()[-1]["path"]

    _run(api, super_org)
    title1 = f"{org_a.marker} sentinel-1"
    _incident(api, org_a, title1)
    time.sleep(LAG)
    _run(api, super_org)
    sent = [row for x in receiver.ingests() for row in json.loads(x["body"])]
    assert any(row["EventType"] == "incident.opened" and row["SubjectName"] == title1 for row in sent)
    c1 = api.get("/integrations/sentinel", headers=h).json()["connector"]
    assert c1["sent_total"] >= 1 and c1["last_error"] is None

    # porażka nie przesuwa kursora; po naprawie zdarzenie dociera (bez dziur)
    receiver.ingest_status = 500
    title2 = f"{org_a.marker} sentinel-2"
    _incident(api, org_a, title2)
    time.sleep(LAG)
    _run(api, super_org)
    c2 = api.get("/integrations/sentinel", headers=h).json()["connector"]
    assert c2["last_error"] and c2["cursor_seq"] == c1["cursor_seq"]
    receiver.ingest_status = 204
    admin_val("UPDATE siem_connectors SET last_error_at = NOW() - interval '2 hours' WHERE tenant_id = $1",
              uuid.UUID(org_a.id))
    _run(api, super_org)
    c3 = api.get("/integrations/sentinel", headers=h).json()["connector"]
    assert c3["last_error"] is None and c3["cursor_seq"] > c1["cursor_seq"]
    sent = [row for x in receiver.ingests() for row in json.loads(x["body"])]
    assert any(row["SubjectName"] == title2 for row in sent)

    # izolacja
    hb = auth(org_b.token)
    assert api.get("/integrations/sentinel", headers=hb).json()["connector"] is None
    assert api.post("/integrations/sentinel/test", headers=hb).status_code == 404
    assert all(row["TenantSlug"] == org_a.slug for x in receiver.ingests() for row in json.loads(x["body"]))
    assert api.post("/integrations/sentinel/disable", headers=h).json()["connector"]["enabled"] is False


def test_event_catalog_and_permissions(api, org_a, org_b):
    cat = api.get("/integrations/event-types", headers=auth(org_a.token)).json()
    names = {x["type"] for x in cat["types"]}
    assert {"call.blocked", "incident.opened", "kri.breach_opened", "credential.revoked", "gateway.offline"} <= names
    assert all(x["example"]["schema"] == "govai.event.v1" for x in cat["types"])
    # zdarzenia trzymane per organizacja (RLS): B nie widzi strumienia A
    rows = admin_fetch("SELECT count(*) AS n FROM integration_events WHERE tenant_id = $1", uuid.UUID(org_b.id))
    assert rows[0]["n"] == 0
