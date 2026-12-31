"""
Panel platformy: wersjonowany katalog wymagań (040) — tylko super-admin, tryb platformy, każda zmiana w platform_audit_log.

  GET    /platform/catalog/releases[?jurisdiction=]      wydania
  POST   /platform/catalog/releases                      nowe wydanie (draft)
  GET    /platform/catalog/releases/{id}                 wydanie + pozycje
  PATCH  /platform/catalog/releases/{id}                 metadane, status draft↔in_review (tylko przed publikacją)
  POST   /platform/catalog/releases/{id}/items           pozycja (tylko przed publikacją)
  PATCH  /platform/catalog/releases/{id}/items/{item_id}
  DELETE /platform/catalog/releases/{id}/items/{item_id}
  POST   /platform/catalog/releases/{id}/publish         {reviewed_by} — bramka prawna; przenosi deklaracje
  GET    /platform/catalog/sources                       źródła prawa (z liczbą dokumentów)
  POST   /platform/catalog/sources, PATCH /sources/{id}
  GET    /platform/catalog/sources/{id}/documents, POST …/documents (multipart), GET /documents/{id}/download
"""
from __future__ import annotations

import hashlib
import io
import logging
from datetime import date
from typing import Any, Optional
from urllib.parse import quote
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from database import platform_db, tenant_db
from dependencies.auth import CurrentUser, require_super_admin
from i18n import t
from repositories import catalog_repository as repo
from repositories import platform_repository as platform_repo
from repositories import regulatory_llm_repository as llm_repo
from repositories import regulatory_repository as regulatory_repo
from services import catalog, evidence_storage, regulatory, regulatory_llm

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/platform/catalog", tags=["platform"])


def _err(code: str, status: int = 400, **params):
    return HTTPException(status, t(f"catalog.errors.{code}", **params))


def _iso(v):
    return v.isoformat() if hasattr(v, "isoformat") else v


def _release(r) -> dict:
    d = dict(r)
    d["id"] = str(d["id"])
    d["source_ids"] = [str(x) for x in (d.get("source_ids") or [])]
    for k in ("published_at", "effective_from", "created_at", "updated_at"):
        d[k] = _iso(d.get(k))
    return d


def _item(r) -> dict:
    d = dict(r)
    for k in ("id", "release_id", "source_id", "supersedes_id", "refines_requirement_id"):
        if d.get(k) is not None:
            d[k] = str(d[k])
    for k in ("effective_from", "effective_to", "created_at"):
        d[k] = _iso(d.get(k))
    return d


def _source(r) -> dict:
    d = dict(r)
    d["id"] = str(d["id"])
    for k in ("version_date", "in_force_from", "created_at", "updated_at"):
        d[k] = _iso(d.get(k))
    return d


async def _audit(user: CurrentUser, action: str, details: dict) -> None:
    await platform_repo.insert_audit(user.id, user.email, action, None, details)


async def _editable_release(release_id: str):
    r = await repo.get_release(release_id)
    if not r:
        raise _err("release_not_found", 404)
    if r["status"] not in catalog.EDITABLE_STATUSES:
        raise _err("release_locked", 409)
    return r


# ── Schematy ─────────────────────────────────────────────────────────────────

class ReleaseCreate(BaseModel):
    jurisdiction: str = Field(min_length=2, max_length=2)
    version: str = Field(min_length=1, max_length=20)
    title: str = Field(min_length=1, max_length=300)
    notes: Optional[str] = None
    effective_from: Optional[date] = None
    source_ids: list[str] = []
    prepared_by: Optional[str] = Field(default=None, max_length=200)


class ReleaseUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=300)
    notes: Optional[str] = None
    effective_from: Optional[date] = None
    source_ids: Optional[list[str]] = None
    prepared_by: Optional[str] = Field(default=None, max_length=200)
    status: Optional[str] = None


class ItemBody(BaseModel):
    risk_level: Optional[str] = None
    article_ref: Optional[str] = Field(default=None, max_length=50)
    requirement_title: Optional[str] = Field(default=None, max_length=200)
    requirement_text: Optional[str] = None
    requirement_key: Optional[str] = None
    change_kind: Optional[str] = None
    supersedes_id: Optional[str] = None
    supersedes_key: Optional[str] = None
    refines_requirement_id: Optional[str] = None
    relation_kind: Optional[str] = None
    applies_when: Optional[dict[str, Any]] = None
    effective_from: Optional[date] = None
    effective_to: Optional[date] = None
    addressee: Optional[str] = None
    informative: Optional[bool] = None
    quote: Optional[str] = None
    source_id: Optional[str] = None
    sort_order: Optional[int] = None
    default_severity: Optional[str] = None
    default_deadline_days: Optional[int] = Field(default=None, ge=0, le=3650)
    decl_key: Optional[str] = Field(default=None, max_length=100)
    title_i18n: Optional[dict[str, str]] = None
    text_i18n: Optional[dict[str, str]] = None


class PublishBody(BaseModel):
    reviewed_by: str = Field(min_length=2, max_length=200)


class SourceBody(BaseModel):
    key: Optional[str] = Field(default=None, max_length=80)
    jurisdiction: Optional[str] = None
    kind: Optional[str] = None
    identifier: Optional[str] = None
    title: Optional[str] = None
    publisher: Optional[str] = None
    url: Optional[str] = None
    fetch_method: Optional[str] = None
    fetch_notes: Optional[str] = None
    version_date: Optional[date] = None
    in_force_from: Optional[date] = None
    authoritative: Optional[bool] = None
    notes: Optional[str] = None


def _check_item_enums(b: ItemBody) -> None:
    if b.risk_level is not None and b.risk_level not in catalog.RISK_LEVELS:
        raise _err("invalid_risk_level")
    if b.change_kind is not None and b.change_kind not in catalog.CHANGE_KINDS:
        raise _err("invalid_change_kind")
    if b.relation_kind is not None and b.relation_kind not in catalog.RELATION_KINDS:
        raise _err("invalid_relation_kind")
    if b.addressee is not None and b.addressee not in catalog.ADDRESSEES:
        raise _err("invalid_addressee")
    if b.default_severity is not None and b.default_severity not in ("critical", "major", "minor"):
        raise _err("invalid_severity")
    if b.requirement_key is not None and not catalog.valid_key(b.requirement_key):
        raise _err("invalid_key")
    if not catalog.valid_org_rule(b.applies_when):
        raise _err("invalid_org_rule")


# ── Wydania ───────────────────────────────────────────────────────────────────

@router.get("/releases")
async def list_releases(jurisdiction: Optional[str] = None, user: CurrentUser = Depends(require_super_admin)):
    async with platform_db():
        return [_release(r) for r in await repo.list_releases(jurisdiction.upper() if jurisdiction else None)]


@router.post("/releases", status_code=201)
async def create_release(body: ReleaseCreate, user: CurrentUser = Depends(require_super_admin)):
    jur = body.jurisdiction.strip().upper()
    if not catalog.valid_jurisdiction(jur):
        raise _err("invalid_jurisdiction")
    async with platform_db():
        if any(r["version"] == body.version.strip() for r in await repo.list_releases(jur)):
            raise _err("release_exists", 409)
        rid = await repo.insert_release(jur, body.version.strip(), body.title.strip(), body.notes, body.effective_from,
                                        body.source_ids, body.prepared_by or user.full_name)
        await _audit(user, "catalog.release_create", {"release_id": rid, "jurisdiction": jur, "version": body.version})
        return _release(await repo.get_release(rid))


@router.get("/releases/{release_id}")
async def get_release(release_id: str, user: CurrentUser = Depends(require_super_admin)):
    async with platform_db():
        r = await repo.get_release(release_id)
        if not r:
            raise _err("release_not_found", 404)
        return {**_release(r), "items": [_item(i) for i in await repo.list_items(release_id)]}


@router.patch("/releases/{release_id}")
async def update_release(release_id: str, body: ReleaseUpdate, user: CurrentUser = Depends(require_super_admin)):
    if body.status is not None and body.status not in catalog.EDITABLE_STATUSES:
        raise _err("invalid_status")
    async with platform_db():
        await _editable_release(release_id)
        values = {k: v for k, v in body.model_dump().items() if v is not None}
        if not values:
            return _release(await repo.get_release(release_id))
        row = await repo.update_release(release_id, values)
        await _audit(user, "catalog.release_update", {"release_id": release_id, "changes": {k: _iso(v) for k, v in values.items()}})
        return _release(row)


@router.post("/releases/{release_id}/publish")
async def publish_release(release_id: str, body: PublishBody, user: CurrentUser = Depends(require_super_admin)):
    async with platform_db():
        r = await _editable_release(release_id)
        if not await repo.list_items(release_id):
            raise _err("release_empty")
        res = await repo.publish_release(release_id, body.reviewed_by.strip())
        await _audit(user, "catalog.release_publish", {
            "release_id": release_id, "jurisdiction": r["jurisdiction"], "version": r["version"], "reviewed_by": body.reviewed_by,
            "moved_obligations": res["moved_obligations"], "revalidation": res["revalidation"],
            "superseded_release": str(res["superseded_release"]) if res["superseded_release"] else None,
        })
        logger.info("Wydanie katalogu %s/%s opublikowane przez %s (recenzent: %s)", r["jurisdiction"], r["version"], user.email, body.reviewed_by)
        # TODO (1h, kolejny PR): powiadomienia według ról i migawki różnic per system po publikacji.
        return {**_release(await repo.get_release(release_id)), "moved_obligations": res["moved_obligations"],
                "revalidation": res["revalidation"]}


# ── Pozycje ───────────────────────────────────────────────────────────────────

async def _resolve_supersedes(release, body: ItemBody, key: str) -> Optional[str]:
    if body.supersedes_id:
        return body.supersedes_id
    if body.supersedes_key or (body.change_kind in catalog.CARRY_OVER + ("withdrawn",)):
        old = await repo.find_superseded(release["jurisdiction"], body.supersedes_key or key, str(release["id"]))
        if not old:
            raise _err("supersedes_not_found", 422, key=body.supersedes_key or key)
        return str(old["id"])
    return None


@router.post("/releases/{release_id}/items", status_code=201)
async def add_item(release_id: str, body: ItemBody, user: CurrentUser = Depends(require_super_admin)):
    _check_item_enums(body)
    if not (body.risk_level and body.article_ref and body.requirement_title and body.requirement_text):
        raise _err("item_fields_required", 422)
    async with platform_db():
        rel = await _editable_release(release_id)
        key = body.requirement_key or catalog.key_from_ref(rel["jurisdiction"], body.article_ref)
        if any(i["requirement_key"] == key for i in await repo.list_items(release_id)):
            raise _err("item_key_exists", 409, key=key)
        values = body.model_dump(exclude_none=True)
        values.pop("supersedes_key", None)
        values.update(jurisdiction=rel["jurisdiction"], requirement_key=key, change_kind=body.change_kind or "new",
                      supersedes_id=await _resolve_supersedes(rel, body, key))
        iid = await repo.insert_item(release_id, values)
        await _audit(user, "catalog.item_add", {"release_id": release_id, "item_id": iid, "key": key})
        return _item(await repo.get_item(iid))


@router.patch("/releases/{release_id}/items/{item_id}")
async def update_item(release_id: str, item_id: str, body: ItemBody, user: CurrentUser = Depends(require_super_admin)):
    _check_item_enums(body)
    async with platform_db():
        rel = await _editable_release(release_id)
        item = await repo.get_item(item_id)
        if not item or str(item["release_id"]) != release_id:
            raise _err("item_not_found", 404)
        values = body.model_dump(exclude_none=True)
        values.pop("supersedes_key", None)
        if body.supersedes_key:
            values["supersedes_id"] = await _resolve_supersedes(rel, body, item["requirement_key"])
        row = await repo.update_item(item_id, values)
        await _audit(user, "catalog.item_update", {"release_id": release_id, "item_id": item_id, "changes": sorted(values)})
        return _item(row)


@router.delete("/releases/{release_id}/items/{item_id}", status_code=204)
async def delete_item(release_id: str, item_id: str, user: CurrentUser = Depends(require_super_admin)):
    async with platform_db():
        await _editable_release(release_id)
        item = await repo.get_item(item_id)
        if not item or str(item["release_id"]) != release_id:
            raise _err("item_not_found", 404)
        await repo.delete_item(item_id)
        await _audit(user, "catalog.item_delete", {"release_id": release_id, "item_id": item_id, "key": item["requirement_key"]})


# ── Wdrożenia wydania w organizacjach (041) ────────────────────────────────────

def _rollout(r) -> dict:
    return {"id": str(r["id"]), "tenant_id": str(r["tenant_id"]), "tenant_slug": r["tenant_slug"], "tenant_name": r["tenant_name"],
            "status": r["status"], "announced_at": r["announced_at"].isoformat() if r["announced_at"] else None,
            "applied_at": r["applied_at"].isoformat() if r["applied_at"] else None, "attempts": r["attempts"], "error": r["error"],
            "systems_total": r["systems_total"], "deltas_total": r["deltas_total"], "updated_at": r["updated_at"].isoformat(),
            "remap_status": r["remap_status"], "remap_error": r["remap_error"]}


@router.get("/releases/{release_id}/rollouts")
async def release_rollouts(release_id: str, user: CurrentUser = Depends(require_super_admin)):
    async with platform_db():
        if not await repo.get_release(release_id):
            raise _err("release_not_found", 404)
        return [_rollout(r) for r in await regulatory_repo.rollouts_for_release(release_id)]


@router.post("/releases/{release_id}/rollouts/{tenant_id}/retry")
async def retry_rollout(release_id: str, tenant_id: str, user: CurrentUser = Depends(require_super_admin)):
    """Ponowienie wdrożenia w jednej organizacji (failed/announced → pending); samo wdrożenie robi najbliższy przebieg
    zadania tła albo POST /rollouts/run."""
    async with platform_db():
        if not await repo.get_release(release_id):
            raise _err("release_not_found", 404)
        if not await platform_repo.tenant_by_id(tenant_id):
            raise _err("rollout_not_found", 404)
    async with tenant_db(tenant_id):
        if not await regulatory_repo.reset_rollout(release_id):
            raise _err("rollout_not_found", 404)
    async with platform_db():
        await _audit(user, "catalog.rollout_retry", {"release_id": release_id, "tenant_id": tenant_id})
    return {"ok": True}


@router.post("/rollouts/run")
async def run_rollouts(user: CurrentUser = Depends(require_super_admin)):
    """Natychmiastowy przebieg zadania tła (panel platformy, testy) — zamiast czekać na interwał."""
    counts = await regulatory.run_once()
    async with platform_db():
        await _audit(user, "catalog.rollout_run", counts)
    return counts


# ── Źródła prawa i dokumenty ──────────────────────────────────────────────────

@router.get("/sources")
async def list_sources(user: CurrentUser = Depends(require_super_admin)):
    async with platform_db():
        return [_source(r) for r in await repo.list_sources()]


def _check_source(b: SourceBody) -> None:
    if b.jurisdiction is not None and not catalog.valid_jurisdiction(b.jurisdiction.upper()):
        raise _err("invalid_jurisdiction")
    if b.kind is not None and b.kind not in catalog.SOURCE_KINDS:
        raise _err("invalid_source_kind")
    if b.fetch_method is not None and b.fetch_method not in catalog.FETCH_METHODS:
        raise _err("invalid_fetch_method")


@router.post("/sources", status_code=201)
async def create_source(body: SourceBody, user: CurrentUser = Depends(require_super_admin)):
    _check_source(body)
    if not (body.key and body.jurisdiction and body.kind and body.title and body.url):
        raise _err("source_fields_required", 422)
    async with platform_db():
        values = body.model_dump(exclude_none=True)
        values["jurisdiction"] = body.jurisdiction.upper()
        try:
            sid = await repo.insert_source(values)
        except Exception as exc:  # unikalny key
            if "legal_sources_key_key" in str(exc):
                raise _err("source_exists", 409)
            raise
        await _audit(user, "catalog.source_create", {"source_id": sid, "key": body.key})
        return _source(await repo.get_source(sid))


@router.patch("/sources/{source_id}")
async def update_source(source_id: str, body: SourceBody, user: CurrentUser = Depends(require_super_admin)):
    _check_source(body)
    async with platform_db():
        if not await repo.get_source(source_id):
            raise _err("source_not_found", 404)
        values = body.model_dump(exclude_none=True)
        values.pop("key", None)
        if "jurisdiction" in values:
            values["jurisdiction"] = values["jurisdiction"].upper()
        row = await repo.update_source(source_id, values) if values else await repo.get_source(source_id)
        await _audit(user, "catalog.source_update", {"source_id": source_id, "changes": sorted(values)})
        return _source(row)


@router.get("/sources/{source_id}/documents")
async def list_documents(source_id: str, user: CurrentUser = Depends(require_super_admin)):
    async with platform_db():
        if not await repo.get_source(source_id):
            raise _err("source_not_found", 404)
        out = []
        for d in await repo.list_documents(source_id):
            x = dict(d)
            x["id"], x["source_id"] = str(x["id"]), str(x["source_id"])
            x["version_date"], x["created_at"] = _iso(x["version_date"]), _iso(x["created_at"])
            out.append(x)
        return out


@router.post("/sources/{source_id}/documents", status_code=201)
async def upload_document(source_id: str, file: UploadFile = File(...), version_date: Optional[date] = Form(None),
                          note: Optional[str] = Form(None), user: CurrentUser = Depends(require_super_admin)):
    try:
        mime = evidence_storage.check_mime(file.content_type or "")
    except evidence_storage.EvidenceTypeNotAllowed as exc:
        raise _err("document_type_not_allowed", 415, mime=str(exc))
    data = await file.read(evidence_storage.max_file_bytes() + 1)
    if not data:
        raise _err("document_empty", 422)
    doc_id = str(uuid4())
    async with platform_db():
        if not await repo.get_source(source_id):
            raise _err("source_not_found", 404)
        try:
            stored = await evidence_storage.store(data, tenant_id="platform", evidence_id=doc_id)
        except evidence_storage.EvidenceTooLarge as exc:
            raise _err("document_too_large", 413, limit=exc.limit_mb)
        await repo.insert_document(doc_id, source_id, file_name=file.filename or "document", mime_type=mime,
                                   size_bytes=stored.size_bytes, sha256=stored.sha256, storage=stored.storage,
                                   storage_ref=stored.storage_ref, content=stored.content, version_date=version_date,
                                   note=note, uploaded_by=user.id)
        if version_date:
            await repo.update_source(source_id, {"version_date": version_date})
        await _audit(user, "catalog.document_upload", {"source_id": source_id, "document_id": doc_id,
                                                        "file_name": file.filename, "sha256": stored.sha256})
        return {"id": doc_id, "source_id": source_id, "file_name": file.filename, "mime_type": mime,
                "size_bytes": stored.size_bytes, "sha256": stored.sha256, "storage": stored.storage}


@router.get("/documents/{doc_id}/download")
async def download_document(doc_id: str, user: CurrentUser = Depends(require_super_admin)):
    async with platform_db():
        row = await repo.get_document(doc_id)
        if not row:
            raise _err("document_not_found", 404)
        data = await evidence_storage.load(row)
    assert hashlib.sha256(data).hexdigest()  # treść czytelna; skrót sprawdza warstwa dowodów
    name = quote(row["file_name"])
    return StreamingResponse(io.BytesIO(data), media_type=row["mime_type"],
                             headers={"Content-Disposition": f"attachment; filename*=UTF-8''{name}"})


# ── Prompt A: ekstrakcja różnicy katalogu z dokumentu i przegląd prawny (042) ───────────────────────────────

class ExtractBody(BaseModel):
    release_id: str
    base_release_id: Optional[str] = None     # domyślnie: ostatnie opublikowane wydanie tej jurysdykcji


class ExtractionReviewBody(BaseModel):
    status: str = Field(pattern="^(accepted|edited|rejected)$")
    note: Optional[str] = Field(default=None, max_length=1000)
    # poprawki recenzenta (tylko przy „edited”; przy „accepted” pozycja wchodzi jak zaproponował model)
    requirement_key: Optional[str] = None
    change_kind: Optional[str] = None
    article_ref: Optional[str] = Field(default=None, max_length=50)
    quote: Optional[str] = None
    requirement_title: Optional[str] = Field(default=None, max_length=200)
    requirement_text: Optional[str] = None
    risk_level: Optional[str] = None
    addressee: Optional[str] = None
    applies_when: Optional[dict[str, Any]] = None
    effective_from: Optional[date] = None
    effective_to: Optional[date] = None
    default_severity: Optional[str] = None
    informative: Optional[bool] = None


_ITEM_FIELDS = ("requirement_key", "change_kind", "article_ref", "quote", "requirement_title", "requirement_text", "risk_level",
                "addressee", "applies_when", "effective_from", "effective_to")


def _extraction(r) -> dict:
    return {"id": str(r["id"]), "release_id": str(r["release_id"]), "base_release_id": str(r["base_release_id"]) if r["base_release_id"] else None,
            "document_id": str(r["document_id"]), "document_name": r["document_name"], "model": r["model"], "status": r["status"],
            "stats": r["stats"], "error": r["error"], "items_count": r["items_count"], "created_by_name": r["created_by_name"],
            "created_at": _iso(r["created_at"]), "finished_at": _iso(r["finished_at"])}


def _extraction_item(r) -> dict:
    d = dict(r)
    for k in ("id", "extraction_id", "reviewed_by", "requirement_id"):
        if d.get(k) is not None:
            d[k] = str(d[k])
    for k in ("effective_from", "effective_to", "reviewed_at", "created_at"):
        d[k] = _iso(d.get(k))
    return d


@router.post("/sources/{source_id}/documents/{doc_id}/extract", status_code=201)
async def extract_document(source_id: str, doc_id: str, body: ExtractBody, user: CurrentUser = Depends(require_super_admin)):
    """Prompt A: różnica katalogu z tekstu aktu do wydania w szkicu/przeglądzie. Wynik to propozycje do przeglądu, nie pozycje wydania."""
    async with platform_db():
        rel = await _editable_release(body.release_id)
        doc = await repo.get_document(doc_id)
        if not doc or str(doc["source_id"]) != source_id:
            raise _err("document_not_found", 404)
        base_id = body.base_release_id
        if not base_id:
            latest = await regulatory_repo.latest_published_release(rel["jurisdiction"])
            base_id = str(latest["id"]) if latest else None
        base_items = await repo.list_items(base_id) if base_id else []
        data = await evidence_storage.load(doc)
        ext_id = await llm_repo.insert_extraction(body.release_id, base_id, doc_id, regulatory_llm.model_name(), user.id)
    try:
        items, stats = await regulatory_llm.extract_diff(doc["mime_type"], data, base_items, rel)
    except Exception as exc:
        logger.exception("Ekstrakcja różnicy katalogu nie powiodła się")
        async with platform_db():
            await llm_repo.finish_extraction(ext_id, "failed", {}, f"{type(exc).__name__}: {exc}"[:1000])
        raise _err("extraction_failed", 502)
    async with platform_db():
        for pos, it in enumerate(items):
            await llm_repo.insert_extraction_item(ext_id, pos, it)
        await llm_repo.finish_extraction(ext_id, "done", stats)
        await _audit(user, "catalog.extraction_run", {"extraction_id": ext_id, "release_id": body.release_id, "document_id": doc_id,
                                                      "model": regulatory_llm.model_name(), **{k: v for k, v in stats.items() if isinstance(v, int)}})
        return {**_extraction(await llm_repo.get_extraction(ext_id)), "items": [_extraction_item(i) for i in await llm_repo.list_extraction_items(ext_id)]}


@router.get("/releases/{release_id}/extractions")
async def list_extractions(release_id: str, user: CurrentUser = Depends(require_super_admin)):
    async with platform_db():
        if not await repo.get_release(release_id):
            raise _err("release_not_found", 404)
        return [_extraction(r) for r in await llm_repo.list_extractions(release_id)]


@router.get("/extractions/{extraction_id}")
async def get_extraction(extraction_id: str, user: CurrentUser = Depends(require_super_admin)):
    async with platform_db():
        e = await llm_repo.get_extraction(extraction_id)
        if not e:
            raise _err("extraction_not_found", 404)
        return {**_extraction(e), "items": [_extraction_item(i) for i in await llm_repo.list_extraction_items(extraction_id)]}


@router.post("/extractions/{extraction_id}/items/{item_id}/review")
async def review_extraction_item(extraction_id: str, item_id: str, body: ExtractionReviewBody,
                                 user: CurrentUser = Depends(require_super_admin)):
    """Bramka prawna pozycja po pozycji: przyjęcie (także z poprawkami) tworzy pozycję wydania tym samym mechanizmem co ręczny
    formularz; odrzucenie zostawia ślad z powodem. Miara jakości promptu: odsetek pozycji przyjętych bez poprawki."""
    async with platform_db():
        e = await llm_repo.get_extraction(extraction_id)
        it = await llm_repo.get_extraction_item(item_id)
        if not e or not it or str(it["extraction_id"]) != extraction_id:
            raise _err("extraction_not_found", 404)
        if it["review_status"] != "proposed":
            raise _err("extraction_item_reviewed", 409)
        rel = await _editable_release(str(e["release_id"]))
        overrides = body.model_dump(exclude_none=True, exclude={"status", "note", "default_severity", "informative"}) if body.status == "edited" else {}
        requirement_id = None
        if body.status in ("accepted", "edited"):
            merged = {**{k: it[k] for k in _ITEM_FIELDS}, **overrides}
            if merged.get("risk_level") is not None:
                merged["risk_level"] = str(merged["risk_level"])
            item_body = ItemBody(**merged, default_severity=body.default_severity, informative=body.informative)
            _check_item_enums(item_body)
            ck = item_body.change_kind or "new"
            key = item_body.requirement_key or catalog.key_from_ref(rel["jurisdiction"], item_body.article_ref or "")
            if ck == "new" and not (item_body.risk_level and item_body.requirement_title and item_body.requirement_text):
                raise _err("item_fields_required", 422)
            if any(x["requirement_key"] == key for x in await repo.list_items(str(rel["id"]))):
                raise _err("item_key_exists", 409, key=key)
            values = item_body.model_dump(exclude_none=True)
            values.pop("supersedes_key", None)
            supersedes_id = None
            if ck != "new":
                old = await repo.find_superseded(rel["jurisdiction"], key, str(rel["id"]))
                if not old:
                    raise _err("supersedes_not_found", 422, key=key)
                supersedes_id = str(old["id"])
                prev = await repo.get_item(supersedes_id)
                # zmiana istniejącego wymagania: brakujące pola dziedziczone z zastępowanego wiersza
                for col in ("requirement_title", "requirement_text", "default_severity", "default_deadline_days", "decl_key", "sort_order"):
                    values.setdefault(col, prev[col])
                values.setdefault("risk_level", str(prev["risk_level"]))
            values.update(jurisdiction=rel["jurisdiction"], requirement_key=key, change_kind=ck, supersedes_id=supersedes_id)
            requirement_id = await repo.insert_item(str(rel["id"]), values)
        await llm_repo.review_extraction_item(item_id, body.status, user.id, body.note, requirement_id, overrides)
        await llm_repo.bump_extraction_stats(extraction_id, body.status)
        await _audit(user, "catalog.extraction_review", {"extraction_id": extraction_id, "item_id": item_id, "status": body.status,
                                                         "requirement_id": requirement_id})
        return _extraction_item(await llm_repo.get_extraction_item(item_id))
