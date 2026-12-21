"""
Repozytorium wdrożeń wydań katalogu w organizacjach (041): stan wdrożenia, migawki oceny, różnice per system,
powiadomienia — JEDYNE miejsce z SQL dla tych tabel. Zapis w kontekście organizacji (tenant_db); odczyt stanu wdrożeń
we wszystkich organizacjach z panelu platformy (platform_db, polityka z is_platform()).
"""
from __future__ import annotations

from datetime import date
from typing import Any, Optional

from database import get_pool

_DELTA_COLS = """d.id, d.system_id, s.name AS system_name, d.from_release_id, d.to_release_id,
                 r.jurisdiction, r.version AS release_version, r.title AS release_title, r.published_at,
                 d.kind, d.requirement_id, d.requirement_key, d.article_ref, d.title, d.severity, d.effective_from,
                 d.action_id, a.status AS action_status, a.due_date AS action_due_date, d.created_at"""
_DELTA_FROM = """FROM compliance_deltas d
                 JOIN ai_systems s ON s.id = d.system_id
                 JOIN catalog_releases r ON r.id = d.to_release_id
                 LEFT JOIN remediation_actions a ON a.id = d.action_id"""


# ── Platforma: wydania i organizacje do wdrożenia (platform_db) ───────────────────────────────────────────────

async def releases_to_roll_out():
    """Opublikowane (także później zastąpione) wydania z liczbą pozycji innych niż „bez zmian”."""
    return await get_pool().fetch(
        """SELECT r.id, r.jurisdiction, r.version, r.title, r.published_at, r.effective_from,
                  (SELECT count(*) FROM ai_act_requirements q
                    WHERE q.release_id = r.id AND q.tenant_id IS NULL AND COALESCE(q.change_kind, 'unchanged') <> 'unchanged') AS changes
             FROM catalog_releases r
            WHERE r.status IN ('published', 'superseded') AND r.published_at IS NOT NULL
            ORDER BY r.published_at""")


async def tenants_for_jurisdiction(jurisdiction: str):
    return await get_pool().fetch(
        """SELECT id, slug, name, jurisdictions FROM tenants
            WHERE status = 'active' AND deleted_at IS NULL
              AND ($1 = 'EU' OR $1 = ANY(jurisdictions))
            ORDER BY created_at""", jurisdiction)


async def rollouts_for_release(release_id: str):
    return await get_pool().fetch(
        """SELECT ro.id, ro.tenant_id, t.slug AS tenant_slug, t.name AS tenant_name, ro.status, ro.announced_at, ro.applied_at,
                  ro.attempts, ro.error, ro.systems_total, ro.deltas_total, ro.updated_at, ro.remap_status, ro.remap_error
             FROM catalog_release_rollouts ro JOIN tenants t ON t.id = ro.tenant_id
            WHERE ro.release_id = $1 ORDER BY t.name""", release_id)


async def release_items(release_id: str):
    """Pozycje wydania platformy wraz z zastępowanym wierszem (do różnic per system)."""
    return await get_pool().fetch(
        """SELECT q.id, q.risk_level::text AS risk_level, q.article_ref, q.requirement_title, q.requirement_key, q.jurisdiction,
                  q.applies_when, q.effective_from, q.change_kind, q.supersedes_id, q.informative, q.default_severity,
                  q.default_deadline_days, q.addressee
             FROM ai_act_requirements q WHERE q.release_id = $1 AND q.tenant_id IS NULL
            ORDER BY q.sort_order, q.article_ref""", release_id)


# ── Organizacja: stan wdrożenia ───────────────────────────────────────────────────────────────────────────────

async def announce_days(default: int = 14) -> int:
    """Okno zapowiedzi organizacji (nadpisanie albo domyślna platformy) — czytane z bazy, nie z cache, żeby zadanie tła
    widziało zmianę natychmiast."""
    v = await get_pool().fetchval(
        """SELECT COALESCE(v.value, s.value) FROM app_settings s
             LEFT JOIN app_settings_values v ON v.key = s.key AND v.tenant_id = current_tenant_id()
            WHERE s.key = 'catalog.announce_days'""")
    try:
        return max(0, int(v)) if v is not None else default
    except (TypeError, ValueError):
        return default


async def get_rollout(release_id: str):
    return await get_pool().fetchrow("SELECT * FROM catalog_release_rollouts WHERE release_id = $1", release_id)


async def ensure_rollout(release_id: str):
    return await get_pool().fetchrow(
        """INSERT INTO catalog_release_rollouts (release_id) VALUES ($1)
           ON CONFLICT (tenant_id, release_id) DO UPDATE SET updated_at = NOW()
           RETURNING *""", release_id)


async def set_rollout(release_id: str, status: str, *, error: Optional[str] = None, systems_total: Optional[int] = None,
                      deltas_total: Optional[int] = None, bump_attempts: bool = False) -> None:
    await get_pool().execute(
        """UPDATE catalog_release_rollouts
              SET status = $2, error = $3,
                  announced_at = CASE WHEN $2 = 'announced' THEN COALESCE(announced_at, NOW()) ELSE announced_at END,
                  applied_at   = CASE WHEN $2 = 'applied' THEN NOW() ELSE applied_at END,
                  attempts     = attempts + CASE WHEN $6 THEN 1 ELSE 0 END,
                  systems_total = COALESCE($4, systems_total), deltas_total = COALESCE($5, deltas_total),
                  updated_at = NOW()
            WHERE release_id = $1""",
        release_id, status, error, systems_total, deltas_total, bump_attempts)


async def reset_rollout(release_id: str) -> bool:
    """Ponowienie z panelu platformy: failed/announced → pending (applied nie cofamy)."""
    row = await get_pool().fetchrow(
        """UPDATE catalog_release_rollouts SET status = 'pending', error = NULL, updated_at = NOW()
            WHERE release_id = $1 AND status <> 'applied' RETURNING id""", release_id)
    return row is not None


# ── Organizacja: migawki i różnice ────────────────────────────────────────────────────────────────────────────

async def has_any_snapshot() -> bool:
    return bool(await get_pool().fetchval("SELECT EXISTS (SELECT 1 FROM compliance_snapshots)"))


async def latest_published_release(jurisdiction: str = "EU"):
    return await get_pool().fetchrow(
        """SELECT id, version FROM catalog_releases WHERE jurisdiction = $1 AND status = 'published'
            ORDER BY published_at DESC NULLS LAST LIMIT 1""", jurisdiction)


async def upsert_snapshot(system_id: str, release_id: Optional[str], jurisdiction: str, overall: str,
                          items: list[dict[str, Any]], gaps: int, upcoming_gaps: int) -> str:
    return str(await get_pool().fetchval(
        """INSERT INTO compliance_snapshots (system_id, release_id, jurisdiction, overall, items, gaps, upcoming_gaps)
           VALUES ($1, $2, $3, $4, $5, $6, $7)
           ON CONFLICT (tenant_id, system_id, COALESCE(release_id, '00000000-0000-0000-0000-000000000000'::uuid))
           DO UPDATE SET overall = EXCLUDED.overall, items = EXCLUDED.items, gaps = EXCLUDED.gaps,
                         upcoming_gaps = EXCLUDED.upcoming_gaps, jurisdiction = EXCLUDED.jurisdiction, computed_at = NOW()
           RETURNING id""",
        system_id, release_id, jurisdiction, overall, items, gaps, upcoming_gaps))


async def list_snapshots(system_id: str):
    return await get_pool().fetch(
        """SELECT c.id, c.system_id, c.release_id, r.version AS release_version, c.jurisdiction, c.overall, c.gaps,
                  c.upcoming_gaps, c.computed_at
             FROM compliance_snapshots c LEFT JOIN catalog_releases r ON r.id = c.release_id
            WHERE c.system_id = $1 ORDER BY c.computed_at DESC""", system_id)


async def insert_delta(system_id: str, from_release_id: Optional[str], to_release_id: str, kind: str,
                       requirement_id: Optional[str], requirement_key: Optional[str], article_ref: Optional[str],
                       title: str, severity: str, effective_from: Optional[date]) -> Optional[str]:
    """Zwraca id nowej różnicy albo None, gdy już istniała (idempotentność ponowień)."""
    row = await get_pool().fetchrow(
        """INSERT INTO compliance_deltas (system_id, from_release_id, to_release_id, kind, requirement_id, requirement_key,
                                          article_ref, title, severity, effective_from)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
           ON CONFLICT (tenant_id, system_id, to_release_id, kind, requirement_id) DO NOTHING
           RETURNING id""",
        system_id, from_release_id, to_release_id, kind, requirement_id, requirement_key, article_ref, title, severity, effective_from)
    return str(row["id"]) if row else None


async def set_delta_action(delta_id: str, action_id: str) -> None:
    await get_pool().execute("UPDATE compliance_deltas SET action_id = $2 WHERE id = $1", delta_id, action_id)


async def shift_action_due(system_id: str, requirement_ids: list[str], due: date) -> int:
    """Przesunięcie terminu otwartych zadań powiązanych z wymaganiem (date_shift)."""
    if not requirement_ids:
        return 0
    res = await get_pool().execute(
        """UPDATE remediation_actions SET due_date = $3, updated_at = NOW()
            WHERE system_id = $1 AND requirement_id = ANY($2::uuid[]) AND status IN ('open', 'in_progress')""",
        system_id, requirement_ids, due)
    return int(res.split()[-1]) if res else 0


async def list_deltas(system_id: Optional[str] = None, release_id: Optional[str] = None, limit: int = 500):
    conds, params = [], []
    if system_id:
        params.append(system_id); conds.append(f"d.system_id = ${len(params)}")
    if release_id:
        params.append(release_id); conds.append(f"d.to_release_id = ${len(params)}")
    where = f"WHERE {' AND '.join(conds)}" if conds else ""
    params.append(limit)
    return await get_pool().fetch(
        f"SELECT {_DELTA_COLS} {_DELTA_FROM} {where} ORDER BY r.published_at DESC, s.name, d.kind, d.article_ref LIMIT ${len(params)}",
        *params)


async def releases_with_deltas():
    """Wydania, które zostawiły ślad w organizacji (do nagłówków strony „Zmiany przepisów”)."""
    return await get_pool().fetch(
        """SELECT r.id, r.jurisdiction, r.version, r.title, r.published_at, r.effective_from,
                  ro.status AS rollout_status, ro.announced_at, ro.applied_at,
                  (SELECT count(*) FROM compliance_deltas d WHERE d.to_release_id = r.id) AS deltas,
                  (SELECT count(DISTINCT d.system_id) FROM compliance_deltas d WHERE d.to_release_id = r.id) AS systems
             FROM catalog_release_rollouts ro JOIN catalog_releases r ON r.id = ro.release_id
            ORDER BY r.published_at DESC""")


# ── Organizacja: odbiorcy ─────────────────────────────────────────────────────────────────────────────────────

async def users_with_permission(code: str):
    """Aktywni użytkownicy organizacji mający uprawnienie (przez role; funkcja user_permissions z 031)."""
    return await get_pool().fetch(
        """SELECT u.id, u.email, u.full_name, u.locale FROM users u
            WHERE u.status = 'active'
              AND EXISTS (SELECT 1 FROM user_permissions(u.id) p WHERE p.permission_code = $1)
            ORDER BY u.email""", code)


async def users_by_ids(ids: list[str]):
    if not ids:
        return []
    return await get_pool().fetch(
        "SELECT id, email, full_name, locale FROM users WHERE id = ANY($1::uuid[]) AND status = 'active'", ids)


async def systems_for_rollout():
    """Systemy AI organizacji poza wycofanymi — z efektywnymi jurysdykcjami, poziomem ryzyka i właścicielem."""
    return await get_pool().fetch(
        """SELECT s.id, s.name, s.owner_user_id, s.owner_email, s.lifecycle_stage, s.high_risk_basis, s.ai_act_role,
                  s.jurisdictions, s.status,
                  (SELECT max(a.risk_level)::text FROM agents a WHERE a.ai_system_id = s.id) AS risk_level,
                  COALESCE((SELECT t.jurisdictions FROM tenants t WHERE t.id = s.tenant_id), ARRAY['EU']) AS tenant_jurisdictions
             FROM ai_systems s WHERE s.status <> 'retired' ORDER BY s.name""")


# ── Organizacja: powiadomienia ────────────────────────────────────────────────────────────────────────────────

async def insert_notification(user_id: str, kind: str, object_type: Optional[str], object_id: Optional[str],
                              payload: dict[str, Any]) -> Optional[str]:
    row = await get_pool().fetchrow(
        """INSERT INTO notifications (user_id, kind, object_type, object_id, payload) VALUES ($1, $2, $3, $4, $5)
           ON CONFLICT (tenant_id, user_id, kind, object_id) DO NOTHING RETURNING id""",
        user_id, kind, object_type, object_id, payload)
    return str(row["id"]) if row else None


async def unsent_notifications(limit: int = 200):
    return await get_pool().fetch(
        """SELECT n.id, n.user_id, u.email, u.locale, n.kind, n.object_type, n.object_id, n.payload
             FROM notifications n JOIN users u ON u.id = n.user_id
            WHERE n.sent_email_at IS NULL AND n.email_error IS NULL AND u.status = 'active'
            ORDER BY n.created_at LIMIT $1""", limit)


async def mark_email(notification_id: str, error: Optional[str]) -> None:
    await get_pool().execute(
        """UPDATE notifications SET sent_email_at = CASE WHEN $2 IS NULL THEN NOW() ELSE sent_email_at END, email_error = $2
            WHERE id = $1""", notification_id, error)


async def list_notifications(user_id: str, limit: int, offset: int, unread_only: bool):
    extra = "AND read_at IS NULL" if unread_only else ""
    return await get_pool().fetch(
        f"""SELECT id, kind, object_type, object_id, payload, read_at, sent_email_at, created_at
              FROM notifications WHERE user_id = $1 {extra}
             ORDER BY read_at IS NOT NULL, created_at DESC LIMIT $2 OFFSET $3""", user_id, limit, offset)


async def unread_count(user_id: str) -> int:
    return int(await get_pool().fetchval("SELECT count(*) FROM notifications WHERE user_id = $1 AND read_at IS NULL", user_id))


async def mark_read(user_id: str, notification_id: str) -> bool:
    row = await get_pool().fetchrow(
        """UPDATE notifications SET read_at = COALESCE(read_at, NOW()) WHERE id = $1 AND user_id = $2 RETURNING id""",
        notification_id, user_id)
    return row is not None


async def mark_all_read(user_id: str) -> int:
    res = await get_pool().execute("UPDATE notifications SET read_at = NOW() WHERE user_id = $1 AND read_at IS NULL", user_id)
    return int(res.split()[-1]) if res else 0


async def systems_without_snapshot() -> set[str]:
    """Systemy bez żadnej migawki — dostają migawkę bazową przy najbliższym przebiegu (także dodane po pierwszym wdrożeniu)."""
    rows = await get_pool().fetch(
        """SELECT s.id FROM ai_systems s WHERE s.status <> 'retired'
              AND NOT EXISTS (SELECT 1 FROM compliance_snapshots c WHERE c.system_id = s.id)""")
    return {str(r["id"]) for r in rows}
