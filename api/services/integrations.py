"""
Integracje (053; etap 3d): kanoniczny strumień zdarzeń organizacji, webhooki z podpisem HMAC i eksport do
Microsoft Sentinel (Azure Monitor Logs Ingestion API).

Strumień: zadanie tła co INTEGRATIONS_INTERVAL_SECONDS zbiera zdarzenia z tabel źródłowych od kursora — tylko
w organizacjach z aktywną integracją (bez integracji nic się nie zbiera ani nie przechowuje). Pierwszy przebieg
ustawia kursory na „teraz” (bez zalewania odbiorców historią). Id zdarzenia = uuid5(źródło, wiersz, typ), więc
powtórny przebieg niczego nie dubluje. Koperta govai.event.v1 zawiera wyłącznie metadane: bez treści promptów
i odpowiedzi, bez treści decyzji nadzoru, bez sekretów i argumentów narzędzi.

Webhooki: at-least-once (odbiorca deduplikuje po X-GovAI-Event-Id), podpis X-GovAI-Signature: t=<ts>,v1=<hex>
(HMAC-SHA256 nad "<ts>.<body>"; przy rotacji sekretu dwa podpisy v1 przez okres nakładania), ponowienia z odczekaniem
do 24 h od pierwszej próby, 410 = wyłączenie odbiorcy, N kolejnych porażek = wyłączenie + powiadomienie.
Ochrona SSRF: tylko https i adresy publiczne (sprawdzane przy zapisie i przed każdą wysyłką), chyba że platforma
dopuści adresy prywatne (integrations.allow_private_targets — instancje dedykowane).

Sentinel: partie do 500 zdarzeń / ~1 MB, kursor seq per konektor (przesuwany dopiero po udanej wysyłce — bez dziur),
token Entra (client credentials) w pamięci do wygaśnięcia.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import socket
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import urlsplit

import httpx

from config import settings
from database import platform_db, tenant_db
from repositories import integrations_repository as repo
from repositories import policy_tests_repository as notif_repo
from repositories import regulatory_repository as regulatory_repo
from services import secret_box

logger = logging.getLogger(__name__)

SCHEMA = "govai.event.v1"
SEVERITIES = ("info", "low", "medium", "high", "critical")
_NS = uuid.UUID("6f1c2a0e-7b3d-4f52-9a61-3c0de0a1e053")

# Katalog typów zdarzeń: domyślna waga i przykładowe pola data (dokumentacja dla klienta: GET /integrations/event-types)
EVENT_TYPES: dict[str, dict[str, Any]] = {
    "call.blocked": {"severity": "medium", "subject": "agent", "example": {
        "call_id": "…", "event_type": "blocked", "policy_result": "blocked", "block_code": "pii_privileged",
        "pii_categories": ["PERSON"], "model": "gpt-4.1-mini", "data_sensitivity": "confidential"}},
    "call.pii_detected": {"severity": "low", "subject": "agent", "example": {
        "call_id": "…", "pii_categories": ["EMAIL_ADDRESS"], "pii_count": 2, "data_sensitivity": "confidential"}},
    "oversight.pending": {"severity": "medium", "subject": "agent", "example": {
        "oversight_id": "…", "decision_type": "credit_decision", "ttl_expires_at": "2026-12-28T10:00:00Z"}},
    "oversight.decided": {"severity": "low", "subject": "agent", "example": {"oversight_id": "…", "status": "approved"}},
    "incident.opened": {"severity": "high", "subject": "incident", "example": {
        "number": "INC-0007", "title": "…", "severity": "critical", "kind": "pii", "status": "open"}},
    "incident.updated": {"severity": "medium", "subject": "incident", "example": {
        "number": "INC-0007", "change": "status", "from": "open", "to": "investigating"}},
    "incident.escalated": {"severity": "high", "subject": "incident", "example": {"number": "INC-0007", "escalated_to": "cro"}},
    "incident.closed": {"severity": "low", "subject": "incident", "example": {"number": "INC-0007", "status": "closed"}},
    "kri.breach_opened": {"severity": "medium", "subject": "kri", "example": {
        "code": "blocked_ratio", "level": "critical", "kind": "threshold", "peak_value": 0.21, "threshold": 0.15}},
    "kri.breach_resolved": {"severity": "info", "subject": "kri", "example": {"code": "blocked_ratio", "level": "critical"}},
    "lifecycle.request_submitted": {"severity": "low", "subject": "ai_system", "example": {
        "request_id": "…", "target_stage": "production", "risk_level": "high"}},
    "lifecycle.request_decided": {"severity": "low", "subject": "ai_system", "example": {
        "request_id": "…", "target_stage": "production", "status": "approved"}},
    "access.change_requested": {"severity": "low", "subject": "agent", "example": {"access_event_id": "…"}},
    "access.change_approved": {"severity": "low", "subject": "agent", "example": {"access_event_id": "…"}},
    "access.change_rejected": {"severity": "info", "subject": "agent", "example": {"access_event_id": "…"}},
    "credential.rotated": {"severity": "info", "subject": "agent", "example": {"api_key_id": "…", "key_prefix": "gai_ab12"}},
    "credential.suspended": {"severity": "medium", "subject": "agent", "example": {"api_key_id": "…", "key_prefix": "gai_ab12"}},
    "credential.revoked": {"severity": "medium", "subject": "agent", "example": {"api_key_id": "…", "key_prefix": "gai_ab12"}},
    "tool_policy.changed": {"severity": "low", "subject": "agent", "example": {
        "change_id": "…", "mode": "enforce", "tools_set": ["crm_read"], "tools_removed": []}},
    "regulatory.release_applied": {"severity": "low", "subject": "catalog_release", "example": {
        "jurisdiction": "EU", "version": "2.0", "systems_total": 5, "deltas_total": 12}},
    "gateway.stale": {"severity": "medium", "subject": "gateway", "example": {"last_seen_at": "…", "version": "0.4.0"}},
    "gateway.offline": {"severity": "high", "subject": "gateway", "example": {"last_seen_at": "…", "version": "0.4.0"}},
    "gateway.online": {"severity": "info", "subject": "gateway", "example": {"last_seen_at": "…", "version": "0.4.0"}},
    "provider.health_changed": {"severity": "high", "subject": "provider", "example": {"healthy": False, "error": "ConnectError"}},
    "integration.test": {"severity": "info", "subject": "integration", "example": {"message": "GOVai test event"}},
}
WILDCARD = "*"
GATEWAY_STALE_S = 15 * 60
GATEWAY_OFFLINE_S = 2 * 3600
BACKOFF_S = (30, 120, 600, 1800, 3600, 7200, 14400, 28800)
RETRY_WINDOW = timedelta(hours=24)
SNIPPET = 200
BATCH_EVENTS = 500
BATCH_BYTES = 950_000
NOTIFY_KIND_DISABLED = "integration.disabled"


class TargetNotAllowed(ValueError):
    """Adres docelowy odrzucony (schemat, adres prywatny, nazwa nierozwiązywalna)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def sev_rank(s: str) -> int:
    return SEVERITIES.index(s) if s in SEVERITIES else 0


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if dt else None


def _uid(*parts: Any) -> uuid.UUID:
    return uuid.uuid5(_NS, ":".join(str(p) for p in parts))


# ── Ochrona SSRF ───────────────────────────────────────────────────────────────────────────────────────────

async def allow_private_targets() -> bool:
    return bool(await repo.setting_value("integrations.allow_private_targets"))


def _ip_allowed(ip: ipaddress._BaseAddress) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global and not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
                                 or ip.is_reserved or ip.is_unspecified)


async def validate_target(url: str, allow_private: bool) -> None:
    """Schemat https (http tylko przy dopuszczonych adresach prywatnych), bez danych logowania w adresie, każdy adres
    IP, na który rozwiązuje się nazwa, publiczny. Wołane przy zapisie konfiguracji i przed każdą wysyłką
    (ochrona przed zmianą rekordu DNS po walidacji)."""
    try:
        parts = urlsplit(url)
    except ValueError:
        raise TargetNotAllowed("invalid_url")
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise TargetNotAllowed("invalid_url")
    if parts.scheme == "http" and not allow_private:
        raise TargetNotAllowed("https_required")
    if parts.username or parts.password:
        raise TargetNotAllowed("invalid_url")
    if allow_private:
        return
    host = parts.hostname
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, parts.port or 443, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise TargetNotAllowed("unresolvable")
    addrs = {info[4][0] for info in infos}
    if not addrs:
        raise TargetNotAllowed("unresolvable")
    for a in addrs:
        try:
            ip = ipaddress.ip_address(a.split("%")[0])
        except ValueError:
            raise TargetNotAllowed("private_target")
        if not _ip_allowed(ip):
            raise TargetNotAllowed("private_target")


# ── Koperta zdarzenia ──────────────────────────────────────────────────────────────────────────────────────

def _event(source: str, rid: str, etype: str, ts: datetime, *, severity: Optional[str] = None,
           subject: tuple[Optional[str], Optional[Any], Optional[str]] = (None, None, None),
           actor: tuple[Optional[str], Optional[Any]] = (None, None), data: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    return {"id": _uid(source, rid, etype), "type": etype, "severity": severity or EVENT_TYPES[etype]["severity"],
            "occurred_at": ts, "source": source,
            "subject_type": subject[0], "subject_id": str(subject[1]) if subject[1] is not None else None,
            "subject_name": subject[2], "actor_type": actor[0],
            "actor_id": str(actor[1]) if actor[1] is not None else None, "data": data or {}}


def envelope(ev: Any, tenant_id: str, tenant_slug: Optional[str]) -> dict[str, Any]:
    return {"id": str(ev["id"]), "type": ev["type"], "schema": SCHEMA, "occurred_at": _iso(ev["occurred_at"]),
            "tenant": {"id": str(tenant_id), "slug": tenant_slug}, "source": ev["source"], "severity": ev["severity"],
            "subject": {"type": ev["subject_type"], "id": ev["subject_id"], "name": ev["subject_name"]},
            "actor": {"type": ev["actor_type"], "id": ev["actor_id"]}, "data": ev["data"] or {}}


_INC_SEV = {"critical": "critical", "major": "high", "minor": "medium"}
_BLOCK_EVENTS = {"blocked", "budget_exceeded", "model_not_allowed", "no_eligible_provider", "agent_not_approved",
                 "tool_not_allowed", "tool_call_not_allowed"}


def _from_audit(r: Any) -> dict[str, Any]:
    blocked = r["policy_result"] == "blocked" or r["event_type"] in _BLOCK_EVENTS
    data = {"call_id": str(r["call_id"]) if r["call_id"] else None, "task_id": r["task_id"],
            "event_type": r["event_type"], "policy_result": r["policy_result"],
            "pii_categories": list(r["pii_categories"] or []), "pii_count": r["pii_count"] or 0,
            "model": r["model_used"], "provider_id": str(r["provider_id"]) if r["provider_id"] else None,
            "data_sensitivity": r["data_sensitivity"], "latency_ms": r["latency_ms"]}
    if blocked:
        data["block_code"] = r["block_code"]
        etype, sev = "call.blocked", "medium"
    else:
        etype = "call.pii_detected"
        sev = "medium" if r["data_sensitivity"] in ("confidential", "privileged") else "low"
    return _event("audit", r["rid"], etype, r["ts"], severity=sev, subject=("agent", r["agent_id"], r["agent_name"]),
                  data=data)


def _from_incident(r: Any) -> Optional[dict[str, Any]]:
    k = r["event_kind"]
    if k == "note":
        return None
    if k == "created":
        etype = "incident.opened"
    elif k == "escalated":
        etype = "incident.escalated"
    elif k == "status" and r["to_status"] == "closed":
        etype = "incident.closed"
    else:
        etype = "incident.updated"
    sev = _INC_SEV.get(r["severity"], "medium") if etype in ("incident.opened", "incident.escalated") else \
        ("low" if etype == "incident.closed" else "medium")
    data = {"incident_id": str(r["incident_id"]), "number": f"INC-{int(r['seq'] or 0):04d}", "severity": r["severity"],
            "kind": r["kind"], "status": r["status"], "change": k, "from": r["from_status"], "to": r["to_status"],
            "system_id": str(r["system_id"]) if r["system_id"] else None,
            "agent_id": str(r["agent_id"]) if r["agent_id"] else None, "origin": r["incident_source"]}
    if etype == "incident.escalated":
        data["escalated_to"] = r["escalated_to"]
    return _event("incident_events", r["rid"], etype, r["ts"], severity=sev,
                  subject=("incident", r["incident_id"], r["title"]), actor=("user", r["user_id"]), data=data)


_ACCESS = {"request_submitted": "access.change_requested", "request_approved": "access.change_approved",
           "request_rejected": "access.change_rejected", "key_rotated": "credential.rotated",
           "key_suspended": "credential.suspended", "key_revoked": "credential.revoked",
           "credential_revoked": "credential.revoked"}


async def _collect_sources() -> list[dict[str, Any]]:
    """Zdarzenia z tabel źródłowych od kursorów (kursor brakujący = start od teraz, bez historii)."""
    out: list[dict[str, Any]] = []

    async def run(source: str, fetch, build) -> None:
        cur = await repo.get_cursor(source)
        if cur is None:
            await repo.init_cursor(source)
            return
        rows = await fetch(cur["last_ts"], cur["last_id"], BATCH_EVENTS)
        for r in rows:
            ev = build(r)
            if ev:
                out.append(ev)
        if rows:
            await repo.set_cursor(source, rows[-1]["ts"], rows[-1]["rid"])

    await run("audit", repo.src_audit, _from_audit)
    await run("oversight_created", repo.src_oversight_created, lambda r: _event(
        "oversight", r["rid"], "oversight.pending", r["ts"], subject=("agent", r["agent_id"], r["agent_name"]),
        data={"oversight_id": r["rid"], "task_id": r["task_id"], "decision_type": r["decision_type"],
              "confidence": float(r["confidence"]) if r["confidence"] is not None else None,
              "ttl_expires_at": _iso(r["ttl_expires_at"])}))
    await run("oversight_reviewed", repo.src_oversight_reviewed, lambda r: _event(
        "oversight", r["rid"], "oversight.decided", r["ts"], subject=("agent", r["agent_id"], r["agent_name"]),
        actor=("user", r["reviewer_id"]),
        data={"oversight_id": r["rid"], "task_id": r["task_id"], "decision_type": r["decision_type"], "status": r["status"]}))
    await run("incident_events", repo.src_incident_events, _from_incident)
    await run("kri_opened", repo.src_kri_opened, lambda r: _event(
        "kri_breaches", r["rid"], "kri.breach_opened", r["ts"],
        severity="high" if r["level"] == "critical" else "medium", subject=("kri", r["kri_id"], r["name"]),
        data={"breach_id": r["rid"], "code": r["code"], "category": r["category"], "level": r["level"],
              "kind": r["kind"], "peak_value": float(r["peak_value"]) if r["peak_value"] is not None else None,
              "threshold": float(r["threshold"]) if r["threshold"] is not None else None,
              "incident_id": str(r["incident_id"]) if r["incident_id"] else None}))
    await run("kri_resolved", repo.src_kri_resolved, lambda r: _event(
        "kri_breaches", r["rid"], "kri.breach_resolved", r["ts"], subject=("kri", r["kri_id"], r["name"]),
        data={"breach_id": r["rid"], "code": r["code"], "level": r["level"], "status": r["status"]}))
    await run("lifecycle_submitted", repo.src_lifecycle_submitted, lambda r: _event(
        "approval_requests", r["rid"], "lifecycle.request_submitted", r["ts"],
        subject=("ai_system", r["system_id"], r["system_name"]), actor=("user", r["requested_by"]),
        data={"request_id": r["rid"], "target_stage": r["target_stage"], "risk_level": r["risk_level"]}))
    await run("lifecycle_decided", repo.src_lifecycle_decided, lambda r: _event(
        "approval_requests", r["rid"], "lifecycle.request_decided", r["ts"],
        subject=("ai_system", r["system_id"], r["system_name"]),
        data={"request_id": r["rid"], "target_stage": r["target_stage"], "status": r["status"],
              "risk_level": r["risk_level"]}))
    await run("access_events", repo.src_access_events, lambda r: _event(
        "access_events", r["rid"], _ACCESS[r["kind"]], r["ts"], subject=("agent", r["agent_id"], r["agent_name"]),
        actor=("user", r["actor_id"]),
        data={"access_event_id": r["rid"], "kind": r["kind"],
              "api_key_id": str(r["api_key_id"]) if r["api_key_id"] else None, "key_prefix": r["key_prefix"],
              "credential_id": str(r["credential_id"]) if r["credential_id"] else None}))

    def _tool(r: Any) -> dict[str, Any]:
        change = r["change"] or {}
        sets = change.get("set") or []
        names = [s.get("tool_name") for s in sets if isinstance(s, dict)] if isinstance(sets, list) else []
        return _event("tool_policy_changes", r["rid"], "tool_policy.changed", r["ts"],
                      subject=("agent", r["agent_id"], r["agent_name"]), actor=("user", r["decided_by"]),
                      data={"change_id": r["rid"], "mode": change.get("mode") or r["tool_policy_mode"],
                            "default": change.get("default"), "tools_set": names,
                            "tools_removed": list(change.get("remove") or [])})
    await run("tool_policy", repo.src_tool_policy, _tool)
    await run("rollouts", repo.src_rollouts, lambda r: _event(
        "catalog_release_rollouts", r["rid"], "regulatory.release_applied", r["ts"],
        subject=("catalog_release", r["release_id"], f"{r['jurisdiction']}/{r['version']}"),
        data={"jurisdiction": r["jurisdiction"], "version": r["version"], "systems_total": r["systems_total"],
              "deltas_total": r["deltas_total"]}))
    return out


async def _collect_watch() -> list[dict[str, Any]]:
    """Przejścia stanów obiektów bez historii: bramki (online / stale / offline) i zdrowie dostawców organizacji.
    Pierwsza obserwacja tylko zapisuje stan (bez zdarzenia)."""
    out: list[dict[str, Any]] = []
    known = await repo.watch_states()
    now = datetime.now(timezone.utc)
    for g in await repo.watched_gateways():
        age = int(g["age_s"] or 0)
        state = "offline" if age >= GATEWAY_OFFLINE_S else "stale" if age >= GATEWAY_STALE_S else "online"
        key = f"gateway:{g['id']}"
        prev = known.get(key)
        if prev != state:
            await repo.set_watch(key, state)
            if prev is not None:
                out.append(_event("gateways", f"{g['id']}:{_iso(g['last_seen_at'])}:{state}", f"gateway.{state}", now,
                                  subject=("gateway", g["id"], g["name"]),
                                  data={"last_seen_at": _iso(g["last_seen_at"]), "version": g["gateway_version"],
                                        "environment": g["environment"], "previous": prev}))
    for p in await repo.watched_providers():
        state = "healthy" if p["is_healthy"] else "unhealthy"
        key = f"provider:{p['id']}"
        prev = known.get(key)
        if prev != state:
            await repo.set_watch(key, state)
            if prev is not None:
                out.append(_event("providers", f"{p['id']}:{now.isoformat()}", "provider.health_changed", now,
                                  severity="high" if state == "unhealthy" else "info",
                                  subject=("provider", p["id"], p["name"]),
                                  data={"healthy": state == "healthy", "provider_type": p["provider_type"],
                                        "error": p["last_probe_error"] if state == "unhealthy" else None}))
    return out


def _matches(etype: str, severity: str, types: Optional[list[str]], min_sev: str) -> bool:
    if types and WILDCARD not in types and etype not in types:
        return False
    return sev_rank(severity) >= sev_rank(min_sev)


async def collect(tenant_id: str) -> dict[str, int]:
    """Zbiera zdarzenia organizacji i rozdziela je na webhooki — jedna transakcja pod blokadą doradczą."""
    out = {"events": 0, "deliveries": 0}
    async with tenant_db(tenant_id):
        if not await repo.has_active_integration():
            return out
        if not await repo.try_lock(tenant_id):
            return out
        slug = await repo.tenant_slug()
        events = await _collect_sources() + await _collect_watch()
        endpoints = await repo.enabled_endpoints()
        for ev in events:
            if not await repo.insert_event(ev):
                continue
            out["events"] += 1
            env = None
            for ep in endpoints:
                if _matches(ev["type"], ev["severity"], list(ep["event_types"] or []), ep["min_severity"]):
                    env = env or envelope(ev, tenant_id, slug)
                    if await repo.insert_delivery(str(ep["id"]), str(ev["id"]), ev["type"], env):
                        out["deliveries"] += 1
        await repo.prune(30)
    return out


# ── Webhooki: podpis i wysyłka ─────────────────────────────────────────────────────────────────────────────

def new_secret() -> str:
    return "whsec_" + secrets.token_urlsafe(32)


def sign(secret: str, ts: int, body: bytes) -> str:
    return hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()


def signature_header(secrets_: list[str], ts: int, body: bytes) -> str:
    return ",".join([f"t={ts}"] + [f"v1={sign(s, ts, body)}" for s in secrets_])


def body_bytes(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()


async def _post(url: str, headers: dict[str, str], body: bytes) -> tuple[Optional[int], Optional[str], Optional[str]]:
    try:
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
            r = await client.post(url, content=body, headers=headers)
        return r.status_code, None, (r.text or "")[:SNIPPET]
    except httpx.HTTPError as exc:
        return None, type(exc).__name__, None


async def _endpoint_secrets(ep: Any) -> list[str]:
    out = [secret_box.decrypt(ep["secret_encrypted"])]
    exp = ep["previous_secret_expires_at"]
    if ep["previous_secret_encrypted"] and exp and exp > datetime.now(timezone.utc):
        out.append(secret_box.decrypt(ep["previous_secret_encrypted"]))
    return out


async def send_one(ep: Any, delivery_id: str, event_id: str, event_type: str, payload: dict[str, Any],
                   allow_private: bool) -> tuple[Optional[int], Optional[str], Optional[str]]:
    try:
        await validate_target(ep["url"], allow_private)
    except TargetNotAllowed as exc:
        return None, f"target_{exc.code}", None
    body = body_bytes(payload)
    ts = int(time.time())
    headers = {"Content-Type": "application/json", "User-Agent": "GOVai-Webhooks/1",
               "X-GovAI-Event-Id": event_id, "X-GovAI-Event-Type": event_type, "X-GovAI-Delivery-Id": delivery_id,
               "X-GovAI-Signature": signature_header(await _endpoint_secrets(ep), ts, body)}
    return await _post(ep["url"], headers, body)


async def _notify_disabled(ep: Any, reason: str) -> None:
    payload = {"audience": "integration", "endpoint_id": str(ep["id"]), "name": ep["name"], "error": reason}
    for u in await regulatory_repo.users_with_permission("integrations.manage"):
        await notif_repo.upsert_notification(str(u["id"]), NOTIFY_KIND_DISABLED, "webhook", str(ep["id"]), payload)


async def deliver(tenant_id: str, limit: int = 50) -> dict[str, int]:
    """Dostarcza zaległe zdarzenia organizacji (zajęcie w jednej transakcji, wysyłka poza nią, wynik w kolejnej)."""
    out = {"delivered": 0, "failed": 0, "retry": 0}
    async with tenant_db(tenant_id):
        claimed = await repo.claim_due(limit, 60)
        allow_private = await allow_private_targets()
        max_failures = int(await repo.setting_value("integrations.webhook_max_failures") or 10)
        endpoints = {str(c["endpoint_id"]): await repo.endpoint_for_delivery(str(c["endpoint_id"])) for c in claimed}
    for c in claimed:
        ep = endpoints.get(str(c["endpoint_id"]))
        if ep is None or not ep["enabled"]:
            continue
        payload = c["payload"] if isinstance(c["payload"], dict) else json.loads(c["payload"])
        code, err, snippet = await send_one(ep, str(c["id"]), str(c["event_id"]), c["event_type"], payload, allow_private)
        attempts = int(c["attempts"] or 0) + 1
        now = datetime.now(timezone.utc)
        async with tenant_db(tenant_id):
            if code is not None and 200 <= code < 300:
                await repo.finish_delivery(str(c["id"]), status="delivered", attempts=attempts, next_attempt_at=None,
                                           code=code, error=None, snippet=snippet)
                await repo.endpoint_result(str(ep["id"]), True)
                out["delivered"] += 1
                continue
            if code == 410:
                await repo.finish_delivery(str(c["id"]), status="failed", attempts=attempts, next_attempt_at=None,
                                           code=code, error="gone", snippet=snippet)
                await repo.set_endpoint_enabled(str(ep["id"]), False, "gone")
                await _notify_disabled(ep, "410 Gone")
                out["failed"] += 1
                continue
            first = c["first_attempt_at"] or now
            exhausted = now - first >= RETRY_WINDOW
            delay = BACKOFF_S[min(attempts - 1, len(BACKOFF_S) - 1)]
            await repo.finish_delivery(
                str(c["id"]), status="failed" if exhausted else "pending", attempts=attempts,
                next_attempt_at=None if exhausted else now + timedelta(seconds=delay), code=code,
                error=err or (f"http_{code}" if code else "error"), snippet=snippet)
            failures = await repo.endpoint_result(str(ep["id"]), False)
            out["failed" if exhausted else "retry"] += 1
            if failures >= max_failures:
                await repo.set_endpoint_enabled(str(ep["id"]), False, "too_many_failures")
                await _notify_disabled(ep, err or f"HTTP {code}")
    return out


# ── Microsoft Sentinel (Azure Monitor Logs Ingestion API) ──────────────────────────────────────────────────

_tokens: dict[str, tuple[str, float]] = {}
SENTINEL_DEFAULTS = {"authority_host": "https://login.microsoftonline.com", "stream_name": "Custom-GovAIEvents_CL",
                     "api_version": "2023-01-01"}


def sentinel_row(ev: Any, tenant_slug: Optional[str]) -> dict[str, Any]:
    return {"TimeGenerated": _iso(ev["occurred_at"]), "EventId": str(ev["id"]), "EventType": ev["type"],
            "Severity": ev["severity"], "TenantSlug": tenant_slug, "SubjectType": ev["subject_type"],
            "SubjectId": ev["subject_id"], "SubjectName": ev["subject_name"], "ActorType": ev["actor_type"],
            "ActorId": ev["actor_id"], "Data": ev["data"] or {}, "SchemaVersion": SCHEMA}


async def _token(conn_id: str, cfg: dict[str, Any], client_secret: str) -> str:
    cached = _tokens.get(conn_id)
    if cached and cached[1] > time.time() + 60:
        return cached[0]
    authority = (cfg.get("authority_host") or SENTINEL_DEFAULTS["authority_host"]).rstrip("/")
    url = f"{authority}/{cfg['entra_tenant_id']}/oauth2/v2.0/token"
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
        r = await client.post(url, data={"grant_type": "client_credentials", "client_id": cfg["client_id"],
                                         "client_secret": client_secret,
                                         "scope": "https://monitor.azure.com//.default"})
    if r.status_code != 200:
        raise RuntimeError(f"token_http_{r.status_code}")
    data = r.json()
    tok = data.get("access_token")
    if not tok:
        raise RuntimeError("token_missing")
    _tokens[conn_id] = (tok, time.time() + int(data.get("expires_in") or 3600))
    return tok


def _ingest_url(cfg: dict[str, Any]) -> str:
    dce = cfg["dce_url"].rstrip("/")
    stream = cfg.get("stream_name") or SENTINEL_DEFAULTS["stream_name"]
    return f"{dce}/dataCollectionRules/{cfg['dcr_immutable_id']}/streams/{stream}?api-version={SENTINEL_DEFAULTS['api_version']}"


async def sentinel_post(conn_id: str, cfg: dict[str, Any], client_secret: str, rows: list[dict[str, Any]]) -> None:
    token = await _token(conn_id, cfg, client_secret)
    body = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode()
    async with httpx.AsyncClient(timeout=30.0, follow_redirects=False) as client:
        r = await client.post(_ingest_url(cfg), content=body,
                              headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    if r.status_code == 401:
        _tokens.pop(conn_id, None)
    if r.status_code not in (200, 204):
        raise RuntimeError(f"ingest_http_{r.status_code}: {(r.text or '')[:150]}")


def _batches(rows: list[tuple[int, dict[str, Any]]]) -> list[list[tuple[int, dict[str, Any]]]]:
    out, cur, size = [], [], 2
    for seq, row in rows:
        n = len(json.dumps(row, ensure_ascii=False)) + 1
        if cur and size + n > BATCH_BYTES:
            out.append(cur)
            cur, size = [], 2
        cur.append((seq, row))
        size += n
    if cur:
        out.append(cur)
    return out


async def export_siem(tenant_id: str) -> dict[str, int]:
    out = {"sent": 0, "errors": 0}
    async with tenant_db(tenant_id):
        connectors = await repo.enabled_connectors()
        work = []
        allow_private = await allow_private_targets()
        for c in connectors:
            if c["consecutive_failures"] and c["last_error_at"]:
                wait = min(30 * (2 ** min(int(c["consecutive_failures"]), 7)), 3600)
                if (datetime.now(timezone.utc) - c["last_error_at"]).total_seconds() < wait:
                    continue
            events = await repo.events_after(int(c["cursor_seq"]), BATCH_EVENTS)
            secret_enc = await repo.connector_secret(c["kind"])
            work.append((c, events, secret_enc))
    for c, events, secret_enc in work:
        if not events:
            continue
        cfg = {**SENTINEL_DEFAULTS, **(c["config"] or {})}
        types = list(c["event_types"] or [])
        rows = [(int(e["seq"]), sentinel_row(e, e["tenant_slug"])) for e in events
                if _matches(e["type"], e["severity"], types, c["min_severity"])]
        last_seq = int(events[-1]["seq"])
        try:
            if not secret_enc:
                raise RuntimeError("secret_missing")
            await validate_target(cfg["dce_url"], allow_private)
            await validate_target(cfg["authority_host"], allow_private)
            secret = secret_box.decrypt(secret_enc)
            sent = 0
            for batch in _batches(rows):
                await sentinel_post(str(c["id"]), cfg, secret, [r for _, r in batch])
                sent += len(batch)
                async with tenant_db(tenant_id):
                    await repo.connector_success(str(c["id"]), batch[-1][0], len(batch))
            async with tenant_db(tenant_id):
                # zdarzenia odfiltrowane (typ / waga) też przesuwają kursor — bez ponownego czytania
                if sent:
                    await repo.connector_success(str(c["id"]), last_seq, 0)
                else:
                    await repo.connector_cursor_only(str(c["id"]), last_seq)
            out["sent"] += sent
        except (TargetNotAllowed, RuntimeError, httpx.HTTPError, secret_box.SecretBoxError, KeyError) as exc:
            msg = f"target_{exc.code}" if isinstance(exc, TargetNotAllowed) else str(exc) or type(exc).__name__
            async with tenant_db(tenant_id):
                await repo.connector_failure(str(c["id"]), msg)
            out["errors"] += 1
    return out


async def test_sentinel(tenant_id: str) -> dict[str, Any]:
    """Pobranie tokenu i wysyłka jednego zdarzenia testowego (bez ruszania kursora)."""
    async with tenant_db(tenant_id):
        c = await repo.get_connector("sentinel")
        secret_enc = await repo.connector_secret("sentinel")
        allow_private = await allow_private_targets()
        slug = await repo.tenant_slug()
    if c is None or not secret_enc:
        return {"ok": False, "error": "not_configured"}
    cfg = {**SENTINEL_DEFAULTS, **(c["config"] or {})}
    ev = {"id": uuid.uuid4(), "type": "integration.test", "severity": "info", "occurred_at": datetime.now(timezone.utc),
          "subject_type": "integration", "subject_id": str(c["id"]), "subject_name": "sentinel", "actor_type": None,
          "actor_id": None, "data": {"message": "GOVai test event"}}
    try:
        await validate_target(cfg["dce_url"], allow_private)
        await validate_target(cfg["authority_host"], allow_private)
        _tokens.pop(str(c["id"]), None)
        await sentinel_post(str(c["id"]), cfg, secret_box.decrypt(secret_enc), [sentinel_row(ev, slug)])
        return {"ok": True}
    except TargetNotAllowed as exc:
        return {"ok": False, "error": f"target_{exc.code}"}
    except (RuntimeError, httpx.HTTPError, secret_box.SecretBoxError, KeyError) as exc:
        return {"ok": False, "error": str(exc) or type(exc).__name__}


# ── Pętla ──────────────────────────────────────────────────────────────────────────────────────────────────

async def run_once() -> dict[str, int]:
    totals = {"tenants": 0, "events": 0, "deliveries": 0, "delivered": 0, "retry": 0, "failed": 0, "siem_sent": 0,
              "siem_errors": 0, "errors": 0}
    async with platform_db():
        tenants = await repo.active_tenants()
    for t in tenants:
        tid = str(t["id"])
        try:
            c = await collect(tid)
            if not c["events"] and not await _has_work(tid):
                continue
            totals["tenants"] += 1
            totals["events"] += c["events"]
            totals["deliveries"] += c["deliveries"]
            d = await deliver(tid)
            for k in ("delivered", "retry", "failed"):
                totals[k] += d[k]
            s = await export_siem(tid)
            totals["siem_sent"] += s["sent"]
            totals["siem_errors"] += s["errors"]
        except Exception:
            totals["errors"] += 1
            logger.exception("Integracje organizacji %s: przebieg nieudany", t["slug"])
    return totals


async def _has_work(tenant_id: str) -> bool:
    async with tenant_db(tenant_id):
        return await repo.has_active_integration()


async def integrations_loop() -> None:
    interval = settings.integrations_interval_seconds
    if interval <= 0:
        logger.info("Pętla integracji wyłączona (INTEGRATIONS_INTERVAL_SECONDS=0)")
        return
    await asyncio.sleep(min(20, interval))
    while True:
        try:
            await run_once()
        except Exception:
            logger.exception("Błąd pętli integracji")
        await asyncio.sleep(interval)
