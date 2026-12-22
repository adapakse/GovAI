"""
Logowanie jednokrotne (048).

Publiczne (bez JWT, platform_db — logowanie):
  POST /auth/sso/discover {email}              czy domena e-mail ma SSO (bez ujawniania, czy konto istnieje)
  GET  /auth/sso/{slug}/start?bind=&return=    302 do dostawcy tożsamości (state, nonce, PKCE w Redis)
  GET  /auth/sso/callback?code=&state=         od dostawcy: weryfikacja id_token → 302 do panelu z kodem wymiany
  POST /auth/sso/exchange {code, bind_secret}  kod wymiany → sesja GOVai (amr = sso)

Konfiguracja organizacji (sso.manage):
  GET/PUT/DELETE /sso, POST /sso/test, POST /sso/domains, DELETE /sso/domains/{id},
  POST /sso/domains/{id}/verify (rekord TXT), PUT /sso/exempt/{user_id}, GET /sso/events
Sekret klienta jest tylko zapisywany (secret_box) — nigdy nie wraca w odpowiedzi.
"""
from __future__ import annotations

import logging
import re
import uuid
from typing import Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from database import platform_db, tenant_db
from dependencies.auth import CurrentUser, require_permission
from i18n import t
from repositories import sso_repository as repo
from services import permissions, secret_box, sso
from services.auth_service import create_user, generate_temporary_password, get_identity
from services.sso import SsoError
from services.tenant_host import request_host, slug_from_host

logger = logging.getLogger(__name__)
public = APIRouter(prefix="/auth/sso", tags=["auth"])
router = APIRouter(prefix="/sso", tags=["sso"])

LEGACY_ROLES = {"partner", "associate", "compliance_officer", "it_admin", "reviewer"}
TXT_PREFIX = "_govai-verification"
_DOMAIN_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")
_ENTRA_TID_RE = re.compile(r"^([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[a-z0-9.-]+\.[a-z]{2,})$")


def _ip(request: Request) -> Optional[str]:
    return request.client.host if request.client else None


def _err(code: str, status: int, **params) -> HTTPException:
    return HTTPException(status, t(f"sso.errors.{code}", **params))


# ── Publiczne: przepływ logowania ───────────────────────────────────────────────

class DiscoverRequest(BaseModel):
    email: str = Field(max_length=254)


@public.post("/discover")
async def discover(body: DiscoverRequest, request: Request):
    domain = sso.email_domain(body.email)
    if not domain:
        return {"sso": False}
    host_slug = slug_from_host(request_host(request.headers))
    async with platform_db():
        tenant_id = None
        if host_slug:
            from repositories import auth_repository as auth_repo
            tenant_id = await auth_repo.tenant_id_by_slug(host_slug)
            if tenant_id is None:
                return {"sso": False}
        row = await repo.discover_platform(domain, str(tenant_id) if tenant_id else None)
    if not row:
        return {"sso": False}
    return {"sso": True, "provider": row["display_name"], "tenant_slug": row["slug"]}


def _login_redirect(origin: str, **params) -> RedirectResponse:
    return RedirectResponse(f"{origin}/login?{urlencode(params)}", status_code=302)


@public.get("/{slug}/start")
async def start(slug: str, request: Request, bind: str = Query(..., min_length=64, max_length=64),
                return_: Optional[str] = Query(None, alias="return"), login_hint: Optional[str] = Query(None, max_length=254)):
    try:
        origin = sso.safe_return_origin(return_)
    except SsoError as exc:
        raise _err(exc.code, 400)
    async with platform_db():
        cfg = await repo.config_by_slug_platform(slug)
    if not cfg:
        return _login_redirect(origin, sso_error="sso_disabled")
    try:
        url = await sso.start(dict(cfg), slug, bind.lower(), origin, login_hint)
    except SsoError as exc:
        logger.warning("SSO start %s: %s %s", slug, exc.code, exc.detail)
        return _login_redirect(origin, sso_error=exc.code)
    return RedirectResponse(url, status_code=302)


async def _jit_user(tenant_id: str, cfg: dict, email: str, name: str, claims: dict) -> str:
    """Konto zakładane przy pierwszym logowaniu (JIT) — w kontekście organizacji; role z mapy grup albo domyślna."""
    roles = sso.mapped_roles(cfg, claims) or [cfg["default_role"]]
    async with tenant_db(tenant_id):
        roles = [r for r in roles if await repo.role_exists(r)]
        if not roles:
            raise SsoError("no_role")
        legacy = roles[0] if roles[0] in LEGACY_ROLES else "reviewer"
        created = await create_user(email=email, full_name=name, role=legacy, password=generate_temporary_password(),
                                    department=None, phone=None, created_by=None)
        await repo.set_user_roles(created["id"], roles)
    return created["id"]


@public.get("/callback")
async def callback(request: Request, state: str = "", code: str = "", error: str = ""):
    try:
        st = await sso.pop_state(state)
    except SsoError as exc:
        try:
            return _login_redirect(sso.safe_return_origin(None), sso_error=exc.code)
        except SsoError:
            raise _err(exc.code, 400)
    origin, tenant_id = st["return"], st["tenant_id"]
    email: Optional[str] = None
    user_id: Optional[str] = None
    try:
        async with platform_db():
            cfg = await repo.config_by_tenant_platform(tenant_id)
        if not cfg:
            raise SsoError("sso_disabled")
        cfg = dict(cfg)
        if error:
            raise SsoError("provider_error", error[:80])
        if not code:
            raise SsoError("invalid_code")
        id_token = await sso.exchange_code(cfg, code, st["verifier"])
        claims = await sso.validate_id_token(cfg, id_token, st["nonce"])
        email = sso.claim_email(cfg, claims)
        domain = sso.email_domain(email)
        async with platform_db():
            dom = await repo.tenant_domain_platform(tenant_id, domain)
            existing = await repo.user_in_tenant_platform(tenant_id, email) if dom else None
        if not dom:
            raise SsoError("domain_not_allowed")
        if existing:
            if existing["status"] != "active":
                raise SsoError("account_inactive")
            user_id = str(existing["id"])
        elif cfg["jit_provisioning"] and dom["verified"]:
            user_id = await _jit_user(tenant_id, cfg, email, sso.claim_name(cfg, claims, email), claims)
        else:
            raise SsoError("no_account")
        xcode = await sso.put_exchange(user_id, st["bind"])
    except SsoError as exc:
        logger.warning("SSO callback (organizacja %s): %s %s", tenant_id, exc.code, exc.detail)
        async with platform_db():
            await repo.log_event(tenant_id, user_id, email, "sso", "failed", exc.code, _ip(request))
        return _login_redirect(origin, sso_error=exc.code)
    async with platform_db():
        await repo.log_event(tenant_id, user_id, email, "sso", "ok", None, _ip(request))
    return _login_redirect(origin, sso_code=xcode)


class ExchangeRequest(BaseModel):
    code: str = Field(max_length=200)
    bind_secret: str = Field(max_length=200)


@public.post("/exchange")
async def exchange(body: ExchangeRequest, request: Request):
    from routers.auth import _ensure_active, issue_session
    try:
        user_id = await sso.pop_exchange(body.code, body.bind_secret)
    except SsoError as exc:
        raise _err(exc.code, 401)
    async with platform_db():
        user = await get_identity(user_id)
    if not user:
        raise _err("no_account", 401)
    _ensure_active(user)
    host_slug = slug_from_host(request_host(request.headers))
    if host_slug is not None and host_slug != user["tenant_slug"]:
        raise HTTPException(403, t("auth.errors.tenant_host_mismatch"))
    return await issue_session(user, request, "sso")


# ── Konfiguracja organizacji ────────────────────────────────────────────────────

class SsoConfigIn(BaseModel):
    provider_kind: str = Field(pattern="^(entra|oidc)$")
    display_name: str = Field(min_length=1, max_length=80)
    entra_tenant_id: Optional[str] = Field(default=None, max_length=100)
    issuer: Optional[str] = Field(default=None, max_length=300)
    client_id: str = Field(min_length=1, max_length=200)
    # None = bez zmian, "" = usuń (klient publiczny), tekst = nowy sekret
    client_secret: Optional[str] = Field(default=None, max_length=500)
    scopes: str = Field(default="openid email profile", max_length=200)
    email_claim: str = Field(default="email", max_length=60)
    name_claim: str = Field(default="name", max_length=60)
    groups_claim: Optional[str] = Field(default=None, max_length=60)
    group_role_map: dict[str, str] = Field(default_factory=dict)
    default_role: str = Field(default="associate", max_length=60)
    enabled: bool = False
    enforce: bool = False
    jit_provisioning: bool = False


def _config_out(cfg) -> Optional[dict]:
    if not cfg:
        return None
    d = {k: cfg[k] for k in ("provider_kind", "display_name", "entra_tenant_id", "issuer", "client_id", "scopes",
                             "email_claim", "name_claim", "groups_claim", "group_role_map", "default_role",
                             "enabled", "enforce", "jit_provisioning", "last_test_ok", "last_test_error")}
    d["has_client_secret"] = bool(cfg["client_secret_encrypted"])
    for k in ("last_test_at", "created_at", "updated_at"):
        d[k] = cfg[k].isoformat() if cfg[k] else None
    return d


def _domain_out(r) -> dict:
    return {"id": str(r["id"]), "domain": r["domain"], "verified": r["verified"],
            "verified_at": r["verified_at"].isoformat() if r["verified_at"] else None,
            "verified_by": r["verified_by"],
            "txt_name": f"{TXT_PREFIX}.{r['domain']}", "txt_value": f"govai-verification={r['verify_token']}"}


@router.get("")
async def get_sso(user: CurrentUser = Depends(require_permission(permissions.SSO_MANAGE))):
    cfg = await repo.get_config()
    try:
        redirect = sso.redirect_uri()
    except SsoError:
        redirect = None
    return {
        "config": _config_out(cfg),
        "domains": [_domain_out(r) for r in await repo.list_domains()],
        "exempt_users": [{"id": str(r["id"]), "email": r["email"], "full_name": r["full_name"], "status": r["status"]}
                         for r in await repo.exempt_users()],
        "redirect_uri": redirect,
    }


@router.put("")
async def put_sso(body: SsoConfigIn, user: CurrentUser = Depends(require_permission(permissions.SSO_MANAGE))):
    current = await repo.get_config()
    if body.provider_kind == "entra":
        tid = (body.entra_tenant_id or "").strip().lower()
        if not _ENTRA_TID_RE.match(tid):
            raise _err("invalid_entra_tenant", 422)
        issuer = sso.entra_issuer(tid)
    else:
        tid = None
        try:
            issuer = sso.check_issuer_url(body.issuer or "")
        except SsoError:
            raise _err("invalid_issuer", 422)
    for role in {body.default_role, *body.group_role_map.values()}:
        if not await repo.role_exists(role):
            raise _err("unknown_role", 422, role=role)
    if "openid" not in body.scopes.split():
        raise _err("scope_openid", 422)
    if body.enforce:
        if not body.enabled:
            raise _err("enforce_needs_enabled", 422)
        if not await repo.has_verified_domain():
            raise _err("enforce_needs_domain", 422)
        if await repo.active_exempt_count() < 1:
            raise _err("enforce_needs_exempt", 422)
    if body.client_secret is None:
        secret_enc = current["client_secret_encrypted"] if current else None
    elif body.client_secret == "":
        secret_enc = None
    else:
        if not secret_box.is_configured():
            raise _err("secret_box_missing", 500)
        secret_enc = secret_box.encrypt(body.client_secret)
    await repo.upsert_config({
        "provider_kind": body.provider_kind, "display_name": body.display_name.strip(), "entra_tenant_id": tid,
        "issuer": issuer, "client_id": body.client_id.strip(), "client_secret_encrypted": secret_enc,
        "scopes": " ".join(body.scopes.split()), "email_claim": body.email_claim, "name_claim": body.name_claim,
        "groups_claim": body.groups_claim or None, "group_role_map": body.group_role_map,
        "default_role": body.default_role, "enabled": body.enabled, "enforce": body.enforce,
        "jit_provisioning": body.jit_provisioning,
    })
    logger.info("Konfiguracja SSO organizacji %s zmieniona przez %s", user.tenant_slug, user.email)
    return await get_sso(user)


@router.delete("")
async def delete_sso(user: CurrentUser = Depends(require_permission(permissions.SSO_MANAGE))):
    await repo.delete_config()
    return {"deleted": True}


@router.post("/test")
async def test_sso(user: CurrentUser = Depends(require_permission(permissions.SSO_MANAGE))):
    cfg = await repo.get_config()
    if not cfg:
        raise _err("not_configured", 404)
    try:
        result = await sso.test_config(cfg["issuer"])
        await repo.set_test_result(True, None)
        return {"ok": True, **result}
    except SsoError as exc:
        await repo.set_test_result(False, exc.code)
        return {"ok": False, "error": exc.code}


class DomainIn(BaseModel):
    domain: str = Field(min_length=3, max_length=253)


@router.post("/domains", status_code=201)
async def add_domain(body: DomainIn, user: CurrentUser = Depends(require_permission(permissions.SSO_MANAGE))):
    domain = body.domain.strip().lower().rstrip(".")
    if not _DOMAIN_RE.match(domain):
        raise _err("invalid_domain", 422)
    if await repo.domain_taken(domain):
        raise _err("domain_taken", 409)
    if any(d["domain"] == domain for d in await repo.list_domains()):
        raise _err("domain_exists", 409)
    did = await repo.add_domain(domain)
    return _domain_out(next(r for r in await repo.list_domains() if str(r["id"]) == did))


def _uuid(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise _err("domain_not_found", 404)


@router.delete("/domains/{domain_id}")
async def delete_domain(domain_id: str, user: CurrentUser = Depends(require_permission(permissions.SSO_MANAGE))):
    if not await repo.delete_domain(_uuid(domain_id)):
        raise _err("domain_not_found", 404)
    return {"deleted": True}


@router.post("/domains/{domain_id}/verify")
async def verify_domain(domain_id: str, user: CurrentUser = Depends(require_permission(permissions.SSO_MANAGE))):
    """Weryfikacja przez rekord TXT _govai-verification.<domena> = govai-verification=<token>."""
    row = await repo.get_domain(_uuid(domain_id))
    if not row:
        raise _err("domain_not_found", 404)
    if row["verified"]:
        return {"verified": True}
    expected = f"govai-verification={row['verify_token']}"
    found = False
    try:
        import dns.asyncresolver
        answers = await dns.asyncresolver.resolve(f"{TXT_PREFIX}.{row['domain']}", "TXT", lifetime=5)
        for rdata in answers:
            txt = b"".join(rdata.strings).decode("utf-8", "replace")
            if txt.strip() == expected:
                found = True
                break
    except Exception as exc:          # NXDOMAIN, timeout, brak rekordu — wynik „niezweryfikowana”
        logger.info("Weryfikacja domeny %s: %s", row["domain"], type(exc).__name__)
    if found:
        await repo.mark_domain_verified(str(row["id"]), "dns")
    return {"verified": found, "txt_name": f"{TXT_PREFIX}.{row['domain']}", "txt_value": expected}


class ExemptIn(BaseModel):
    exempt: bool


@router.put("/exempt/{user_id}")
async def set_exempt(user_id: str, body: ExemptIn, user: CurrentUser = Depends(require_permission(permissions.SSO_MANAGE))):
    try:
        uid = str(uuid.UUID(user_id))
    except ValueError:
        raise HTTPException(404, t("auth.errors.user_not_found"))
    if not body.exempt:
        cfg = await repo.get_config()
        if cfg and cfg["enforce"] and await repo.active_exempt_count() <= 1:
            exempt_ids = {str(r["id"]) for r in await repo.exempt_users()}
            if uid in exempt_ids:
                raise _err("enforce_needs_exempt", 422)
    if not await repo.set_sso_exempt(uid, body.exempt):
        raise HTTPException(404, t("auth.errors.user_not_found"))
    return {"user_id": uid, "exempt": body.exempt}


@router.get("/events")
async def events(limit: int = Query(100, ge=1, le=500),
                 user: CurrentUser = Depends(require_permission(permissions.SSO_MANAGE))):
    return [{"id": str(r["id"]), "user_id": str(r["user_id"]) if r["user_id"] else None, "email": r["email"],
             "method": r["method"], "result": r["result"], "reason": r["reason"], "ip_address": r["ip_address"],
             "created_at": r["created_at"].isoformat()} for r in await repo.list_events(limit)]
