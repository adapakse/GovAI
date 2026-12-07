"""
Powiadomienia o budżecie agentów (pętla tła API). Co BUDGET_ALERT_INTERVAL_SECONDS: dla każdej organizacji z agentami
mającymi budżet (monthly_budget_eur > 0, budget_enforcement alert|block) liczy wydatek w bieżącym miesiącu UTC i przy
przekroczeniu progu ostrzeżenia (cost_alert_threshold_eur, a gdy 0 — 80% budżetu) albo budżetu wysyła e-mail.
Jedno powiadomienie na (agent, miesiąc, poziom) — gwarantuje UNIQUE w budget_alerts, także przy kilku replikach API.
Odbiorcy: administratorzy organizacji (partner, it_admin), właściciel i kontakt techniczny agenta, adresy z
budget_notify_emails. Każdy dostaje osobną wiadomość w swoim języku (konto w organizacji → users.locale, inaczej
domyślny język organizacji). Treść maila zawiera tylko metadane (nazwa agenta, kwoty) — nigdy treść wywołań.
"""
from __future__ import annotations

import asyncio
import html
import logging
from datetime import datetime, timezone
from typing import Any, Optional

from config import settings
from database import platform_db, tenant_db
from i18n import LOCALES, t
from repositories import budgets_repository as repo
from services import mailer, settings_service

logger = logging.getLogger(__name__)

DEFAULT_THRESHOLD_RATIO = 0.8


def threshold_for(budget: float, configured: float) -> float:
    """Próg ostrzeżenia: skonfigurowany (> 0 i < budżet), inaczej 80% budżetu."""
    if configured and 0 < configured < budget:
        return float(configured)
    return round(budget * DEFAULT_THRESHOLD_RATIO, 2)


def level_for(spend: float, budget: float, threshold: float) -> Optional[str]:
    if budget <= 0:
        return None
    if spend >= budget:
        return "exceeded"
    if spend >= threshold:
        return "threshold"
    return None


def panel_url(slug: str) -> str:
    domains = settings.tenant_base_domains
    if domains:
        return f"https://{slug}.{domains[0]}/usage"
    base = (settings.panel_base_url or "").rstrip("/")
    return f"{base}/usage" if base else ""


def recipients_for(agent: Any, admins: list) -> list[str]:
    seen: dict[str, str] = {}
    candidates = [a["email"] for a in admins] + [agent["owner_email"], agent["technical_contact_email"]] \
        + list(agent["budget_notify_emails"] or [])
    for email in candidates:
        e = (email or "").strip()
        if mailer.valid_email(e) and e.lower() not in seen:
            seen[e.lower()] = e
    return list(seen.values())


def render(locale: str, *, agent_name: str, level: str, spend: float, budget: float, threshold: float,
           enforcement: str, period: str, url: str) -> tuple[str, str, str]:
    params = dict(agent=agent_name, spend=f"{spend:.2f}", budget=f"{budget:.2f}", threshold=f"{threshold:.2f}",
                  percent=f"{(spend / budget * 100) if budget else 0:.0f}", period=period)
    subject = t(f"budgets.email.subject_{level}", locale=locale, **params)
    lines = [t(f"budgets.email.body_{level}", locale=locale, **params)]
    if level == "exceeded":
        lines.append(t(f"budgets.email.enforcement_{enforcement}", locale=locale, **params))
    lines.append(t("budgets.email.footer", locale=locale, **params))
    if url:
        lines.append(t("budgets.email.link", locale=locale, url=url))
    text = "\n\n".join(lines)
    body = "".join(f"<p>{html.escape(line)}</p>" for line in lines)
    if url:
        body = body.replace(html.escape(url), f'<a href="{html.escape(url)}">{html.escape(url)}</a>')
    return subject, text, f'<div style="font-family:Arial,sans-serif;font-size:14px;color:#1f2937">{body}</div>'


async def _notify(alert_id: int, agent: Any, level: str, spend: float, budget: float, threshold: float,
                  period: str, slug: str, tenant_id: str) -> None:
    async with tenant_db(tenant_id):
        admins = await repo.admin_recipients()
        recipients = recipients_for(agent, admins)
        locales = await repo.user_locales(recipients)
        default_locale = settings_service.get_str("i18n.default_locale", "pl")
    if not recipients:
        delivery, error = "no_recipients", None
    elif not mailer.configured():
        delivery, error = "not_configured", None
        logger.warning("Budżet agenta %s (%s): %s — SMTP nieskonfigurowany, powiadomienie tylko w panelu",
                       agent["name"], period, level)
    else:
        sent, failures = 0, []
        url = panel_url(slug)
        for email in recipients:
            locale = locales.get(email.lower()) or default_locale
            locale = locale if locale in LOCALES else "pl"
            subject, text, body = render(locale, agent_name=agent["name"], level=level, spend=spend, budget=budget,
                                         threshold=threshold, enforcement=agent["budget_enforcement"],
                                         period=period, url=url)
            try:
                await mailer.send(email, subject, text, body)
                sent += 1
            except Exception as exc:   # pojedynczy adres nie zatrzymuje pozostałych
                failures.append(f"{email}: {type(exc).__name__}")
                logger.warning("Powiadomienie o budżecie do %s nie wysłane: %s", email, exc)
        delivery = "sent" if not failures else ("partial" if sent else "failed")
        error = "; ".join(failures)[:1000] or None
    async with tenant_db(tenant_id):
        await repo.update_alert_delivery(alert_id, delivery, recipients, error)


async def check_tenant(tenant_id: str, slug: str, now: Optional[datetime] = None) -> int:
    """Sprawdza budżety jednej organizacji; zwraca liczbę nowych powiadomień (testowalne bez pętli)."""
    now = now or datetime.now(timezone.utc)
    period = now.strftime("%Y-%m")
    pending: list[tuple[int, Any, str, float, float, float]] = []
    async with tenant_db(tenant_id):
        for agent in await repo.agents_budget_rows():
            budget = float(agent["monthly_budget_eur"] or 0)
            if budget <= 0 or agent["budget_enforcement"] == "off":
                continue
            spend = float(agent["month_spend_eur"] or 0)
            threshold = threshold_for(budget, float(agent["cost_alert_threshold_eur"] or 0))
            level = level_for(spend, budget, threshold)
            if level is None:
                continue
            # Przekroczenie bez wcześniejszego ostrzeżenia (skok kosztu) — wysyłamy tylko „exceeded”,
            # ale rejestrujemy też próg, żeby nie przyszło spóźnione ostrzeżenie.
            levels = ["threshold", "exceeded"] if level == "exceeded" else ["threshold"]
            for lvl in levels:
                alert_id = await repo.insert_alert(str(agent["id"]), period, lvl, spend, budget, threshold,
                                                   agent["budget_enforcement"])
                if alert_id is not None and lvl == level:
                    pending.append((alert_id, agent, lvl, spend, budget, threshold))
                elif alert_id is not None:
                    await repo.update_alert_delivery(alert_id, "no_recipients", [], "superseded by exceeded")
    for alert_id, agent, lvl, spend, budget, threshold in pending:
        await _notify(alert_id, agent, lvl, spend, budget, threshold, period, slug, tenant_id)
    return len(pending)


async def check_all() -> int:
    async with platform_db():
        tenants = await repo.tenants_with_budgets()
    total = 0
    for row in tenants:
        try:
            total += await check_tenant(str(row["id"]), row["slug"])
        except Exception:
            logger.exception("Błąd sprawdzania budżetów organizacji %s", row["slug"])
    return total


async def alert_loop() -> None:
    interval = settings.budget_alert_interval_seconds
    if interval <= 0:
        logger.info("Pętla powiadomień o budżecie wyłączona (BUDGET_ALERT_INTERVAL_SECONDS=0)")
        return
    await asyncio.sleep(min(30, interval))   # po starcie: pula i ustawienia gotowe
    while True:
        try:
            await check_all()
        except Exception:
            logger.exception("Błąd pętli powiadomień o budżecie")
        await asyncio.sleep(interval)
