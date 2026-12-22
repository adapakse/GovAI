"""
Logowanie jednokrotne OIDC (048): authorization code + PKCE (S256), preset Entra ID.

Przepływ (przeglądarka):
  1. panel: POST /auth/sso/discover {email} → czy domena ma SSO i dokąd startować;
     panel losuje bind_secret, trzyma go w sessionStorage i przechodzi na
     GET /auth/sso/{slug}/start?bind=sha256(bind_secret)&return=<origin panelu>
  2. start: state + nonce + code_verifier w Redis (10 min) → 302 do authorization_endpoint dostawcy
  3. dostawca → GET /auth/sso/callback?code&state: wymiana kodu (z code_verifier), weryfikacja id_token
     (podpis JWKS, iss, aud, exp, nonce, dla Entra tid), mapowanie na konto organizacji →
     jednorazowy kod wymiany (2 min) → 302 na <origin panelu>/login?sso_code=…
  4. panel: POST /auth/sso/exchange {code, bind_secret} → ta sama sesja co po haśle (amr = sso)
Wiązanie z przeglądarką przez bind (hash sekretu z sessionStorage) zamiast ciasteczka, bo adres powrotu
od dostawcy (jeden, zarejestrowany w Entra) jest inny niż subdomena organizacji.

Dokumenty discovery i JWKS są buforowane w pamięci procesu (10 min; JWKS odświeżany przy nieznanym kid).
Tokeny dostawcy nie trafiają do logów ani bazy.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
import time
from typing import Any, Optional
from urllib.parse import urlencode, urlsplit

import httpx
from jose import jwt
from jose.exceptions import JWTError

from config import settings
from services import kv
from services.secret_box import decrypt

logger = logging.getLogger(__name__)

STATE_TTL = 600
EXCHANGE_TTL = 120
CACHE_TTL = 600
HTTP_TIMEOUT = 10.0

_discovery_cache: dict[str, tuple[float, dict]] = {}
_jwks_cache: dict[str, tuple[float, dict]] = {}


class SsoError(Exception):
    """Błąd przepływu SSO; code trafia do panelu (sso_error=…) i do dziennika logowań."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


def entra_issuer(entra_tenant_id: str) -> str:
    return f"https://login.microsoftonline.com/{entra_tenant_id.strip()}/v2.0"


def check_issuer_url(issuer: str) -> str:
    issuer = (issuer or "").strip().rstrip("/")
    parts = urlsplit(issuer)
    if parts.scheme == "https" and parts.netloc:
        return issuer
    if parts.scheme == "http" and parts.netloc and settings.sso_allow_http:
        return issuer
    raise SsoError("invalid_issuer")


def redirect_uri() -> str:
    base = (settings.sso_redirect_base or settings.panel_base_url or "").rstrip("/")
    if not base:
        raise SsoError("redirect_not_configured")
    return f"{base}/api/auth/sso/callback"


def safe_return_origin(origin: Optional[str]) -> str:
    """Origin panelu, na który wracamy po zalogowaniu — tylko znane adresy (bez otwartego przekierowania)."""
    allowed = {o.rstrip("/") for o in settings.allowed_origins}
    if settings.panel_base_url:
        allowed.add(settings.panel_base_url.rstrip("/"))
    if origin:
        origin = origin.strip().rstrip("/")
        if origin in allowed:
            return origin
        parts = urlsplit(origin)
        host = (parts.hostname or "").lower()
        if parts.scheme == "https" and not parts.path and not parts.query:
            for base in settings.tenant_base_domains:
                if host == base or host.endswith("." + base):
                    return origin
    if settings.panel_base_url:
        return settings.panel_base_url.rstrip("/")
    raise SsoError("invalid_return")


async def discovery(issuer: str) -> dict:
    issuer = check_issuer_url(issuer)
    hit = _discovery_cache.get(issuer)
    if hit and hit[0] > time.time():
        return hit[1]
    try:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as c:
            r = await c.get(f"{issuer}/.well-known/openid-configuration")
        r.raise_for_status()
        doc = r.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise SsoError("provider_unreachable", type(exc).__name__) from exc
    for key in ("authorization_endpoint", "token_endpoint", "jwks_uri", "issuer"):
        if not doc.get(key):
            raise SsoError("invalid_discovery", key)
    _discovery_cache[issuer] = (time.time() + CACHE_TTL, doc)
    return doc


async def jwks(uri: str, force: bool = False) -> dict:
    hit = _jwks_cache.get(uri)
    if hit and hit[0] > time.time() and not force:
        return hit[1]
    try:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as c:
            r = await c.get(uri)
        r.raise_for_status()
        keys = r.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise SsoError("provider_unreachable", type(exc).__name__) from exc
    if not isinstance(keys, dict) or not isinstance(keys.get("keys"), list) or not keys["keys"]:
        raise SsoError("invalid_jwks")
    _jwks_cache[uri] = (time.time() + CACHE_TTL, keys)
    return keys


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def bind_hash(bind_secret: str) -> str:
    return hashlib.sha256(bind_secret.encode("utf-8")).hexdigest()


async def start(cfg: dict, tenant_slug: str, bind: str, return_origin: str, login_hint: Optional[str] = None) -> str:
    """URL autoryzacji u dostawcy; stan przepływu w Redis."""
    if not bind or len(bind) != 64:
        raise SsoError("invalid_bind")
    doc = await discovery(cfg["issuer"])
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    await kv.client().set(f"sso:state:{state}", json.dumps({
        "tenant_id": str(cfg["tenant_id"]), "tenant_slug": tenant_slug, "nonce": nonce, "verifier": verifier,
        "bind": bind, "return": return_origin,
    }), ex=STATE_TTL)
    params = {
        "response_type": "code", "client_id": cfg["client_id"], "redirect_uri": redirect_uri(),
        "scope": cfg["scopes"] or "openid email profile", "state": state, "nonce": nonce,
        "code_challenge": challenge, "code_challenge_method": "S256", "response_mode": "query",
    }
    if login_hint:
        params["login_hint"] = login_hint
    return f"{doc['authorization_endpoint']}?{urlencode(params)}"


async def pop_state(state: str) -> dict:
    if not state:
        raise SsoError("invalid_state")
    raw = await kv.client().getdel(f"sso:state:{state}")
    if not raw:
        raise SsoError("invalid_state")
    return json.loads(raw)


async def exchange_code(cfg: dict, code: str, verifier: str) -> str:
    """Wymiana kodu na tokeny u dostawcy; zwraca surowy id_token."""
    doc = await discovery(cfg["issuer"])
    form = {
        "grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri(),
        "client_id": cfg["client_id"], "code_verifier": verifier,
    }
    if cfg.get("client_secret_encrypted"):
        form["client_secret"] = decrypt(cfg["client_secret_encrypted"])
    try:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as c:
            r = await c.post(doc["token_endpoint"], data=form, headers={"Accept": "application/json"})
    except httpx.HTTPError as exc:
        raise SsoError("provider_unreachable", type(exc).__name__) from exc
    if r.status_code != 200:
        # treść błędu dostawcy bez tokenów — tylko kod błędu OAuth
        err = ""
        try:
            err = str(r.json().get("error", ""))[:80]
        except ValueError:
            pass
        raise SsoError("token_exchange_failed", err or str(r.status_code))
    id_token = (r.json() or {}).get("id_token")
    if not id_token:
        raise SsoError("token_exchange_failed", "no id_token")
    return id_token


async def validate_id_token(cfg: dict, id_token: str, nonce: str) -> dict:
    doc = await discovery(cfg["issuer"])
    try:
        header = jwt.get_unverified_header(id_token)
    except JWTError as exc:
        raise SsoError("invalid_token", "header") from exc
    if header.get("alg") not in ("RS256", "RS384", "RS512", "ES256", "ES384", "PS256"):
        raise SsoError("invalid_token", "alg")
    keys = await jwks(doc["jwks_uri"])
    kid = header.get("kid")
    if kid and not any(k.get("kid") == kid for k in keys["keys"]):
        keys = await jwks(doc["jwks_uri"], force=True)     # rotacja kluczy u dostawcy
    try:
        claims = jwt.decode(
            id_token, keys, algorithms=[header["alg"]], audience=cfg["client_id"], issuer=doc["issuer"],
            options={"verify_at_hash": False, "leeway": 60},
        )
    except JWTError as exc:
        raise SsoError("invalid_token", type(exc).__name__) from exc
    if not nonce or not secrets.compare_digest(str(claims.get("nonce", "")), nonce):
        raise SsoError("invalid_token", "nonce")
    if cfg["provider_kind"] == "entra" and cfg.get("entra_tenant_id"):
        if str(claims.get("tid", "")).lower() != cfg["entra_tenant_id"].strip().lower():
            raise SsoError("invalid_token", "tid")
    return claims


def claim_email(cfg: dict, claims: dict) -> str:
    candidates = [cfg.get("email_claim") or "email"]
    if cfg["provider_kind"] == "entra":
        candidates += ["email", "preferred_username", "upn"]
    for c in candidates:
        v = claims.get(c)
        if isinstance(v, str) and "@" in v:
            return v.strip().lower()
    raise SsoError("no_email")


def claim_name(cfg: dict, claims: dict, email: str) -> str:
    v = claims.get(cfg.get("name_claim") or "name")
    return v.strip()[:200] if isinstance(v, str) and v.strip() else email


def mapped_roles(cfg: dict, claims: dict) -> list[str]:
    """Role GOVai z grup dostawcy (mapa grupa → kod roli); pusta lista = rola domyślna."""
    gclaim = cfg.get("groups_claim")
    mapping = cfg.get("group_role_map") or {}
    if not gclaim or not mapping:
        return []
    groups = claims.get(gclaim) or []
    if isinstance(groups, str):
        groups = [groups]
    return sorted({mapping[g] for g in groups if isinstance(g, str) and g in mapping})


async def put_exchange(user_id: str, bind: str) -> str:
    code = secrets.token_urlsafe(32)
    await kv.client().set(f"sso:x:{code}", json.dumps({"user_id": user_id, "bind": bind}), ex=EXCHANGE_TTL)
    return code


async def pop_exchange(code: str, bind_secret: str) -> str:
    raw = await kv.client().getdel(f"sso:x:{code}") if code else None
    if not raw:
        raise SsoError("invalid_code")
    data = json.loads(raw)
    if not bind_secret or not secrets.compare_digest(bind_hash(bind_secret), data["bind"]):
        raise SsoError("invalid_bind")
    return data["user_id"]


async def test_config(issuer: str) -> dict:
    """Test konfiguracji z panelu: discovery + JWKS (bez logowania)."""
    doc = await discovery(issuer)
    keys = await jwks(doc["jwks_uri"], force=True)
    return {"issuer": doc["issuer"], "authorization_endpoint": doc["authorization_endpoint"],
            "keys": len(keys["keys"])}


def email_domain(email: str) -> str:
    return email.rsplit("@", 1)[-1].strip().lower() if "@" in (email or "") else ""


def tenant_id_from_claims(claims: dict) -> Optional[Any]:
    return claims.get("tid")
