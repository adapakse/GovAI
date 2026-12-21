"""
Widoki ról (krok 1g).

  GET /workspace            które widoki są dostępne dla użytkownika (z uprawnień)
  GET /workspace/{kind}     dane widoku: cro | compliance | cto | ceo | board

Każdy widok zwraca te same bloki (systems, approvals, obligations, evidence, actions, risks, gateway, decisions,
reviews) w zakresie odpowiednim dla roli; frontend decyduje o układzie. Rada (board) dostaje wyłącznie agregaty —
bez list operacyjnych z nazwiskami właścicieli i treścią działań.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from dependencies.auth import CurrentUser, get_current_user
from i18n import t
from services import workspace_data, workspaces

router = APIRouter(prefix="/workspace", tags=["workspace"])


@router.get("")
async def list_workspaces(user: CurrentUser = Depends(get_current_user, scope="function")):
    return {"available": workspaces.available(user.permissions)}


@router.get("/{kind}")
async def workspace(kind: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    if kind not in workspaces.WORKSPACES:
        raise HTTPException(404, t("workspace.errors.unknown"))
    if not workspaces.can_open(kind, user.permissions):
        raise HTTPException(403, t("workspace.errors.forbidden"))
    return await workspace_data.build(kind)
