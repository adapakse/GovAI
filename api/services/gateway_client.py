"""
Wywołania wewnętrzne API → bramka (symulator polityk, plan przełączenia). Bramka wymaga uwierzytelnienia
(AuthMiddleware) — API mintuje krótki token serwisowy z tożsamości zalogowanego użytkownika (wspólny
JWT_SECRET), więc po stronie bramki obowiązuje ta sama organizacja i ten sam ślad „kto”. Błędy bramki
tłumaczone na HTTPException z zachowaniem statusu; brak połączenia → 503.
"""
from __future__ import annotations

import logging
from typing import Any

import httpx
from fastapi import HTTPException

from config import settings
from dependencies.auth import CurrentUser
from i18n import t
from services.auth_service import create_access_token

logger = logging.getLogger(__name__)


async def post(user: CurrentUser, path: str, body: dict[str, Any], timeout: float = 60.0) -> dict[str, Any]:
    token = create_access_token(user.id, user.email, user.role, user.home_tenant_id or user.tenant_id,
                                act_tenant_id=user.tenant_id if user.acting_as else None)
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.post(f"{settings.gateway_url}{path}", json=body,
                                  headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    except (httpx.ConnectError, httpx.ReadTimeout, httpx.ConnectTimeout) as exc:
        logger.warning("Bramka niedostępna (%s %s): %s", path, type(exc).__name__, exc)
        raise HTTPException(503, t("policies.errors.gateway_unavailable")) from exc
    if r.status_code >= 400:
        try:
            err = r.json().get("error") or {}
        except ValueError:
            err = {}
        message = err.get("message") if isinstance(err, dict) else None
        logger.warning("Bramka odrzuciła %s: %s %s", path, r.status_code, (message or r.text)[:200])
        raise HTTPException(r.status_code if r.status_code in (400, 403, 404, 422) else 502,
                            message or t("policies.errors.gateway_error", status=r.status_code))
    return r.json()
