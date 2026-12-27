"""
Repozytorium wydań katalogu, pozycji wydań, źródeł prawa i dokumentów (040) — JEDYNE miejsce z SQL dla
catalog_releases / legal_documents i dla zapisu legal_sources. Wołane wyłącznie z panelu super-admina w platform_db
(wiersze platformy: tenant_id NULL). Odczyt wymagań dla organizacji jest w compliance_repository (jedna funkcja filtrująca).
"""
from __future__ import annotations

from datetime import date
from typing import Any, Optional

from database import get_pool

_RELEASE_COLS = """r.id, r.jurisdiction, r.version, r.status, r.title, r.notes, r.source_ids, r.prepared_by, r.reviewed_by,
                   r.published_at, r.effective_from, r.created_at, r.updated_at,
                   (SELECT count(*) FROM ai_act_requirements q WHERE q.release_id = r.id AND q.tenant_id IS NULL) AS items_count"""

_ITEM_COLS = """q.id, q.release_id, q.risk_level, q.article_ref, q.requirement_title, q.requirement_text, q.active, q.sort_order,
                q.default_severity, q.default_deadline_days, q.decl_key, q.title_i18n, q.text_i18n, q.source_id, q.jurisdiction,
                q.requirement_key, q.applies_when, q.effective_from, q.effective_to, q.change_kind, q.supersedes_id,
                q.refines_requirement_id, q.relation_kind, q.addressee, q.informative, q.quote, q.created_at,
                s.article_ref AS supersedes_article_ref, s.requirement_title AS supersedes_title"""


# ── Wydania ───────────────────────────────────────────────────────────────────

async def list_releases(jurisdiction: Optional[str] = None):
    where = "WHERE r.jurisdiction = $1" if jurisdiction else ""
    args = [jurisdiction] if jurisdiction else []
    return await get_pool().fetch(
        f"SELECT {_RELEASE_COLS} FROM catalog_releases r {where} ORDER BY r.jurisdiction, r.created_at DESC", *args)


async def get_release(release_id: str):
    return await get_pool().fetchrow(f"SELECT {_RELEASE_COLS} FROM catalog_releases r WHERE r.id = $1", release_id)


async def insert_release(jurisdiction: str, version: str, title: str, notes: Optional[str], effective_from: Optional[date],
                         source_ids: list[str], prepared_by: Optional[str]) -> str:
    return str(await get_pool().fetchval(
        """INSERT INTO catalog_releases (jurisdiction, version, title, notes, effective_from, source_ids, prepared_by)
           VALUES ($1, $2, $3, $4, $5, $6::uuid[], $7) RETURNING id""",
        jurisdiction, version, title, notes, effective_from, source_ids, prepared_by))


async def update_release(release_id: str, values: dict[str, Any]):
    """Pola: title, notes, effective_from, source_ids, prepared_by, status (draft|in_review)."""
    sets, params = ["updated_at = NOW()"], []
    for col, val in values.items():
        params.append(val)
        cast = "::uuid[]" if col == "source_ids" else ""
        sets.append(f"{col} = ${len(params)}{cast}")
    params.append(release_id)
    return await get_pool().fetchrow(
        f"UPDATE catalog_releases r SET {', '.join(sets)} WHERE r.id = ${len(params)} RETURNING {_RELEASE_COLS}", *params)


async def publish_release(release_id: str, reviewed_by: str):
    return await get_pool().fetchrow("SELECT * FROM publish_catalog_release($1, $2)", release_id, reviewed_by)


# ── Pozycje wydania ───────────────────────────────────────────────────────────

async def list_items(release_id: str):
    return await get_pool().fetch(
        f"""SELECT {_ITEM_COLS} FROM ai_act_requirements q LEFT JOIN ai_act_requirements s ON s.id = q.supersedes_id
            WHERE q.release_id = $1 AND q.tenant_id IS NULL
            ORDER BY CASE q.risk_level WHEN 'unacceptable' THEN 1 WHEN 'high' THEN 2 WHEN 'limited' THEN 3 ELSE 4 END, q.sort_order, q.article_ref""",
        release_id)


async def get_item(item_id: str):
    return await get_pool().fetchrow(
        f"SELECT {_ITEM_COLS} FROM ai_act_requirements q LEFT JOIN ai_act_requirements s ON s.id = q.supersedes_id WHERE q.id = $1 AND q.tenant_id IS NULL",
        item_id)


async def find_superseded(jurisdiction: str, requirement_key: str, exclude_release: str):
    """Najnowszy wiersz platformy o tym kluczu z wydania już opublikowanego (lub zastąpionego) — cel supersedes_id."""
    return await get_pool().fetchrow(
        """SELECT q.id, q.article_ref, q.requirement_title FROM ai_act_requirements q
           JOIN catalog_releases r ON r.id = q.release_id
           WHERE q.tenant_id IS NULL AND q.jurisdiction = $1 AND q.requirement_key = $2 AND q.release_id <> $3
             AND r.status IN ('published', 'superseded') AND q.active
           ORDER BY r.published_at DESC NULLS LAST LIMIT 1""",
        jurisdiction, requirement_key, exclude_release)


async def insert_item(release_id: str, v: dict[str, Any]) -> str:
    return str(await get_pool().fetchval(
        """INSERT INTO ai_act_requirements
               (tenant_id, release_id, risk_level, article_ref, requirement_title, requirement_text, active, sort_order,
                default_severity, default_deadline_days, decl_key, source_id, jurisdiction, requirement_key, applies_when,
                effective_from, effective_to, change_kind, supersedes_id, refines_requirement_id, relation_kind, addressee,
                informative, quote, title_i18n, text_i18n)
           VALUES (NULL, $1, $2::risk_level, $3, $4, $5, false, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19,
                   $20, $21, $22, COALESCE($23::jsonb, '{}'::jsonb), COALESCE($24::jsonb, '{}'::jsonb))
           RETURNING id""",
        release_id, v["risk_level"], v["article_ref"], v["requirement_title"], v["requirement_text"], v.get("sort_order", 100),
        v.get("default_severity", "major"), v.get("default_deadline_days", 30), v.get("decl_key"), v.get("source_id"),
        v["jurisdiction"], v["requirement_key"], v.get("applies_when") or {}, v.get("effective_from"), v.get("effective_to"),
        v.get("change_kind", "new"), v.get("supersedes_id"), v.get("refines_requirement_id"), v.get("relation_kind"),
        v.get("addressee", "both"), bool(v.get("informative", False)), v.get("quote"), v.get("title_i18n"), v.get("text_i18n")))


async def update_item(item_id: str, values: dict[str, Any]):
    sets, params = [], []
    for col, val in values.items():
        params.append(val)
        cast = {"risk_level": "::risk_level", "applies_when": "::jsonb", "title_i18n": "::jsonb", "text_i18n": "::jsonb"}.get(col, "")
        sets.append(f"{col} = ${len(params)}{cast}")
    if not sets:
        return await get_item(item_id)
    params.append(item_id)
    await get_pool().execute(
        f"UPDATE ai_act_requirements SET {', '.join(sets)} WHERE id = ${len(params)} AND tenant_id IS NULL", *params)
    return await get_item(item_id)


async def delete_item(item_id: str) -> None:
    await get_pool().execute("DELETE FROM ai_act_requirements WHERE id = $1 AND tenant_id IS NULL", item_id)


# ── Źródła prawa i dokumenty ──────────────────────────────────────────────────

_SOURCE_COLS = """s.id, s.key, s.jurisdiction, s.kind, s.identifier, s.title, s.publisher, s.url, s.fetch_method, s.fetch_notes,
                  s.version_date, s.in_force_from, s.authoritative, s.notes, s.created_at, s.updated_at,
                  (SELECT count(*) FROM legal_documents d WHERE d.source_id = s.id) AS documents_count"""


async def list_sources():
    return await get_pool().fetch(
        f"SELECT {_SOURCE_COLS} FROM legal_sources s ORDER BY s.jurisdiction, s.authoritative DESC, s.version_date DESC NULLS LAST, s.title")


async def get_source(source_id: str):
    return await get_pool().fetchrow(f"SELECT {_SOURCE_COLS} FROM legal_sources s WHERE s.id = $1", source_id)


async def insert_source(v: dict[str, Any]) -> str:
    return str(await get_pool().fetchval(
        """INSERT INTO legal_sources (key, jurisdiction, kind, identifier, title, publisher, url, fetch_method, fetch_notes,
                                      version_date, in_force_from, authoritative, notes)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13) RETURNING id""",
        v["key"], v["jurisdiction"], v["kind"], v.get("identifier"), v["title"], v.get("publisher"), v["url"],
        v.get("fetch_method", "manual"), v.get("fetch_notes"), v.get("version_date"), v.get("in_force_from"),
        bool(v.get("authoritative", True)), v.get("notes")))


async def update_source(source_id: str, values: dict[str, Any]):
    sets, params = ["updated_at = NOW()"], []
    for col, val in values.items():
        params.append(val)
        sets.append(f"{col} = ${len(params)}")
    params.append(source_id)
    await get_pool().execute(f"UPDATE legal_sources SET {', '.join(sets)} WHERE id = ${len(params)}", *params)
    return await get_source(source_id)


async def list_documents(source_id: str):
    return await get_pool().fetch(
        """SELECT d.id, d.source_id, d.file_name, d.mime_type, d.size_bytes, d.sha256, d.storage, d.version_date, d.note,
                  d.created_at, COALESCE(u.full_name, u.email) AS uploaded_by_name
           FROM legal_documents d LEFT JOIN users u ON u.id = d.uploaded_by
           WHERE d.source_id = $1 ORDER BY d.created_at DESC""", source_id)


async def insert_document(doc_id: str, source_id: str, *, file_name: str, mime_type: str, size_bytes: int, sha256: str,
                          storage: str, storage_ref: Optional[str], content: Optional[bytes], version_date: Optional[date],
                          note: Optional[str], uploaded_by: str) -> None:
    await get_pool().execute(
        """INSERT INTO legal_documents (id, source_id, file_name, mime_type, size_bytes, sha256, storage, storage_ref, content,
                                        version_date, note, uploaded_by)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)""",
        doc_id, source_id, file_name, mime_type, size_bytes, sha256, storage, storage_ref, content, version_date, note, uploaded_by)


async def get_document(doc_id: str):
    return await get_pool().fetchrow(
        "SELECT id, source_id, file_name, mime_type, size_bytes, storage, storage_ref, content FROM legal_documents WHERE id = $1", doc_id)
