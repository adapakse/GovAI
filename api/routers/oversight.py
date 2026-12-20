import json
import logging
from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from uuid import uuid4

from dependencies.auth import CurrentUser, get_current_user, require_permission
from services import permissions
from i18n import t
from repositories import gateways_repository as gateways_repo
from repositories import oversight_repository as oversight_repo
from services import bundle as bundle_service
from services import content_token as content_token_service
from services import settings_service

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/oversight", tags=["oversight"])

_REVIEW_ROLES = require_permission(permissions.OVERSIGHT_DECIDE)


class ReviewSubmit(BaseModel):
    action: Literal["approved", "rejected", "escalated"]
    comment: Optional[str] = None


@router.get("/pending")
async def list_pending(user: CurrentUser = Depends(get_current_user, scope="function")):
    """Zadania oczekujące na decyzję recenzenta."""
    rows = await oversight_repo.fetch_pending()
    return [_row_to_dict(r) for r in rows]


# Przed "/{oversight_id}" — inaczej "history" trafiało jako id do trasy z parametrem (500).
@router.get("/history")
async def list_history(
    days: Optional[int] = Query(None, ge=1),
    status: Optional[str] = Query(None),
    agent_id: Optional[str] = Query(None),
    user: CurrentUser = Depends(get_current_user, scope="function"),
):
    """Historia wszystkich decyzji nadzorczych."""
    max_days = settings_service.get_int("oversight.history_max_days", 90)
    days = min(days or max_days, max_days)
    hist_limit = settings_service.get_int("oversight.history_limit", 200)
    rows = await oversight_repo.fetch_history(
        days=days, hist_limit=hist_limit, status=status, agent_id=agent_id
    )
    return [_row_to_dict(r) for r in rows]


def _row_to_dict(row) -> dict:
    d = dict(row)
    for k, v in d.items():
        if hasattr(v, 'isoformat'):
            d[k] = v.isoformat()
    for f in ("id", "agent_id", "gateway_id"):
        if d.get(f):
            d[f] = str(d[f])
    return d


# ── Nadzór wariant A (E4.1): treść sprawy w Local Gateway, link z krótkim tokenem ─────

@router.post("/{oversight_id}/content-token")
async def content_token(oversight_id: str, user: CurrentUser = Depends(_REVIEW_ROLES)):
    """Token (5 min, EdDSA kluczem platformy; aud = bramka, sub = sprawa) i link do strony podglądu treści
    serwowanej przez bramkę w sieci klienta. Treść nigdy nie przechodzi przez platformę; zapisujemy tylko,
    kto i kiedy poprosił o dostęp (bramka raportuje wyświetlenie zdarzeniem content_viewed)."""
    row = await oversight_repo.fetch_with_agent(oversight_id)
    if not row:
        raise HTTPException(404, t("oversight.errors.task_not_found"))
    if not row["gateway_id"]:
        raise HTTPException(409, t("oversight.errors.not_remote"))
    if not row["gateway_content_url"]:
        raise HTTPException(409, t("oversight.errors.no_content_url"))
    try:
        minted = content_token_service.mint(str(row["gateway_id"]), oversight_id, user.tenant_id, user.email)
    except bundle_service.BundleSigningUnavailable:
        raise HTTPException(503, t("gateways.errors.signing_unavailable"))
    logger.info("Token podglądu treści sprawy %s dla %s (bramka %s)", oversight_id, user.email, row["gateway_id"])
    return {"oversight_id": oversight_id, "gateway_id": str(row["gateway_id"]), "expires_at": minted["expires_at"],
            "url": content_token_service.content_url(row["gateway_content_url"], oversight_id, minted["token"])}


@router.get("/{oversight_id}")
async def get_oversight(oversight_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    """Status pojedynczego zadania nadzoru — używane przez govai-sdk do pollingu."""
    row = await oversight_repo.fetch_with_agent(oversight_id)
    if not row:
        raise HTTPException(404, t("oversight.errors.task_not_found"))
    return _row_to_dict(row)


@router.post("/{oversight_id}/start-review")
async def start_review(oversight_id: str, user: CurrentUser = Depends(_REVIEW_ROLES)):
    """
    Oznacza moment otwarcia zadania przez recenzenta.
    Czas od tego momentu do zatwierdzenia jest mierzony
    w celu wykrycia pozornego nadzoru (< 10 sekund).
    """
    row = await oversight_repo.fetch_status(oversight_id)
    if not row:
        raise HTTPException(404, t("oversight.errors.task_not_found"))
    if row["status"] != "pending":
        raise HTTPException(409, t("oversight.errors.cannot_start_review", status=row["status"]))

    await oversight_repo.mark_review_start(oversight_id)
    return {"oversight_id": oversight_id, "review_started_at": datetime.now(timezone.utc).isoformat()}


@router.post("/{oversight_id}/review")
async def submit_review(
    oversight_id: str,
    body: ReviewSubmit,
    user: CurrentUser = Depends(_REVIEW_ROLES),
):
    """
    Zatwierdź / odrzuć / eskaluj decyzję agenta.

    Mierzy czas przeglądu. Jeśli recenzent zatwierdził w mniej niż 10 sekund
    — loguje alert o potencjalnym pozornym nadzorze.
    """
    row = await oversight_repo.fetch_with_agent(oversight_id)
    if not row:
        raise HTTPException(404, t("oversight.errors.task_not_found"))
    if row["status"] != "pending":
        raise HTTPException(409, t("oversight.errors.already_reviewed", status=row["status"]))

    # Pomiar czasu przeglądu
    review_duration_s = None
    rubber_stamp_alert = False
    if row["review_start_at"]:
        review_duration_s = (
            datetime.now(timezone.utc) - row["review_start_at"].replace(tzinfo=timezone.utc)
        ).total_seconds()

        min_review_seconds = settings_service.get_int("oversight.min_review_seconds", 10)
        if review_duration_s < min_review_seconds and body.action == "approved":
            rubber_stamp_alert = True
            logger.warning(
                "ALERT: Pozorny nadzór wykryty! Recenzent %s zatwierdził w %.1fs (min %ds) — agent: %s",
                user.id, review_duration_s, min_review_seconds, row["agent_name"],
            )

    await oversight_repo.update_review_decision(
        oversight_id, body.action, user.id, body.comment
    )
    # Sprawa z Local Gateway (E4.2): decyzja zostaje w Core (rozliczalność), bramka dostaje ją kanałem
    # poleceń — bez treści komentarza.
    if row["gateway_id"]:
        await gateways_repo.insert_command(str(uuid4()), str(row["gateway_id"]), "oversight_decision",
                                           {"oversight_id": oversight_id, "action": body.action}, user.id)

    result = {
        "oversight_id": oversight_id,
        "agent_name": row["agent_name"],
        "action": body.action,
        "reviewer_id": user.id,
        "review_duration_seconds": review_duration_s,
    }
    if rubber_stamp_alert:
        result["alert"] = t("oversight.alerts.rubber_stamp", seconds=min_review_seconds)

    return result
