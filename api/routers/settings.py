"""
Router parametrów aplikacji (panel "Parametry").

  GET  /settings            — wszystkie parametry pogrupowane wg kategorii (odczyt: zalogowany)
  GET  /settings/{key}      — pojedynczy parametr
  PUT  /settings/{key}      — zmiana wartości (tylko it_admin)
  POST /settings/reload     — wymuszenie przeładowania cache (tylko it_admin)
"""
from __future__ import annotations

import logging
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from dependencies.auth import CurrentUser, get_current_user, require_permission
from services import permissions
from i18n import localized, t
from repositories import settings_repository as repo
from services import settings_service

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/settings", tags=["settings"])

_IT_ADMIN = require_permission(permissions.SETTINGS_EDIT)


async def _ADMIN(user: CurrentUser = Depends(get_current_user, scope="function")) -> CurrentUser:
    """it_admin organizacji albo super-admin platformy (niezależnie od roli
    w swojej organizacji — parametry platformy zmienia tylko on)."""
    if user.is_super_admin:
        return user
    return await _IT_ADMIN(user)


class SettingUpdate(BaseModel):
    value: Any


def _row_to_dict(row: dict) -> dict:
    d = dict(row)
    # Etykieta/opis/jednostka w języku żądania; surowe kolumny *_i18n nie trafiają do klienta
    for col in ("label", "description", "unit"):
        if f"{col}_i18n" in d:
            d[col] = localized(d.pop(f"{col}_i18n"), d.get(col))
    for k, v in d.items():
        if isinstance(v, Decimal):
            d[k] = float(v)
        elif hasattr(v, "isoformat"):
            d[k] = v.isoformat()
    return d


@router.get("")
async def list_settings(user: CurrentUser = Depends(get_current_user, scope="function")):
    """Parametry pogrupowane wg kategorii — do renderowania panelu."""
    rows = await repo.fetch_all()
    grouped: dict[str, list] = {}
    for r in rows:
        grouped.setdefault(r["category"], []).append(_row_to_dict(r))
    return grouped


@router.get("/{key}")
async def get_setting(key: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    row = await repo.fetch_one(key)
    if not row:
        raise HTTPException(404, t("settings.errors.not_found", key=key))
    return _row_to_dict(row)


@router.get("/{key}/history")
async def get_setting_history(
    key: str, limit: int = 20, user: CurrentUser = Depends(get_current_user, scope="function")
):
    """Ostatnie zmiany wartości parametru (stara → nowa, kto, kiedy)."""
    rows = await repo.fetch_history(key, limit)
    return [_row_to_dict(r) for r in rows]


@router.put("/{key}")
async def update_setting(
    key: str,
    body: SettingUpdate,
    user: CurrentUser = Depends(_ADMIN),
):
    """Zmiana wartości parametru. Waliduje typ i zakres min/max."""
    meta = await repo.fetch_one(key)
    if not meta:
        raise HTTPException(404, t("settings.errors.not_found", key=key))
    if not meta.get("editable", True):
        raise HTTPException(403, t("settings.errors.not_editable", key=key))

    try:
        if meta.get("tenant_editable", True):
            # Nadpisanie tylko dla organizacji użytkownika.
            row = await settings_service.set_value(key, body.value, meta, user.email)
        elif user.is_super_admin:
            # Parametr techniczny platformy — wartość domyślna dla wszystkich organizacji.
            row = await settings_service.set_default(key, body.value, meta, user.email)
        else:
            raise HTTPException(403, t("settings.errors.platform_only", key=key))
    except ValueError as exc:
        raise HTTPException(400, t("settings.errors.invalid_value", error=exc))

    logger.info("Parametr '%s' zmieniony na %r przez %s", key, body.value, user.email)
    return _row_to_dict(row)


@router.post("/reload")
async def reload_settings(user: CurrentUser = Depends(_ADMIN)):
    """Ręczne przeładowanie cache z bazy."""
    await settings_service.load()
    return {"status": "reloaded"}
