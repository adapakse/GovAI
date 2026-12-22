"""
Rejestr decyzji, zobowiązania i komitety (047; CEO-04, BOARD-05/06/07).

  GET  /decisions                         rejestr decyzji zarządczych + decyzje cyklu życia (jeden widok, union)
  POST /decisions                         decisions.record; bez edycji — korekta = nowa decyzja z supersedes_id
  GET  /decisions/{id}
  GET  /commitments?open=                 zobowiązania
  POST /commitments                       decisions.record albo remediation.manage
  PATCH /commitments/{id}                 {status, evidence_id?, closure_note?} — właściciel albo decisions.record
  GET  /committees                        komitety widoczne dla użytkownika (członkostwo albo board.read/decisions.record/committees.manage)
  POST /committees, PATCH/DELETE /committees/{id}   committees.manage
  GET  /committees/{id}/view              widok mandatu (bloki i systemy komitetu + wątki, decyzje, zobowiązania)
  GET/POST /committees/{id}/snapshots, GET .../{sid}, GET .../{sid}/pdf   pakiety komitetu (migawki 039)

Rejestr decyzji w GOVai nie zastępuje uchwał organów; formalne uchwały pozostają w dokumentacji spółki.
"""
from __future__ import annotations

import io
from datetime import date
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from dependencies.auth import CurrentUser, get_current_user, require_permission
from i18n import t
from repositories import governance_repository as repo
from services import governance as svc
from services import permissions, snapshot_pdf, snapshots

router = APIRouter(tags=["governance"])


def _err(key: str, status: int = 400, **params: Any) -> HTTPException:
    return HTTPException(status, t(f"governance.errors.{key}", **params))


# ── Decyzje ────────────────────────────────────────────────────────────────────────────────────────────────────

class Alternative(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    note: Optional[str] = Field(default=None, max_length=2000)


class Related(BaseModel):
    object_type: str
    object_id: str


class DecisionCreate(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    context: Optional[str] = Field(default=None, max_length=8000)
    recommendation: Optional[str] = Field(default=None, max_length=4000)
    alternatives: list[Alternative] = Field(default_factory=list, max_length=10)
    body: str
    committee_id: Optional[str] = None
    decided_at: Optional[date] = None
    outcome: str
    rationale: Optional[str] = Field(default=None, max_length=8000)
    related: list[Related] = Field(default_factory=list, max_length=20)
    system_id: Optional[str] = None
    source_type: Optional[str] = None
    source_id: Optional[str] = None
    supersedes_id: Optional[str] = None


@router.get("/decisions")
async def list_decisions(body: Optional[str] = None, user: CurrentUser = Depends(get_current_user, scope="function")):
    if body and body not in svc.BODIES:
        raise _err("invalid_body", 422)
    register = [svc._decision_brief(r) for r in await repo.list_decisions(body=body)]
    lifecycle = [repo.json_row(r) for r in await repo.lifecycle_decisions()]
    return {"items": register, "lifecycle": lifecycle,
            "can_record": user.has_permission(permissions.DECISIONS_RECORD)}


@router.post("/decisions", status_code=201)
async def create_decision(body: DecisionCreate, user: CurrentUser = Depends(require_permission(permissions.DECISIONS_RECORD))):
    if body.body not in svc.BODIES:
        raise _err("invalid_body", 422)
    if body.outcome not in svc.OUTCOMES:
        raise _err("invalid_outcome", 422)
    for ref in (body.committee_id, body.system_id, body.source_id, body.supersedes_id):
        if ref is not None and not svc.is_uuid(ref):
            raise _err("invalid_reference", 422)
    if body.committee_id and not await repo.get_committee(body.committee_id):
        raise _err("invalid_reference", 422)
    if body.system_id and not (await repo.object_system("ai_system", body.system_id))[0]:
        raise _err("invalid_reference", 422)
    if body.supersedes_id:
        prev = await repo.get_decision(body.supersedes_id)
        if not prev:
            raise _err("invalid_reference", 422)
        if prev["superseded_by"]:
            raise _err("already_superseded", 409)
    related = []
    for r in body.related:
        if r.object_type not in svc.OBJECT_TYPES or not svc.is_uuid(r.object_id) \
                or not (await repo.object_system(r.object_type, r.object_id))[0]:
            raise _err("invalid_reference", 422)
        related.append({"object_type": r.object_type, "object_id": r.object_id})
    if body.source_type is not None and body.source_type not in ("thread", "incident", "catalog_release", "kri_breach", "other"):
        raise _err("invalid_reference", 422)
    did = await repo.insert_decision({
        "title": body.title.strip(), "context": body.context, "recommendation": body.recommendation,
        "alternatives": [a.model_dump() for a in body.alternatives], "body": body.body, "committee_id": body.committee_id,
        "decided_at": body.decided_at, "outcome": body.outcome, "rationale": body.rationale, "related": related,
        "system_id": body.system_id, "source_type": body.source_type, "source_id": body.source_id,
        "supersedes_id": body.supersedes_id, "recorded_by": user.id, "recorded_by_name": user.full_name or user.email,
    })
    return svc._decision_brief(await repo.get_decision(did))


@router.get("/decisions/{decision_id}")
async def get_decision(decision_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    row = await repo.get_decision(decision_id) if svc.is_uuid(decision_id) else None
    if not row:
        raise _err("not_found", 404)
    out = svc._decision_brief(row)
    out["commitments"] = [repo.json_row(c) for c in await repo.list_commitments(decision_ids=[decision_id])]
    return out


# ── Zobowiązania ───────────────────────────────────────────────────────────────────────────────────────────────

class CommitmentCreate(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    description: Optional[str] = Field(default=None, max_length=4000)
    decision_id: Optional[str] = None
    thread_id: Optional[str] = None
    owner_user_id: Optional[str] = None
    due_date: Optional[date] = None
    remediation_action_id: Optional[str] = None


class CommitmentUpdate(BaseModel):
    status: str
    evidence_id: Optional[str] = None
    closure_note: Optional[str] = Field(default=None, max_length=4000)


@router.get("/commitments")
async def list_commitments(open: bool = Query(default=False), user: CurrentUser = Depends(get_current_user, scope="function")):
    return {"items": [repo.json_row(r) for r in await repo.list_commitments(open_only=open)],
            "summary": await repo.commitments_summary(),
            "can_create": user.has_permission(permissions.DECISIONS_RECORD, permissions.REMEDIATION_MANAGE)}


@router.post("/commitments", status_code=201)
async def create_commitment(body: CommitmentCreate,
                            user: CurrentUser = Depends(require_permission(permissions.DECISIONS_RECORD, permissions.REMEDIATION_MANAGE))):
    if not (body.decision_id or body.thread_id):
        raise _err("commitment_source_required", 422)
    for ref in (body.decision_id, body.thread_id, body.owner_user_id, body.remediation_action_id):
        if ref is not None and not svc.is_uuid(ref):
            raise _err("invalid_reference", 422)
    if body.decision_id and not await repo.get_decision(body.decision_id):
        raise _err("invalid_reference", 422)
    if body.thread_id and not await repo.get_thread(body.thread_id):
        raise _err("invalid_reference", 422)
    if body.owner_user_id and not await repo.valid_user_ids([body.owner_user_id]):
        raise _err("invalid_reference", 422)
    if body.remediation_action_id and not (await repo.object_system("remediation_action", body.remediation_action_id))[0]:
        raise _err("invalid_reference", 422)
    cid = await repo.insert_commitment({**body.model_dump(), "title": body.title.strip(), "created_by": user.id})
    return repo.json_row(await repo.get_commitment(cid))


@router.patch("/commitments/{commitment_id}")
async def update_commitment(commitment_id: str, body: CommitmentUpdate,
                            user: CurrentUser = Depends(get_current_user, scope="function")):
    row = await repo.get_commitment(commitment_id) if svc.is_uuid(commitment_id) else None
    if not row:
        raise _err("not_found", 404)
    if body.status not in svc.COMMITMENT_STATUSES:
        raise _err("invalid_status", 422)
    is_owner = row["owner_user_id"] is not None and str(row["owner_user_id"]) == user.id
    if not (is_owner or user.has_permission(permissions.DECISIONS_RECORD)):
        raise _err("forbidden", 403)
    if body.evidence_id is not None and not (svc.is_uuid(body.evidence_id)
                                             and (await repo.object_system("evidence", body.evidence_id))[0]):
        raise _err("invalid_reference", 422)
    await repo.update_commitment(commitment_id, status=body.status, user_id=user.id, evidence_id=body.evidence_id,
                                 closure_note=body.closure_note)
    return repo.json_row(await repo.get_commitment(commitment_id))


# ── Komitety ───────────────────────────────────────────────────────────────────────────────────────────────────

class CommitteeBody(BaseModel):
    name: Optional[str] = Field(default=None, min_length=2, max_length=120)
    mandate: Optional[str] = None
    description: Optional[str] = Field(default=None, max_length=2000)
    member_ids: Optional[list[str]] = Field(default=None, max_length=100)
    chair_user_id: Optional[str] = None
    cadence: Optional[str] = Field(default=None, max_length=120)
    blocks: Optional[list[str]] = None
    system_filter: Optional[str] = None


class PackCreate(BaseModel):
    title: Optional[str] = Field(default=None, max_length=200)
    period_days: int = Field(default=90, ge=7, le=366)


async def _validate_committee(b: CommitteeBody) -> dict[str, Any]:
    v = b.model_dump(exclude_unset=True)
    if "mandate" in v and v["mandate"] not in svc.MANDATES:
        raise _err("invalid_mandate", 422)
    if "blocks" in v:
        v["blocks"] = [x for x in dict.fromkeys(v["blocks"] or []) if x in svc.BLOCKS]
    if "system_filter" in v and v["system_filter"] not in ("all", "high_risk"):
        raise _err("invalid_filter", 422)
    if "member_ids" in v:
        ids = [x for x in (v["member_ids"] or []) if svc.is_uuid(x)]
        valid = await repo.valid_user_ids(ids)
        if len(valid) != len(set(v["member_ids"] or [])):
            raise _err("invalid_member", 422)
        v["member_ids"] = valid
    if v.get("chair_user_id") is not None and not (svc.is_uuid(v["chair_user_id"]) and await repo.valid_user_ids([v["chair_user_id"]])):
        raise _err("invalid_member", 422)
    return v


async def _committee_for(committee_id: str, user: CurrentUser):
    row = await repo.get_committee(committee_id) if svc.is_uuid(committee_id) else None
    if not row or not svc.can_view_committee(row, user.id, user.permissions):
        raise _err("committee_not_found", 404)
    return row


@router.get("/committees")
async def list_committees(user: CurrentUser = Depends(get_current_user, scope="function")):
    rows = [r for r in await repo.list_committees() if svc.can_view_committee(r, user.id, user.permissions)]
    can_manage = user.has_permission(permissions.COMMITTEES_MANAGE)
    users = [repo.json_row(u) for u in await repo.active_users()] if can_manage else []
    return {"items": [repo.json_row(r) for r in rows], "users": users,
            "can_manage": can_manage,
            "mandates": list(svc.MANDATES), "blocks": list(svc.BLOCKS)}


@router.post("/committees", status_code=201)
async def create_committee(body: CommitteeBody, user: CurrentUser = Depends(require_permission(permissions.COMMITTEES_MANAGE))):
    v = await _validate_committee(body)
    if not v.get("name") or not v.get("mandate"):
        raise _err("name_mandate_required", 422)
    cid = await repo.insert_committee(v, user.id)
    return repo.json_row(await repo.get_committee(cid))


@router.patch("/committees/{committee_id}")
async def update_committee(committee_id: str, body: CommitteeBody,
                           user: CurrentUser = Depends(require_permission(permissions.COMMITTEES_MANAGE))):
    await _committee_for(committee_id, user)
    await repo.update_committee(committee_id, await _validate_committee(body))
    return repo.json_row(await repo.get_committee(committee_id))


@router.delete("/committees/{committee_id}")
async def delete_committee(committee_id: str, user: CurrentUser = Depends(require_permission(permissions.COMMITTEES_MANAGE))):
    await _committee_for(committee_id, user)
    await repo.delete_committee(committee_id)
    return {"deleted": True}


@router.get("/committees/{committee_id}/view")
async def committee_view(committee_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    row = await _committee_for(committee_id, user)
    return await svc.committee_view(row)


def _snap(r, with_payload: bool = False) -> dict[str, Any]:
    out = {"id": str(r["id"]), "kind": r["kind"], "committee_id": str(r["committee_id"]) if r["committee_id"] else None,
           "title": r["title"], "period_days": r["period_days"], "kpis": r["kpis"], "diff": r["diff"],
           "previous_id": str(r["previous_id"]) if r["previous_id"] else None, "created_at": r["created_at"].isoformat(),
           "created_by_name": r["created_by_name"]}
    if with_payload:
        out["payload"] = r["payload"]
    return out


def _can_pack(row, user: CurrentUser) -> bool:
    """Pakiet komitetu sporządza przewodniczący, członek z prawem decyzji albo zarząd/compliance/CRO (jak pakiet rady)."""
    if user.has_permission(*snapshots.BOARD_PACK_AUTHORS) or user.has_permission(permissions.COMMITTEES_MANAGE):
        return True
    return row["chair_user_id"] is not None and str(row["chair_user_id"]) == user.id


@router.get("/committees/{committee_id}/snapshots")
async def list_packs(committee_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    row = await _committee_for(committee_id, user)
    return {"items": [_snap(r) for r in await repo.list_committee_snapshots(committee_id)], "can_create": _can_pack(row, user)}


@router.post("/committees/{committee_id}/snapshots", status_code=201)
async def create_pack(committee_id: str, body: PackCreate, user: CurrentUser = Depends(get_current_user, scope="function")):
    row = await _committee_for(committee_id, user)
    if not _can_pack(row, user):
        raise HTTPException(403, t("snapshots.errors.forbidden_create"))
    payload = await svc.committee_view(row)
    kpis = snapshots.kpis_from_payload(payload)
    prev = await repo.latest_committee_snapshot(committee_id)          # poprzedni pakiet TEGO komitetu
    d = snapshots.diff(kpis, prev["kpis"] if prev else None)
    title = (body.title or "").strip() or t("snapshots.default_title_committee", name=row["name"])
    sid = await repo.insert_committee_snapshot(committee_id, title, body.period_days, payload, kpis, d,
                                               str(prev["id"]) if prev else None, user.id)
    return _snap(await repo.get_committee_snapshot(sid), with_payload=True)


async def _pack(committee_id: str, snapshot_id: str, user: CurrentUser):
    await _committee_for(committee_id, user)
    r = await repo.get_committee_snapshot(snapshot_id) if svc.is_uuid(snapshot_id) else None
    if not r or str(r["committee_id"] or "") != committee_id:
        raise HTTPException(404, t("snapshots.errors.not_found"))
    return r


@router.get("/committees/{committee_id}/snapshots/{snapshot_id}")
async def get_pack(committee_id: str, snapshot_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    return _snap(await _pack(committee_id, snapshot_id, user), with_payload=True)


@router.get("/committees/{committee_id}/snapshots/{snapshot_id}/pdf")
async def pack_pdf(committee_id: str, snapshot_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    r = await _pack(committee_id, snapshot_id, user)
    pdf = snapshot_pdf.render(_snap(r, with_payload=True), org_name=user.tenant_name)
    name = f"govai-committee-pack-{r['created_at'].strftime('%Y%m%d')}.pdf"
    return StreamingResponse(io.BytesIO(pdf), media_type="application/pdf",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})
