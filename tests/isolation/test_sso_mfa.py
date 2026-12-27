"""
SSO (OIDC, authorization code + PKCE) i MFA TOTP (048).

Dostawca OIDC jest podstawiony: mały serwer HTTP w procesie testów (discovery, JWKS, endpoint tokenu) z kluczem RSA
generowanym w teście; API łączy się z nim po adresie IP kontenera testów (SSO_ALLOW_HTTP=1 — tylko testy/CI).
Przeglądarkę udaje test: start → odczyt parametrów z przekierowania → kod wydany przez podstawionego dostawcę →
callback → kod wymiany → /auth/sso/exchange.

Testy SSO działają na organizacji A z unikalną domeną testową (konta partnera i administratora A mają inną domenę,
więc wymuszenie SSO ich nie dotyczy); konfiguracja jest usuwana po module.
"""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import socket
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from conftest import API_URL, admin_fetch, admin_val, auth, enroll_mfa, login, mfa_token, totp_code
from test_platform import super_org  # noqa: F401 — fixture platformy (super-admin z MFA)

CLIENT_ID = "govai-test-client"
CLIENT_SECRET = "s3cret-" + secrets.token_hex(8)
RETURN = "https://app.govai.test"


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _sign(claims: dict, key, kid: str) -> str:
    header = _b64(json.dumps({"alg": "RS256", "kid": kid, "typ": "JWT"}).encode())
    body = _b64(json.dumps(claims).encode())
    sig = key.sign(f"{header}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{header}.{body}.{_b64(sig)}"


class FakeIdp:
    """Podstawiony dostawca OIDC: discovery, JWKS, token endpoint (z weryfikacją PKCE i sekretu klienta)."""

    def __init__(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = "k1"
        self.codes: dict[str, dict] = {}
        ip = socket.gethostbyname(socket.gethostname())
        self.server = ThreadingHTTPServer(("0.0.0.0", 0), self._handler())
        self.issuer = f"http://{ip}:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def jwk(self) -> dict:
        n = self.key.public_key().public_numbers()
        return {"kty": "RSA", "kid": self.kid, "use": "sig", "alg": "RS256",
                "n": _b64(n.n.to_bytes((n.n.bit_length() + 7) // 8, "big")), "e": _b64(n.e.to_bytes(3, "big"))}

    def issue_code(self, challenge: str, claims: dict, sign_with=None) -> str:
        code = secrets.token_urlsafe(16)
        self.codes[code] = {"challenge": challenge, "claims": claims, "key": sign_with or self.key}
        return code

    def _handler(self):
        idp = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, status: int, data: dict):
                raw = json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if self.path == "/.well-known/openid-configuration":
                    return self._json(200, {"issuer": idp.issuer, "authorization_endpoint": f"{idp.issuer}/authorize",
                                            "token_endpoint": f"{idp.issuer}/token", "jwks_uri": f"{idp.issuer}/jwks"})
                if self.path == "/jwks":
                    return self._json(200, {"keys": [idp.jwk()]})
                self._json(404, {})

            def do_POST(self):
                form = {k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode()).items()}
                entry = idp.codes.pop(form.get("code", ""), None)
                if not entry or form.get("client_id") != CLIENT_ID or form.get("client_secret") != CLIENT_SECRET:
                    return self._json(400, {"error": "invalid_grant"})
                challenge = _b64(hashlib.sha256(form.get("code_verifier", "").encode()).digest())
                if challenge != entry["challenge"]:
                    return self._json(400, {"error": "invalid_grant", "error_description": "pkce"})
                self._json(200, {"id_token": _sign(entry["claims"], entry["key"], idp.kid), "token_type": "Bearer"})

        return H


@pytest.fixture(scope="module")
def idp():
    server = FakeIdp()
    yield server
    server.server.shutdown()


@pytest.fixture(scope="module")
def sso_domain(org_a, super_org, idp):  # noqa: F811
    """Organizacja A z dostawcą OIDC i zweryfikowaną domeną testową; sprzątanie po module."""
    domain = f"sso-{secrets.token_hex(4)}.isolation.test"
    h = auth(org_a.token)
    r = httpx.put(f"{API_URL}/sso", headers=h, timeout=30, json={
        "provider_kind": "oidc", "display_name": "Test IdP", "issuer": idp.issuer, "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET, "default_role": "associate", "enabled": True})
    assert r.status_code == 200, r.text
    r = httpx.post(f"{API_URL}/sso/domains", headers=h, json={"domain": domain}, timeout=30)
    assert r.status_code == 201, r.text
    did = r.json()["id"]
    r = httpx.post(f"{API_URL}/platform/tenants/{org_a.id}/sso/domains/{did}/verify",
                   headers=auth(super_org.token), timeout=30)
    assert r.status_code == 200, r.text
    yield domain
    httpx.delete(f"{API_URL}/sso", headers=h, timeout=30)
    admin_val("DELETE FROM tenant_sso_domains WHERE domain = $1", domain)
    admin_val("UPDATE users SET sso_exempt = false WHERE tenant_id = $1", uuid.UUID(org_a.id))


def _user(org, email: str, password: str | None = None) -> str:
    r = httpx.post(f"{API_URL}/auth/users", headers=auth(org.token), timeout=30, json={
        "email": email, "full_name": "SSO test", "role": "associate", "password": password or "Haslo-testowe-123"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _sso_login(idp: FakeIdp, slug: str, client_id: str = CLIENT_ID, **claim_overrides) -> tuple[str, str]:
    """Przepływ przeglądarki; zwraca (parametr z przekierowania na panel: sso_code|sso_error, wartość), bind_secret."""
    bind_secret = secrets.token_urlsafe(32)
    bind = hashlib.sha256(bind_secret.encode()).hexdigest()
    with httpx.Client(base_url=API_URL, timeout=30, follow_redirects=False) as c:
        r = c.get(f"/auth/sso/{slug}/start", params={"bind": bind, "return": RETURN})
        assert r.status_code == 302, r.text
        q = {k: v[0] for k, v in parse_qs(urlsplit(r.headers["location"]).query).items()}
        assert "sso_error" not in q, q
        assert q["code_challenge_method"] == "S256" and q["client_id"] == client_id
        now = int(time.time())
        claims = {"iss": idp.issuer, "aud": client_id, "sub": secrets.token_hex(8), "iat": now, "exp": now + 300,
                  "nonce": q["nonce"]}
        sign_with = claim_overrides.pop("_sign_with", None)
        claims.update(claim_overrides)
        code = idp.issue_code(q["code_challenge"], claims, sign_with)
        cb = c.get("/auth/sso/callback", params={"code": code, "state": q["state"]})
    assert cb.status_code == 302, cb.text
    loc = urlsplit(cb.headers["location"])
    assert f"{loc.scheme}://{loc.netloc}" == RETURN and loc.path == "/login"
    out = {k: v[0] for k, v in parse_qs(loc.query).items()}
    key = "sso_code" if "sso_code" in out else "sso_error"
    return (key, out[key]), bind_secret


def _exchange(code: str, bind_secret: str) -> httpx.Response:
    return httpx.post(f"{API_URL}/auth/sso/exchange", json={"code": code, "bind_secret": bind_secret}, timeout=30)


# ── SSO ───────────────────────────────────────────────────────────────────────

def test_sso_config_secret_never_returned_and_isolation(api, org_a, org_b, sso_domain):
    r = api.get("/sso", headers=auth(org_a.token))
    assert r.status_code == 200
    body = r.json()
    assert body["config"]["has_client_secret"] is True and CLIENT_SECRET not in r.text
    assert "client_secret" not in body["config"] and "client_secret_encrypted" not in body["config"]
    assert [d["domain"] for d in body["domains"]] == [sso_domain] and body["domains"][0]["verified"] is True
    assert body["domains"][0]["txt_name"] == f"_govai-verification.{sso_domain}"
    # organizacja B nie widzi konfiguracji ani domeny A; domena A jest dla B zajęta (409)
    rb = api.get("/sso", headers=auth(org_b.token))
    assert rb.status_code == 200 and rb.json()["config"] is None and sso_domain not in rb.text
    assert api.post("/sso/domains", headers=auth(org_b.token), json={"domain": sso_domain}).status_code == 409
    did = body["domains"][0]["id"]
    assert api.delete(f"/sso/domains/{did}", headers=auth(org_b.token)).status_code == 404
    # bez uprawnienia sso.manage (associate) — 403
    assoc = f"assoc-{secrets.token_hex(3)}@isolation.test"
    _user(org_a, assoc, "Haslo-testowe-123")
    assert api.get("/sso", headers=auth(login(assoc, "Haslo-testowe-123").json()["access_token"])).status_code == 403
    # walidacja: wystawca bez http(s), wymuszenie bez konta awaryjnego
    bad = {"provider_kind": "oidc", "display_name": "x", "issuer": "ftp://idp", "client_id": "x"}
    assert api.put("/sso", headers=auth(org_b.token), json=bad).status_code == 422
    cfg = {"provider_kind": "oidc", "display_name": "Test IdP", "issuer": body["config"]["issuer"], "client_id": CLIENT_ID,
           "default_role": "associate", "enabled": True, "enforce": True}
    r = api.put("/sso", headers=auth(org_a.token), json=cfg)
    assert r.status_code == 422, r.text            # brak aktywnego konta awaryjnego
    # preset Entra: issuer wyliczany z identyfikatora katalogu
    entra = {"provider_kind": "entra", "display_name": "Entra", "entra_tenant_id": "00000000-0000-0000-0000-000000000001",
             "client_id": "x", "default_role": "associate"}
    r = api.put("/sso", headers=auth(org_b.token), json=entra)
    assert r.status_code == 200 and r.json()["config"]["issuer"] == \
        "https://login.microsoftonline.com/00000000-0000-0000-0000-000000000001/v2.0"
    assert api.delete("/sso", headers=auth(org_b.token)).status_code == 200


def test_sso_discover(api, org_a, sso_domain):
    r = api.post("/auth/sso/discover", json={"email": f"kto-kolwiek@{sso_domain}"})
    assert r.json() == {"sso": True, "provider": "Test IdP", "tenant_slug": org_a.slug}
    assert api.post("/auth/sso/discover", json={"email": "x@nieznana-domena.test"}).json() == {"sso": False}
    assert api.post("/auth/sso/discover", json={"email": "bez-malpy"}).json() == {"sso": False}


def test_sso_full_flow_and_one_time_exchange(api, org_a, idp, sso_domain):
    email = f"anna-{secrets.token_hex(3)}@{sso_domain}"
    _user(org_a, email)
    (key, code), bind_secret = _sso_login(idp, org_a.slug, email=email)
    assert key == "sso_code", code
    assert _exchange(code, "zly-sekret").status_code == 401           # inna przeglądarka
    (key, code), bind_secret = _sso_login(idp, org_a.slug, email=email)
    r = _exchange(code, bind_secret)
    assert r.status_code == 200, r.text
    token = r.json()["access_token"]
    me = api.get("/auth/me", headers=auth(token)).json()
    assert me["email"] == email and me["tenant"]["id"] == org_a.id and me["auth_method"] == "sso"
    assert _exchange(code, bind_secret).status_code == 401              # kod jednorazowy
    # odświeżenie zachowuje sposób logowania
    r = api.post("/auth/refresh", json={"refresh_token": r.json()["refresh_token"]})
    assert api.get("/auth/me", headers=auth(r.json()["access_token"])).json()["auth_method"] == "sso"
    # dziennik logowań organizacji
    ev = api.get("/sso/events", headers=auth(org_a.token)).json()
    assert any(e["email"] == email and e["method"] == "sso" and e["result"] == "ok" for e in ev)


@pytest.mark.parametrize("case", ["nonce", "aud", "iss", "signature", "expired"])
def test_sso_rejects_bad_id_token(org_a, idp, sso_domain, case):
    email = f"bad-{case}-{secrets.token_hex(3)}@{sso_domain}"
    _user(org_a, email)
    over = {"email": email}
    now = int(time.time())
    if case == "nonce":
        over["nonce"] = "inny"
    elif case == "aud":
        over["aud"] = "inny-klient"
    elif case == "iss":
        over["iss"] = "https://inny.idp.test"
    elif case == "signature":
        over["_sign_with"] = idp.other_key
    elif case == "expired":
        over.update(iat=now - 3600, exp=now - 600)
    (key, value), _ = _sso_login(idp, org_a.slug, **over)
    assert (key, value) == ("sso_error", "invalid_token")


def test_sso_domain_account_and_jit(api, org_a, idp, sso_domain):
    (key, value), _ = _sso_login(idp, org_a.slug, email="obcy@inna-domena.test")
    assert (key, value) == ("sso_error", "domain_not_allowed")
    newcomer = f"nowy-{secrets.token_hex(3)}@{sso_domain}"
    (key, value), _ = _sso_login(idp, org_a.slug, email=newcomer)
    assert (key, value) == ("sso_error", "no_account")
    cfg = api.get("/sso", headers=auth(org_a.token)).json()["config"]
    body = {k: cfg[k] for k in ("provider_kind", "display_name", "issuer", "client_id", "scopes", "email_claim",
                                "name_claim", "default_role", "enabled")} | {"jit_provisioning": True}
    assert api.put("/sso", headers=auth(org_a.token), json=body).status_code == 200
    try:
        (key, code), bind_secret = _sso_login(idp, org_a.slug, email=newcomer, name="Nowy Użytkownik")
        assert key == "sso_code", code
        token = _exchange(code, bind_secret).json()["access_token"]
        me = api.get("/auth/me", headers=auth(token)).json()
        assert me["email"] == newcomer and me["full_name"] == "Nowy Użytkownik" and me["roles"] == ["associate"]
    finally:
        assert api.put("/sso", headers=auth(org_a.token), json=body | {"jit_provisioning": False}).status_code == 200


def test_sso_enforce_blocks_password_except_break_glass(api, org_a, idp, sso_domain):
    pw = "Haslo-testowe-123"
    member = f"czlonek-{secrets.token_hex(3)}@{sso_domain}"
    breakglass = f"awaryjne-{secrets.token_hex(3)}@{sso_domain}"
    _user(org_a, member, pw)
    bg_id = _user(org_a, breakglass, pw)
    assert api.put(f"/sso/exempt/{bg_id}", headers=auth(org_a.token), json={"exempt": True}).status_code == 200
    cfg = api.get("/sso", headers=auth(org_a.token)).json()["config"]
    body = {k: cfg[k] for k in ("provider_kind", "display_name", "issuer", "client_id", "scopes", "email_claim",
                                "name_claim", "default_role", "enabled")}
    assert api.put("/sso", headers=auth(org_a.token), json=body | {"enforce": True}).status_code == 200
    try:
        r = login(member, pw)
        assert r.status_code == 403 and r.headers.get("x-govai-error") == "sso_required"
        assert login(breakglass, pw).status_code == 200
        # ostatniego konta awaryjnego nie da się zdjąć, gdy SSO jest wymuszone
        assert api.put(f"/sso/exempt/{bg_id}", headers=auth(org_a.token), json={"exempt": False}).status_code == 422
        # konta spoza domeny (partner A) logują się jak dotąd
        assert login(org_a.email, org_a.password).status_code == 200
    finally:
        assert api.put("/sso", headers=auth(org_a.token), json=body | {"enforce": False}).status_code == 200


# ── MFA ───────────────────────────────────────────────────────────────────────

def test_mfa_enroll_two_step_login_reuse_and_recovery(api, org_a):
    email, pw = f"mfa-{secrets.token_hex(3)}@isolation.test", "Haslo-testowe-123"
    _user(org_a, email, pw)
    token = login(email, pw).json()["access_token"]
    assert api.get("/auth/me", headers=auth(token)).json()["mfa_enabled"] is False
    secret, codes = enroll_mfa(token)
    assert len(codes) == 10 and len(set(codes)) == 10
    me = api.get("/auth/me", headers=auth(token)).json()
    assert me["mfa_enabled"] is True and me["recovery_codes_left"] == 10
    assert api.post("/auth/mfa/enroll", headers=auth(token)).status_code == 409
    # hasło już nie wystarcza
    r = login(email, pw)
    assert r.status_code == 200 and r.json()["mfa_required"] is True and "access_token" not in r.json()
    pending = r.json()["mfa_token"]
    assert api.post("/auth/login/mfa", json={"mfa_token": pending, "code": "000000"}).status_code == 401
    good = totp_code(secret)
    r = api.post("/auth/login/mfa", json={"mfa_token": pending, "code": good})
    assert r.status_code == 200, r.text
    assert api.get("/auth/me", headers=auth(r.json()["access_token"])).json()["auth_method"] == "mfa"
    # ten sam kod drugi raz — odrzucony
    assert api.post("/auth/login/mfa", json={"mfa_token": login(email, pw).json()["mfa_token"], "code": good}).status_code == 401
    # kod zapasowy — jednorazowy
    rc = codes[0]
    r = api.post("/auth/login/mfa", json={"mfa_token": login(email, pw).json()["mfa_token"], "recovery_code": rc})
    assert r.status_code == 200, r.text
    assert api.post("/auth/login/mfa", json={"mfa_token": login(email, pw).json()["mfa_token"],
                                             "recovery_code": rc}).status_code == 401
    token = r.json()["access_token"]
    assert api.get("/auth/me", headers=auth(token)).json()["recovery_codes_left"] == 9
    # token pośredni nie jest sesją
    assert api.get("/agents", headers=auth(pending)).status_code == 401
    # wyłączenie: hasło + kod
    assert api.post("/auth/mfa/disable", headers=auth(token), json={"password": "zle", "code": totp_code(secret, 1)}).status_code == 401
    assert api.post("/auth/mfa/disable", headers=auth(token), json={"password": pw, "code": totp_code(secret, 1)}).status_code == 200
    r = login(email, pw)
    assert r.status_code == 200 and "access_token" in r.json()


def test_mfa_attempt_limit(api, org_a):
    email, pw = f"mfa-lock-{secrets.token_hex(3)}@isolation.test", "Haslo-testowe-123"
    _user(org_a, email, pw)
    secret, _ = enroll_mfa(login(email, pw).json()["access_token"])
    for _ in range(5):
        r = api.post("/auth/login/mfa", json={"mfa_token": login(email, pw).json()["mfa_token"], "code": "123456"})
        assert r.status_code in (401, 429)
    r = api.post("/auth/login/mfa", json={"mfa_token": login(email, pw).json()["mfa_token"], "code": totp_code(secret)})
    assert r.status_code == 429


def _act(super_org, tenant_id: str) -> dict:  # noqa: F811
    """Super-admin (z MFA) w kontekście organizacji — wymóg MFA organizacji go nie ogranicza."""
    r = httpx.post(f"{API_URL}/platform/tenants/{tenant_id}/enter", headers=auth(super_org.token), timeout=30)
    assert r.status_code == 200, r.text
    return auth(r.json()["access_token"])


def test_org_require_mfa_restricts_session_until_enrolled(api, org_a, super_org):  # noqa: F811
    email, pw = f"mfa-req-{secrets.token_hex(3)}@isolation.test", "Haslo-testowe-123"
    _user(org_a, email, pw)
    h_act = _act(super_org, org_a.id)
    assert api.put("/settings/security.require_mfa", headers=h_act, json={"value": True}).status_code == 200
    try:
        token = login(email, pw).json()["access_token"]
        r = api.get("/agents", headers=auth(token))
        assert r.status_code == 403 and r.headers.get("x-govai-error") == "mfa_setup_required"
        me = api.get("/auth/me", headers=auth(token)).json()
        assert me["mfa_required"] is True and me["mfa_setup_required"] is True
        secret, _ = enroll_mfa(token)
        assert api.get("/agents", headers=auth(token)).status_code == 200      # ograniczenie znika od razu
        # wymaganego MFA nie da się wyłączyć
        assert api.post("/auth/mfa/disable", headers=auth(token),
                        json={"password": pw, "code": totp_code(secret, 1)}).status_code == 403
        # partner A bez MFA też jest teraz ograniczony
        assert api.get("/agents", headers=auth(org_a.token)).status_code == 403
    finally:
        assert api.put("/settings/security.require_mfa", headers=h_act, json={"value": False}).status_code == 200
    assert api.get("/agents", headers=auth(org_a.token)).status_code == 200


def test_super_admin_must_enroll_and_platform_reset(api, org_a, super_org):  # noqa: F811
    email, pw = f"sa-{secrets.token_hex(3)}@isolation.test", "Haslo-testowe-123"
    uid = _user(org_a, email, pw)
    admin_val("UPDATE users SET is_super_admin = true WHERE id = $1", uuid.UUID(uid))
    try:
        token = login(email, pw).json()["access_token"]
        r = api.get("/platform/tenants", headers=auth(token))
        assert r.status_code == 403 and r.headers.get("x-govai-error") == "mfa_setup_required"
        secret, _ = enroll_mfa(token)
        token = mfa_token(email, pw, secret)
        assert api.get("/platform/tenants", headers=auth(token)).status_code == 200
        # reset MFA przez innego super-admina: sesje unieważnione, ponowna konfiguracja przy logowaniu
        r = api.post(f"/platform/tenants/{org_a.id}/users/{uid}/mfa/reset", headers=auth(super_org.token))
        assert r.status_code == 200 and r.json() == {"mfa_enabled": False}
        r = login(email, pw)
        assert "access_token" in r.json()
        assert api.get("/platform/tenants", headers=auth(r.json()["access_token"])).status_code == 403
        audit = api.get("/platform/audit", headers=auth(super_org.token)).json()
        assert any(a["action"] == "user.mfa_reset" for a in audit)
    finally:
        admin_val("UPDATE users SET is_super_admin = false WHERE id = $1", uuid.UUID(uid))


def test_mfa_secrets_never_exposed(api, org_a):
    rows = admin_fetch("SELECT mfa_totp_secret_encrypted FROM users WHERE mfa_totp_secret_encrypted IS NOT NULL LIMIT 1")
    assert not rows or rows[0]["mfa_totp_secret_encrypted"].startswith("v1:")
    users = api.get("/auth/users", headers=auth(org_a.token)).text
    assert "mfa_totp_secret" not in users and "code_hash" not in users
