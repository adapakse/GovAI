import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from dependencies.auth import CurrentUser, get_current_user, require_permission
from services import permissions
from i18n import t
from repositories import audit_repository as audit_repo
from services import settings_service
from services.block_reasons import localize_block_reason

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/audit", tags=["audit"])

_AUDIT_ROLES = require_permission(permissions.AUDIT_READ)


@router.get("")
async def list_audit(
    agent_id: Optional[str] = Query(None),
    event_type: Optional[str] = Query(None),
    policy_result: Optional[str] = Query(None),
    has_pii: Optional[str] = Query(None, pattern="^(true|false|new)$"),
    days: Optional[int] = Query(None, ge=1),
    limit: Optional[int] = Query(None, ge=1),
    offset: int = Query(0, ge=0),
    date_from: Optional[datetime] = Query(None, alias="from"),
    date_to: Optional[datetime] = Query(None, alias="to"),
    feature: Optional[str] = Query(None, max_length=64),
    pii_category: Optional[str] = Query(None, max_length=40),
    user: CurrentUser = Depends(_AUDIT_ROLES),
):
    """Dziennik audytowy z filtrowaniem: okres (from/to ISO z godziną albo days), agent, zdarzenie, wynik,
    PII (true/false/new — PII w bieżącej wiadomości), funkcja, kategoria PII."""
    date_from, date_to = _aware(date_from), _aware(date_to)
    if date_from and date_to and date_to <= date_from:
        raise HTTPException(422, t("audit.errors.invalid_period"))
    days = days or settings_service.get_int("pagination.default_window_days", 7)
    max_limit = settings_service.get_int("pagination.audit_max_limit", 500)
    limit = min(limit or settings_service.get_int("pagination.audit_default_limit", 100), max_limit)
    rows = await audit_repo.list_audit(
        days=days,
        limit=limit,
        offset=offset,
        agent_id=agent_id,
        event_type=event_type,
        policy_result=policy_result,
        has_pii=has_pii,
        date_from=date_from,
        date_to=date_to,
        feature=feature or None,
        pii_category=pii_category or None,
    )
    return [_row_to_dict(r, keep_metadata=False) for r in rows]


def _aware(value: Optional[datetime]) -> Optional[datetime]:
    """Data bez strefy = UTC (asyncpg wymaga datetime ze strefą dla timestamptz)."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


@router.get("/filters")
async def audit_filters(
    date_from: Optional[datetime] = Query(None, alias="from"),
    date_to: Optional[datetime] = Query(None, alias="to"),
    user: CurrentUser = Depends(_AUDIT_ROLES),
):
    """Wartości filtrów Dziennika (funkcje, kategorie PII) w okresie; domyślnie ostatnie 90 dni."""
    end = _aware(date_to) or datetime.now(timezone.utc)
    start = _aware(date_from) or end - timedelta(days=90)
    return await audit_repo.filter_values(start, end)


@router.get("/summary")
async def get_summary(
    days: Optional[int] = Query(None, ge=1),
    user: CurrentUser = Depends(_AUDIT_ROLES),
):
    """Podsumowanie dziennika audytowego."""
    days = days or settings_service.get_int("pagination.default_window_days", 7)
    row = await audit_repo.summary(days)
    return {**dict(row), "period_days": days}


@router.get("/{call_id}")
async def get_call(call_id: str, user: CurrentUser = Depends(_AUDIT_ROLES)):
    """Szczegóły pojedynczego wywołania."""
    row = await audit_repo.get_call(call_id)
    if not row:
        raise HTTPException(404, t("audit.errors.call_not_found", call_id=call_id))
    return _row_to_dict(row)


def _row_to_dict(row, keep_metadata: bool = True) -> dict:
    d = dict(row)
    # Powód blokady w języku żądania (kod + parametry z metadata, fallback: tekst z bazy)
    metadata = d.get("metadata") if isinstance(d.get("metadata"), dict) else None
    if "block_reason" in d:
        d["block_reason"] = localize_block_reason(d["block_reason"], metadata)
    if not keep_metadata:
        # Lista: bez pełnych metadanych, ale z atrybucją wywołania bramki
        # (X-GovAI-Feature/-End-User/-Client, user, api_key_id) do widoku szczegółów.
        d.pop("metadata", None)
        if metadata:
            attribution = metadata.get("attribution")
            if isinstance(attribution, dict):
                d["attribution"] = attribution
            if metadata.get("has_images"):
                d["has_images"] = True
            if isinstance(metadata.get("pii_mode"), str):
                d["pii_mode"] = metadata["pii_mode"]
    # PII bieżącej wiadomości (bez historii rozmowy) — od 2026-12-08; starsze wpisy: brak (UI pokazuje całość)
    pii_new = metadata.get("pii_new") if metadata else None
    if isinstance(pii_new, dict):
        d["pii_new_count"] = int(pii_new.get("count") or 0)
        d["pii_new_categories"] = list(pii_new.get("categories") or [])
    for k, v in d.items():
        if hasattr(v, 'isoformat'):
            d[k] = v.isoformat()
        elif hasattr(v, '__iter__') and not isinstance(v, (str, bytes, dict)):
            d[k] = list(v)
    for f in ("id", "agent_id", "call_id"):
        if d.get(f):
            d[f] = str(d[f])
    return d
