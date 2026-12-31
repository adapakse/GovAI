"""
Router /edge/v1 — kanał wychodzący Local Gateway (plan local-gateway, E2.3; projekt §6).
Wszystkie endpointy poza enroll (routers/gateways.py) i bundle-key wymagają podpisu żądania
kluczem bramki (services/edge_auth.py). Organizacja wynika z bramki, a nie z JWT — zapisy idą
w kontekście jej organizacji (RLS).

  GET  /edge/v1/bundle                 pakiet konfiguracji (ETag = skrót; 304 gdy bez zmian)
  GET  /edge/v1/commands               polecenia do wykonania (oznaczane jako dostarczone)
  POST /edge/v1/commands/{id}/ack      potwierdzenie wykonania (ok/failed + metadane)
  POST /edge/v1/events                 partia zdarzeń audytu/nadzoru — tylko metadane (D1),
                                       idempotentna po event_id, numerowana sekwencyjnie
  POST /edge/v1/heartbeat              wersja, pakiet w użyciu, stan outboxu
  POST /edge/v1/rotate-key             rotacja kluczy bramki (podpis starym + dowód nowym)
  POST /edge/v1/discovery              część wyniku odkrywania zasobów AI w Azure klienta (3c) — tylko metadane
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Literal, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field, field_validator

from database import platform_db, tenant_db
from i18n import t
from repositories import budgets_repository as budgets_repo
from repositories import discovery_repository as discovery_repo
from repositories import gateways_repository as gateways_repo
from routers import dashboard
from routers.gateways import build_signed_bundle
from services import bundle as bundle_service
from services import discovery as discovery_service
from services import edge_auth

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/edge/v1", tags=["edge"])

EVENTS_MAX_BATCH = 500
# Lista dozwolonych pól zdarzenia audytu (D1 — do platformy wyłącznie metadane). Wszystko inne odrzucane.
AUDIT_FIELDS = {
    "event_id", "seq", "time", "agent_id", "agent_name", "task_id", "event_type", "policy_result", "policy_id",
    "pii_categories", "pii_count", "input_hash", "output_hash", "model_used", "latency_ms", "tokens_in",
    "tokens_out", "cost_eur", "block_reason_code", "block_reason_params", "data_sensitivity", "provider_id",
    "metadata",
}
METADATA_FIELDS = {
    "attribution", "has_images", "pii_mode", "pii_profile", "pii_actions", "pii_shadow", "pii_shadow_would_block",
    "oversight_id", "output_pii", "http_status", "block_reason_code", "block_reason_params",
    "api_dialect", "deployment", "stream", "routed_from_agent", "routed_to_agent", "pii_new",
}
ATTRIBUTION_FIELDS = {"feature", "end_user", "client", "api_key_id", "auth_via", "user_id"}
EVENT_TYPES = {"call_completed", "blocked", "llm_error", "model_not_allowed", "no_eligible_provider",
               "unknown_agent", "agent_inactive", "oversight_pending", "oversight_required", "content_viewed",
               "budget_exceeded",
               # LGW ≥ 0.2.0: system AI poza etapem pilot/production przy egzekwowaniu cyklu życia (034)
               "agent_not_approved",
               # bramka ≥ 0.3.0 (2b): przełączenie na kolejnego dostawcę po awarii (odporność)
               "provider_failover",
               # bramka ≥ 0.4.0 (050): odmowy z polityki narzędzi (tryb enforce)
               "tool_not_allowed", "tool_call_not_allowed"}
POLICY_RESULTS = {"allowed", "blocked", "oversight_required", "error"}


class GatewayContext(BaseModel):
    gateway_id: str
    tenant_id: str
    log_level: Optional[str] = None


async def signed_gateway(request: Request) -> GatewayContext:
    """Zależność: weryfikacja podpisu żądania. Odmowy jednym 401 (szczegół w logu)."""
    parsed = edge_auth.parse_headers(request.headers)
    if not parsed:
        _reject("brak nagłówków podpisu")
    if not edge_auth.within_window(parsed.timestamp):
        _reject(f"znacznik czasu poza oknem (bramka {parsed.gateway_id})")
    try:
        UUID(parsed.gateway_id)
    except ValueError:
        _reject("identyfikator bramki nie jest UUID")
    async with platform_db():
        gw = await gateways_repo.gateway_auth_record(parsed.gateway_id)
    if not gw or gw["status"] != "active" or not gw["signing_pubkey"]:
        _reject(f"bramka {parsed.gateway_id} nieznana lub nieaktywna")
    body = await request.body()
    payload = edge_auth.signing_payload(request.method, request.url.path, parsed.timestamp, parsed.nonce, body)
    if not edge_auth.verify_signature(gw["signing_pubkey"], payload, parsed.signature_b64):
        _reject(f"zły podpis (bramka {parsed.gateway_id})")
    async with tenant_db(str(gw["tenant_id"])):
        fresh = await gateways_repo.register_nonce(parsed.gateway_id, parsed.nonce)
    if not fresh:
        _reject(f"powtórzony nonce (bramka {parsed.gateway_id})")
    return GatewayContext(gateway_id=str(gw["id"]), tenant_id=str(gw["tenant_id"]), log_level=gw["log_level"])


def _reject(reason: str) -> None:
    logger.warning("Odrzucone żądanie /edge/v1: %s", reason)
    raise HTTPException(401, t("gateways.errors.edge_unauthorized"))


# ── Pakiet ─────────────────────────────────────────────────────────────────────

@router.get("/bundle")
async def get_bundle(response: Response, gw: GatewayContext = Depends(signed_gateway),
                     if_none_match: Optional[str] = Header(None)):
    async with tenant_db(gw.tenant_id):
        try:
            bundle = await build_signed_bundle(gateway_id=gw.gateway_id)
        except bundle_service.BundleSigningUnavailable:
            raise HTTPException(503, t("gateways.errors.signing_unavailable"))
        etag = f'"{bundle["digest"]}"'
        if if_none_match and if_none_match.strip() == etag:
            await gateways_repo.mark_bundle_delivered(gw.gateway_id, bundle["digest"])
            return Response(status_code=304, headers={"ETag": etag})
        await gateways_repo.mark_bundle_delivered(gw.gateway_id, bundle["digest"])
    response.headers["ETag"] = etag
    return bundle


# ── Polecenia ──────────────────────────────────────────────────────────────────

class CommandAck(BaseModel):
    ok: bool = True
    result: Optional[dict[str, Any]] = None

    @field_validator("result")
    @classmethod
    def small_result(cls, v):
        if v is not None and len(str(v)) > 4000:
            raise ValueError("result too large")
        return v


@router.get("/commands")
async def get_commands(gw: GatewayContext = Depends(signed_gateway)):
    async with tenant_db(gw.tenant_id):
        rows = await gateways_repo.pending_commands_for_delivery(gw.gateway_id)
    return {"commands": [{"id": str(r["id"]), "command": r["command"], "params": _jsonb(r["params"]),
                          "created_at": r["created_at"].isoformat(), "expires_at": r["expires_at"].isoformat()}
                         for r in rows]}


@router.post("/commands/{command_id}/ack")
async def ack_command(command_id: str, body: CommandAck, gw: GatewayContext = Depends(signed_gateway)):
    try:
        UUID(command_id)
    except ValueError:
        raise HTTPException(404, t("gateways.errors.command_not_found"))
    async with tenant_db(gw.tenant_id):
        row = await gateways_repo.ack_command(gw.gateway_id, command_id, body.ok, body.result)
    if not row:
        raise HTTPException(404, t("gateways.errors.command_not_found"))
    return {"id": str(row["id"]), "status": row["status"]}


# ── Zdarzenia ──────────────────────────────────────────────────────────────────

class EdgeEvent(BaseModel):
    event_id: UUID
    seq: int = Field(ge=1)
    kind: Literal["audit", "oversight"] = "audit"
    time: datetime
    agent_id: UUID
    agent_name: Optional[str] = Field(None, max_length=200)
    task_id: Optional[str] = Field(None, max_length=200)
    event_type: str = Field(max_length=50)
    policy_result: str = "allowed"
    policy_id: Optional[str] = Field(None, max_length=100)
    pii_categories: list[str] = Field(default_factory=list, max_length=32)
    pii_count: int = Field(0, ge=0)
    input_hash: Optional[str] = Field(None, max_length=64)
    output_hash: Optional[str] = Field(None, max_length=64)
    model_used: Optional[str] = Field(None, max_length=100)
    latency_ms: Optional[int] = Field(None, ge=0)
    tokens_in: Optional[int] = Field(None, ge=0)
    tokens_out: Optional[int] = Field(None, ge=0)
    cost_eur: Optional[float] = Field(None, ge=0)
    block_reason_code: Optional[str] = Field(None, max_length=64)
    block_reason_params: Optional[dict[str, str]] = None
    data_sensitivity: Optional[str] = None
    provider_id: Optional[UUID] = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    # nadzór (kind=oversight): identyfikator sprawy i TTL — bez treści zapytania
    oversight_id: Optional[UUID] = None
    decision_type: Optional[str] = Field(None, max_length=50)
    ttl_expires_at: Optional[datetime] = None

    @field_validator("event_type")
    @classmethod
    def v_event_type(cls, v):
        if v not in EVENT_TYPES:
            raise ValueError("event_type")
        return v

    @field_validator("policy_result")
    @classmethod
    def v_policy_result(cls, v):
        if v not in POLICY_RESULTS:
            raise ValueError("policy_result")
        return v

    @field_validator("data_sensitivity")
    @classmethod
    def v_sens(cls, v):
        if v is not None and v not in ("public", "internal", "confidential", "privileged"):
            raise ValueError("data_sensitivity")
        return v

    @field_validator("pii_categories")
    @classmethod
    def v_cats(cls, v):
        return [c[:40] for c in v if isinstance(c, str)]

    @field_validator("block_reason_params")
    @classmethod
    def v_params(cls, v):
        if v is None:
            return v
        return {k[:40]: str(val)[:200] for k, val in list(v.items())[:10]}

    @field_validator("metadata")
    @classmethod
    def v_meta(cls, v):
        # Twarda lista pól (D1): odrzucamy wszystko, co nie jest znaną metadaną — także ewentualne
        # próby przesłania treści w dodatkowych polach.
        out = {k: val for k, val in v.items() if k in METADATA_FIELDS}
        if isinstance(out.get("attribution"), dict):
            out["attribution"] = {k: str(val)[:128] for k, val in out["attribution"].items() if k in ATTRIBUTION_FIELDS}
        if "pii_new" in out:
            pn = out["pii_new"] if isinstance(out["pii_new"], dict) else {}
            cats = pn.get("categories") if isinstance(pn.get("categories"), list) else []
            try:
                count = max(0, int(pn.get("count") or 0))
            except (TypeError, ValueError):
                count = 0
            out["pii_new"] = {"count": count, "categories": [str(c)[:40] for c in cats[:20]]}
        if len(str(out)) > 8000:
            raise ValueError("metadata too large")
        return out


class EventsBatch(BaseModel):
    events: list[EdgeEvent] = Field(min_length=1, max_length=EVENTS_MAX_BATCH)


@router.post("/events")
async def post_events(batch: EventsBatch, gw: GatewayContext = Depends(signed_gateway)):
    events = sorted(batch.events, key=lambda e: e.seq)
    audit_rows, oversight_rows, seen = [], [], []
    for e in events:
        meta = {**e.metadata, "gateway_id": gw.gateway_id, "seq": e.seq}
        if e.block_reason_code:
            meta["block_reason_code"] = e.block_reason_code
            meta["block_reason_params"] = e.block_reason_params or {}
        audit_rows.append((
            e.time, str(e.agent_id), e.agent_name, e.task_id, str(e.event_id), e.event_type,
            e.policy_result, e.policy_id, e.pii_categories, e.pii_count,
            e.input_hash, e.output_hash, e.model_used, e.latency_ms,
            e.tokens_in, e.tokens_out, e.cost_eur, e.block_reason_code, meta,
            e.data_sensitivity, str(e.provider_id) if e.provider_id else None,
        ))
        if e.kind == "oversight" and e.oversight_id and e.ttl_expires_at:
            # agent_decision = tylko metadane sprawy (treść zostaje w LGW — podgląd w wariancie A, E4)
            oversight_rows.append((str(e.oversight_id), str(e.agent_id), e.task_id or "", e.decision_type or "llm_call",
                                   t("gateways.oversight_remote_summary", gateway=gw.gateway_id),
                                   e.input_hash, e.ttl_expires_at, e.time, gw.gateway_id))
        else:
            oversight_rows.append(None)
        seen.append((str(e.event_id), e.seq))

    async with tenant_db(gw.tenant_id):
        # audit_log.agent_id nie ma klucza obcego, a RLS pilnuje tylko tenant_id — bramka nie może
        # zapisać audytu na agenta spoza swojej organizacji. Obcy agent = odrzucenie całej partii.
        wanted = {str(e.agent_id) for e in events}
        unknown = wanted - await gateways_repo.known_agent_ids(sorted(wanted))
        if unknown:
            logger.warning("Bramka %s: zdarzenia z nieznanymi agentami (%d) — partia odrzucona", gw.gateway_id, len(unknown))
            raise HTTPException(422, t("gateways.errors.unknown_agents", count=len(unknown)))
        previous = await gateways_repo.last_event_seq(gw.gateway_id)
        imported, skipped = await gateways_repo.import_events(gw.gateway_id, audit_rows, oversight_rows, seen)
        # Luki w sekwencji: oczekujemy previous+1 .. ; każda przerwa = utrata zdarzeń po stronie LGW (alarm).
        gaps = _count_gaps(previous, [s for _, s in seen])
        await gateways_repo.add_event_gaps(gw.gateway_id, gaps)

    _publish_live(gw.tenant_id, events)
    return {"imported": imported, "skipped_duplicates": skipped, "gaps": gaps, "last_seq": max(s for _, s in seen)}


# Limit publikacji zdarzeń live feed (Redis pub/sub); live feed jest pomocniczy
LIVE_PUBLISH_TIMEOUT_S = 3


def _count_gaps(previous: Optional[int], seqs: list[int]) -> int:
    gaps = 0
    expected = (previous or 0) + 1
    for s in seqs:
        if s > expected:
            gaps += 1
        if s >= expected:
            expected = s + 1
    return gaps


async def _publish_quietly(redis, channel: str, payload: str) -> None:
    """Live feed jest pomocniczy: publikacja ma limit czasu, a błąd trafia do logu zamiast w porzucone zadanie."""
    import asyncio
    try:
        await asyncio.wait_for(redis.publish(channel, payload), timeout=LIVE_PUBLISH_TIMEOUT_S)
    except Exception as exc:
        logger.warning("Live feed: nie opublikowano zdarzenia LGW (%s)", type(exc).__name__)


def _publish_live(tenant_id: str, events: list[EdgeEvent]) -> None:
    """Zdarzenia live feed po imporcie — to robiła bramka przez wspólny Redis; z LGW robi to API."""
    redis = dashboard._redis
    if redis is None:
        return
    import asyncio, json
    for e in events:
        channel = {"blocked": "audit:blocked", "llm_error": "audit:error"}.get(e.event_type, "audit:new_call")
        if e.kind == "oversight":
            channel = "oversight:pending"
        payload = json.dumps({"agent_id": str(e.agent_id), "agent_name": e.agent_name, "task_id": e.task_id,
                              "call_id": str(e.event_id), "policy_id": e.policy_id, "model_used": e.model_used,
                              "cost_eur": e.cost_eur, "latency_ms": e.latency_ms, "event_type": e.event_type,
                              "source": "lgw"})
        asyncio.create_task(_publish_quietly(redis, f"tenant:{tenant_id}:{channel}", payload))


# ── Heartbeat ──────────────────────────────────────────────────────────────────

class JournalHead(BaseModel):
    """Kotwica lokalnego dziennika treści (E3.4): numer i skrót głowy łańcucha — bez treści."""
    seq: int = Field(ge=1)
    head: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")


class DiscoveryState(BaseModel):
    """Stan odkrywania (3c) — bez zakresów: identyfikatory subskrypcji zostają u klienta."""
    enabled: bool = False
    scopes: int = Field(0, ge=0, le=1000)
    last_run: Optional[float] = Field(None, ge=0)


class Heartbeat(BaseModel):
    gateway_version: Optional[str] = Field(None, max_length=64)
    bundle_digest: Optional[str] = Field(None, min_length=64, max_length=64)
    outbox_pending: Optional[int] = Field(None, ge=0)
    deployment_kind: Optional[str] = None
    uptime_seconds: Optional[int] = Field(None, ge=0)
    journal_head: Optional[JournalHead] = None
    discovery: Optional[DiscoveryState] = None

    @field_validator("deployment_kind")
    @classmethod
    def v_kind(cls, v):
        if v is not None and v not in ("k8s-helm", "vm-compose", "aca"):
            raise ValueError("deployment_kind")
        return v


@router.post("/heartbeat")
async def heartbeat(body: Heartbeat, gw: GatewayContext = Depends(signed_gateway)):
    async with tenant_db(gw.tenant_id):
        await gateways_repo.touch_heartbeat(gw.gateway_id, body.gateway_version, body.bundle_digest,
                                            body.outbox_pending, body.deployment_kind)
        if body.discovery is not None:
            await discovery_repo.update_gateway_discovery(gw.gateway_id, body.discovery.enabled, body.discovery.scopes,
                                                          body.discovery.last_run)
        try:
            current = (await build_signed_bundle(gateway_id=gw.gateway_id))["digest"]
        except bundle_service.BundleSigningUnavailable:
            current = None
        anchor = None
        if body.journal_head:
            anchor = await gateways_repo.record_journal_anchor(gw.gateway_id, body.journal_head.seq, body.journal_head.head)
            if anchor in ("conflict", "regressed"):
                logger.warning("Bramka %s: kotwica dziennika treści seq %d — %s (dziennik zmieniony lub skrócony?)",
                               gw.gateway_id, body.journal_head.seq, anchor)
        # Budżety (030): agenci w trybie block z wydatkiem >= budżet w bieżącym miesiącu — liczone przez platformę
        # z wszystkich zdarzeń organizacji (bramka hostowana i wszystkie bramki lokalne razem).
        budget_blocked = await budgets_repo.budget_blocked_agent_ids()
    return {"ok": True, "server_time": datetime.now(timezone.utc).isoformat(),
            "bundle_current": current is not None and body.bundle_digest == current,
            "log_level": gw.log_level, "journal_anchor": anchor, "budget_blocked": budget_blocked}


@router.get("/journal-anchors")
async def journal_anchors(gw: GatewayContext = Depends(signed_gateway), after_seq: int = 0, limit: int = 500):
    """Kotwice tej bramki do `govai-lgw verify-journal` — bramka porównuje je z lokalnym łańcuchem."""
    async with tenant_db(gw.tenant_id):
        rows = await gateways_repo.list_journal_anchors(gw.gateway_id, max(0, after_seq), min(max(1, limit), 2000))
    return {"anchors": [{"seq": r["seq"], "head": r["head"], "received_at": r["received_at"].isoformat()} for r in rows]}


# ── Rotacja kluczy bramki (E3.2, `govai-lgw rotate-identity`) ──────────────────

class RotateKeys(BaseModel):
    signing_pubkey: str = Field(min_length=40, max_length=100)
    encryption_pubkey: str = Field(min_length=40, max_length=100)
    # podpis NOWYM kluczem nad rotation_proof_payload — żądanie samo jest podpisane STARYM
    proof: str = Field(min_length=40, max_length=200)


# ── Odkrywanie zasobów AI (3c) ─────────────────────────────────────────────────

_ARM_ID = r"^/subscriptions/[0-9a-fA-F-]{36}/resourceGroups/[^/]{1,90}/providers/[A-Za-z.]{3,80}/[^?#]{1,400}$"
DISCOVERY_TYPES = {"microsoft.cognitiveservices/accounts", "microsoft.machinelearningservices/workspaces",
                   "microsoft.search/searchservices", "microsoft.botservice/botservices"}


class DiscoveredDeployment(BaseModel):
    name: str = Field(max_length=200)
    model: Optional[str] = Field(None, max_length=200)
    version: Optional[str] = Field(None, max_length=100)
    format: Optional[str] = Field(None, max_length=100)
    sku: Optional[str] = Field(None, max_length=100)
    capacity: Optional[int] = Field(None, ge=0)


class DiscoveredResource(BaseModel):
    """Lista dozwolonych pól (jak w audycie): nic poza metadanymi zasobu nie jest przyjmowane."""
    resource_id: str = Field(pattern=_ARM_ID, max_length=600)
    type: str = Field(max_length=120)
    kind: Optional[str] = Field(None, max_length=100)
    name: str = Field(max_length=260)
    location: Optional[str] = Field(None, max_length=60)
    subscription_id: Optional[str] = Field(None, max_length=60)
    resource_group: Optional[str] = Field(None, max_length=120)
    endpoint: Optional[str] = Field(None, max_length=500)
    public_network_access: Optional[str] = Field(None, max_length=40)
    private_endpoints: int = Field(0, ge=0, le=1000)
    local_auth_enabled: Optional[bool] = None
    created_at: Optional[str] = Field(None, max_length=40)
    tags: dict[str, str] = Field(default_factory=dict)
    deployments: list[DiscoveredDeployment] = Field(default_factory=list, max_length=500)

    @field_validator("type")
    @classmethod
    def v_type(cls, v):
        if v.lower() not in DISCOVERY_TYPES:
            raise ValueError("type")
        return v.lower()

    @field_validator("tags")
    @classmethod
    def v_tags(cls, v):
        if len(v) > 30 or any(len(k) > 64 or len(str(x)) > 256 for k, x in v.items()):
            raise ValueError("tags")
        return v


class DiscoveryError(BaseModel):
    scope: str = Field(max_length=200)
    code: str = Field(max_length=64)


class DiscoveryPart(BaseModel):
    run_id: UUID
    source: Literal["azure"] = "azure"
    part: int = Field(ge=1, le=1000)
    parts: int = Field(ge=1, le=1000)
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    scopes: list[str] = Field(default_factory=list, max_length=200)
    scanned_scopes: list[str] = Field(default_factory=list, max_length=200)
    errors: list[DiscoveryError] = Field(default_factory=list, max_length=200)
    resources_total: int = Field(0, ge=0)
    resources: list[DiscoveredResource] = Field(default_factory=list, max_length=discovery_service.MAX_RESOURCES_PER_PART)


@router.post("/discovery")
async def post_discovery(body: DiscoveryPart, gw: GatewayContext = Depends(signed_gateway)):
    """Część wyniku skanu (bramka ≥ 0.5.0). Organizacja wynika z bramki — zasoby trafiają tylko do niej (RLS)."""
    part = body.model_dump()   # daty jako datetime (asyncpg), zasoby i błędy jako dict (JSONB bez json.dumps)
    part["run_id"] = str(part["run_id"])
    async with tenant_db(gw.tenant_id):
        try:
            result = await discovery_service.ingest_part(gw.gateway_id, part)
        except PermissionError:
            raise HTTPException(409, t("discovery.errors.run_conflict"))
    return result


@router.post("/rotate-key")
async def rotate_key(body: RotateKeys, gw: GatewayContext = Depends(signed_gateway)):
    """Bramka podmienia swoje klucze publiczne: żądanie podpisane dotychczasowym kluczem (zależność
    signed_gateway) + dowód posiadania nowego. Stary klucz przestaje działać natychmiast."""
    async with platform_db():
        old = await gateways_repo.gateway_auth_record(gw.gateway_id)
    proof_payload = edge_auth.rotation_proof_payload(gw.gateway_id, old["signing_pubkey"])
    if not edge_auth.verify_signature(body.signing_pubkey, proof_payload, body.proof):
        _reject(f"zły dowód rotacji (bramka {gw.gateway_id})")
    async with tenant_db(gw.tenant_id):
        row = await gateways_repo.rotate_gateway_keys(gw.gateway_id, body.signing_pubkey, body.encryption_pubkey)
    if not row:
        _reject(f"rotacja: bramka {gw.gateway_id} nieaktywna")
    logger.info("Bramka %s (%s): rotacja kluczy", row["name"], gw.gateway_id)
    return {"ok": True, "rotated_at": row["updated_at"].isoformat()}


def _jsonb(v):
    if isinstance(v, str):
        import json
        try:
            return json.loads(v)
        except ValueError:
            return {}
    return v or {}
