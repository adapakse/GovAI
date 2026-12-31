"""
Wdrożenie opublikowanego wydania katalogu w organizacjach (krok 1h, część 2; plan — sekcje 4–5).

Zadanie tła (pętla jak budget_alerts, CATALOG_ROLLOUT_INTERVAL_SECONDS): dla każdego opublikowanego wydania i każdej
organizacji z jego jurysdykcją, w kontekście organizacji (tenant_db):
  1. migawka bazowa — przy pierwszym przebiegu w organizacji zamrażamy ocenę każdego systemu wobec katalogu
     obowiązującego dziś, żeby było z czym porównywać;
  2. okno zapowiedzi — do published_at + catalog.announce_days (ustawienie organizacji, domyślnie 14 dni) wydanie
     jest tylko zapowiadane (status announced, powiadomienie do Compliance);
  3. wdrożenie — różnice per system liczone deterministycznie z pozycji wydania (rodzaj zmiany × czy pozycja dotyczy
     systemu): nowe → luka + zadanie naprawcze z terminem = effective_from dla właściciela systemu; zmienione → do ponownej
     walidacji (flagę ustawiła już publikacja); złagodzone / wycofane → informacja (luka znika); przesunięty termin →
     aktualizacja terminów otwartych zadań; zmiana zakresu klasyfikacji → tylko propozycja przeglądu (poziom ryzyka
     nigdy automatycznie). Migawka systemu wobec nowego wydania, powiadomienia według uprawnień, status applied.
Błąd jednej organizacji = status failed + treść błędu, pozostałe idą dalej; ponowienie w kolejnym przebiegu (albo
z panelu platformy). Wszystkie zapisy są idempotentne (UNIQUE w bazie), więc przebieg można powtarzać.

Powiadomienia: jedno na użytkownika i wydanie (payload z listami), routing po uprawnieniach, nie po nazwach ról:
  compliance.validate      pełna lista zmian, systemy dotknięte, deklaracje do ponownej walidacji
  risk.assess/risk.accept  systemy w produkcji z nowym wymaganiem krytycznym, propozycje przeglądu klasyfikacji
  gateways.manage          zmiany wymagań technicznych (klucze art. 12, 14, 15, 49 i kolejne wersje)
  właściciel systemu       jego systemy: nowe deklaracje do złożenia i terminy
  decisions.record         podsumowanie tylko przy luce krytycznej albo propozycji zmiany klasyfikacji
E-mail przez mailer.py w języku odbiorcy, tylko gdy SMTP skonfigurowane; inaczej tylko skrzynka w panelu.
Raport wpływu PDF i ekstrakcja LLM — część 3.
"""
from __future__ import annotations

import asyncio
import html
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from config import settings
from database import platform_db, tenant_db
from i18n import LOCALES, t
from repositories import assessment_repository as assess_repo
from repositories import compliance_repository as compliance_repo
from repositories import regulatory_repository as repo
from services import catalog, mailer, settings_service

logger = logging.getLogger(__name__)

KIND_ANNOUNCED = "catalog.release_announced"
KIND_APPLIED = "catalog.release_applied"
# Wymagania „techniczne” (CTO / IT): klucz wymagania bez prefiksu jurysdykcji
TECHNICAL_KEYS = frozenset({"art_12", "art_14", "art_15", "art_49", "art_15_1"})
DECLARED_OK = ("yes", "na")


# ── Migawka oceny systemu ─────────────────────────────────────────────────────────────────────────────────────

def _effective_jurisdictions(system: Any) -> list[str]:
    return list(system["jurisdictions"]) if system["jurisdictions"] else list(system["tenant_jurisdictions"] or ["EU"])


def snapshot_items(requirements: list[Any], obligations: dict[str, Any]) -> tuple[list[dict[str, Any]], str, int, int]:
    """Pozycje migawki i ocena ogólna: gaps = wymaganie obowiązujące bez deklaracji „tak/nie dotyczy” albo odrzucone;
    upcoming_gaps = to samo dla wymagań nadchodzących; pozycje informacyjne nie liczą się."""
    items, gaps, upcoming = [], 0, 0
    for r in requirements:
        rid = str(r["id"])
        o = obligations.get(rid)
        declared = o["declared_status"] if o else None
        validation = o["validation_status"] if o else "pending"
        reval = bool(o["needs_revalidation"]) if o else False
        is_gap = (not r["informative"]) and (declared not in DECLARED_OK or validation == "rejected")
        if is_gap:
            if r["upcoming"]:
                upcoming += 1
            else:
                gaps += 1
        items.append({
            "requirement_id": rid, "key": r["requirement_key"], "article_ref": r["article_ref"], "title": r["requirement_title"],
            "jurisdiction": r["jurisdiction"], "release_version": r["release_version"], "informative": bool(r["informative"]),
            "upcoming": bool(r["upcoming"]), "effective_from": r["effective_from"].isoformat() if r["effective_from"] else None,
            "declared_status": declared, "validation_status": validation, "needs_revalidation": reval, "gap": is_gap,
        })
    if not requirements:
        overall = "unknown"
    elif gaps:
        overall = "gaps"
    elif upcoming:
        overall = "upcoming_gaps"
    else:
        overall = "compliant"
    return items, overall, gaps, upcoming


async def snapshot_system(system: Any, release_id: Optional[str]) -> dict[str, Any]:
    """Ocena systemu wobec katalogu obowiązującego teraz (po publikacji = nowe wydanie); zapis migawki."""
    risk = system["risk_level"] or "minimal"
    jur = _effective_jurisdictions(system)
    reqs = [r for r in await compliance_repo.list_requirements(risk, active_only=True, jurisdictions=jur)
            if catalog.applies_to_system(dict(r), dict(system))]
    obligations = {str(o["requirement_id"]): o for o in await assess_repo.obligations_for_system(str(system["id"]))}
    items, overall, gaps, upcoming = snapshot_items(reqs, obligations)
    await repo.upsert_snapshot(str(system["id"]), release_id, jur[0] if jur else "EU", overall, items, gaps, upcoming)
    return {"overall": overall, "gaps": gaps, "upcoming_gaps": upcoming, "items": items}


# ── Różnice per system ────────────────────────────────────────────────────────────────────────────────────────

def item_applies(item: Any, system: Any, org: Optional[dict] = None) -> bool:
    """Czy pozycja wydania dotyczy systemu: jurysdykcja, poziom ryzyka (applies_when.risk_levels albo kolumna), reguły paszportu."""
    jur = _effective_jurisdictions(system)
    if item["jurisdiction"] != "EU" and item["jurisdiction"] not in jur:
        return False
    risk = system["risk_level"] or "minimal"           # jak obowiązki systemu: bez klasyfikacji = ryzyko minimalne
    rule = item["applies_when"] or {}
    levels = rule.get("risk_levels") if isinstance(rule, dict) else None
    if isinstance(levels, list) and levels:
        if risk not in levels:
            return False
    elif item["risk_level"] != risk:
        return False
    if catalog.applies_to_org({"applies_when": rule}, org) is False:   # „może dotyczyć” liczymy jak dotyczy
        return False
    return catalog.applies_to_system({"applies_when": rule}, dict(system))


def delta_kind(item: Any, system: Any) -> Optional[str]:
    ck = item["change_kind"] or "unchanged"
    if ck == "new":
        return None if item["informative"] else "new_gap"
    if ck == "changed":
        # zmiana zakresu klasyfikacji (art. 6): dla systemów wysokiego ryzyka propozycja przeglądu, nie zmiana poziomu
        key = (item["requirement_key"] or "").split(".", 1)[-1]
        if key.startswith("art_6") and system["risk_level"] in ("high", "unacceptable"):
            return "classification_review"
        return "changed_revalidate"
    if ck in ("relaxed", "withdrawn", "date_shift"):
        return ck
    return None                                        # unchanged / editorial — bez śladu


def is_technical(item: Any) -> bool:
    key = (item["requirement_key"] or "").split(".", 1)[-1]
    return any(key == k or key.startswith(k + "_") for k in TECHNICAL_KEYS)


async def apply_release_to_system(release: Any, items: list[Any], system: Any, from_release_id: Optional[str],
                                  default_locale: str) -> list[dict[str, Any]]:
    """Różnice systemu dla wydania + zadania naprawcze dla nowych luk. Zwraca listę nowych różnic (idempotentnie)."""
    sid = str(system["id"])
    out: list[dict[str, Any]] = []
    shifted: list[str] = []
    org = await compliance_repo.org_legal_profile()      # profil prawny organizacji (055)
    for item in items:
        if not item_applies(item, system, org):
            continue
        kind = delta_kind(item, system)
        if kind is None:
            continue
        severity = item["default_severity"] or "major"
        delta_id = await repo.insert_delta(sid, from_release_id, str(release["id"]), kind, str(item["id"]), item["requirement_key"],
                                           item["article_ref"], item["requirement_title"], severity, item["effective_from"])
        if delta_id is None:
            continue                                   # ponowienie — różnica już zapisana
        entry = {"id": delta_id, "kind": kind, "requirement_id": str(item["id"]), "requirement_key": item["requirement_key"],
                 "article_ref": item["article_ref"], "title": item["requirement_title"], "severity": severity,
                 "effective_from": item["effective_from"].isoformat() if item["effective_from"] else None,
                 "technical": is_technical(item), "system_id": sid, "system_name": system["name"],
                 "lifecycle_stage": system["lifecycle_stage"], "action_id": None}
        if kind == "new_gap":
            due = item["effective_from"] or (date.today() + timedelta(days=int(item["default_deadline_days"] or 30)))
            action_id = await assess_repo.insert_action(sid, {
                "requirement_id": str(item["id"]), "severity": severity, "source": "gap",
                "owner_user_id": str(system["owner_user_id"]) if system["owner_user_id"] else None, "due_date": due,
                "title": t("notifications.action_title", locale=default_locale, article=item["article_ref"], title=item["requirement_title"]),
                "description": t("notifications.action_description", locale=default_locale, jurisdiction=release["jurisdiction"],
                                 version=release["version"], release=release["title"]),
            }, created_by=None)
            await repo.set_delta_action(delta_id, action_id)
            entry["action_id"] = action_id
            entry["due_date"] = due.isoformat()
        elif kind == "date_shift" and item["effective_from"] and item["supersedes_id"]:
            shifted.append(str(item["supersedes_id"]))
            shifted.append(str(item["id"]))
            entry["due_date"] = item["effective_from"].isoformat()
        out.append(entry)
    if shifted:
        # po publikacji zadania wskazują już nowy wiersz (publish_catalog_release przenosi requirement_id); stary id na wszelki wypadek
        due = max(i["effective_from"] for i in items if i["change_kind"] == "date_shift" and i["effective_from"])
        await repo.shift_action_due(sid, shifted, due)
    return out


# ── Powiadomienia ─────────────────────────────────────────────────────────────────────────────────────────────

def _summarize(deltas: list[dict[str, Any]]) -> dict[str, Any]:
    by_kind: dict[str, int] = {}
    systems: dict[str, dict[str, Any]] = {}
    for d in deltas:
        by_kind[d["kind"]] = by_kind.get(d["kind"], 0) + 1
        s = systems.setdefault(d["system_id"], {"system_id": d["system_id"], "system_name": d["system_name"],
                                                "lifecycle_stage": d["lifecycle_stage"], "new_gaps": 0, "revalidate": 0,
                                                "classification_review": 0, "items": []})
        if d["kind"] == "new_gap":
            s["new_gaps"] += 1
        elif d["kind"] == "changed_revalidate":
            s["revalidate"] += 1
        elif d["kind"] == "classification_review":
            s["classification_review"] += 1
        if len(s["items"]) < 20:
            s["items"].append({k: d.get(k) for k in ("kind", "article_ref", "title", "severity", "effective_from", "due_date")})
    return {"by_kind": by_kind, "systems": list(systems.values()), "total": len(deltas)}


async def notify_release(release: Any, deltas: list[dict[str, Any]], systems: list[Any], kind: str) -> int:
    """Jedno powiadomienie na użytkownika i wydanie; treść dopasowana do uprawnienia / własności systemu."""
    rel = {"release_id": str(release["id"]), "jurisdiction": release["jurisdiction"], "version": release["version"],
           "title": release["title"], "published_at": release["published_at"].isoformat() if release["published_at"] else None,
           "effective_from": release["effective_from"].isoformat() if release["effective_from"] else None}
    created = 0
    if kind == KIND_ANNOUNCED:
        for u in await repo.users_with_permission("compliance.validate"):
            if await repo.insert_notification(str(u["id"]), kind, "catalog_release", str(release["id"]), {**rel, "audience": "compliance"}):
                created += 1
        return created

    summary = _summarize(deltas)
    critical_prod = [d for d in deltas if d["kind"] == "new_gap" and d["severity"] == "critical" and d["lifecycle_stage"] == "production"]
    reviews = [d for d in deltas if d["kind"] == "classification_review"]
    technical = [d for d in deltas if d["technical"]]
    audiences: list[tuple[str, dict[str, Any], list[Any]]] = []
    audiences.append(("compliance", {**rel, "audience": "compliance", **summary}, await repo.users_with_permission("compliance.validate")))
    if critical_prod or reviews:
        risk_users = {str(u["id"]): u for p in ("risk.assess", "risk.accept") for u in await repo.users_with_permission(p)}
        payload = {**rel, "audience": "risk", "critical_production": [{k: d.get(k) for k in ("system_name", "article_ref", "title", "due_date")} for d in critical_prod],
                   "classification_review": [{k: d.get(k) for k in ("system_name", "article_ref", "title")} for d in reviews], "total": summary["total"]}
        audiences.append(("risk", payload, list(risk_users.values())))
        exec_payload = {**rel, "audience": "executive", "systems_affected": len(summary["systems"]),
                        "critical_gaps": len(critical_prod), "classification_review": len(reviews), "total": summary["total"]}
        audiences.append(("executive", exec_payload, await repo.users_with_permission("decisions.record")))
    if technical:
        payload = {**rel, "audience": "technical", "items": [{k: d.get(k) for k in ("system_name", "article_ref", "title", "kind", "effective_from")} for d in technical[:30]],
                   "total": len(technical)}
        audiences.append(("technical", payload, await repo.users_with_permission("gateways.manage")))
    # właściciele systemów: tylko ich systemy, tylko nowe deklaracje / ponowne walidacje
    owners: dict[str, list[dict[str, Any]]] = {}
    owner_of = {str(s["id"]): str(s["owner_user_id"]) for s in systems if s["owner_user_id"]}
    for d in deltas:
        if d["kind"] in ("new_gap", "changed_revalidate") and d["system_id"] in owner_of:
            owners.setdefault(owner_of[d["system_id"]], []).append(d)
    owner_rows = {str(u["id"]): u for u in await repo.users_by_ids(list(owners))}
    seen: set[str] = set()
    for audience, payload, users in audiences:
        for u in users:
            uid = str(u["id"])
            if uid in seen:
                continue                               # użytkownik z kilkoma rolami dostaje najszerszy wariant (kolejność list)
            seen.add(uid)
            if await repo.insert_notification(uid, kind, "catalog_release", str(release["id"]), payload):
                created += 1
    for uid, ds in owners.items():
        if uid in seen or uid not in owner_rows:
            continue
        payload = {**rel, "audience": "owner", "items": [{k: d.get(k) for k in ("system_name", "kind", "article_ref", "title", "due_date")} for d in ds[:30]],
                   "total": len(ds)}
        if await repo.insert_notification(uid, kind, "catalog_release", str(release["id"]), payload):
            created += 1
    return created


def panel_url(slug: str, path: str) -> str:
    domains = settings.tenant_base_domains
    if domains:
        return f"https://{slug}.{domains[0]}{path}"
    base = (settings.panel_base_url or "").rstrip("/")
    return f"{base}{path}" if base else ""


def render_email(locale: str, n: Any, url: str) -> tuple[str, str, str]:
    p = n["payload"] or {}
    params = dict(jurisdiction=p.get("jurisdiction", ""), version=p.get("version", ""), title=p.get("title", ""),
                  total=p.get("total", 0), systems=len(p.get("systems", [])) or p.get("systems_affected", 0),
                  effective=p.get("effective_from") or "—",
                  # zdrowie dostawców / przypadki testowe (045)
                  name=p.get("name", ""), status=p.get("status", ""), failed=p.get("failed", 0), error=p.get("error") or "—",
                  # rotacja klucza (051)
                  prefix=p.get("prefix", ""), days=p.get("days", ""), agent=p.get("agent_name") or "—")
    audience = p.get("audience", "compliance")
    suffix = "announced" if n["kind"] == KIND_ANNOUNCED else audience
    subject = t(f"notifications.email.subject_{suffix}", locale=locale, **params)
    lines = [t(f"notifications.email.body_{suffix}", locale=locale, **params)]
    for it in (p.get("items") or p.get("critical_production") or [])[:10]:
        lines.append(f"• {it.get('system_name', '')}: {it.get('article_ref', '')} — {it.get('title', '')}"
                     + (f" ({it.get('due_date')})" if it.get("due_date") else ""))
    lines.append(t("notifications.email.footer", locale=locale))
    if url:
        lines.append(t("notifications.email.link", locale=locale, url=url))
    text = "\n\n".join(lines)
    body = "".join(f"<p>{html.escape(line)}</p>" for line in lines)
    if url:
        body = body.replace(html.escape(url), f'<a href="{html.escape(url)}">{html.escape(url)}</a>')
    return subject, text, f'<div style="font-family:Arial,sans-serif;font-size:14px;color:#1f2937">{body}</div>'


async def send_pending_emails(tenant_id: str, slug: str) -> int:
    """E-maile dla powiadomień bez wysyłki — poza transakcją zapisu (SMTP bywa wolny)."""
    if not mailer.configured():
        return 0
    async with tenant_db(tenant_id):
        rows = await repo.unsent_notifications()
        default_locale = settings_service.get_str("i18n.default_locale", "pl")
    sent = 0
    for n in rows:
        locale = n["locale"] if n["locale"] in LOCALES else default_locale
        locale = locale if locale in LOCALES else "pl"
        subject, text, body = render_email(locale, n, panel_url(slug, "/notifications"))
        error = None
        try:
            await mailer.send(n["email"], subject, text, body)
            sent += 1
        except Exception as exc:                        # pojedynczy adres nie zatrzymuje pozostałych
            error = f"{type(exc).__name__}: {exc}"[:500]
            logger.warning("Powiadomienie %s do %s nie wysłane: %s", n["kind"], n["email"], exc)
        async with tenant_db(tenant_id):
            await repo.mark_email(str(n["id"]), error)
    return sent


# ── Przebieg dla organizacji ──────────────────────────────────────────────────────────────────────────────────

async def process_release_for_tenant(tenant: Any, release: Any, items: list[Any], now: Optional[datetime] = None) -> str:
    """Jedno wydanie w jednej organizacji; zwraca status wdrożenia. Cała praca w jednej transakcji organizacji."""
    now = now or datetime.now(timezone.utc)
    tid = str(tenant["id"])
    async with tenant_db(tid):
        rollout = await repo.ensure_rollout(str(release["id"]))
        if rollout["status"] == "applied":
            return "applied"
        systems = await repo.systems_for_rollout()
        # migawka bazowa: pierwszy kontakt systemu z mechanizmem (także system dodany później) — stan „dziś”
        missing = await repo.systems_without_snapshot()
        if missing:
            base = await repo.latest_published_release("EU")
            for s in systems:
                if str(s["id"]) in missing:
                    await snapshot_system(s, str(base["id"]) if base else None)
        if release["changes"] == 0:
            # wydanie bazowe (same pozycje „bez zmian”) — bez różnic i bez powiadomień
            await repo.set_rollout(str(release["id"]), "applied", systems_total=len(systems), deltas_total=0)
            return "applied"
        days = await repo.announce_days()
        applies_at = release["published_at"] + timedelta(days=days)
        if now < applies_at:
            if rollout["status"] != "announced":
                await notify_release(release, [], systems, KIND_ANNOUNCED)
                await repo.set_rollout(str(release["id"]), "announced")
            return "announced"
        default_locale = settings_service.get_str("i18n.default_locale", "pl")
        deltas: list[dict[str, Any]] = []
        from_release = None
        for s in systems:
            deltas += await apply_release_to_system(release, items, s, from_release, default_locale)
            await snapshot_system(s, str(release["id"]))
        if deltas:
            await notify_release(release, deltas, systems, KIND_APPLIED)
        await repo.set_rollout(str(release["id"]), "applied", systems_total=len(systems), deltas_total=len(deltas), bump_attempts=True)
        # Prompt B (042): przemapowanie systemów modelem tylko za zgodą organizacji (ustawienie catalog.llm_remap); kolejka
        # obsługiwana po wdrożeniach w tym samym przebiegu — błąd modelu nie cofa wdrożenia (część deterministyczna jest źródłem prawdy)
        from repositories import regulatory_llm_repository as llm_repo
        enabled = deltas and await llm_repo.tenant_bool_setting("catalog.llm_remap", False)
        await llm_repo.set_remap_status(str(release["id"]), "pending" if enabled else "skipped")
        return "applied"


async def run_once(now: Optional[datetime] = None) -> dict[str, int]:
    """Jeden przebieg zadania tła (wołany też z panelu platformy / testów). Zwraca liczniki statusów."""
    counts = {"applied": 0, "announced": 0, "failed": 0, "emails": 0}
    async with platform_db():
        releases = await repo.releases_to_roll_out()
        plan = []
        for r in releases:
            tenants = await repo.tenants_for_jurisdiction(r["jurisdiction"])
            items = await repo.release_items(str(r["id"])) if r["changes"] else []
            plan.append((r, items, tenants))
    touched: dict[str, str] = {}
    for release, items, tenants in plan:
        for tenant in tenants:
            tid = str(tenant["id"])
            try:
                status = await process_release_for_tenant(tenant, release, items, now)
                counts[status] = counts.get(status, 0) + 1
                touched[tid] = tenant["slug"]
            except Exception as exc:
                counts["failed"] += 1
                logger.exception("Wdrożenie wydania %s/%s w organizacji %s nie powiodło się", release["jurisdiction"], release["version"], tenant["slug"])
                try:
                    async with tenant_db(tid):
                        await repo.ensure_rollout(str(release["id"]))
                        await repo.set_rollout(str(release["id"]), "failed", error=f"{type(exc).__name__}: {exc}"[:1000], bump_attempts=True)
                except Exception:
                    logger.exception("Nie udało się zapisać błędu wdrożenia dla %s", tenant["slug"])
    for tid, slug in touched.items():
        try:
            counts["emails"] += await send_pending_emails(tid, slug)
        except Exception:
            logger.exception("Błąd wysyłki e-maili powiadomień dla %s", slug)
    try:
        from services import regulatory_llm
        counts["remapped"] = await regulatory_llm.run_remaps()
    except Exception:
        counts["remapped"] = 0
        logger.exception("Błąd kolejki przemapowań (Prompt B)")
    return counts


async def rollout_loop() -> None:
    interval = settings.catalog_rollout_interval_seconds
    if interval <= 0:
        logger.info("Pętla wdrożeń wydań katalogu wyłączona (CATALOG_ROLLOUT_INTERVAL_SECONDS=0)")
        return
    await asyncio.sleep(min(45, interval))
    while True:
        try:
            await run_once()
        except Exception:
            logger.exception("Błąd pętli wdrożeń wydań katalogu")
        await asyncio.sleep(interval)
