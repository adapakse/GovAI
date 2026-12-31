"""
Repozytorium wymagań EU AI Act — JEDYNE miejsce z SQL dla tabeli ai_act_requirements.

Routery nigdy nie składają zapytań samodzielnie; wołają te funkcje.
Funkcje zwracają surowy wynik asyncpg (Record / list[Record]) — bez konwersji na dict.
Wszystkie wartości przekazywane jako parametry pozycyjne ($n) — brak interpolacji.
"""
from __future__ import annotations

from typing import Any, Optional

from database import get_pool
from services import catalog
from i18n import get_locale


async def list_requirements(
    risk_level: Optional[str] = None,
    active_only: bool = False,
    jurisdictions: Optional[list[str]] = None,
):
    """Lista wymagań — opcjonalnie filtrowana wg risk_level / active.

    Multitenancy: katalog platformy (tenant_id NULL, is_platform) + własne
    wymagania organizacji — RLS zwraca oba zbiory w kontekście organizacji.

    requirement_title / requirement_text są już w języku żądania (tłumaczenie
    z title_i18n/text_i18n, fallback: kolumna bazowa po polsku) — dzięki temu
    każdy konsument (router, raporty PDF) dostaje treść we właściwym języku.

    Katalog wersjonowany (040) — JEDYNE miejsce z regułą widoczności, używane przez panel, obowiązki systemu,
    ocenę agenta i raporty: wiersze platformy tylko z wydań published/superseded (własne wymagania organizacji
    nie mają wydania), jurysdykcja EU + jurysdykcje organizacji (albo przekazane: efektywne jurysdykcje systemu),
    wymaganie po effective_to niewidoczne, przed effective_from widoczne z flagą upcoming.
    """
    pool = get_pool()
    conditions = [
        "(release_id IS NULL OR release_id IN (SELECT id FROM catalog_releases WHERE status IN ('published', 'superseded')))",
        "jurisdiction = ANY(ARRAY['EU']::text[] || COALESCE($2::text[], "
        "(SELECT jurisdictions FROM tenants WHERE id = current_tenant_id()), ARRAY[]::text[]))",
        "(effective_to IS NULL OR effective_to >= CURRENT_DATE)",
    ]
    params: list = [get_locale(), [j.upper() for j in jurisdictions] if jurisdictions else None]
    idx = 3

    if risk_level:
        conditions.append(f"risk_level = ${idx}::risk_level")
        params.append(risk_level); idx += 1
    if active_only:
        conditions.append("active = true")

    rows = await pool.fetch(
        f"""SELECT id, risk_level, article_ref,
                   COALESCE(NULLIF(title_i18n ->> $1::text, ''), requirement_title) AS requirement_title,
                   COALESCE(NULLIF(text_i18n  ->> $1::text, ''), requirement_text)  AS requirement_text,
                   active, sort_order, created_at,
                   default_severity, default_deadline_days, decl_key,
                   (tenant_id IS NULL) AS is_platform,
                   jurisdiction, requirement_key, applies_when, effective_from, effective_to, change_kind, addressee,
                   informative, quote, release_id,
                   (effective_from IS NOT NULL AND effective_from > CURRENT_DATE) AS upcoming,
                   (SELECT r.version FROM catalog_releases r WHERE r.id = release_id) AS release_version
            FROM ai_act_requirements
            WHERE {' AND '.join(conditions)}
            ORDER BY
                CASE risk_level
                    WHEN 'unacceptable' THEN 1
                    WHEN 'high'         THEN 2
                    WHEN 'limited'      THEN 3
                    WHEN 'minimal'      THEN 4
                END,
                sort_order ASC""",
        *params,
    )
    # Reguły zależne od profilu prawnego organizacji (055): wymaganie „nie dotyczy” znika, „może dotyczyć”
    # (typ/wielkość nieustalone) zostaje z flagą org_profile_unknown.
    org = await org_legal_profile()
    out = []
    for r in rows:
        d = dict(r)
        verdict = catalog.applies_to_org(d, org)
        if verdict is False:
            continue
        d["org_profile_unknown"] = verdict is None
        out.append(d)
    return out


async def insert_requirement(
    req_id: str,
    risk_level: str,
    article_ref: str,
    requirement_title: str,
    requirement_text: str,
    sort_order: int,
    default_severity: str = "major",
    default_deadline_days: int = 30,
    decl_key: Optional[str] = None,
):
    """Wstawia nowe wymaganie i zwraca pełny wiersz."""
    pool = get_pool()
    await pool.execute(
        """INSERT INTO ai_act_requirements
               (id, risk_level, article_ref, requirement_title, requirement_text, sort_order,
                default_severity, default_deadline_days, decl_key)
           VALUES ($1, $2::risk_level, $3, $4, $5, $6, $7, $8, $9)""",
        req_id, risk_level, article_ref,
        requirement_title, requirement_text, sort_order,
        default_severity, default_deadline_days, decl_key,
    )
    return await pool.fetchrow(
        "SELECT * FROM ai_act_requirements WHERE id = $1", req_id
    )


async def get_requirement(req_id: str, columns: str = "*"):
    """Pobiera pojedyncze wymaganie po id (wybór kolumn sterowany przez wołającego)."""
    pool = get_pool()
    return await pool.fetchrow(
        f"SELECT {columns} FROM ai_act_requirements WHERE id = $1", req_id
    )


async def update_requirement(req_id: str, fields: dict[str, Any]):
    """Aktualizuje przekazane (nie-None) pola i zwraca pełny wiersz.

    `fields` to mapa {kolumna: wartość} — wartości None są pomijane.
    Zachowuje kolejność iteracji słownika z routera.
    """
    pool = get_pool()
    updates, params = [], []
    idx = 1
    for field, val in fields.items():
        if val is not None:
            updates.append(f"{field} = ${idx}"); params.append(val); idx += 1

    if not updates:
        return None

    params.append(req_id)
    await pool.execute(
        f"UPDATE ai_act_requirements SET {', '.join(updates)} WHERE id = ${idx}",
        *params,
    )
    return await pool.fetchrow("SELECT * FROM ai_act_requirements WHERE id = $1", req_id)


async def set_requirement_translation(req_id: str, locale: str, title: Optional[str], text: Optional[str]):
    """Zapisuje tłumaczenie tytułu/treści w kolumnach *_i18n (klucz = locale).

    Wartości None są pomijane. Kolumna bazowa (polski) pozostaje bez zmian.
    Słowniki przekazywane natywnie — pula asyncpg ma kodek jsonb.
    """
    pool = get_pool()
    if title is not None:
        await pool.execute(
            "UPDATE ai_act_requirements SET title_i18n = COALESCE(title_i18n, '{}'::jsonb) || $1::jsonb WHERE id = $2",
            {locale: title}, req_id,
        )
    if text is not None:
        await pool.execute(
            "UPDATE ai_act_requirements SET text_i18n = COALESCE(text_i18n, '{}'::jsonb) || $1::jsonb WHERE id = $2",
            {locale: text}, req_id,
        )
    return await pool.fetchrow("SELECT * FROM ai_act_requirements WHERE id = $1", req_id)


async def delete_requirement(req_id: str):
    """Usuwa wymaganie po id."""
    pool = get_pool()
    await pool.execute("DELETE FROM ai_act_requirements WHERE id = $1", req_id)


async def org_legal_profile() -> Optional[dict]:
    """Profil prawny bieżącej organizacji (055); None poza kontekstem organizacji."""
    row = await get_pool().fetchrow(
        "SELECT entity_type, financial_institution, org_size FROM tenants WHERE id = current_tenant_id()")
    return dict(row) if row else None
