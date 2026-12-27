"""
Wskaźniki ryzyka KRI z progami (044; CRO-04 apetyt na ryzyko, CTO-06 alerty anomalii).

Zadanie tła (pętla jak wdrożenia wydań, interwał KRI_INTERVAL_SECONDS) dla każdej aktywnej organizacji:
  1. sieje domyślny zestaw KRI przy pierwszym przebiegu (jak szablony bramek akceptacji),
  2. liczy wartość każdego włączonego wskaźnika (kri_repository.compute: audyt, rejestr, zadania, dowody),
  3. ocenia status wobec progów (warn/critical, kierunek above/below) i wykrywa anomalię: wartość > k × mediana
     z N poprzednich wartości (domyślnie 3 × mediana z 7) — osobny rodzaj naruszenia,
  4. otwiera / podbija / zamyka naruszenia (kri_breaches),
  5. powiadamia według uprawnień — jedno powiadomienie na użytkownika i przebieg (nie per KRI):
     risk.assess → wszystkie naruszenia, gateways.manage → techniczne, decisions.record → tylko critical,
  6. przy auto_incident otwiera incydent z naruszenia critical (source = kri_breach, bez duplikatu przy trwającym naruszeniu).
Błąd jednej organizacji nie zatrzymuje pozostałych.
"""
from __future__ import annotations

import asyncio
import logging
import statistics
from typing import Any, Optional
from uuid import uuid4

from config import settings
from database import platform_db, tenant_db
from repositories import kri_repository as repo
from repositories import regulatory_repository as notif_repo
from services import incidents as incidents_service
from services import governance, regulatory

logger = logging.getLogger(__name__)

KIND_BREACH = "kri.breach"
TECHNICAL_CODES = ("blocked_ratio", "pii_detections", "cost_eur", "error_ratio")

# Kod → (kategoria, jednostka, domyślne okno, kierunek, warn, critical, auto_incident, rodzaj incydentu)
DEFINITIONS: dict[str, dict[str, Any]] = {
    "blocked_ratio": {"category": "technical", "unit": "%", "window": "24h", "direction": "above", "warn": 5, "critical": 15,
                      "auto_incident": True, "incident_kind": "security"},
    "pii_detections": {"category": "technical", "unit": "", "window": "24h", "direction": "above", "warn": 20, "critical": 100,
                       "auto_incident": True, "incident_kind": "pii"},
    "cost_eur": {"category": "technical", "unit": "EUR", "window": "24h", "direction": "above", "warn": 50, "critical": 200,
                 "auto_incident": False, "incident_kind": "cost"},
    "error_ratio": {"category": "technical", "unit": "%", "window": "24h", "direction": "above", "warn": 5, "critical": 20,
                    "auto_incident": True, "incident_kind": "availability"},
    "oversight_pending_age_h": {"category": "compliance", "unit": "h", "window": "24h", "direction": "above", "warn": 24, "critical": 72,
                                "auto_incident": False, "incident_kind": "compliance"},
    "actions_overdue": {"category": "compliance", "unit": "", "window": "24h", "direction": "above", "warn": 1, "critical": 5,
                        "auto_incident": False, "incident_kind": "compliance"},
    "evidence_expired": {"category": "compliance", "unit": "", "window": "24h", "direction": "above", "warn": 1, "critical": 3,
                         "auto_incident": False, "incident_kind": "compliance"},
    "high_risk_without_validation": {"category": "risk", "unit": "", "window": "24h", "direction": "above", "warn": 1, "critical": 2,
                                     "auto_incident": False, "incident_kind": "compliance"},
    # odporność (045): agenci bez planu awaryjnego wg ostatniego testu przełączenia każdego dostawcy
    "providers_without_failover": {"category": "technical", "unit": "", "window": "24h", "direction": "above", "warn": 1, "critical": 3,
                                   "auto_incident": False, "incident_kind": "availability"},
    # ład (047): zobowiązania zarządu po terminie (z decyzji i odpowiedzi na pytania rady)
    "commitments_overdue": {"category": "risk", "unit": "", "window": "24h", "direction": "above", "warn": 1, "critical": 3,
                            "auto_incident": False, "incident_kind": "compliance"},
    # uprawnienia narzędzi (050): narzędzia wywoływane przez modele bez wpisu w polityce + write/execute bez akceptacji
    "tools_unreviewed_write_execute": {"category": "technical", "unit": "", "window": "7d", "direction": "above", "warn": 1,
                                       "critical": 5, "auto_incident": False, "incident_kind": "security"},
    # tożsamości (051): aktywne klucze API starsze niż access.key_max_age_days bez rotacji
    "keys_overdue_rotation": {"category": "technical", "unit": "", "window": "24h", "direction": "above", "warn": 1,
                              "critical": 5, "auto_incident": False, "incident_kind": "security"},
    # odkrywanie (052): zasoby AI z subskrypcji klienta bez powiązania z systemem/dostawcą i bez decyzji
    "unmanaged_ai_resources": {"category": "technical", "unit": "", "window": "24h", "direction": "above", "warn": 1,
                               "critical": 5, "auto_incident": False, "incident_kind": "security"},
}


def default_values(code: str, name: str) -> dict[str, Any]:
    d = DEFINITIONS[code]
    return {"code": code, "name": name, "category": d["category"], "scope": "tenant", "time_window": d["window"],
            "direction": d["direction"], "warn_threshold": d["warn"], "critical_threshold": d["critical"],
            "anomaly_enabled": code in TECHNICAL_CODES, "auto_incident": d["auto_incident"]}


def status_for(value: float, direction: str, warn: Optional[float], critical: Optional[float]) -> str:
    def hit(th: Optional[float]) -> bool:
        if th is None:
            return False
        return value >= float(th) if direction == "above" else value <= float(th)
    if hit(critical):
        return "critical"
    if hit(warn):
        return "warn"
    return "ok"


def anomaly(value: float, previous: list[float], factor: float, windows: int) -> Optional[float]:
    """Mediana poprzednich N wartości, jeśli bieżąca ją przekracza k-krotnie (i jest dodatnia); inaczej None."""
    if len(previous) < max(3, min(windows, 3)) or value <= 0:
        return None
    base = statistics.median(previous[:windows])
    if base <= 0:
        return None
    return base if value > float(factor) * base else None


async def seed_defaults(created_by: Optional[str] = None) -> int:
    """Domyślny zestaw KRI organizacji (idempotentnie — po jednym na kod)."""
    from i18n import LOCALES, t
    from services import settings_service
    locale = settings_service.get_str("i18n.default_locale", "pl")
    locale = locale if locale in LOCALES else "pl"          # język domyślny organizacji (jak e-maile), nie zawsze pl
    existing = {k["code"] for k in await repo.list_kris() if k["is_default"]}
    n = 0
    for code in DEFINITIONS:
        if code in existing:
            continue
        await repo.insert_kri(default_values(code, t(f"kris.names.{code}", locale=locale)), created_by, is_default=True)
        n += 1
    return n


async def evaluate_kri(k: Any) -> list[dict[str, Any]]:
    """Liczy wartość, zapisuje historię, zarządza naruszeniami. Zwraca NOWE naruszenia (do powiadomień)."""
    value = await repo.compute(k["code"], k["scope"], str(k["scope_id"]) if k["scope_id"] else None, k["time_window"])
    previous = await repo.previous_values(str(k["id"]), int(k["anomaly_windows"]))
    status = status_for(value, k["direction"], k["warn_threshold"], k["critical_threshold"])
    await repo.record_value(str(k["id"]), value, status)
    new_breaches: list[dict[str, Any]] = []

    # próg
    open_th = await repo.open_breach(str(k["id"]), "threshold")
    if status in ("warn", "critical"):
        threshold = k["critical_threshold"] if status == "critical" else k["warn_threshold"]
        if open_th:
            escalated = status == "critical" and open_th["level"] != "critical"
            await repo.bump_breach(str(open_th["id"]), value, status)
            if escalated:
                new_breaches.append({"id": str(open_th["id"]), "kri": k, "kind": "threshold", "level": "critical", "value": value,
                                     "threshold": float(threshold or 0), "baseline": None})
        else:
            bid = await repo.insert_breach(str(k["id"]), "threshold", status, value, threshold, None)
            new_breaches.append({"id": bid, "kri": k, "kind": "threshold", "level": status, "value": value,
                                 "threshold": float(threshold or 0), "baseline": None})
    elif open_th:
        await repo.end_breach(str(open_th["id"]))

    # anomalia (skok ponad k × mediana poprzednich okien)
    if k["anomaly_enabled"]:
        base = anomaly(value, previous, float(k["anomaly_factor"]), int(k["anomaly_windows"]))
        open_an = await repo.open_breach(str(k["id"]), "anomaly")
        if base is not None:
            if open_an:
                await repo.bump_breach(str(open_an["id"]), value, "warn")
            else:
                bid = await repo.insert_breach(str(k["id"]), "anomaly", "warn", value, None, base)
                new_breaches.append({"id": bid, "kri": k, "kind": "anomaly", "level": "warn", "value": value,
                                     "threshold": None, "baseline": base})
        elif open_an:
            await repo.end_breach(str(open_an["id"]))
    return new_breaches


async def open_incident_for(breach: dict[str, Any]) -> Optional[str]:
    """Incydent z naruszenia critical przy auto_incident; bez duplikatu, gdy incydent z tego naruszenia już trwa."""
    k = breach["kri"]
    if breach["level"] != "critical" or not k["auto_incident"]:
        return None
    if await incidents_repo_find_open(breach["id"]):
        return None
    d = DEFINITIONS[k["code"]]
    scope_system = str(k["scope_id"]) if k["scope"] == "system" and k["scope_id"] else None
    scope_agent = str(k["scope_id"]) if k["scope"] == "agent" and k["scope_id"] else None
    title = f"KRI {k['name']}: {breach['value']:g}{d['unit']} (próg {breach['threshold']:g}{d['unit']})"
    incident_id = await incidents_service.create(
        {"title": title[:200], "severity": "critical", "kind": d["incident_kind"], "system_id": scope_system, "agent_id": scope_agent,
         "source": "kri_breach", "source_ref": breach["id"],
         "description": f"Automatycznie z naruszenia wskaźnika {k['code']} ({k['time_window']}).", "owner_user_id": k["owner_user_id"]},
        None, "KRI")
    await repo.link_incident(breach["id"], incident_id)
    return incident_id


async def incidents_repo_find_open(source_ref: str):
    from repositories import incidents_repository
    return await incidents_repository.find_open_by_source("kri_breach", source_ref)


async def notify(new_breaches: list[dict[str, Any]], run_id: str) -> int:
    """Jedno powiadomienie na użytkownika i przebieg; treść zależna od uprawnienia."""
    if not new_breaches:
        return 0

    def item(b: dict[str, Any]) -> dict[str, Any]:
        k = b["kri"]
        return {"breach_id": b["id"], "kri_id": str(k["id"]), "code": k["code"], "kri_name": k["name"], "category": k["category"],
                "kind": b["kind"], "level": b["level"], "value": b["value"], "threshold": b["threshold"], "baseline": b["baseline"],
                "system_name": k["scope_name"], "article_ref": k["name"], "title": f"{b['value']:g}"}

    critical = [b for b in new_breaches if b["level"] == "critical"]
    technical = [b for b in new_breaches if b["kri"]["code"] in TECHNICAL_CODES]
    audiences: list[tuple[list[dict[str, Any]], list[Any]]] = [
        (new_breaches, await notif_repo.users_with_permission("risk.assess")),
    ]
    if technical:
        audiences.append((technical, await notif_repo.users_with_permission("gateways.manage")))
    if critical:
        audiences.append((critical, await notif_repo.users_with_permission("decisions.record")))
    seen: set[str] = set()
    created = 0
    for breaches, users in audiences:
        for u in users:
            uid = str(u["id"])
            if uid in seen:
                continue
            seen.add(uid)
            payload = {"audience": "kri", "run_id": run_id, "total": len(breaches), "critical": sum(1 for b in breaches if b["level"] == "critical"),
                       "items": [item(b) for b in breaches[:30]]}
            if await notif_repo.insert_notification(uid, KIND_BREACH, "kri_run", run_id, payload):
                created += 1
    return created


async def run_tenant(tenant_id: str) -> dict[str, int]:
    """Przebieg dla jednej organizacji — w jej kontekście."""
    out = {"kris": 0, "breaches": 0, "incidents": 0, "notifications": 0, "seeded": 0}
    run_id = str(uuid4())
    async with tenant_db(tenant_id):
        if await repo.count_kris() == 0:
            out["seeded"] = await seed_defaults()
        new_breaches: list[dict[str, Any]] = []
        for k in await repo.list_kris(enabled_only=True):
            try:
                new_breaches.extend(await evaluate_kri(k))
                out["kris"] += 1
            except Exception:
                logger.exception("KRI %s (%s) nie policzony", k["code"], k["id"])
        out["breaches"] = len(new_breaches)
        for b in new_breaches:
            try:
                if await open_incident_for(b):
                    out["incidents"] += 1
            except Exception:
                logger.exception("Incydent z naruszenia %s nie utworzony", b["id"])
        out["notifications"] = await notify(new_breaches, run_id)
        # ład (047): przypomnienia o wątkach po terminie i zaległych zobowiązaniach — raz na obiekt
        try:
            out["notifications"] += await governance.remind_due()
        except Exception:
            logger.exception("Przypomnienia ładu nie wysłane")
        # tożsamości (051): przypomnienie o rotacji klucza dla właściciela technicznego — raz na klucz
        try:
            from services import access as access_service
            out["notifications"] += await access_service.remind_rotation()
        except Exception:
            logger.exception("Przypomnienia o rotacji kluczy nie wysłane")
    return out


async def run_once() -> dict[str, int]:
    """Jeden przebieg dla wszystkich aktywnych organizacji (wołany z pętli, panelu platformy i testów)."""
    totals = {"tenants": 0, "kris": 0, "breaches": 0, "incidents": 0, "notifications": 0, "failed": 0, "emails": 0}
    async with platform_db():
        tenants = await notif_repo.tenants_for_jurisdiction("EU")       # wszystkie aktywne organizacje
    for tenant in tenants:
        tid, slug = str(tenant["id"]), tenant["slug"]
        try:
            r = await run_tenant(tid)
            totals["tenants"] += 1
            for key in ("kris", "breaches", "incidents", "notifications"):
                totals[key] += r[key]
            # zawsze: wysyła też zaległe powiadomienia z żądań HTTP (incydenty, wątki) — zapytanie tylko o niewysłane
            totals["emails"] += await regulatory.send_pending_emails(tid, slug)
        except Exception:
            totals["failed"] += 1
            logger.exception("Przebieg KRI dla organizacji %s nie powiódł się", slug)
    return totals


async def kri_loop() -> None:
    interval = settings.kri_interval_seconds
    if interval <= 0:
        logger.info("Pętla KRI wyłączona (KRI_INTERVAL_SECONDS=0)")
        return
    await asyncio.sleep(min(60, interval))
    while True:
        try:
            await run_once()
        except Exception:
            logger.exception("Błąd pętli KRI")
        await asyncio.sleep(interval)
