"""
Migawki pakietów widoków ról (039).

  GET  /workspace/{kind}/snapshots              lista (bez payloadu)
  POST /workspace/{kind}/snapshots              zapis bieżącego stanu widoku {title?, period_days?}
  GET  /workspace/{kind}/snapshots/{id}         pełna migawka (payload, kpis, diff)
  GET  /workspace/{kind}/snapshots/{id}/pdf     pakiet PDF liczony z payloadu
"""
from __future__ import annotations

import io
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from dependencies.auth import CurrentUser, get_current_user
from i18n import t
from repositories import snapshots_repository as repo
from services import snapshot_pdf, snapshots, workspace_data, workspaces

router = APIRouter(prefix="/workspace/{kind}/snapshots", tags=["workspace"])


class SnapshotCreate(BaseModel):
    title: Optional[str] = Field(default=None, max_length=200)
    period_days: int = Field(default=90, ge=7, le=366)


def _check(kind: str, user: CurrentUser) -> None:
    """Czyta migawki ten, kto otwiera widok, albo ten, kto je sporządza (pakiet rady przygotowuje zarząd/compliance/CRO,
    którzy samego widoku rady mogą nie mieć)."""
    if kind not in workspaces.WORKSPACES:
        raise HTTPException(404, t("workspace.errors.unknown"))
    if not (workspaces.can_open(kind, user.permissions) or snapshots.can_create(kind, user.permissions)):
        raise HTTPException(403, t("workspace.errors.forbidden"))


def _row(r, with_payload: bool = False) -> dict:
    out = {"id": str(r["id"]), "kind": r["kind"], "title": r["title"], "period_days": r["period_days"],
           "kpis": r["kpis"], "diff": r["diff"], "previous_id": str(r["previous_id"]) if r["previous_id"] else None,
           "created_at": r["created_at"].isoformat(), "created_by_name": r["created_by_name"]}
    if with_payload:
        out["payload"] = r["payload"]
    return out


@router.get("")
async def list_snapshots(kind: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    _check(kind, user)
    return {"items": [_row(r) for r in await repo.list_for_kind(kind)],
            "can_create": snapshots.can_create(kind, user.permissions)}


@router.post("", status_code=201)
async def create_snapshot(kind: str, body: SnapshotCreate, user: CurrentUser = Depends(get_current_user, scope="function")):
    _check(kind, user)
    if not snapshots.can_create(kind, user.permissions):
        raise HTTPException(403, t("snapshots.errors.forbidden_create"))
    payload = await workspace_data.build(kind)
    kpis = snapshots.kpis_from_payload(payload)
    prev = await repo.latest(kind)
    d = snapshots.diff(kpis, prev["kpis"] if prev else None)
    title = (body.title or "").strip() or t("snapshots.default_title", kind=t(f"snapshots.kinds.{kind}"))
    sid = await repo.insert(kind, title, body.period_days, payload, kpis, d, str(prev["id"]) if prev else None, user.id)
    return _row(await repo.get(sid), with_payload=True)


@router.get("/{snapshot_id}")
async def get_snapshot(kind: str, snapshot_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    _check(kind, user)
    r = await repo.get(snapshot_id)
    if not r or r["kind"] != kind:
        raise HTTPException(404, t("snapshots.errors.not_found"))
    return _row(r, with_payload=True)


@router.get("/{snapshot_id}/pdf")
async def snapshot_pdf_export(kind: str, snapshot_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    _check(kind, user)
    r = await repo.get(snapshot_id)
    if not r or r["kind"] != kind:
        raise HTTPException(404, t("snapshots.errors.not_found"))
    pdf = snapshot_pdf.render(_row(r, with_payload=True), org_name=user.tenant_name)
    name = f"govai-{kind}-pack-{r['created_at'].strftime('%Y%m%d')}.pdf"
    return StreamingResponse(io.BytesIO(pdf), media_type="application/pdf",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})
