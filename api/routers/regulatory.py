"""
Zmiany przepisów w organizacji (041, 042): różnice per wydanie i system, migawki oceny systemu, raport wpływu PDF
i przegląd propozycji przemapowania (Prompt B).

  GET  /compliance/changes                                   różnice organizacji (filtr system_id / release_id) + wydania z wdrożeniem
  GET  /ai-systems/{id}/compliance/changes                   różnice i migawki jednego systemu
  GET  /compliance/changes/releases/{release_id}/report.pdf  raport wpływu zmiany (z zamrożonych danych wdrożenia)
  GET  /compliance/remap[?status=&system_id=]                propozycje przemapowania (Compliance)
  GET  /ai-systems/{id}/compliance/remap                     propozycje jednego systemu
  POST /compliance/remap/{id}/apply                          przyjęcie: zadania naprawcze + propozycja przeglądu klasyfikacji
  POST /compliance/remap/{id}/dismiss                        odrzucenie z powodem
Odczyt dla każdego zalogowanego użytkownika organizacji; przyjęcie/odrzucenie — uprawnienie compliance.validate.
"""
from __future__ import annotations

import io
from datetime import date
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from dependencies.auth import CurrentUser, get_current_user, require_permission
from i18n import t
from repositories import ai_systems_repository as systems_repo
from repositories import assessment_repository as assess_repo
from repositories import regulatory_llm_repository as llm_repo
from repositories import regulatory_repository as repo
from services import impact_report, permissions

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


def _suggestion(r) -> dict:
    return {"id": str(r["id"]), "system_id": str(r["system_id"]), "system_name": r["system_name"], "release_id": str(r["release_id"]),
            "jurisdiction": r["jurisdiction"], "release_version": r["release_version"], "release_title": r["release_title"],
            "model": r["model"], "status": r["status"], "items": r["items"], "stats": r["stats"], "error": r["error"],
            "review_note": r["review_note"], "reviewed_by_name": r["reviewed_by_name"],
            "reviewed_at": r["reviewed_at"].isoformat() if r["reviewed_at"] else None,
            "created_at": r["created_at"].isoformat(), "updated_at": r["updated_at"].isoformat()}


@router.get("/compliance/changes")
async def org_changes(system_id: Optional[str] = None, release_id: Optional[str] = None,
                      user: CurrentUser = Depends(get_current_user, scope="function")):
    return {"releases": [_release(r) for r in await repo.releases_with_deltas()],
            "items": [_delta(r) for r in await repo.list_deltas(system_id, release_id)],
            "pending_suggestions": await llm_repo.pending_suggestions_count()}


@router.get("/ai-systems/{system_id}/compliance/changes")
async def system_changes(system_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    if not await systems_repo.get_system(system_id):
        raise HTTPException(404, t("aiSystems.errors.not_found"))
    return {"items": [_delta(r) for r in await repo.list_deltas(system_id)],
            "snapshots": [_snapshot(r) for r in await repo.list_snapshots(system_id)]}


# ── Raport wpływu ─────────────────────────────────────────────────────────────────────────────────────────────

@router.get("/compliance/changes/releases/{release_id}/report.pdf")
async def impact_report_pdf(release_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    data = await impact_report.build(release_id)
    if data is None:
        raise HTTPException(404, t("regulatory.errors.report_not_available"))
    pdf = impact_report.render(data, org_name=user.tenant_name)
    rel = data["release"]
    name = f"govai-impact-{rel['jurisdiction']}-{rel['version']}-{date.today().isoformat()}.pdf".replace("/", "-")
    return StreamingResponse(io.BytesIO(pdf), media_type="application/pdf",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ── Propozycje przemapowania (Prompt B) ──────────────────────────────────────────────────────────────────────

class ApplyBody(BaseModel):
    """Które pozycje przyjąć: jawna lista kluczy wymagań albo próg pewności (domyślnie tylko high — hurtowo)."""
    requirement_keys: Optional[list[str]] = None
    min_confidence: str = Field(default="high", pattern="^(high|medium|low)$")
    note: Optional[str] = Field(default=None, max_length=1000)


class DismissBody(BaseModel):
    note: str = Field(min_length=2, max_length=1000)


_CONF_RANK = {"high": 3, "medium": 2, "low": 1}


@router.get("/compliance/remap")
async def list_remap(status: Optional[str] = None, system_id: Optional[str] = None,
                     user: CurrentUser = Depends(get_current_user, scope="function")):
    return {"items": [_suggestion(r) for r in await llm_repo.list_suggestions(system_id, status)],
            "can_review": user.has_permission(permissions.COMPLIANCE_VALIDATE)}


@router.get("/ai-systems/{system_id}/compliance/remap")
async def system_remap(system_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    if not await systems_repo.get_system(system_id):
        raise HTTPException(404, t("aiSystems.errors.not_found"))
    return {"items": [_suggestion(r) for r in await llm_repo.list_suggestions(system_id)],
            "can_review": user.has_permission(permissions.COMPLIANCE_VALIDATE)}


async def _open_suggestion(suggestion_id: str):
    s = await llm_repo.get_suggestion(suggestion_id)
    if not s:
        raise HTTPException(404, t("regulatory.errors.suggestion_not_found"))
    if s["status"] != "pending_review":
        raise HTTPException(409, t("regulatory.errors.suggestion_closed"))
    return s


@router.post("/compliance/remap/{suggestion_id}/apply")
async def apply_remap(suggestion_id: str, body: ApplyBody,
                      user: CurrentUser = Depends(require_permission(permissions.COMPLIANCE_VALIDATE))):
    """Przyjęcie propozycji: dla przyjętych pozycji powstają zadania naprawcze (działania modelu) i — gdy model sugeruje —
    wpis „propozycja przeglądu klasyfikacji” w różnicach systemu (poziom ryzyka bez zmian). Pozostałe pozycje liczone jako
    zmienione przez człowieka (miara jakości promptu)."""
    s = await _open_suggestion(suggestion_id)
    items: list[dict[str, Any]] = list(s["items"] or [])
    chosen = set(body.requirement_keys or [])
    system = await systems_repo.get_system(str(s["system_id"]))
    accepted = created = reviews = 0
    for it in items:
        take = (it["requirement_key"] in chosen) if body.requirement_keys is not None else (_CONF_RANK.get(it.get("confidence"), 0) >= _CONF_RANK[body.min_confidence])
        it["decision"] = "accepted" if take else "changed_by_human"
        if not take:
            continue
        accepted += 1
        for a in it.get("actions") or []:
            due = None
            if a.get("due_date"):
                try:
                    due = date.fromisoformat(a["due_date"][:10])
                except ValueError:
                    due = None
            aid = await assess_repo.insert_action(str(s["system_id"]), {
                "title": a["title"][:200], "severity": "major", "source": "gap",
                "description": t("regulatory.remap.action_description", jurisdiction=s["jurisdiction"], version=s["release_version"],
                                 article=it.get("article_ref") or "", role=a.get("owner_role") or "compliance"),
                "owner_user_id": str(system["owner_user_id"]) if system and system["owner_user_id"] else None, "due_date": due,
            }, created_by=user.id)
            a["action_id"] = aid
            a["accepted"] = True
            created += 1
        if it.get("risk_review_suggested"):
            did = await repo.insert_delta(str(s["system_id"]), None, str(s["release_id"]), "classification_review", None,
                                          it["requirement_key"], it.get("article_ref"), it.get("title") or it["requirement_key"], "major", None)
            reviews += int(did is not None)
    stats = dict(s["stats"] or {})
    stats.update({"accepted": accepted, "changed_by_human": len(items) - accepted, "actions_created": created, "classification_reviews": reviews,
                  "human_change_rate": round((len(items) - accepted) / len(items), 2) if items else 0})
    await llm_repo.close_suggestion(suggestion_id, "applied", items, stats, user.id, body.note)
    return _suggestion(await llm_repo.get_suggestion(suggestion_id))


@router.post("/compliance/remap/{suggestion_id}/dismiss")
async def dismiss_remap(suggestion_id: str, body: DismissBody,
                        user: CurrentUser = Depends(require_permission(permissions.COMPLIANCE_VALIDATE))):
    s = await _open_suggestion(suggestion_id)
    items = [{**it, "decision": "changed_by_human"} for it in (s["items"] or [])]
    stats = dict(s["stats"] or {})
    stats.update({"accepted": 0, "changed_by_human": len(items), "actions_created": 0, "human_change_rate": 1.0 if items else 0})
    await llm_repo.close_suggestion(suggestion_id, "dismissed", items, stats, user.id, body.note)
    return _suggestion(await llm_repo.get_suggestion(suggestion_id))
