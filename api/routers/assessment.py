"""
Ocena i dowody systemu AI (migracja 037, krok 1f).

  GET  /ai-systems/{id}/obligations                       obowiązki w trzech kolumnach: deklaracja, walidacja, dowody
  PUT  /ai-systems/{id}/obligations/{req_id}              deklaracja właściciela          agents.registry_edit
  POST /ai-systems/{id}/obligations/{req_id}/validate     walidacja compliance            compliance.validate
  GET  /ai-systems/{id}/evidence[?history=1]              biblioteka dowodów
  POST /ai-systems/{id}/evidence  (multipart)             nowy dowód / nowa wersja         evidence.manage
  GET  /ai-systems/{id}/evidence/{eid}/download           plik
  PUT  /ai-systems/{id}/evidence/{eid}/requirements       mapowanie na wymagania          evidence.manage
  POST /ai-systems/{id}/evidence/{eid}/review             recenzja (accepted/rejected)    compliance.validate
  POST /ai-systems/{id}/evidence/{eid}/withdraw           wycofanie (bez kasowania)       evidence.manage
  GET/POST /ai-systems/{id}/actions, PATCH .../actions/{aid}   działania naprawcze       remediation.manage
  GET/POST /ai-systems/{id}/risks,   PATCH .../risks/{rid}     rejestr ryzyk             risk.assess (+ risk.accept)
  GET  /assessment/actions?open=1, GET /assessment/risks?open=1   listy całej organizacji

Wymagania systemu wynikają z jego poziomu ryzyka (max z komponentów). Gdy system nie ma własnej deklaracji,
API pokazuje (tylko do odczytu) samo-deklarację komponentów sprzed 037 jako źródło „agent”.
Maker–checker: walidujący nie może być autorem deklaracji (chyba że organizacja ma allow_self_approval).
"""
from __future__ import annotations

from datetime import date
from typing import Any, Optional
from urllib.parse import quote
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, field_validator

from dependencies.auth import CurrentUser, get_current_user, require_permission
from i18n import localized, t
from repositories import ai_systems_repository as systems_repo
from repositories import assessment_repository as repo
from repositories import compliance_repository as compliance_repo
from services import catalog, evidence_storage, permissions

router = APIRouter(tags=["assessment"])

DECLARED = ("yes", "partial", "no", "na")
VALIDATION = ("validated", "rejected")
EVIDENCE_KINDS = ("document", "test_result", "policy", "certificate", "assessment", "other")
ACTION_STATUS = ("open", "in_progress", "done", "cancelled")
SEVERITY = ("critical", "major", "minor")
RISK_CATEGORY = ("legal", "operational", "model", "data", "security", "ethical", "financial")
TREATMENT = ("accept", "mitigate", "transfer", "avoid")
RISK_STATUS = ("open", "mitigating", "accepted", "closed")


def _err(key: str, status: int = 400, **params) -> HTTPException:
    return HTTPException(status, t(f"aiSystems.assessment.errors.{key}", **params))


def _row(r) -> dict:
    d = dict(r)
    for k, v in list(d.items()):
        if hasattr(v, "isoformat"):
            d[k] = v.isoformat()
        elif hasattr(v, "hex") and not isinstance(v, (bytes, str)):
            d[k] = str(v)
        elif isinstance(v, list):
            d[k] = [str(x) for x in v]
    return d


async def _system_or_404(system_id: str):
    row = await systems_repo.get_system(system_id)
    if not row:
        raise HTTPException(404, t("aiSystems.errors.not_found"))
    return row


async def _self_approval_allowed(user: CurrentUser) -> bool:
    s = await systems_repo.lifecycle_settings(user.tenant_id)
    return bool(s and s["allow_self_approval"])


# ── Obowiązki ─────────────────────────────────────────────────────────────────

@router.get("/ai-systems/{system_id}/obligations")
async def obligations(system_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    system = await _system_or_404(system_id)
    risk = system["risk_level"] or "minimal"
    jurisdictions = list(system["jurisdictions"]) if system["jurisdictions"] else None   # pusta = jurysdykcje organizacji
    reqs = [r for r in await compliance_repo.list_requirements(risk, active_only=True, jurisdictions=jurisdictions)
            if catalog.applies_to_system(dict(r), dict(system))]
    own = {str(o["requirement_id"]): o for o in await repo.obligations_for_system(system_id)}
    evid = {str(e["requirement_id"]): e for e in await repo.evidence_counts(system_id)}
    acts = {str(a["requirement_id"]): a["n"] for a in await repo.open_action_counts(system_id)}
    # źródło zastępcze: samo-deklaracje komponentów (pierwsza napotkana per klucz)
    agent_decl: dict[str, dict] = {}
    for row in await repo.agent_declarations(system_id):
        for key, entry in (row["compliance_decl"] or {}).items():
            if isinstance(entry, dict) and entry.get("status") in DECLARED and key not in agent_decl:
                agent_decl[key] = entry
    items, counts = [], {"declared": 0, "validated": 0, "rejected": 0, "gaps": 0, "with_evidence": 0, "total": 0,
                         "upcoming": 0, "needs_revalidation": 0, "informative": 0}
    for r in reqs:
        rid = str(r["id"])
        o = own.get(rid)
        item: dict[str, Any] = {
            "requirement_id": rid, "article_ref": r["article_ref"], "title": r["requirement_title"],
            "text": r["requirement_text"], "severity": r["default_severity"], "deadline_days": r["default_deadline_days"],
            "decl_key": r["decl_key"], "is_platform": r["is_platform"],
            "jurisdiction": r["jurisdiction"], "release_version": r["release_version"], "change_kind": r["change_kind"],
            "addressee": r["addressee"], "informative": r["informative"], "upcoming": r["upcoming"],
            "effective_from": r["effective_from"].isoformat() if r["effective_from"] else None,
            "needs_revalidation": False,
            "org_profile_unknown": bool(r.get("org_profile_unknown")),   # 055: może dotyczyć — typ/wielkość organizacji nieustalone
            "obligation_id": None,          # 047: wątki przy obowiązku (jest tylko po deklaracji)
            "declared_status": None, "declared_note": None, "declared_by_name": None, "declared_at": None, "declared_source": None,
            "validation_status": "pending", "validation_note": None, "validated_by_name": None, "validated_at": None,
            "evidence_count": int(evid[rid]["n"]) if rid in evid else 0,
            "evidence_accepted": int(evid[rid]["accepted"]) if rid in evid else 0,
            "open_actions": int(acts.get(rid, 0)),
        }
        if o:
            item.update({
                "declared_status": o["declared_status"], "declared_note": o["declared_note"],
                "declared_by_name": o["declared_by_name"], "declared_by": str(o["declared_by"]) if o["declared_by"] else None,
                "declared_at": o["declared_at"].isoformat(), "declared_source": "system",
                "validation_status": o["validation_status"], "validation_note": o["validation_note"],
                "validated_by_name": o["validated_by_name"],
                "validated_at": o["validated_at"].isoformat() if o["validated_at"] else None,
                "needs_revalidation": bool(o["needs_revalidation"]),
                "obligation_id": str(o["id"]),
            })
        elif r["decl_key"] and r["decl_key"] in agent_decl:
            e = agent_decl[r["decl_key"]]
            item.update({"declared_status": e["status"], "declared_note": e.get("notes") or None, "declared_source": "agent"})
        if item["informative"]:
            counts["informative"] += 1
            items.append(item)
            continue                      # pozycja informacyjna: bez deklaracji i bez luki
        counts["total"] += 1
        if item["upcoming"]:
            counts["upcoming"] += 1
        if item["needs_revalidation"]:
            counts["needs_revalidation"] += 1
        if item["declared_status"]:
            counts["declared"] += 1
        if item["validation_status"] == "validated":
            counts["validated"] += 1
        elif item["validation_status"] == "rejected":
            counts["rejected"] += 1
        if item["declared_status"] in (None, "no", "partial"):
            counts["gaps"] += 1
        if item["evidence_count"]:
            counts["with_evidence"] += 1
        items.append(item)
    return {"system_id": system_id, "risk_level": risk, "summary": {**counts, **(await repo.summary_for_system(system_id))},
            "items": items}


class Declaration(BaseModel):
    status: str
    note: Optional[str] = None

    @field_validator("status")
    @classmethod
    def status_ok(cls, v: str) -> str:
        if v not in DECLARED:
            raise ValueError("status: yes | partial | no | na")
        return v


@router.put("/ai-systems/{system_id}/obligations/{requirement_id}")
async def declare(system_id: str, requirement_id: str, body: Declaration,
                  user: CurrentUser = Depends(require_permission(permissions.AGENTS_REGISTRY_EDIT))):
    await _system_or_404(system_id)
    if not await repo.requirement_ids_exist([requirement_id]):
        raise _err("requirement_not_found", 404)
    await repo.declare(system_id, requirement_id, body.status, (body.note or "")[:2000] or None, user.id)
    return await obligations(system_id, user)


class Validation(BaseModel):
    status: str
    note: Optional[str] = None

    @field_validator("status")
    @classmethod
    def status_ok(cls, v: str) -> str:
        if v not in VALIDATION:
            raise ValueError("status: validated | rejected")
        return v


@router.post("/ai-systems/{system_id}/obligations/{requirement_id}/validate")
async def validate(system_id: str, requirement_id: str, body: Validation,
                   user: CurrentUser = Depends(require_permission(permissions.COMPLIANCE_VALIDATE))):
    await _system_or_404(system_id)
    o = await repo.get_obligation(system_id, requirement_id)
    if not o:
        raise _err("not_declared", 409)
    if body.status == "rejected" and not (body.note or "").strip():
        raise _err("validation_note_required", 422)
    if o["declared_by"] and str(o["declared_by"]) == user.id and not await _self_approval_allowed(user):
        raise _err("self_validation_forbidden", 403)
    await repo.validate(system_id, requirement_id, body.status, (body.note or "")[:2000] or None, user.id)
    return await obligations(system_id, user)


# ── Dowody ────────────────────────────────────────────────────────────────────

@router.get("/ai-systems/{system_id}/evidence")
async def list_evidence(system_id: str, history: bool = Query(False),
                        user: CurrentUser = Depends(get_current_user, scope="function")):
    await _system_or_404(system_id)
    return [_row(r) for r in await repo.list_evidence(system_id, include_history=history)]


def _parse_ids(raw: Optional[str]) -> list[str]:
    return [x.strip() for x in (raw or "").split(",") if x.strip()]


@router.post("/ai-systems/{system_id}/evidence", status_code=201)
async def upload_evidence(system_id: str,
                          file: UploadFile = File(...),
                          title: str = Form(..., min_length=1, max_length=200),
                          kind: str = Form("document"),
                          description: Optional[str] = Form(None),
                          valid_until: Optional[date] = Form(None),
                          requirement_ids: Optional[str] = Form(None),
                          supersedes_id: Optional[str] = Form(None),
                          user: CurrentUser = Depends(require_permission(permissions.EVIDENCE_MANAGE))):
    await _system_or_404(system_id)
    if kind not in EVIDENCE_KINDS:
        raise _err("invalid_kind", 422)
    try:
        mime = evidence_storage.check_mime(file.content_type or "")
    except evidence_storage.EvidenceTypeNotAllowed as exc:
        raise _err("file_type_not_allowed", 415, mime=str(exc))
    data = await file.read(evidence_storage.max_file_bytes() + 1)
    if not data:
        raise _err("file_empty", 422)
    evidence_id = str(uuid4())   # id z góry: nazwa blobu zawiera id dowodu i organizacji
    try:
        stored = await evidence_storage.store(data, tenant_id=user.tenant_id, evidence_id=evidence_id)
    except evidence_storage.EvidenceTooLarge as exc:
        raise _err("file_too_large", 413, limit=exc.limit_mb)
    ids = _parse_ids(requirement_ids)
    if ids and len(await repo.requirement_ids_exist(ids)) != len(set(ids)):
        raise _err("requirement_not_found", 404)
    if supersedes_id:
        prev = await repo.get_evidence(supersedes_id)
        if not prev or str(prev["system_id"]) != system_id or prev["status"] != "current":
            raise _err("evidence_not_found", 404)
    eid = await repo.insert_evidence(
        system_id, evidence_id=evidence_id, title=title.strip(), kind=kind, description=(description or "")[:4000] or None,
        file_name=(file.filename or "plik")[:255], mime_type=mime, size_bytes=stored.size_bytes, sha256=stored.sha256,
        storage=stored.storage, storage_ref=stored.storage_ref, content=stored.content, valid_until=valid_until,
        uploaded_by=user.id, supersedes_id=supersedes_id or None,
    )
    if ids:
        await repo.set_evidence_requirements(eid, ids)
    return _row(await repo.get_evidence(eid))


async def _evidence_or_404(system_id: str, evidence_id: str):
    e = await repo.get_evidence(evidence_id)
    if not e or str(e["system_id"]) != system_id:
        raise _err("evidence_not_found", 404)
    return e


@router.get("/ai-systems/{system_id}/evidence/{evidence_id}/download")
async def download_evidence(system_id: str, evidence_id: str,
                            user: CurrentUser = Depends(get_current_user, scope="function")):
    await _evidence_or_404(system_id, evidence_id)
    row = await repo.get_evidence_content(evidence_id)
    data = await evidence_storage.load(row)
    ascii_name = "".join(ch if ch.isascii() and ch.isprintable() and ch not in '";' else "_" for ch in row["file_name"]) or "plik"
    return Response(content=data, media_type=row["mime_type"], headers={
        "Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(row['file_name'])}",
        "X-Content-Type-Options": "nosniff",
    })


class EvidenceLinks(BaseModel):
    requirement_ids: list[str]


@router.put("/ai-systems/{system_id}/evidence/{evidence_id}/requirements")
async def link_evidence(system_id: str, evidence_id: str, body: EvidenceLinks,
                        user: CurrentUser = Depends(require_permission(permissions.EVIDENCE_MANAGE))):
    await _evidence_or_404(system_id, evidence_id)
    ids = list(dict.fromkeys(body.requirement_ids))[:50]
    if len(await repo.requirement_ids_exist(ids)) != len(ids):
        raise _err("requirement_not_found", 404)
    await repo.set_evidence_requirements(evidence_id, ids)
    return _row(await repo.get_evidence(evidence_id))


class EvidenceReview(BaseModel):
    status: str
    note: Optional[str] = None

    @field_validator("status")
    @classmethod
    def status_ok(cls, v: str) -> str:
        if v not in ("accepted", "rejected"):
            raise ValueError("status: accepted | rejected")
        return v


@router.post("/ai-systems/{system_id}/evidence/{evidence_id}/review")
async def review_evidence(system_id: str, evidence_id: str, body: EvidenceReview,
                          user: CurrentUser = Depends(require_permission(permissions.COMPLIANCE_VALIDATE))):
    e = await _evidence_or_404(system_id, evidence_id)
    if body.status == "rejected" and not (body.note or "").strip():
        raise _err("validation_note_required", 422)
    # recenzent ≠ autor dowodu (maker–checker), chyba że organizacja dopuszcza samoakceptację (demo)
    if e["uploaded_by"] and str(e["uploaded_by"]) == user.id and not await _self_approval_allowed(user):
        raise _err("self_validation_forbidden", 403)
    await repo.review_evidence(evidence_id, body.status, (body.note or "")[:2000] or None, user.id)
    return _row(await repo.get_evidence(evidence_id))


@router.post("/ai-systems/{system_id}/evidence/{evidence_id}/withdraw")
async def withdraw_evidence(system_id: str, evidence_id: str,
                            user: CurrentUser = Depends(require_permission(permissions.EVIDENCE_MANAGE))):
    await _evidence_or_404(system_id, evidence_id)
    if not await repo.withdraw_evidence(evidence_id):
        raise _err("evidence_not_current", 409)
    return _row(await repo.get_evidence(evidence_id))


# ── Działania naprawcze ───────────────────────────────────────────────────────

class ActionCreate(BaseModel):
    title: str
    description: Optional[str] = None
    severity: str = "major"
    source: str = "manual"
    requirement_id: Optional[str] = None
    risk_id: Optional[str] = None
    owner_user_id: Optional[str] = None
    due_date: Optional[date] = None

    @field_validator("title")
    @classmethod
    def title_ok(cls, v: str) -> str:
        v = v.strip()
        if not v or len(v) > 200:
            raise ValueError("title")
        return v

    @field_validator("severity")
    @classmethod
    def sev_ok(cls, v: str) -> str:
        if v not in SEVERITY:
            raise ValueError("severity")
        return v

    @field_validator("source")
    @classmethod
    def src_ok(cls, v: str) -> str:
        if v not in ("manual", "gap", "validation", "risk", "incident"):
            raise ValueError("source")
        return v


class ActionUpdate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    severity: Optional[str] = None
    status: Optional[str] = None
    owner_user_id: Optional[str] = None
    due_date: Optional[date] = None
    closure_note: Optional[str] = None
    requirement_id: Optional[str] = None

    @field_validator("status")
    @classmethod
    def status_ok(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in ACTION_STATUS:
            raise ValueError("status")
        return v

    @field_validator("severity")
    @classmethod
    def sev_ok(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in SEVERITY:
            raise ValueError("severity")
        return v


@router.get("/ai-systems/{system_id}/actions")
async def system_actions(system_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    await _system_or_404(system_id)
    return [_row(r) for r in await repo.list_actions(system_id)]


@router.get("/assessment/actions")
async def all_actions(open: bool = Query(False), user: CurrentUser = Depends(get_current_user, scope="function")):
    return [_row(r) for r in await repo.list_actions(None, only_open=open)]


@router.post("/ai-systems/{system_id}/actions", status_code=201)
async def create_action(system_id: str, body: ActionCreate,
                        user: CurrentUser = Depends(require_permission(permissions.REMEDIATION_MANAGE))):
    await _system_or_404(system_id)
    if body.requirement_id and not await repo.requirement_ids_exist([body.requirement_id]):
        raise _err("requirement_not_found", 404)
    if body.risk_id:
        k = await repo.get_risk(body.risk_id)
        if not k or str(k["system_id"]) != system_id:
            raise _err("risk_not_found", 404)
    aid = await repo.insert_action(system_id, body.model_dump(), user.id)
    return _row(await repo.get_action(aid))


@router.patch("/ai-systems/{system_id}/actions/{action_id}")
async def update_action(system_id: str, action_id: str, body: ActionUpdate,
                        user: CurrentUser = Depends(require_permission(permissions.REMEDIATION_MANAGE))):
    a = await repo.get_action(action_id)
    if not a or str(a["system_id"]) != system_id:
        raise _err("action_not_found", 404)
    values = body.model_dump(exclude_none=True)
    closer = None
    if values.get("status") in ("done", "cancelled"):
        if not (values.get("closure_note") or a["closure_note"] or "").strip():
            raise _err("closure_note_required", 422)
        closer = user.id
    await repo.update_action(action_id, values, closer)
    return _row(await repo.get_action(action_id))


# ── Rejestr ryzyk ─────────────────────────────────────────────────────────────

class RiskCreate(BaseModel):
    title: str
    description: Optional[str] = None
    category: str = "operational"
    likelihood: int
    impact: int
    treatment: str = "mitigate"
    owner_user_id: Optional[str] = None
    review_date: Optional[date] = None

    @field_validator("title")
    @classmethod
    def title_ok(cls, v: str) -> str:
        v = v.strip()
        if not v or len(v) > 200:
            raise ValueError("title")
        return v

    @field_validator("category")
    @classmethod
    def cat_ok(cls, v: str) -> str:
        if v not in RISK_CATEGORY:
            raise ValueError("category")
        return v

    @field_validator("likelihood", "impact")
    @classmethod
    def scale_ok(cls, v: int) -> int:
        if not 1 <= v <= 5:
            raise ValueError("1..5")
        return v

    @field_validator("treatment")
    @classmethod
    def tr_ok(cls, v: str) -> str:
        if v not in TREATMENT:
            raise ValueError("treatment")
        return v


class RiskUpdate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    category: Optional[str] = None
    likelihood: Optional[int] = None
    impact: Optional[int] = None
    treatment: Optional[str] = None
    status: Optional[str] = None
    owner_user_id: Optional[str] = None
    review_date: Optional[date] = None
    acceptance_note: Optional[str] = None

    @field_validator("status")
    @classmethod
    def status_ok(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in RISK_STATUS:
            raise ValueError("status")
        return v

    @field_validator("likelihood", "impact")
    @classmethod
    def scale_ok(cls, v: Optional[int]) -> Optional[int]:
        if v is not None and not 1 <= v <= 5:
            raise ValueError("1..5")
        return v

    @field_validator("category")
    @classmethod
    def cat_ok(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in RISK_CATEGORY:
            raise ValueError("category")
        return v

    @field_validator("treatment")
    @classmethod
    def tr_ok(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in TREATMENT:
            raise ValueError("treatment")
        return v


@router.get("/ai-systems/{system_id}/risks")
async def system_risks(system_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    await _system_or_404(system_id)
    return [_row(r) for r in await repo.list_risks(system_id)]


@router.get("/assessment/risks")
async def all_risks(open: bool = Query(False), user: CurrentUser = Depends(get_current_user, scope="function")):
    return [_row(r) for r in await repo.list_risks(None, only_open=open)]


@router.post("/ai-systems/{system_id}/risks", status_code=201)
async def create_risk(system_id: str, body: RiskCreate,
                      user: CurrentUser = Depends(require_permission(permissions.RISK_ASSESS))):
    await _system_or_404(system_id)
    rid = await repo.insert_risk(system_id, body.model_dump(), user.id)
    return _row(await repo.get_risk(rid))


@router.patch("/ai-systems/{system_id}/risks/{risk_id}")
async def update_risk(system_id: str, risk_id: str, body: RiskUpdate,
                      user: CurrentUser = Depends(require_permission(permissions.RISK_ASSESS))):
    k = await repo.get_risk(risk_id)
    if not k or str(k["system_id"]) != system_id:
        raise _err("risk_not_found", 404)
    values = body.model_dump(exclude_none=True)
    acceptor = None
    # Akceptacja ryzyka (status accepted albo postępowanie accept) to decyzja zarządu / Komitetu Ryzyka: osobne uprawnienie
    if values.get("status") == "accepted" or values.get("treatment") == "accept":
        if not user.has_permission(permissions.RISK_ACCEPT):
            raise _err("risk_accept_forbidden", 403)
        if values.get("status") == "accepted":
            if not (values.get("acceptance_note") or k["acceptance_note"] or "").strip():
                raise _err("acceptance_note_required", 422)
            acceptor = user.id
    await repo.update_risk(risk_id, values, acceptor)
    return _row(await repo.get_risk(risk_id))
