"""
Skrzynka powiadomień użytkownika (041): własne powiadomienia, nieprzeczytane najpierw; oznaczanie jako przeczytane.
Powiadomienia zapisuje zadanie tła (services/regulatory.py) — tu tylko odczyt i read_at.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from dependencies.auth import CurrentUser, get_current_user
from i18n import t
from repositories import regulatory_repository as repo

router = APIRouter(prefix="/notifications", tags=["notifications"])


def _row(r) -> dict:
    return {"id": str(r["id"]), "kind": r["kind"], "object_type": r["object_type"],
            "object_id": str(r["object_id"]) if r["object_id"] else None, "payload": r["payload"],
            "read_at": r["read_at"].isoformat() if r["read_at"] else None,
            "sent_email_at": r["sent_email_at"].isoformat() if r["sent_email_at"] else None,
            "created_at": r["created_at"].isoformat()}


@router.get("")
async def list_notifications(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0), unread_only: bool = False,
                             user: CurrentUser = Depends(get_current_user, scope="function")):
    rows = await repo.list_notifications(user.id, limit, offset, unread_only)
    return {"items": [_row(r) for r in rows], "unread": await repo.unread_count(user.id), "limit": limit, "offset": offset}


@router.get("/unread-count")
async def unread_count(user: CurrentUser = Depends(get_current_user, scope="function")):
    return {"unread": await repo.unread_count(user.id)}


@router.post("/read-all")
async def read_all(user: CurrentUser = Depends(get_current_user, scope="function")):
    return {"marked": await repo.mark_all_read(user.id)}


@router.post("/{notification_id}/read")
async def read_one(notification_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    if not await repo.mark_read(user.id, notification_id):
        raise HTTPException(404, t("notifications.errors.not_found"))
    return {"ok": True}
