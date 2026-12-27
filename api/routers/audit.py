import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from dependencies.auth import CurrentUser, get_current_user, require_permission
from services import permissions
from i18n import t
from repositories import audit_repository as audit_repo
from services import settings_service
from services.block_reasons import localize_block_reason

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/audit", tags=["audit"])

_AUDIT_ROLES = require_permission(permissions.AUDIT_READ)


@router.get("")
async def list_audit(
    agent_id: Optional[str] = Query(None),
    event_type: Optional[str] = Query(None),
    policy_result: Optional[str] = Query(None),
    has_pii: Optional[str] = Query(None, pattern="^(true|false|new)$"),
    days: Optional[int] = Query(None, ge=1),
    limit: Optional[int] = Query(None, ge=1),
    offset: int = Query(0, ge=0),
    date_from: Optional[datetime] = Query(None, alias="from"),
    date_to: Optional[datetime] = Query(None, alias="to"),
    feature: Optional[str] = Query(None, max_length=64),
    pii_category: Optional[str] = Query(None, max_length=40),
    credential_id: Optional[str] = Query(None, max_length=64),
    user: CurrentUser = Depends(_AUDIT_ROLES),
):
    """Dziennik audytowy z filtrowaniem: okres (from/to ISO z godziną albo days), agent, zdarzenie, wynik,
    PII (true/false/new — PII w bieżącej wiadomości), funkcja, kategoria PII."""
    date_from, date_to = _aware(date_from), _aware(date_to)
    if date_from and date_to and date_to <= date_from:
        raise HTTPException(422, t("audit.errors.invalid_period"))
    days = days or settings_service.get_int("pagination.default_window_days", 7)
    max_limit = settings_service.get_int("pagination.audit_max_limit", 500)
    limit = min(limit or settings_service.get_int("pagination.audit_default_limit", 100), max_limit)
    rows = await audit_repo.list_audit(
        days=days,
        limit=limit,
        offset=offset,
        agent_id=agent_id,
        event_type=event_type,
        policy_result=policy_result,
        has_pii=has_pii,
        date_from=date_from,
        date_to=date_to,
        feature=feature or None,
        pii_category=pii_category or None,
        credential_id=credential_id or None,
    )
    return [_row_to_dict(r, keep_metadata=False) for r in rows]


def _aware(value: Optional[datetime]) -> Optional[datetime]:
    """Data bez strefy = UTC (asyncpg wymaga datetime ze strefą dla timestamptz)."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


@router.get("/filters")
async def audit_filters(
    date_from: Optional[datetime] = Query(None, alias="from"),
    date_to: Optional[datetime] = Query(None, alias="to"),
    user: CurrentUser = Depends(_AUDIT_ROLES),
):
    """Wartości filtrów Dziennika (funkcje, kategorie PII) w okresie; domyślnie ostatnie 90 dni."""
    end = _aware(date_to) or datetime.now(timezone.utc)
    start = _aware(date_from) or end - timedelta(days=90)
    return await audit_repo.filter_values(start, end)


@router.get("/summary")
async def get_summary(
    days: Optional[int] = Query(None, ge=1),
    user: CurrentUser = Depends(_AUDIT_ROLES),
):
    """Podsumowanie dziennika audytowego."""
    days = days or settings_service.get_int("pagination.default_window_days", 7)
    row = await audit_repo.summary(days)
    return {**dict(row), "period_days": days}


def _trace_steps(rows, oversight, providers: dict[str, str]) -> list[dict]:
    """Zdarzenia audytu → kroki osi czasu. Narzędzia: zadeklarowane w żądaniu i wywołane w odpowiedzi modelu są
    „obserwowane” — bramka widzi je w treści, ale wykonanie dzieje się poza nią (niezweryfikowane)."""
    steps: list[dict] = []
    for r in rows:
        md = r["metadata"] if isinstance(r["metadata"], dict) else {}
        base = {"time": r["time"].isoformat(), "call_id": str(r["call_id"]), "agent_name": r["agent_name"]}
        if r["pii_count"]:
            steps.append({**base, "kind": "pii", "count": r["pii_count"], "categories": list(r["pii_categories"] or []),
                          "actions": md.get("pii_actions") or {}, "profile": md.get("pii_profile"), "shadow": bool(md.get("pii_shadow"))})
        if md.get("tools_declared"):
            steps.append({**base, "kind": "tools_declared", "tools": md["tools_declared"], "verified": False})
        if r["policy_id"] or r["policy_result"] in ("blocked", "oversight_required"):
            steps.append({**base, "kind": "policy", "policy_id": r["policy_id"], "result": r["policy_result"],
                          "reason": localize_block_reason(r["block_reason"], md) if r["block_reason"] else None})
        res = md.get("resilience") or {}
        for a in res.get("attempts") or []:
            if a.get("result") != "ok" or a.get("kind") != "primary":
                steps.append({**base, "kind": "attempt", "provider": a.get("provider"), "model": a.get("model"),
                              "attempt_kind": a.get("kind"), "result": a.get("result"), "error": a.get("error"),
                              "http_status": a.get("http_status")})
        if r["event_type"] == "provider_failover":
            steps.append({**base, "kind": "failover", "from_provider": md.get("from_provider"), "to_provider": md.get("to_provider"),
                          "model": r["model_used"]})
            continue
        provider = providers.get(str(r["provider_id"])) if r["provider_id"] else None
        steps.append({**base, "kind": "event", "event_type": r["event_type"], "result": r["policy_result"],
                      "model": r["model_used"], "provider": provider, "latency_ms": r["latency_ms"],
                      "tokens_in": r["tokens_in"], "tokens_out": r["tokens_out"],
                      "cost_eur": float(r["cost_eur"]) if r["cost_eur"] is not None else None,
                      "data_sensitivity": r["data_sensitivity"], "stream": bool(md.get("stream")),
                      "api_dialect": md.get("api_dialect"), "block_reason": localize_block_reason(r["block_reason"], md) if r["block_reason"] else None,
                      "output_pii": md.get("output_pii") or []})
        if md.get("tool_calls"):
            steps.append({**base, "kind": "tool_calls", "tools": md["tool_calls"], "verified": False})
    for o in oversight:
        steps.append({"time": o["created_at"].isoformat(), "kind": "oversight", "oversight_id": str(o["id"]), "status": o["status"],
                      "decision_type": o["decision_type"], "decided_at": o["reviewed_at"].isoformat() if o["reviewed_at"] else None,
                      "decided_by": o["reviewer_id"], "verified": True})
    steps.sort(key=lambda x: x["time"])
    return steps


async def _trace(rows) -> dict:
    task_ids = sorted({r["task_id"] for r in rows if r["task_id"]})
    oversight = []
    for tid in task_ids[:5]:
        oversight.extend(await audit_repo.oversight_for_task(tid))
    providers = await audit_repo.provider_names(sorted({str(r["provider_id"]) for r in rows if r["provider_id"]}))
    incidents = []
    for cid in sorted({str(r["call_id"]) for r in rows})[:20]:
        incidents.extend(await audit_repo.incidents_for_call(cid))
    # tożsamość (051): poświadczenia, które wykonały wywołania — id klucza z atrybucji bramki (E8.2), prefiks, nazwa
    key_ids = sorted({str(((r["metadata"] or {}).get("attribution") or {}).get("api_key_id") or "") for r in rows} - {""})
    credentials = []
    if key_ids:
        from repositories import access_repository as access_repo
        for kid in key_ids[:10]:
            try:
                k = await access_repo.get_key(kid)
            except Exception:
                k = None
            if k is not None:
                credentials.append({"id": kid, "type": "api_key", "prefix": k["key_prefix"], "name": k["name"],
                                    "agent_name": k["agent_name"]})
    return {"calls": sorted({str(r["call_id"]) for r in rows}), "task_ids": task_ids, "credentials": credentials,
            "steps": _trace_steps(rows, oversight, providers),
            "incidents": [{**dict(i), "id": str(i["id"]), "number": f"INC-{int(i['seq']):04d}"} for i in incidents],
            "note": "tools_observed"}


@router.get("/trace")
async def trace_by_task(task_id: str = Query(..., min_length=1, max_length=200), user: CurrentUser = Depends(_AUDIT_ROLES)):
    """Oś czasu zadania (nagłówek X-Task-ID): wszystkie wywołania i zdarzenia skorelowane po task_id."""
    rows = await audit_repo.trace_by_task(task_id)
    if not rows:
        raise HTTPException(404, t("audit.errors.trace_not_found"))
    return await _trace(rows)


@router.get("/trace/{call_id}")
async def trace_by_call(call_id: str, user: CurrentUser = Depends(_AUDIT_ROLES)):
    """Oś czasu pojedynczego wywołania: PII → polityki → próby u dostawców / przełączenie → odpowiedź → narzędzia
    (obserwowane) → nadzór → incydenty."""
    rows = await audit_repo.trace_by_call(call_id)
    if not rows:
        raise HTTPException(404, t("audit.errors.call_not_found", call_id=call_id))
    return await _trace(rows)


@router.get("/{call_id}")
async def get_call(call_id: str, user: CurrentUser = Depends(_AUDIT_ROLES)):
    """Szczegóły pojedynczego wywołania."""
    row = await audit_repo.get_call(call_id)
    if not row:
        raise HTTPException(404, t("audit.errors.call_not_found", call_id=call_id))
    return _row_to_dict(row)


def _row_to_dict(row, keep_metadata: bool = True) -> dict:
    d = dict(row)
    # Powód blokady w języku żądania (kod + parametry z metadata, fallback: tekst z bazy)
    metadata = d.get("metadata") if isinstance(d.get("metadata"), dict) else None
    if "block_reason" in d:
        d["block_reason"] = localize_block_reason(d["block_reason"], metadata)
    if not keep_metadata:
        # Lista: bez pełnych metadanych, ale z atrybucją wywołania bramki
        # (X-GovAI-Feature/-End-User/-Client, user, api_key_id) do widoku szczegółów.
        d.pop("metadata", None)
        if metadata:
            attribution = metadata.get("attribution")
            if isinstance(attribution, dict):
                d["attribution"] = attribution
            if metadata.get("has_images"):
                d["has_images"] = True
            if isinstance(metadata.get("pii_mode"), str):
                d["pii_mode"] = metadata["pii_mode"]
    # PII bieżącej wiadomości (bez historii rozmowy) — od 2026-12-08; starsze wpisy: brak (UI pokazuje całość)
    pii_new = metadata.get("pii_new") if metadata else None
    if isinstance(pii_new, dict):
        d["pii_new_count"] = int(pii_new.get("count") or 0)
        d["pii_new_categories"] = list(pii_new.get("categories") or [])
    for k, v in d.items():
        if hasattr(v, 'isoformat'):
            d[k] = v.isoformat()
        elif hasattr(v, '__iter__') and not isinstance(v, (str, bytes, dict)):
            d[k] = list(v)
    for f in ("id", "agent_id", "call_id"):
        if d.get(f):
            d[f] = str(d[f])
    return d
