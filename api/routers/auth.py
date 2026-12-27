"""
Router autentykacji i zarządzania użytkownikami.

Endpointy publiczne (bez JWT):
  POST /auth/login          hasło; przy włączonym MFA zwraca mfa_required + token pośredni
  POST /auth/login/mfa      drugi krok: kod TOTP albo kod zapasowy → sesja
  POST /auth/refresh

MFA własnego konta (048): POST /auth/mfa/enroll | verify | disable | recovery-codes

Endpointy wymagające JWT (dowolna rola):
  POST /auth/logout
  GET  /auth/me
  PUT  /auth/me/locale

Endpointy wymagające roli partner lub it_admin:
  GET    /auth/users
  POST   /auth/users
  PATCH  /auth/users/{id}
  POST   /auth/users/{id}/password

Endpointy wymagające roli it_admin:
  GET  /auth/api-keys
  POST /auth/api-keys
  DELETE /auth/api-keys/{id}
"""
from __future__ import annotations

import logging
import re
from contextlib import nullcontext
from typing import Optional, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from jose import JWTError
from pydantic import BaseModel, Field, field_validator

from database import platform_db, tenant_db
from dependencies.auth import CurrentUser, get_current_user, require_permission
from services import permissions
from services import workspaces
from i18n import DEFAULT_LOCALE, LOCALES, is_locale, t
from repositories import agents_repository as agents_repo
from repositories import auth_repository as auth_repo
from repositories import sso_repository as sso_repo
from services import mfa as mfa_service
from services.sso import email_domain
from services import settings_service
from services.tenant_host import request_host, slug_from_host
from services.auth_service import (
    change_password, create_api_key, create_refresh_token, create_user,
    find_login_identities, generate_temporary_password, get_identity,
    get_user_by_email, get_user_by_id, list_users, revoke_refresh_token,
    update_last_login, update_user, update_user_locale, update_user_theme, verify_api_key,
    verify_refresh_token, create_access_token, verify_password,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])

# ── Schematy wejściowe ─────────────────────────────────────────────────────────

class LoginRequest(BaseModel):
    email: str
    password: str

class RefreshRequest(BaseModel):
    refresh_token: str

class UserCreate(BaseModel):
    email: str
    full_name: str
    role: str
    # Brak hasła — generowane hasło tymczasowe (zwracane raz, wymuszona zmiana)
    password: Optional[str] = None
    department: Optional[str] = None
    phone: Optional[str] = None

    @field_validator("role")
    @classmethod
    def valid_role(cls, v: str) -> str:
        allowed = {"partner", "associate", "compliance_officer", "it_admin", "reviewer"}
        if v not in allowed:
            raise ValueError(t("auth.errors.invalid_role", allowed=allowed))
        return v

    @field_validator("password")
    @classmethod
    def password_strength(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and len(v) < 12:
            raise ValueError(t("auth.errors.password_too_short", min=12))
        return v

class UserUpdate(BaseModel):
    full_name: Optional[str] = None
    role: Optional[str] = None
    status: Optional[str] = None
    department: Optional[str] = None
    phone: Optional[str] = None

    @field_validator("role")
    @classmethod
    def valid_role(cls, v: Optional[str]) -> Optional[str]:
        if v is not None:
            allowed = {"partner", "associate", "compliance_officer", "it_admin", "reviewer"}
            if v not in allowed:
                raise ValueError(t("auth.errors.invalid_role", allowed=allowed))
        return v

    @field_validator("status")
    @classmethod
    def valid_status(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in {"active", "suspended", "pending"}:
            raise ValueError(t("auth.errors.invalid_status"))
        return v

class PasswordChange(BaseModel):
    new_password: str

    @field_validator("new_password")
    @classmethod
    def password_strength(cls, v: str) -> str:
        if len(v) < 12:
            raise ValueError(t("auth.errors.password_too_short", min=12))
        return v

class ApiKeyCreate(BaseModel):
    name: str
    agent_id: Optional[str] = None
    expires_days: Optional[int] = None
    # Etykiety klucza do audytu bez nagłówków X-GovAI-* (E8.2): {"client": "crm-prod", "feature": "call-analysis"}
    attribution: Optional[dict] = None
    # Klucz pilotażowy (034): jedyny, którym system AI na etapie „pilot” przyjmuje ruch
    pilot: bool = False
    # Tożsamość (051): właściciel techniczny (domyślnie twórca) i środowisko
    owner_user_id: Optional[str] = None
    environment: Optional[Literal["dev", "test", "prod"]] = None
    note: Optional[str] = Field(default=None, max_length=1000)

    @field_validator("attribution")
    @classmethod
    def valid_attribution(cls, v: Optional[dict]) -> Optional[dict]:
        if v is None:
            return None
        if not isinstance(v, dict):
            raise ValueError(t("auth.errors.invalid_attribution"))
        out = {}
        for key in ("client", "feature"):
            val = v.get(key)
            if val is None or str(val).strip() == "":
                continue
            val = re.sub(r"[^\w .:/@+-]", "", str(val).strip())[:64]
            if not val:
                raise ValueError(t("auth.errors.invalid_attribution"))
            out[key] = val
        if set(v) - {"client", "feature"}:
            raise ValueError(t("auth.errors.invalid_attribution"))
        return out

class LocaleUpdate(BaseModel):
    locale: Optional[str] = None      # None = domyślny język instancji

    @field_validator("locale")
    @classmethod
    def valid_locale(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and not is_locale(v):
            raise ValueError(t("auth.errors.invalid_locale", allowed=", ".join(LOCALES)))
        return v


def _locale_fields(user: dict) -> dict:
    """Język z profilu + domyślny instancji — frontend wylicza z nich język UI."""
    return {
        "locale": user.get("locale"),
        "theme": user.get("theme"),
        "default_locale": settings_service.get_str("i18n.default_locale", DEFAULT_LOCALE),
    }

# ── Endpointy publiczne ────────────────────────────────────────────────────────

def _tenant_fields(identity: dict) -> dict:
    return {
        "is_super_admin": bool(identity.get("is_super_admin")),
        "must_change_password": bool(identity.get("must_change_password")),
        "tenant": {
            "id": str(identity["tenant_id"]),
            "slug": identity["tenant_slug"],
            "name": identity["tenant_name"],
            "is_demo": bool(identity["tenant_is_demo"]),
        },
    }


def _ensure_active(identity: dict) -> None:
    if identity["tenant_deleted_at"] is not None or identity["tenant_status"] != "active":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=t("auth.errors.tenant_inactive"))
    if identity["status"] != "active":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail=t("auth.errors.account_status", status=identity["status"]))


@router.post("/login")
async def login(body: LoginRequest, request: Request):
    """
    Logowanie — zwraca access_token (JWT, 60 min) i refresh_token (7 dni).
    Refresh token należy przechowywać bezpiecznie i używać do odnowienia sesji.

    Organizacja: na subdomenie {slug}.<domena> — tylko konta tej organizacji;
    na adresie uniwersalnym (app.<domena>) — konto o danym e-mailu i haśle
    w dowolnej organizacji (gdy pasuje kilka — trzeba użyć adresu organizacji).
    """
    host_slug = slug_from_host(request_host(request.headers))
    async with platform_db():
        tenant_id = None
        if host_slug:
            tenant_id = await auth_repo.tenant_id_by_slug(host_slug)
            if tenant_id is None:
                raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                                    detail=t("auth.errors.invalid_credentials"))
        candidates = await find_login_identities(str(body.email), tenant_id)

    matches = [c for c in candidates
               if c.get("password_hash") and verify_password(body.password, c["password_hash"])]
    if not matches:
        logger.warning("Nieudane logowanie dla: %s (IP: %s)", body.email,
                       request.client.host if request.client else "unknown")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail=t("auth.errors.invalid_credentials"))
    if len(matches) > 1:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=t("auth.errors.ambiguous_login"))

    user = matches[0]
    _ensure_active(user)
    user_id, tenant_id = str(user["id"]), str(user["tenant_id"])
    ip = request.client.host if request.client else None

    async with platform_db():
        # Organizacja wymusza SSO dla swojej domeny — hasło działa tylko dla kont awaryjnych (sso_exempt)
        domain = email_domain(user["email"])
        if domain and not user.get("sso_exempt") and await sso_repo.enforced_for_platform(tenant_id, domain):
            await sso_repo.log_event(tenant_id, user_id, user["email"], "password", "failed", "sso_required", ip)
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=t("auth.errors.sso_required"),
                                headers={"X-GovAI-Error": "sso_required"})
        if user.get("mfa_enabled"):
            await sso_repo.log_event(tenant_id, user_id, user["email"], "password", "ok", "mfa_pending", ip)
            return {"mfa_required": True, "mfa_token": mfa_service.pending_token(user_id, tenant_id),
                    "expires_in": mfa_service.PENDING_MINUTES * 60}
        await sso_repo.log_event(tenant_id, user_id, user["email"], "password", "ok", None, ip)

    logger.info("Zalogowano: %s (%s, organizacja %s)", body.email, user["role"], user["tenant_slug"])
    return await issue_session(user, request, "pwd")


async def issue_session(user: dict, request: Request, amr: str) -> dict:
    """Sesja GOVai po udanym uwierzytelnieniu (hasło, hasło + MFA, SSO) — ten sam kształt odpowiedzi."""
    user_id = str(user["id"])
    tenant_id = str(user["tenant_id"])
    access_token = create_access_token(user_id, user["email"], str(user["role"]), tenant_id, amr=amr)
    async with tenant_db(tenant_id):
        refresh_token = await create_refresh_token(
            user_id,
            tenant_id,
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("User-Agent"),
            amr=amr,
        )
        await update_last_login(user_id)
        locale_fields = _locale_fields(user)
    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "expires_in": 3600,
        "user": {
            "id": user_id,
            "email": user["email"],
            "full_name": user["full_name"],
            "role": user["role"],
            **locale_fields,
            **_tenant_fields(user),
        },
    }


class MfaLoginRequest(BaseModel):
    mfa_token: str = Field(max_length=2000)
    code: Optional[str] = Field(default=None, max_length=20)
    recovery_code: Optional[str] = Field(default=None, max_length=40)


@router.post("/login/mfa")
async def login_mfa(body: MfaLoginRequest, request: Request):
    """Drugi krok logowania: kod z aplikacji uwierzytelniającej albo jednorazowy kod zapasowy."""
    try:
        pending = mfa_service.decode_pending(body.mfa_token)
    except JWTError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=t("auth.errors.mfa_token_invalid"))
    user_id = str(pending["sub"])
    if await mfa_service.too_many_failures(user_id):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=t("auth.errors.mfa_locked"))
    ip = request.client.host if request.client else None
    async with platform_db():
        user = await get_identity(user_id)
        if not user or str(user["tenant_id"]) != str(pending.get("tenant_id")):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=t("auth.errors.mfa_token_invalid"))
        _ensure_active(user)
        if body.code:
            method, ok = "mfa", await mfa_service.check_totp(user_id, body.code)
        elif body.recovery_code:
            method, ok = "recovery_code", await mfa_service.check_recovery(user_id, body.recovery_code)
        else:
            method, ok = "mfa", False
        await sso_repo.log_event(str(user["tenant_id"]), user_id, user["email"], method, "ok" if ok else "failed",
                                 None if ok else "invalid_code", ip)
    if not ok:
        await mfa_service.record_failure(user_id)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=t("auth.errors.mfa_code_invalid"))
    await mfa_service.clear_failures(user_id)
    logger.info("Zalogowano z MFA (%s): %s", method, user["email"])
    return await issue_session(user, request, "mfa")


@router.post("/refresh")
async def refresh(body: RefreshRequest, request: Request):
    """Odnawia access_token na podstawie refresh_token."""
    async with platform_db():
        token_data = await verify_refresh_token(body.refresh_token)
        user = await get_identity(token_data["user_id"]) if token_data else None
    if not token_data:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail=t("auth.errors.invalid_refresh_token"))
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail=t("auth.errors.account_inactive"))
    _ensure_active(user)
    host_slug = slug_from_host(request_host(request.headers))
    if host_slug is not None and host_slug != user["tenant_slug"]:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=t("auth.errors.tenant_host_mismatch"))

    access_token = create_access_token(str(user["id"]), user["email"], user["role"], str(user["tenant_id"]),
                                       amr=token_data.get("amr") or "pwd")
    return {"access_token": access_token, "token_type": "bearer", "expires_in": 3600}

# ── Endpointy wymagające JWT ───────────────────────────────────────────────────

@router.post("/logout")
async def logout(body: RefreshRequest, user: CurrentUser = Depends(get_current_user, scope="function")):
    """Unieważnia refresh token (wylogowanie)."""
    async with _own_account_scope(user):
        await revoke_refresh_token(body.refresh_token)
    logger.info("Wylogowano: %s", user.email)
    return {"message": t("auth.messages.logged_out")}


def _own_account_scope(user: CurrentUser):
    """Operacje na własnym koncie. Super-admin w kontekście innej organizacji
    (acting_as) — jego rekord jest w organizacji macierzystej, niewidocznej
    w kontekście żądania (RLS), więc tryb platformy."""
    return platform_db() if user.acting_as else nullcontext()


@router.get("/me")
async def me(user: CurrentUser = Depends(get_current_user, scope="function")):
    """Dane aktualnie zalogowanego użytkownika."""
    async with _own_account_scope(user):
        full = await get_user_by_id(user.id)
        codes_left = await sso_repo.recovery_codes_left(user.id) if full and full.get("mfa_enabled") else 0
    if not full:
        return full
    full = {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in full.items()}
    return {
        **full, **_locale_fields(full),
        "auth_method": user.amr,
        "mfa_enabled": bool(full.get("mfa_enabled")),
        "mfa_required": user.is_super_admin or mfa_service.required(False),
        "mfa_setup_required": user.mfa_setup_required,
        "recovery_codes_left": codes_left,
        "must_change_password": bool(full.get("must_change_password")),
        "is_super_admin": user.is_super_admin,
        "acting_as": user.acting_as,
        "permissions": sorted(user.permissions),
        "roles": await permissions.load_user_roles(user.id),
        "workspaces": workspaces.available(user.permissions),
        "tenant": {"id": user.tenant_id, "slug": user.tenant_slug, "name": user.tenant_name,
                   "is_demo": user.tenant_is_demo},
    }


@router.put("/me/locale")
async def set_my_locale(body: LocaleUpdate, user: CurrentUser = Depends(get_current_user, scope="function")):
    """Zmiana języka interfejsu zalogowanego użytkownika (null = domyślny instancji)."""
    async with _own_account_scope(user):
        await update_user_locale(user.id, body.locale)
        full = await get_user_by_id(user.id)
    return {
        "id": str(full["id"]),
        "email": full["email"],
        "full_name": full["full_name"],
        "role": full["role"],
        **_locale_fields(full),
    }

class ThemeUpdate(BaseModel):
    # Motyw interfejsu (036): light | dark; None = domyślny (jasny)
    theme: Optional[Literal["light", "dark"]] = None


@router.put("/me/theme")
async def set_my_theme(body: ThemeUpdate, user: CurrentUser = Depends(get_current_user, scope="function")):
    """Zmiana motywu interfejsu zalogowanego użytkownika (null = domyślny, jasny)."""
    async with _own_account_scope(user):
        await update_user_theme(user.id, body.theme)
        full = await get_user_by_id(user.id)
    return {
        "id": str(full["id"]),
        "email": full["email"],
        "full_name": full["full_name"],
        "role": full["role"],
        **_locale_fields(full),
    }

# ── MFA własnego konta (048) ───────────────────────────────────────────────────

class MfaCode(BaseModel):
    code: str = Field(max_length=20)


class MfaDisable(BaseModel):
    password: str = Field(max_length=200)
    code: str = Field(max_length=20)


@router.post("/mfa/enroll")
async def mfa_enroll(user: CurrentUser = Depends(get_current_user, scope="function")):
    """Nowy sekret TOTP (jeszcze nieaktywny) i adres otpauth:// do kodu QR — aktywuje go /auth/mfa/verify."""
    if user.mfa_enabled:
        raise HTTPException(status_code=409, detail=t("auth.errors.mfa_already_enabled"))
    async with _own_account_scope(user):
        return await mfa_service.start_enrollment(user.id, user.email)


@router.post("/mfa/verify")
async def mfa_verify(body: MfaCode, request: Request, user: CurrentUser = Depends(get_current_user, scope="function")):
    """Pierwszy kod z aplikacji włącza MFA; odpowiedź zawiera 10 kodów zapasowych (pokazywane tylko raz)."""
    if user.mfa_enabled:
        raise HTTPException(status_code=409, detail=t("auth.errors.mfa_already_enabled"))
    async with _own_account_scope(user):
        codes = await mfa_service.confirm_enrollment(user.id, user.home_tenant_id, body.code)
        await sso_repo.log_event(user.home_tenant_id, user.id, user.email, "mfa_enroll", "ok" if codes else "failed",
                                 None if codes else "invalid_code", request.client.host if request.client else None)
    if not codes:
        raise HTTPException(status_code=422, detail=t("auth.errors.mfa_code_invalid"))
    logger.info("MFA włączone: %s", user.email)
    return {"mfa_enabled": True, "recovery_codes": codes}


@router.post("/mfa/recovery-codes")
async def mfa_recovery_codes(body: MfaCode, user: CurrentUser = Depends(get_current_user, scope="function")):
    """Nowy komplet kodów zapasowych (poprzednie przestają działać); wymaga bieżącego kodu TOTP."""
    if not user.mfa_enabled:
        raise HTTPException(status_code=409, detail=t("auth.errors.mfa_not_enabled"))
    async with _own_account_scope(user):
        if not await mfa_service.check_totp(user.id, body.code):
            raise HTTPException(status_code=422, detail=t("auth.errors.mfa_code_invalid"))
        codes = await mfa_service.new_recovery_codes(user.id, user.home_tenant_id)
    return {"recovery_codes": codes}


@router.post("/mfa/disable")
async def mfa_disable(body: MfaDisable, request: Request, user: CurrentUser = Depends(get_current_user, scope="function")):
    """Wyłączenie MFA (hasło + bieżący kod). Niedostępne, gdy MFA jest wymagane (super-admin, ustawienie organizacji)."""
    if not user.mfa_enabled:
        raise HTTPException(status_code=409, detail=t("auth.errors.mfa_not_enabled"))
    if user.is_super_admin or (not user.acting_as and mfa_service.required(False)):
        raise HTTPException(status_code=403, detail=t("auth.errors.mfa_required_by_policy"))
    async with _own_account_scope(user):
        from repositories import sso_repository as _repo
        st = await _repo.mfa_state(user.id)
        if not st or not st["password_hash"] or not verify_password(body.password, st["password_hash"]):
            raise HTTPException(status_code=401, detail=t("auth.errors.invalid_credentials"))
        if not await mfa_service.check_totp(user.id, body.code):
            raise HTTPException(status_code=422, detail=t("auth.errors.mfa_code_invalid"))
        await sso_repo.clear_mfa(user.id)
        await sso_repo.log_event(user.home_tenant_id, user.id, user.email, "mfa_disable", "ok", None,
                                 request.client.host if request.client else None)
    logger.info("MFA wyłączone: %s", user.email)
    return {"mfa_enabled": False}

# ── Zarządzanie użytkownikami (partner / it_admin) ────────────────────────────

@router.get("/users")
async def list_all_users(
    user: CurrentUser = Depends(require_permission(permissions.USERS_READ)),
):
    """Lista wszystkich użytkowników systemu."""
    return await list_users()


@router.post("/users", status_code=201)
async def create_new_user(
    body: UserCreate,
    user: CurrentUser = Depends(require_permission(permissions.USERS_MANAGE)),
):
    """Tworzy nowe konto użytkownika. Tylko partner lub it_admin."""
    existing = await get_user_by_email(str(body.email))
    if existing:
        raise HTTPException(status_code=409, detail=t("auth.errors.user_exists", email=body.email))

    # it_admin nie może tworzyć kont partner
    if body.role == "partner" and not user.has_permission(permissions.USERS_MANAGE_ADMINS):
        raise HTTPException(status_code=403, detail=t("auth.errors.it_admin_cannot_create_partner"))

    # Bez hasła w żądaniu — hasło tymczasowe (zwracane tylko w tej odpowiedzi),
    # użytkownik musi je zmienić przy pierwszym logowaniu.
    temporary_password = None if body.password else generate_temporary_password()
    new_user = await create_user(
        email=str(body.email),
        full_name=body.full_name,
        role=body.role,
        password=body.password or temporary_password,
        department=body.department,
        phone=body.phone,
        created_by=user.id,
        must_change_password=temporary_password is not None,
    )
    logger.info("Nowy użytkownik: %s (%s) — utworzył: %s", body.email, body.role, user.email)
    if temporary_password:
        new_user["temporary_password"] = temporary_password
    return new_user


@router.patch("/users/{target_id}")
async def update_existing_user(
    target_id: str,
    body: UserUpdate,
    user: CurrentUser = Depends(require_permission(permissions.USERS_MANAGE)),
):
    """Aktualizuje dane użytkownika."""
    # it_admin nie może edytować partnerów
    target = await get_user_by_id(target_id)
    if not target:
        raise HTTPException(404, t("auth.errors.user_not_found"))
    if target.get("role") == "partner" and not user.has_permission(permissions.USERS_MANAGE_ADMINS):
        raise HTTPException(403, t("auth.errors.it_admin_cannot_edit_partner"))

    updated = await update_user(
        target_id, body.full_name, body.role, body.status, body.department, body.phone,
    )
    return updated


@router.post("/users/{target_id}/password")
async def reset_password(
    target_id: str,
    body: PasswordChange,
    user: CurrentUser = Depends(require_permission(permissions.USERS_MANAGE)),
):
    """Zmienia hasło użytkownika i unieważnia wszystkie jego sesje."""
    target = await get_user_by_id(target_id)
    if not target:
        raise HTTPException(404, t("auth.errors.user_not_found"))
    if target.get("role") == "partner" and not user.has_permission(permissions.USERS_MANAGE_ADMINS):
        raise HTTPException(403, t("auth.errors.it_admin_cannot_change_partner_password"))

    # Hasło nadane przez administratora — użytkownik musi je zmienić przy logowaniu
    await change_password(target_id, body.new_password, must_change=target_id != user.id)
    logger.info("Zmieniono hasło dla %s — zmienił: %s", target["email"], user.email)
    return {"message": t("auth.messages.password_changed_sessions_revoked")}


@router.post("/me/password")
async def change_own_password(
    body: PasswordChange,
    user: CurrentUser = Depends(get_current_user, scope="function"),
):
    """Zmiana własnego hasła przez zalogowanego użytkownika (zeruje wymóg zmiany hasła)."""
    async with _own_account_scope(user):
        await change_password(user.id, body.new_password, must_change=False)
    return {"message": t("auth.messages.password_changed_relogin")}

# ── Klucze API (it_admin) ─────────────────────────────────────────────────────

@router.get("/api-keys")
async def list_api_keys(
    user: CurrentUser = Depends(require_permission(permissions.API_KEYS_MANAGE)),
):
    """Lista kluczy API (bez surowych wartości)."""
    rows = await auth_repo.list_api_keys()
    return [_key_row(r) for r in rows]


@router.post("/api-keys", status_code=201)
async def new_api_key(
    body: ApiKeyCreate,
    user: CurrentUser = Depends(require_permission(permissions.API_KEYS_MANAGE)),
):
    """
    Tworzy nowy klucz API. Surowy klucz widoczny TYLKO w tej odpowiedzi —
    zapisz go natychmiast, nie jest przechowywany w czytelnej formie.
    """
    # Klucz obcy api_keys.agent_id nie podlega RLS — bez tej kontroli dałoby się
    # przypiąć klucz do agenta innej organizacji (RLS ukrywa cudzych agentów).
    if body.agent_id and not await agents_repo.get_agent_id_only(body.agent_id):
        raise HTTPException(status_code=404, detail=t("agents.errors.not_found", agent_id=body.agent_id))
    result = await create_api_key(
        name=body.name,
        created_by=user.id,
        agent_id=body.agent_id,
        expires_days=body.expires_days,
        attribution=body.attribution,
        pilot=body.pilot,
    )
    logger.info("Nowy klucz API '%s' — utworzył: %s", body.name, user.email)
    # Tożsamość (051): metadane poświadczenia; klucz agenta, dla którego wydanie wymaga akceptacji (domyślnie agent
    # systemu w produkcji), powstaje NIEAKTYWNY i czeka na decyzję drugiej osoby — sekret widzi tylko wnioskodawca.
    from repositories import access_repository as access_repo
    from services import access as access_service
    await access_repo.set_key_meta(result["id"], body.owner_user_id or user.id, body.environment)
    stage = await access_repo.lifecycle_stage(body.agent_id) if body.agent_id else None
    if body.agent_id and await access_service.requires_approval(stage):
        await access_repo.mark_pending(result["id"])
        rid = await access_repo.create_request(
            body.agent_id, "key_activation", {"api_key_id": result["id"], "name": body.name, "prefix": result["key_prefix"],
                                              "environment": body.environment, "pilot": body.pilot}, {}, body.note, user.id, result["id"])
        await access_repo.log_event("key_pending", user.id, agent_id=body.agent_id, api_key_id=result["id"],
                                    detail={"prefix": result["key_prefix"], "request_id": rid})
        return {**result, "pending_approval": True, "request_id": rid}
    await access_repo.log_event("key_issued", user.id, agent_id=body.agent_id, api_key_id=result["id"],
                                detail={"prefix": result["key_prefix"], "pilot": body.pilot, "environment": body.environment})
    return result


@router.delete("/api-keys/{key_id}")
async def revoke_api_key(
    key_id: str,
    user: CurrentUser = Depends(require_permission(permissions.API_KEYS_MANAGE)),
):
    """Unieważnia klucz API (natychmiast — zawężenie dostępu nie wymaga wniosku)."""
    from repositories import access_repository as access_repo
    key = await access_repo.get_key(key_id)
    if key is None:
        raise HTTPException(404, t("auth.errors.api_key_not_found"))
    if not await access_repo.revoke_key(key_id, user.id):
        await auth_repo.deactivate_api_key(key_id)
    await access_repo.log_event("key_revoked", user.id, agent_id=str(key["agent_id"]) if key["agent_id"] else None,
                                api_key_id=key_id, detail={"prefix": key["key_prefix"]})
    return {"message": t("auth.messages.api_key_deactivated", key_id=key_id)}

# ── Helper ────────────────────────────────────────────────────────────────────

def _key_row(row) -> dict:
    from services import access as access_service
    d = dict(row)
    if "approval_status" in d:
        d["status"] = access_service.key_status(row)
    d["id"] = str(d["id"])
    for k in ("agent_id", "owner_user_id", "rotated_from_id"):
        if d.get(k):
            d[k] = str(d[k])
    for k, v in d.items():
        if hasattr(v, "isoformat"):
            d[k] = v.isoformat()
    return d
