"""
Zmiany przepisów w organizacji (041): różnice per wydanie i system, migawki oceny systemu.

  GET /compliance/changes                     różnice organizacji (filtr system_id / release_id) + wydania z wdrożeniem
  GET /ai-systems/{id}/compliance/changes     różnice i migawki jednego systemu
Odczyt dla każdego zalogowanego użytkownika organizacji (jak obowiązki systemu); dane tylko z kontekstu organizacji (RLS).
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException

from dependencies.auth import CurrentUser, get_current_user
from i18n import t
from repositories import ai_systems_repository as systems_repo
from repositories import regulatory_repository as repo

router = APIRouter(tags=["compliance"])


def _delta(r) -> dict:
    return {"id": str(r["id"]), "system_id": str(r["system_id"]), "system_name": r["system_name"],
            "from_release_id": str(r["from_release_id"]) if r["from_release_id"] else None,
            "to_release_id": str(r["to_release_id"]), "jurisdiction": r["jurisdiction"], "release_version": r["release_version"],
            "release_title": r["release_title"], "published_at": r["published_at"].isoformat() if r["published_at"] else None,
            "kind": r["kind"], "requirement_id": str(r["requirement_id"]) if r["requirement_id"] else None,
            "requirement_key": r["requirement_key"], "article_ref": r["article_ref"], "title": r["title"], "severity": r["severity"],
            "effective_from": r["effective_from"].isoformat() if r["effective_from"] else None,
            "action_id": str(r["action_id"]) if r["action_id"] else None, "action_status": r["action_status"],
            "action_due_date": r["action_due_date"].isoformat() if r["action_due_date"] else None,
            "created_at": r["created_at"].isoformat()}


def _release(r) -> dict:
    return {"id": str(r["id"]), "jurisdiction": r["jurisdiction"], "version": r["version"], "title": r["title"],
            "published_at": r["published_at"].isoformat() if r["published_at"] else None,
            "effective_from": r["effective_from"].isoformat() if r["effective_from"] else None,
            "rollout_status": r["rollout_status"], "announced_at": r["announced_at"].isoformat() if r["announced_at"] else None,
            "applied_at": r["applied_at"].isoformat() if r["applied_at"] else None,
            "deltas": r["deltas"], "systems": r["systems"]}


def _snapshot(r) -> dict:
    return {"id": str(r["id"]), "release_id": str(r["release_id"]) if r["release_id"] else None,
            "release_version": r["release_version"], "jurisdiction": r["jurisdiction"], "overall": r["overall"],
            "gaps": r["gaps"], "upcoming_gaps": r["upcoming_gaps"], "computed_at": r["computed_at"].isoformat()}


@router.get("/compliance/changes")
async def org_changes(system_id: Optional[str] = None, release_id: Optional[str] = None,
                      user: CurrentUser = Depends(get_current_user, scope="function")):
    return {"releases": [_release(r) for r in await repo.releases_with_deltas()],
            "items": [_delta(r) for r in await repo.list_deltas(system_id, release_id)]}


@router.get("/ai-systems/{system_id}/compliance/changes")
async def system_changes(system_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    if not await systems_repo.get_system(system_id):
        raise HTTPException(404, t("aiSystems.errors.not_found"))
    return {"items": [_delta(r) for r in await repo.list_deltas(system_id)],
            "snapshots": [_snapshot(r) for r in await repo.list_snapshots(system_id)]}
