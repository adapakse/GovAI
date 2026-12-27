"""
Integracje (053; etap 3d) — webhooki zdarzeń i eksport do Microsoft Sentinel. Wszystko z uprawnieniem
integrations.manage; sekrety (podpis webhooka, client secret Entra) nigdy w odpowiedziach — tylko „ustawiony” i ostatnie
4 znaki; sekret webhooka pokazywany raz przy utworzeniu i rotacji. Każda zmiana konfiguracji → integration_audit.

  GET    /integrations/event-types                       katalog typów zdarzeń z przykładową kopertą
  GET    /integrations/overview                          stan: webhooki, dostarczenia, Sentinel, dziennik zmian
  GET    /integrations/webhooks                          lista odbiorców
  POST   /integrations/webhooks                          nowy odbiorca → sekret podpisu (raz)
  GET    /integrations/webhooks/{id}                     szczegóły
  PUT    /integrations/webhooks/{id}                     zmiana (nazwa, adres, typy, waga, włączony)
  DELETE /integrations/webhooks/{id}
  POST   /integrations/webhooks/{id}/test                zdarzenie testowe wysłane od razu
  POST   /integrations/webhooks/{id}/rotate-secret       nowy sekret (raz); stary podpisuje równolegle 24 h
  GET    /integrations/webhooks/{id}/deliveries          historia dostarczeń
  POST   /integrations/webhooks/{id}/deliveries/{d}/retry
  GET    /integrations/sentinel                          konfiguracja konektora (bez sekretu)
  PUT    /integrations/sentinel                          zapis (client secret wymagany przy pierwszym zapisie)
  POST   /integrations/sentinel/test                     token + jedno zdarzenie testowe
  POST   /integrations/sentinel/disable
  POST   /platform/integrations/run                      natychmiastowy przebieg pętli (super-admin; testy, panel platformy)
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field


from dependencies.auth import CurrentUser, require_permission, require_super_admin
from i18n import t
from repositories import integrations_repository as repo
from services import integrations as svc
from services import permissions, secret_box

router = APIRouter(prefix="/integrations", tags=["integrations"])
platform_router = APIRouter(prefix="/platform/integrations", tags=["platform"])

Severity = Literal["info", "low", "medium", "high", "critical"]
_manage = require_permission(permissions.INTEGRATIONS_MANAGE)
ROTATION_OVERLAP_HOURS = 24


def _err(code: str, status: int = 422, **params: Any) -> HTTPException:
    return HTTPException(status, t(f"integrations.errors.{code}", **params))


def _iso(v: Optional[datetime]) -> Optional[str]:
    return v.isoformat() if v else None


def _endpoint(r: Any) -> dict[str, Any]:
    return {"id": str(r["id"]), "name": r["name"], "url": r["url"], "enabled": r["enabled"],
            "event_types": list(r["event_types"] or []), "min_severity": r["min_severity"],
            "secret_set": True, "secret_last4": r["secret_last4"],
            "rotation_overlap_until": _iso(r["previous_secret_expires_at"]),
            "consecutive_failures": r["consecutive_failures"], "disabled_reason": r["disabled_reason"],
            "disabled_at": _iso(r["disabled_at"]), "last_success_at": _iso(r["last_success_at"]),
            "last_failure_at": _iso(r["last_failure_at"]), "pending": int(r["pending"] or 0),
            "failed_24h": int(r["failed_24h"] or 0), "created_at": _iso(r["created_at"])}


def _connector(r: Any) -> Optional[dict[str, Any]]:
    if r is None:
        return None
    cfg = dict(r["config"] or {})
    return {"id": str(r["id"]), "kind": r["kind"], "enabled": r["enabled"],
            "dce_url": cfg.get("dce_url"), "dcr_immutable_id": cfg.get("dcr_immutable_id"),
            "stream_name": cfg.get("stream_name") or svc.SENTINEL_DEFAULTS["stream_name"],
            "entra_tenant_id": cfg.get("entra_tenant_id"), "client_id": cfg.get("client_id"),
            "authority_host": cfg.get("authority_host") or svc.SENTINEL_DEFAULTS["authority_host"],
            "secret_set": bool(r["secret_last4"]), "secret_last4": r["secret_last4"],
            "event_types": list(r["event_types"]) if r["event_types"] is not None else None,
            "min_severity": r["min_severity"], "cursor_seq": int(r["cursor_seq"] or 0),
            "sent_total": int(r["sent_total"] or 0), "last_success_at": _iso(r["last_success_at"]),
            "last_error": r["last_error"], "last_error_at": _iso(r["last_error_at"]),
            "consecutive_failures": r["consecutive_failures"]}


def _check_types(types: list[str], allow_empty: bool = False) -> list[str]:
    clean = sorted({x.strip() for x in types if x and x.strip()})
    if not clean and not allow_empty:
        raise _err("event_types_required")
    for x in clean:
        if x != svc.WILDCARD and x not in svc.EVENT_TYPES:
            raise _err("unknown_event_type", type=x)
    return clean


async def _check_target(url: str) -> None:
    try:
        await svc.validate_target(url, await svc.allow_private_targets())
    except svc.TargetNotAllowed as exc:
        raise _err(f"target_{exc.code}")


def _require_box() -> None:
    if not secret_box.is_configured():
        raise _err("secret_box_missing", 503)


# ── Katalog i przegląd ─────────────────────────────────────────────────────────────────────────────────────

@router.get("/event-types")
async def event_types(user: CurrentUser = Depends(_manage)):
    out = []
    for name, meta in svc.EVENT_TYPES.items():
        example = {"id": str(uuid.uuid5(uuid.NAMESPACE_URL, name)), "type": name, "schema": svc.SCHEMA,
                   "occurred_at": "2026-12-28T10:00:00Z", "tenant": {"id": "…", "slug": "…"}, "source": "…",
                   "severity": meta["severity"], "subject": {"type": meta["subject"], "id": "…", "name": "…"},
                   "actor": {"type": None, "id": None}, "data": meta["example"]}
        out.append({"type": name, "severity": meta["severity"], "subject": meta["subject"], "example": example})
    return {"schema": svc.SCHEMA, "wildcard": svc.WILDCARD, "severities": list(svc.SEVERITIES), "types": out}


@router.get("/overview")
async def overview(user: CurrentUser = Depends(_manage)):
    stats = await repo.delivery_stats()
    return {"webhooks": {k: int(stats[k] or 0) for k in stats.keys()},
            "sentinel": _connector(await repo.get_connector("sentinel")),
            "allow_private_targets": await svc.allow_private_targets(),
            "audit": [{"id": str(a["id"]), "action": a["action"], "target_type": a["target_type"],
                       "target_id": str(a["target_id"]) if a["target_id"] else None, "detail": a["detail"],
                       "actor_name": a["actor_name"], "created_at": _iso(a["created_at"])}
                      for a in await repo.audit_log(30)]}


# ── Webhooki ───────────────────────────────────────────────────────────────────────────────────────────────

class WebhookIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    url: str = Field(min_length=8, max_length=2000)
    event_types: list[str] = Field(min_length=1, max_length=60)
    min_severity: Severity = "info"


class WebhookUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    url: Optional[str] = Field(default=None, min_length=8, max_length=2000)
    event_types: Optional[list[str]] = Field(default=None, min_length=1, max_length=60)
    min_severity: Optional[Severity] = None
    enabled: Optional[bool] = None


@router.get("/webhooks")
async def list_webhooks(user: CurrentUser = Depends(_manage)):
    return [_endpoint(r) for r in await repo.list_endpoints()]


@router.post("/webhooks", status_code=201)
async def create_webhook(body: WebhookIn, user: CurrentUser = Depends(_manage)):
    _require_box()
    types = _check_types(body.event_types)
    await _check_target(body.url)
    secret = svc.new_secret()
    eid = await repo.insert_endpoint(body.name.strip(), body.url.strip(), types, body.min_severity,
                                     secret_box.encrypt(secret), secret[-4:], user.id)
    await repo.audit("webhook.created", "webhook", eid, {"name": body.name, "url": body.url, "event_types": types,
                                                          "min_severity": body.min_severity}, user.id)
    out = _endpoint(await repo.get_endpoint(eid))
    out["secret"] = secret                                   # tylko teraz
    return out


async def _get_or_404(endpoint_id: str):
    try:
        uuid.UUID(endpoint_id)
    except ValueError:
        raise _err("not_found", 404)
    r = await repo.get_endpoint(endpoint_id)
    if r is None:
        raise _err("not_found", 404)
    return r


@router.get("/webhooks/{endpoint_id}")
async def get_webhook(endpoint_id: str, user: CurrentUser = Depends(_manage)):
    return _endpoint(await _get_or_404(endpoint_id))


@router.put("/webhooks/{endpoint_id}")
async def update_webhook(endpoint_id: str, body: WebhookUpdate, user: CurrentUser = Depends(_manage)):
    await _get_or_404(endpoint_id)
    fields: dict[str, Any] = {}
    if body.name is not None:
        fields["name"] = body.name.strip()
    if body.url is not None:
        await _check_target(body.url)
        fields["url"] = body.url.strip()
    if body.event_types is not None:
        fields["event_types"] = _check_types(body.event_types)
    if body.min_severity is not None:
        fields["min_severity"] = body.min_severity
    await repo.update_endpoint(endpoint_id, fields)
    if body.enabled is not None:
        await repo.set_endpoint_enabled(endpoint_id, body.enabled, "manual")
    detail = {k: v for k, v in fields.items()}
    if body.enabled is not None:
        detail["enabled"] = body.enabled
    await repo.audit("webhook.updated", "webhook", endpoint_id, detail, user.id)
    return _endpoint(await repo.get_endpoint(endpoint_id))


@router.delete("/webhooks/{endpoint_id}")
async def delete_webhook(endpoint_id: str, user: CurrentUser = Depends(_manage)):
    r = await _get_or_404(endpoint_id)
    await repo.delete_endpoint(endpoint_id)
    await repo.audit("webhook.deleted", "webhook", endpoint_id, {"name": r["name"], "url": r["url"]}, user.id)
    return {"deleted": True}


@router.post("/webhooks/{endpoint_id}/rotate-secret")
async def rotate_secret(endpoint_id: str, user: CurrentUser = Depends(_manage)):
    _require_box()
    await _get_or_404(endpoint_id)
    secret = svc.new_secret()
    await repo.rotate_endpoint_secret(endpoint_id, secret_box.encrypt(secret), secret[-4:], ROTATION_OVERLAP_HOURS)
    await repo.audit("webhook.secret_rotated", "webhook", endpoint_id, {"overlap_hours": ROTATION_OVERLAP_HOURS}, user.id)
    out = _endpoint(await repo.get_endpoint(endpoint_id))
    out["secret"] = secret
    return out


@router.post("/webhooks/{endpoint_id}/test")
async def test_webhook(endpoint_id: str, user: CurrentUser = Depends(_manage)):
    r = await _get_or_404(endpoint_id)
    slug = await repo.tenant_slug()
    event_id = str(uuid.uuid4())
    payload = {"id": event_id, "type": "integration.test", "schema": svc.SCHEMA,
               "occurred_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
               "tenant": {"id": user.tenant_id, "slug": slug}, "source": "integrations", "severity": "info",
               "subject": {"type": "webhook", "id": endpoint_id, "name": r["name"]},
               "actor": {"type": "user", "id": user.id}, "data": {"message": "GOVai test event"}}
    delivery_id = await repo.insert_delivery(endpoint_id, event_id, "integration.test", payload, is_test=True)
    ep = await repo.endpoint_for_delivery(endpoint_id)
    code, err, snippet = await svc.send_one(ep, delivery_id, event_id, "integration.test", payload,
                                            await svc.allow_private_targets())
    ok = code is not None and 200 <= code < 300
    await repo.finish_delivery(delivery_id, status="delivered" if ok else "failed", attempts=1, next_attempt_at=None,
                               code=code, error=None if ok else (err or f"http_{code}"), snippet=snippet)
    await repo.audit("webhook.tested", "webhook", endpoint_id, {"ok": ok, "status_code": code}, user.id)
    return {"ok": ok, "status_code": code, "error": None if ok else (err or f"http_{code}"), "delivery_id": delivery_id}


@router.get("/webhooks/{endpoint_id}/deliveries")
async def deliveries(endpoint_id: str, limit: int = Query(50, ge=1, le=200), user: CurrentUser = Depends(_manage)):
    await _get_or_404(endpoint_id)
    return [{"id": str(d["id"]), "event_id": str(d["event_id"]), "event_type": d["event_type"], "status": d["status"],
             "attempts": d["attempts"], "next_attempt_at": _iso(d["next_attempt_at"]),
             "first_attempt_at": _iso(d["first_attempt_at"]), "delivered_at": _iso(d["delivered_at"]),
             "status_code": d["last_status_code"], "error": d["last_error"], "response_snippet": d["response_snippet"],
             "is_test": d["is_test"], "created_at": _iso(d["created_at"])}
            for d in await repo.list_deliveries(endpoint_id, limit)]


@router.post("/webhooks/{endpoint_id}/deliveries/{delivery_id}/retry")
async def retry(endpoint_id: str, delivery_id: str, user: CurrentUser = Depends(_manage)):
    await _get_or_404(endpoint_id)
    try:
        uuid.UUID(delivery_id)
    except ValueError:
        raise _err("not_found", 404)
    if not await repo.retry_delivery(endpoint_id, delivery_id):
        raise _err("not_found", 404)
    await repo.audit("webhook.delivery_retried", "webhook", endpoint_id, {"delivery_id": delivery_id}, user.id)
    return {"queued": True}


# ── Microsoft Sentinel ─────────────────────────────────────────────────────────────────────────────────────

class SentinelIn(BaseModel):
    enabled: bool = True
    dce_url: str = Field(min_length=8, max_length=500)
    dcr_immutable_id: str = Field(min_length=4, max_length=200, pattern=r"^[A-Za-z0-9-]+$")
    stream_name: str = Field(default="Custom-GovAIEvents_CL", min_length=3, max_length=120, pattern=r"^Custom-[A-Za-z0-9_]+$")
    entra_tenant_id: str = Field(min_length=4, max_length=100, pattern=r"^[A-Za-z0-9.-]+$")
    client_id: str = Field(min_length=4, max_length=100, pattern=r"^[A-Za-z0-9-]+$")
    client_secret: Optional[str] = Field(default=None, min_length=4, max_length=500)
    authority_host: Optional[str] = Field(default=None, max_length=300)
    event_types: Optional[list[str]] = Field(default=None, max_length=60)
    min_severity: Severity = "info"


@router.get("/sentinel")
async def get_sentinel(user: CurrentUser = Depends(_manage)):
    return {"connector": _connector(await repo.get_connector("sentinel")),
            "defaults": svc.SENTINEL_DEFAULTS}


@router.put("/sentinel")
async def put_sentinel(body: SentinelIn, user: CurrentUser = Depends(_manage)):
    _require_box()
    existing = await repo.get_connector("sentinel")
    if existing is None and not body.client_secret:
        raise _err("secret_required")
    authority = (body.authority_host or svc.SENTINEL_DEFAULTS["authority_host"]).rstrip("/")
    await _check_target(body.dce_url)
    await _check_target(authority)
    types = _check_types(body.event_types, allow_empty=True) if body.event_types is not None else None
    cfg = {"dce_url": body.dce_url.rstrip("/"), "dcr_immutable_id": body.dcr_immutable_id,
           "stream_name": body.stream_name, "entra_tenant_id": body.entra_tenant_id, "client_id": body.client_id,
           "authority_host": authority}
    enc = secret_box.encrypt(body.client_secret) if body.client_secret else None
    await repo.upsert_connector("sentinel", body.enabled, cfg, enc, body.client_secret[-4:] if body.client_secret else None,
                                types or None, body.min_severity, user.id, await repo.max_seq())
    await repo.audit("sentinel.saved", "siem_connector", None,
                     {**cfg, "enabled": body.enabled, "event_types": types, "min_severity": body.min_severity,
                      "secret_changed": bool(body.client_secret)}, user.id)
    return {"connector": _connector(await repo.get_connector("sentinel"))}


@router.post("/sentinel/test")
async def sentinel_test(user: CurrentUser = Depends(_manage)):
    if await repo.get_connector("sentinel") is None:
        raise _err("sentinel_not_configured", 404)
    tenant_id = user.tenant_id
    # test wykonujemy poza transakcją żądania (wywołania HTTP do Azure mogą trwać)
    result = await svc.test_sentinel(tenant_id)
    await repo.audit("sentinel.tested", "siem_connector", None, {"ok": result["ok"], "error": result.get("error")}, user.id)
    return result


@router.post("/sentinel/disable")
async def sentinel_disable(user: CurrentUser = Depends(_manage)):
    if not await repo.set_connector_enabled("sentinel", False):
        raise _err("sentinel_not_configured", 404)
    await repo.audit("sentinel.disabled", "siem_connector", None, {}, user.id)
    return {"connector": _connector(await repo.get_connector("sentinel"))}


# ── Platforma ──────────────────────────────────────────────────────────────────────────────────────────────

@platform_router.post("/run")
async def run_now(user: CurrentUser = Depends(require_super_admin)):
    return await svc.run_once()
