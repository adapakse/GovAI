"""
Repozytorium części 3 aktualizacji przepisów (042): ekstrakcje różnicy katalogu (platforma), propozycje przemapowania
systemów (organizacja, RLS), kolejka przemapowań i dane do raportu wpływu — JEDYNE miejsce z SQL dla tych tabel.
"""
from __future__ import annotations

from typing import Any, Optional

from database import get_pool

# ── Platforma: ekstrakcje (Prompt A) ─────────────────────────────────────────────────────────────────────────

_EXTRACTION_COLS = """e.id, e.release_id, e.base_release_id, e.document_id, d.file_name AS document_name, e.model, e.status, e.stats,
                      e.error, e.created_at, e.finished_at, COALESCE(u.full_name, u.email) AS created_by_name,
                      (SELECT count(*) FROM catalog_extraction_items i WHERE i.extraction_id = e.id) AS items_count"""
_EXTRACTION_FROM = """FROM catalog_extractions e JOIN legal_documents d ON d.id = e.document_id
                      LEFT JOIN users u ON u.id = e.created_by"""


async def insert_extraction(release_id: str, base_release_id: Optional[str], document_id: str, model: str, created_by: str) -> str:
    return str(await get_pool().fetchval(
        """INSERT INTO catalog_extractions (release_id, base_release_id, document_id, model, created_by)
           VALUES ($1, $2, $3, $4, $5) RETURNING id""", release_id, base_release_id, document_id, model, created_by))


async def finish_extraction(extraction_id: str, status: str, stats: dict[str, Any], error: Optional[str] = None) -> None:
    await get_pool().execute(
        """UPDATE catalog_extractions SET status = $2, stats = $3, error = $4, finished_at = NOW() WHERE id = $1""",
        extraction_id, status, stats, error)


async def bump_extraction_stats(extraction_id: str, field: str, delta: int = 1) -> None:
    """Liczniki przeglądu (accepted/edited/rejected) w stats — bez nadpisywania pozostałych pól."""
    await get_pool().execute(
        """UPDATE catalog_extractions
              SET stats = stats || jsonb_build_object($2::text, COALESCE((stats ->> $2)::int, 0) + $3)
            WHERE id = $1""", extraction_id, field, delta)


async def list_extractions(release_id: str):
    return await get_pool().fetch(f"SELECT {_EXTRACTION_COLS} {_EXTRACTION_FROM} WHERE e.release_id = $1 ORDER BY e.created_at DESC", release_id)


async def get_extraction(extraction_id: str):
    return await get_pool().fetchrow(f"SELECT {_EXTRACTION_COLS} {_EXTRACTION_FROM} WHERE e.id = $1", extraction_id)


async def insert_extraction_item(extraction_id: str, position: int, v: dict[str, Any]) -> str:
    return str(await get_pool().fetchval(
        """INSERT INTO catalog_extraction_items
               (extraction_id, position, requirement_key, change_kind, article_ref, quote, quote_verified, requirement_title,
                requirement_text, risk_level, addressee, applies_when, effective_from, effective_to, confidence, note)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16) RETURNING id""",
        extraction_id, position, v.get("requirement_key"), v["change_kind"], v["article_ref"], v["quote"], bool(v.get("quote_verified")),
        v.get("requirement_title"), v.get("requirement_text"), v.get("risk_level"), v.get("addressee", "both"),
        v.get("applies_when") or {}, v.get("effective_from"), v.get("effective_to"), v.get("confidence", "medium"), v.get("note")))


async def list_extraction_items(extraction_id: str):
    return await get_pool().fetch(
        """SELECT i.*, COALESCE(u.full_name, u.email) AS reviewed_by_name
             FROM catalog_extraction_items i LEFT JOIN users u ON u.id = i.reviewed_by
            WHERE i.extraction_id = $1 ORDER BY i.position, i.created_at""", extraction_id)


async def get_extraction_item(item_id: str):
    return await get_pool().fetchrow("SELECT * FROM catalog_extraction_items WHERE id = $1", item_id)


async def review_extraction_item(item_id: str, status: str, reviewed_by: str, note: Optional[str],
                                 requirement_id: Optional[str], overrides: dict[str, Any]) -> None:
    """Przegląd pozycji: status, recenzent, uwaga, utworzona pozycja wydania; przy „edited” także poprawione pola."""
    sets = ["review_status = $2", "reviewed_by = $3", "review_note = $4", "requirement_id = $5", "reviewed_at = NOW()"]
    params: list[Any] = [item_id, status, reviewed_by, note, requirement_id]
    for col in ("requirement_key", "change_kind", "article_ref", "quote", "requirement_title", "requirement_text", "risk_level",
                "addressee", "applies_when", "effective_from", "effective_to"):
        if col in overrides and overrides[col] is not None:
            params.append(overrides[col])
            sets.append(f"{col} = ${len(params)}" + ("::jsonb" if col == "applies_when" else ""))
    await get_pool().execute(f"UPDATE catalog_extraction_items SET {', '.join(sets)} WHERE id = $1", *params)


# ── Kolejka przemapowań (Prompt B) ───────────────────────────────────────────────────────────────────────────

async def tenant_bool_setting(key: str, default: bool) -> bool:
    v = await get_pool().fetchval(
        """SELECT COALESCE(v.value, s.value) FROM app_settings s
             LEFT JOIN app_settings_values v ON v.key = s.key AND v.tenant_id = current_tenant_id()
            WHERE s.key = $1""", key)
    if v is None:
        return default
    return str(v).strip().lower() in ("true", "1", "yes")


async def tenant_int_setting(key: str, default: int) -> int:
    v = await get_pool().fetchval(
        """SELECT COALESCE(v.value, s.value) FROM app_settings s
             LEFT JOIN app_settings_values v ON v.key = s.key AND v.tenant_id = current_tenant_id()
            WHERE s.key = $1""", key)
    try:
        return int(str(v).strip('"')) if v is not None else default
    except (TypeError, ValueError):
        return default


async def set_remap_status(release_id: str, status: str, error: Optional[str] = None) -> None:
    await get_pool().execute(
        "UPDATE catalog_release_rollouts SET remap_status = $2, remap_error = $3, updated_at = NOW() WHERE release_id = $1",
        release_id, status, error)


async def pending_remaps():
    """Platforma: wdrożone wydania z kolejką przemapowania (is_platform() w polityce rollouts)."""
    return await get_pool().fetch(
        """SELECT ro.tenant_id, t.slug, ro.release_id, r.jurisdiction, r.version, r.title, r.effective_from
             FROM catalog_release_rollouts ro
             JOIN tenants t ON t.id = ro.tenant_id AND t.status = 'active' AND t.deleted_at IS NULL
             JOIN catalog_releases r ON r.id = ro.release_id
            WHERE ro.status = 'applied' AND ro.remap_status = 'pending'
            ORDER BY ro.applied_at""")


async def systems_with_deltas(release_id: str, limit: int):
    """Systemy organizacji dotknięte wydaniem, bez gotowej propozycji dla tego wydania."""
    return await get_pool().fetch(
        """SELECT s.id, s.name, s.description, s.business_process, s.owner_user_id, s.owner_name, s.lifecycle_stage,
                  s.jurisdictions, s.ai_act_role, s.high_risk_basis, s.interacts_with_persons, s.generates_content, s.autonomy,
                  s.placed_on_market_at, s.status,
                  (SELECT max(a.risk_level)::text FROM agents a WHERE a.ai_system_id = s.id) AS risk_level,
                  (SELECT a.annex_iii_cat FROM agents a WHERE a.ai_system_id = s.id AND a.annex_iii_cat IS NOT NULL LIMIT 1) AS annex_iii_cat,
                  COALESCE((SELECT t.jurisdictions FROM tenants t WHERE t.id = s.tenant_id), ARRAY['EU']) AS tenant_jurisdictions
             FROM ai_systems s
            WHERE s.status <> 'retired'
              AND EXISTS (SELECT 1 FROM compliance_deltas d WHERE d.system_id = s.id AND d.to_release_id = $1)
              AND NOT EXISTS (SELECT 1 FROM compliance_remap_suggestions g WHERE g.system_id = s.id AND g.release_id = $1)
            ORDER BY s.name LIMIT $2""", release_id, limit)


async def count_systems_without_suggestion(release_id: str) -> int:
    return int(await get_pool().fetchval(
        """SELECT count(*) FROM ai_systems s
            WHERE s.status <> 'retired'
              AND EXISTS (SELECT 1 FROM compliance_deltas d WHERE d.system_id = s.id AND d.to_release_id = $1)
              AND NOT EXISTS (SELECT 1 FROM compliance_remap_suggestions g WHERE g.system_id = s.id AND g.release_id = $1)""", release_id))


async def evidence_meta(system_id: str):
    return await get_pool().fetch(
        """SELECT e.title, e.kind, e.review_status, e.valid_until,
                  (SELECT array_agg(er.requirement_id::text) FROM evidence_requirements er WHERE er.evidence_id = e.id) AS requirement_ids
             FROM evidence e WHERE e.system_id = $1 AND e.status = 'current' ORDER BY e.created_at DESC LIMIT 50""", system_id)


_SUGGESTION_COLS = """g.id, g.system_id, s.name AS system_name, g.release_id, r.jurisdiction, r.version AS release_version, r.title AS release_title,
                      g.model, g.status, g.items, g.stats, g.error, g.review_note, g.reviewed_by, g.reviewed_at, g.created_at, g.updated_at,
                      COALESCE(u.full_name, u.email) AS reviewed_by_name"""
_SUGGESTION_FROM = """FROM compliance_remap_suggestions g JOIN ai_systems s ON s.id = g.system_id
                      JOIN catalog_releases r ON r.id = g.release_id LEFT JOIN users u ON u.id = g.reviewed_by"""


async def upsert_suggestion(system_id: str, release_id: str, model: str, items: list[dict[str, Any]], stats: dict[str, Any],
                            error: Optional[str]) -> str:
    return str(await get_pool().fetchval(
        """INSERT INTO compliance_remap_suggestions (system_id, release_id, model, items, stats, error)
           VALUES ($1, $2, $3, $4, $5, $6)
           ON CONFLICT (tenant_id, system_id, release_id) DO UPDATE
               SET model = EXCLUDED.model, items = EXCLUDED.items, stats = EXCLUDED.stats, error = EXCLUDED.error, updated_at = NOW()
           RETURNING id""", system_id, release_id, model, items, stats, error))


async def list_suggestions(system_id: Optional[str] = None, status: Optional[str] = None, limit: int = 200):
    conds, params = [], []
    if system_id:
        params.append(system_id); conds.append(f"g.system_id = ${len(params)}")
    if status:
        params.append(status); conds.append(f"g.status = ${len(params)}")
    where = f"WHERE {' AND '.join(conds)}" if conds else ""
    params.append(limit)
    return await get_pool().fetch(
        f"SELECT {_SUGGESTION_COLS} {_SUGGESTION_FROM} {where} ORDER BY g.status = 'pending_review' DESC, g.created_at DESC LIMIT ${len(params)}",
        *params)


async def get_suggestion(suggestion_id: str):
    return await get_pool().fetchrow(f"SELECT {_SUGGESTION_COLS} {_SUGGESTION_FROM} WHERE g.id = $1", suggestion_id)


async def close_suggestion(suggestion_id: str, status: str, items: list[dict[str, Any]], stats: dict[str, Any],
                           reviewed_by: str, note: Optional[str]) -> None:
    await get_pool().execute(
        """UPDATE compliance_remap_suggestions
              SET status = $2, items = $3, stats = $4, reviewed_by = $5, review_note = $6, reviewed_at = NOW(), updated_at = NOW()
            WHERE id = $1""", suggestion_id, status, items, stats, reviewed_by, note)


async def pending_suggestions_count() -> int:
    return int(await get_pool().fetchval("SELECT count(*) FROM compliance_remap_suggestions WHERE status = 'pending_review'"))


# ── Raport wpływu i widok Compliance ─────────────────────────────────────────────────────────────────────────

async def release_for_report(release_id: str):
    """Wydanie + stan wdrożenia w organizacji (NULL, gdy organizacja nie była objęta wydaniem)."""
    return await get_pool().fetchrow(
        """SELECT r.id, r.jurisdiction, r.version, r.title, r.notes, r.status, r.published_at, r.effective_from, r.reviewed_by,
                  r.prepared_by, r.source_ids, ro.status AS rollout_status, ro.announced_at, ro.applied_at, ro.systems_total,
                  ro.deltas_total, ro.remap_status
             FROM catalog_releases r JOIN catalog_release_rollouts ro ON ro.release_id = r.id
            WHERE r.id = $1""", release_id)


async def release_sources(source_ids: list) -> list:
    if not source_ids:
        return []
    return await get_pool().fetch(
        """SELECT key, jurisdiction, kind, identifier, title, publisher, url, version_date, authoritative
             FROM legal_sources WHERE id = ANY($1::uuid[]) ORDER BY authoritative DESC, title""", [str(x) for x in source_ids])


async def release_change_items(release_id: str):
    return await get_pool().fetch(
        """SELECT q.requirement_key, q.article_ref, q.requirement_title, q.change_kind, q.quote, q.addressee, q.informative,
                  q.effective_from, q.effective_to, q.risk_level::text AS risk_level
             FROM ai_act_requirements q WHERE q.release_id = $1 AND q.tenant_id IS NULL
              AND COALESCE(q.change_kind, 'unchanged') <> 'unchanged'
            ORDER BY q.sort_order, q.article_ref""", release_id)


async def snapshots_for_systems(system_ids: list[str]):
    return await get_pool().fetch(
        """SELECT c.system_id, c.release_id, c.overall, c.gaps, c.upcoming_gaps, c.computed_at, c.items
             FROM compliance_snapshots c WHERE c.system_id = ANY($1::uuid[]) ORDER BY c.computed_at""", system_ids)


async def actions_for_deltas(release_id: str):
    return await get_pool().fetch(
        """SELECT a.id, a.title, a.severity, a.status, a.due_date, s.name AS system_name, COALESCE(u.full_name, u.email) AS owner_name
             FROM compliance_deltas d JOIN remediation_actions a ON a.id = d.action_id
             JOIN ai_systems s ON s.id = a.system_id LEFT JOIN users u ON u.id = a.owner_user_id
            WHERE d.to_release_id = $1 ORDER BY a.due_date NULLS LAST, s.name""", release_id)


async def revalidation_count(system_ids: list[str]) -> int:
    if not system_ids:
        return 0
    return int(await get_pool().fetchval(
        "SELECT count(*) FROM system_obligations WHERE needs_revalidation AND system_id = ANY($1::uuid[])", system_ids))


async def regulatory_overview():
    """Blok „przepisy” do widoku Compliance i pakietów komitetu: ostatnie wdrożone wydanie i jego ślad w organizacji."""
    rel = await get_pool().fetchrow(
        """SELECT r.id, r.jurisdiction, r.version, r.title, r.published_at, ro.applied_at, ro.remap_status,
                  (SELECT count(DISTINCT d.system_id) FROM compliance_deltas d WHERE d.to_release_id = r.id) AS systems_affected,
                  (SELECT count(*) FROM compliance_deltas d WHERE d.to_release_id = r.id AND d.kind = 'new_gap') AS new_gaps,
                  (SELECT count(*) FROM compliance_deltas d WHERE d.to_release_id = r.id AND d.kind = 'changed_revalidate') AS revalidate,
                  (SELECT count(*) FROM compliance_deltas d WHERE d.to_release_id = r.id AND d.kind = 'classification_review') AS classification_review
             FROM catalog_release_rollouts ro JOIN catalog_releases r ON r.id = ro.release_id
            WHERE ro.status = 'applied' AND ro.deltas_total > 0
            ORDER BY ro.applied_at DESC LIMIT 1""")
    announced = await get_pool().fetchrow(
        """SELECT r.jurisdiction, r.version, ro.announced_at FROM catalog_release_rollouts ro JOIN catalog_releases r ON r.id = ro.release_id
            WHERE ro.status = 'announced' ORDER BY ro.announced_at DESC LIMIT 1""")
    needs_reval = int(await get_pool().fetchval("SELECT count(*) FROM system_obligations WHERE needs_revalidation"))
    pending = await pending_suggestions_count()
    out: dict[str, Any] = {"needs_revalidation": needs_reval, "pending_suggestions": pending, "latest": None, "announced": None}
    if rel:
        out["latest"] = {"release_id": str(rel["id"]), "jurisdiction": rel["jurisdiction"], "version": rel["version"], "title": rel["title"],
                         "published_at": rel["published_at"].isoformat() if rel["published_at"] else None,
                         "applied_at": rel["applied_at"].isoformat() if rel["applied_at"] else None,
                         "systems_affected": rel["systems_affected"], "new_gaps": rel["new_gaps"], "revalidate": rel["revalidate"],
                         "classification_review": rel["classification_review"], "remap_status": rel["remap_status"]}
    if announced:
        out["announced"] = {"jurisdiction": announced["jurisdiction"], "version": announced["version"],
                            "announced_at": announced["announced_at"].isoformat() if announced["announced_at"] else None}
    return out
