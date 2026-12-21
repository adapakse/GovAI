"""
Ekran „Wykorzystanie i budżety”: koszty, wywołania i tokeny w okresie (filtry: agent, funkcja, klient), wykres,
podziały, budżety agentów w bieżącym miesiącu (wydatek, procent, prognoza, stan) i historia powiadomień.
Dane z audit_log organizacji (RLS) — wywołania bramki hostowanej i bramek lokalnych razem. Bez treści wywołań.
"""
from __future__ import annotations

import calendar
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from dependencies.auth import CurrentUser, get_current_user
from i18n import t
from repositories import budgets_repository as repo
from services.budget_alerts import threshold_for

router = APIRouter(tags=["usage"])

MAX_RANGE_DAYS = 366


def _period(date_from: Optional[str], date_to: Optional[str]) -> tuple[datetime, datetime, date, date]:
    """[from, to] w dniach (włącznie), UTC; domyślnie bieżący miesiąc do dziś."""
    today = datetime.now(timezone.utc).date()
    try:
        d_from = date.fromisoformat(date_from) if date_from else today.replace(day=1)
        d_to = date.fromisoformat(date_to) if date_to else today
    except ValueError:
        raise HTTPException(422, t("usage.errors.invalid_period"))
    if d_to < d_from or (d_to - d_from).days > MAX_RANGE_DAYS:
        raise HTTPException(422, t("usage.errors.invalid_period"))
    start = datetime.combine(d_from, time.min, tzinfo=timezone.utc)
    end = datetime.combine(d_to + timedelta(days=1), time.min, tzinfo=timezone.utc)
    return start, end, d_from, d_to


def _uuid_or_none(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    import uuid
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise HTTPException(422, t("usage.errors.invalid_filter"))


def _fill(rows: list, start: datetime, end: datetime, bucket: str) -> list[dict]:
    """Seria z zerami dla pustych przedziałów (wykres bez dziur)."""
    step = timedelta(hours=1) if bucket == "hour" else timedelta(days=1)
    by_key = {r["bucket"].replace(tzinfo=timezone.utc): r for r in rows}
    out, cur = [], start
    while cur < end:
        r = by_key.get(cur)
        out.append({"bucket": cur.isoformat(), "cost_eur": round(float(r["cost_eur"]), 6) if r else 0.0,
                    "calls": int(r["calls"]) if r else 0, "blocked": int(r["blocked"]) if r else 0})
        cur += step
    return out


def _agent_series(rows: list, start: datetime, end: datetime, bucket: str) -> list[dict]:
    """Seria w podziale na agenta: przedział → {agent_id: (koszt, wywołania)}; puste przedziały z pustą mapą."""
    step = timedelta(hours=1) if bucket == "hour" else timedelta(days=1)
    by_key: dict[datetime, dict] = {}
    for r in rows:
        by_key.setdefault(r["bucket"].replace(tzinfo=timezone.utc), {})[r["agent_id"] or ""] = {
            "cost_eur": round(float(r["cost_eur"]), 6), "calls": int(r["calls"])}
    out, cur = [], start
    while cur < end:
        out.append({"bucket": cur.isoformat(), "agents": by_key.get(cur, {})})
        cur += step
    return out


def budget_row(r, now: datetime) -> dict:
    budget = float(r["monthly_budget_eur"] or 0)
    spend = float(r["month_spend_eur"] or 0)
    days_in_month = calendar.monthrange(now.year, now.month)[1]
    elapsed = max((now - now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)).total_seconds() / 86400, 1 / 24)
    forecast = spend / elapsed * days_in_month
    threshold = threshold_for(budget, float(r["cost_alert_threshold_eur"] or 0)) if budget > 0 else 0.0
    if budget <= 0:
        state = "no_budget"
    elif spend >= budget:
        state = "blocked" if r["budget_enforcement"] == "block" else "exceeded"
    elif spend >= threshold:
        state = "threshold"
    elif forecast >= budget:
        state = "at_risk"
    else:
        state = "ok"
    return {
        "agent_id": str(r["id"]), "agent_name": r["name"], "agent_status": r["status"], "risk_level": r["risk_level"],
        "monthly_budget_eur": budget, "cost_alert_threshold_eur": float(r["cost_alert_threshold_eur"] or 0),
        "effective_threshold_eur": threshold, "budget_enforcement": r["budget_enforcement"],
        "budget_notify_emails": list(r["budget_notify_emails"] or []),
        "owner_email": r["owner_email"], "technical_contact_email": r["technical_contact_email"],
        "month_spend_eur": round(spend, 4), "month_calls": int(r["month_calls"] or 0),
        "month_budget_blocked": int(r["month_budget_blocked"] or 0),
        "percent_used": round(spend / budget * 100, 1) if budget > 0 else None,
        "forecast_eur": round(forecast, 2), "state": state,
    }


@router.get("/usage")
async def usage(
    date_from: Optional[str] = Query(None, alias="from"),
    date_to: Optional[str] = Query(None, alias="to"),
    agent_id: Optional[str] = None,
    feature: Optional[str] = Query(None, max_length=64),
    client: Optional[str] = Query(None, max_length=64),
    user: CurrentUser = Depends(get_current_user, scope="function"),
):
    start, end, d_from, d_to = _period(date_from, date_to)
    agent_id = _uuid_or_none(agent_id)
    bucket = "hour" if (d_to - d_from).days < 2 else "day"
    args = (start, end, agent_id, feature or None, client or None)

    totals = await repo.usage_totals(*args)
    series = await repo.usage_timeseries(start, end, bucket, agent_id, feature or None, client or None)
    series_by_agent = await repo.usage_timeseries_by_agent(start, end, bucket, agent_id, feature or None,
                                                           client or None)
    names = await repo.agent_names()
    breakdowns = {}
    for dim in ("agent", "feature", "client", "model"):
        rows = await repo.usage_breakdown(dim, *args)
        breakdowns[dim] = [{
            "key": r["key"], "label": names.get(r["key"], r["key"]) if dim == "agent" else r["key"],
            "cost_eur": round(float(r["cost_eur"]), 6), "calls": int(r["calls"]),
            "tokens_in": int(r["tokens_in"]), "tokens_out": int(r["tokens_out"]), "blocked": int(r["blocked"]),
        } for r in rows if dim == "agent" or r["key"]]
    filters = await repo.filter_values(start, end)
    # Filtr agenta: bez wycofanych agentów bez zdarzeń w okresie (wcześniej lista wszystkich agentów organizacji,
    # więc ponownie rejestrowani agenci powtarzali się pod tą samą nazwą).
    agent_options = [{"id": r["id"], "name": r["name"], "status": r["status"]}
                     for r in await repo.agent_filter_options(start, end)]
    now = datetime.now(timezone.utc)
    budgets = [budget_row(r, now) for r in await repo.agents_budget_rows()]

    return {
        "period": {"from": d_from.isoformat(), "to": d_to.isoformat(), "bucket": bucket},
        "totals": {k: (round(float(v), 6) if isinstance(v, float) else int(v or 0)) for k, v in dict(totals).items()},
        "timeseries": _fill(series, start, end, bucket),
        "timeseries_by_agent": _agent_series(series_by_agent, start, end, bucket),
        "breakdowns": breakdowns,
        "filters": {"agents": agent_options, **filters},
        "budgets": budgets,
        "month": now.strftime("%Y-%m"),
    }


@router.get("/usage/alerts")
async def usage_alerts(
    date_from: Optional[str] = Query(None, alias="from"),
    date_to: Optional[str] = Query(None, alias="to"),
    agent_id: Optional[str] = None,
    user: CurrentUser = Depends(get_current_user, scope="function"),
):
    start, end, _, _ = _period(date_from, date_to)
    rows = await repo.list_alerts(start, end, _uuid_or_none(agent_id))
    return [{**dict(r), "agent_id": str(r["agent_id"]), "recipients": list(r["recipients"] or []),
             "created_at": r["created_at"].isoformat()} for r in rows]
