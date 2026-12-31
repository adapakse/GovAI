"""
Repozytorium integracji (053) — JEDYNE miejsce z SQL dla integration_events, integration_cursors, integration_watch,
webhook_endpoints, webhook_deliveries, siem_connectors, integration_audit oraz odczytów tabel źródłowych zdarzeń.
Wszystko w kontekście organizacji (RLS); lista organizacji z aktywną integracją — w kontekście platformy.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from database import get_pool

# ── Organizacje do obsłużenia (kontekst platformy) ─────────────────────────────────────────────────────────

async def active_tenants():
    return await get_pool().fetch(
        "SELECT id, slug FROM tenants WHERE status = 'active' AND deleted_at IS NULL ORDER BY created_at")


async def has_active_integration() -> bool:
    return bool(await get_pool().fetchval(
        """SELECT EXISTS (SELECT 1 FROM webhook_endpoints WHERE enabled)
               OR EXISTS (SELECT 1 FROM siem_connectors WHERE enabled)"""))


async def try_lock(tenant_id: str) -> bool:
    """Blokada doradcza na czas transakcji: jeden zbieracz zdarzeń organizacji naraz (kilka replik API)."""
    return bool(await get_pool().fetchval(
        "SELECT pg_try_advisory_xact_lock(hashtext('govai.integrations:' || $1))", tenant_id))


async def setting_value(key: str):
    """Wartość ustawienia prosto z bazy (bez pamięci podręcznej): nadpisanie organizacji albo wartość domyślna."""
    return await get_pool().fetchval(
        """SELECT COALESCE((SELECT v.value FROM app_settings_values v WHERE v.key = $1 AND v.tenant_id = current_tenant_id()),
                           (SELECT s.value FROM app_settings s WHERE s.key = $1))""", key)


async def tenant_slug() -> Optional[str]:
    return await get_pool().fetchval("SELECT slug FROM tenants WHERE id = current_tenant_id()")


# ── Kursory i stan obserwowany ─────────────────────────────────────────────────────────────────────────────

async def get_cursor(source: str):
    return await get_pool().fetchrow("SELECT last_ts, last_id FROM integration_cursors WHERE source = $1", source)


async def init_cursor(source: str) -> None:
    await get_pool().execute(
        """INSERT INTO integration_cursors (source, last_ts, last_id) VALUES ($1, NOW(), '')
           ON CONFLICT (tenant_id, source) DO NOTHING""", source)


async def set_cursor(source: str, last_ts: datetime, last_id: str) -> None:
    await get_pool().execute(
        """UPDATE integration_cursors SET last_ts = $2, last_id = $3, updated_at = NOW() WHERE source = $1""",
        source, last_ts, last_id)


async def watch_states() -> dict[str, str]:
    rows = await get_pool().fetch("SELECT key, state FROM integration_watch")
    return {r["key"]: r["state"] for r in rows}


async def set_watch(key: str, state: str) -> None:
    await get_pool().execute(
        """INSERT INTO integration_watch (key, state) VALUES ($1, $2)
           ON CONFLICT (tenant_id, key) DO UPDATE SET state = EXCLUDED.state, updated_at = NOW()""", key, state)


# ── Źródła zdarzeń (odczyt od kursora; „ts < NOW() - 3 s” chroni przed wierszami z niezatwierdzonych transakcji) ─

_LAG = "NOW() - interval '3 seconds'"


async def src_audit(ts: datetime, last_id: str, limit: int):
    return await get_pool().fetch(
        f"""SELECT a.time AS ts, a.id::text AS rid, a.agent_id, a.agent_name, a.call_id, a.task_id, a.event_type,
                   a.policy_result::text AS policy_result, a.pii_categories, a.pii_count, a.model_used, a.provider_id,
                   a.data_sensitivity::text AS data_sensitivity, a.latency_ms,
                   a.metadata ->> 'block_reason_code' AS block_code
              FROM audit_log a
             WHERE (a.time, a.id::text) > ($1, $2) AND a.time < {_LAG}
               AND (a.policy_result = 'blocked'
                    OR a.event_type IN ('blocked', 'budget_exceeded', 'model_not_allowed', 'no_eligible_provider',
                                        'agent_not_approved', 'tool_not_allowed', 'tool_call_not_allowed')
                    OR COALESCE(a.pii_count, 0) > 0)
             ORDER BY a.time, a.id::text LIMIT $3""", ts, last_id, limit)


async def src_oversight_created(ts: datetime, last_id: str, limit: int):
    return await get_pool().fetch(
        f"""SELECT o.created_at AS ts, o.id::text AS rid, o.agent_id, a.name AS agent_name, o.task_id, o.decision_type,
                   o.confidence, o.ttl_expires_at
              FROM oversight_queue o LEFT JOIN agents a ON a.id = o.agent_id
             WHERE (o.created_at, o.id::text) > ($1, $2) AND o.created_at < {_LAG}
             ORDER BY o.created_at, o.id::text LIMIT $3""", ts, last_id, limit)


async def src_oversight_reviewed(ts: datetime, last_id: str, limit: int):
    return await get_pool().fetch(
        f"""SELECT o.reviewed_at AS ts, o.id::text AS rid, o.agent_id, a.name AS agent_name, o.task_id, o.decision_type,
                   o.status::text AS status, o.reviewer_id
              FROM oversight_queue o LEFT JOIN agents a ON a.id = o.agent_id
             WHERE o.reviewed_at IS NOT NULL AND (o.reviewed_at, o.id::text) > ($1, $2) AND o.reviewed_at < {_LAG}
             ORDER BY o.reviewed_at, o.id::text LIMIT $3""", ts, last_id, limit)


async def src_incident_events(ts: datetime, last_id: str, limit: int):
    return await get_pool().fetch(
        f"""SELECT e.created_at AS ts, e.id::text AS rid, e.kind AS event_kind, e.from_status, e.to_status, e.user_id,
                   i.id AS incident_id, i.seq, i.title, i.severity, i.kind, i.status, i.system_id, i.agent_id,
                   i.escalated_to, i.source AS incident_source
              FROM incident_events e JOIN incidents i ON i.id = e.incident_id
             WHERE (e.created_at, e.id::text) > ($1, $2) AND e.created_at < {_LAG}
             ORDER BY e.created_at, e.id::text LIMIT $3""", ts, last_id, limit)


async def src_kri_opened(ts: datetime, last_id: str, limit: int):
    return await get_pool().fetch(
        f"""SELECT b.started_at AS ts, b.id::text AS rid, b.kind, b.level, b.peak_value, b.threshold, b.incident_id,
                   k.id AS kri_id, k.code, k.name, k.category
              FROM kri_breaches b JOIN kris k ON k.id = b.kri_id
             WHERE (b.started_at, b.id::text) > ($1, $2) AND b.started_at < {_LAG}
             ORDER BY b.started_at, b.id::text LIMIT $3""", ts, last_id, limit)


async def src_kri_resolved(ts: datetime, last_id: str, limit: int):
    return await get_pool().fetch(
        f"""SELECT b.ended_at AS ts, b.id::text AS rid, b.kind, b.level, b.peak_value, b.threshold, b.status,
                   k.id AS kri_id, k.code, k.name, k.category
              FROM kri_breaches b JOIN kris k ON k.id = b.kri_id
             WHERE b.ended_at IS NOT NULL AND (b.ended_at, b.id::text) > ($1, $2) AND b.ended_at < {_LAG}
             ORDER BY b.ended_at, b.id::text LIMIT $3""", ts, last_id, limit)


async def src_lifecycle_submitted(ts: datetime, last_id: str, limit: int):
    return await get_pool().fetch(
        f"""SELECT r.created_at AS ts, r.id::text AS rid, r.system_id, s.name AS system_name, r.target_stage, r.status,
                   r.risk_level::text AS risk_level, r.requested_by
              FROM approval_requests r LEFT JOIN ai_systems s ON s.id = r.system_id
             WHERE (r.created_at, r.id::text) > ($1, $2) AND r.created_at < {_LAG}
             ORDER BY r.created_at, r.id::text LIMIT $3""", ts, last_id, limit)


async def src_lifecycle_decided(ts: datetime, last_id: str, limit: int):
    return await get_pool().fetch(
        f"""SELECT r.decided_at AS ts, r.id::text AS rid, r.system_id, s.name AS system_name, r.target_stage, r.status,
                   r.risk_level::text AS risk_level
              FROM approval_requests r LEFT JOIN ai_systems s ON s.id = r.system_id
             WHERE r.decided_at IS NOT NULL AND (r.decided_at, r.id::text) > ($1, $2) AND r.decided_at < {_LAG}
             ORDER BY r.decided_at, r.id::text LIMIT $3""", ts, last_id, limit)


async def src_access_events(ts: datetime, last_id: str, limit: int):
    return await get_pool().fetch(
        f"""SELECT e.created_at AS ts, e.id::text AS rid, e.kind, e.agent_id, a.name AS agent_name, e.api_key_id,
                   e.credential_id, e.actor_id, k.key_prefix
              FROM access_events e LEFT JOIN agents a ON a.id = e.agent_id LEFT JOIN api_keys k ON k.id = e.api_key_id
             WHERE (e.created_at, e.id::text) > ($1, $2) AND e.created_at < {_LAG}
               AND e.kind IN ('key_rotated', 'key_revoked', 'key_suspended', 'credential_revoked',
                              'request_submitted', 'request_approved', 'request_rejected')
             ORDER BY e.created_at, e.id::text LIMIT $3""", ts, last_id, limit)


async def src_tool_policy(ts: datetime, last_id: str, limit: int):
    return await get_pool().fetch(
        f"""SELECT c.decided_at AS ts, c.id::text AS rid, c.agent_id, a.name AS agent_name, c.change, c.decided_by,
                   a.tool_policy_mode
              FROM tool_policy_changes c LEFT JOIN agents a ON a.id = c.agent_id
             WHERE c.status = 'approved' AND c.decided_at IS NOT NULL
               AND (c.decided_at, c.id::text) > ($1, $2) AND c.decided_at < {_LAG}
             ORDER BY c.decided_at, c.id::text LIMIT $3""", ts, last_id, limit)


async def src_rollouts(ts: datetime, last_id: str, limit: int):
    return await get_pool().fetch(
        f"""SELECT r.applied_at AS ts, r.id::text AS rid, r.release_id, c.jurisdiction, c.version, r.systems_total,
                   r.deltas_total
              FROM catalog_release_rollouts r JOIN catalog_releases c ON c.id = r.release_id
             WHERE r.applied_at IS NOT NULL AND (r.applied_at, r.id::text) > ($1, $2) AND r.applied_at < {_LAG}
             ORDER BY r.applied_at, r.id::text LIMIT $3""", ts, last_id, limit)


async def watched_gateways():
    return await get_pool().fetch(
        """SELECT id, name, environment, gateway_version, last_seen_at,
                  EXTRACT(EPOCH FROM (NOW() - last_seen_at))::int AS age_s
             FROM gateways WHERE revoked_at IS NULL AND enrolled_at IS NOT NULL AND last_seen_at IS NOT NULL""")


async def watched_providers():
    return await get_pool().fetch(
        """SELECT id, name, provider_type, is_healthy, last_probe_error FROM providers
            WHERE tenant_id = current_tenant_id() AND active""")


# ── Strumień ───────────────────────────────────────────────────────────────────────────────────────────────

async def insert_event(ev: dict[str, Any]) -> bool:
    row = await get_pool().fetchrow(
        """INSERT INTO integration_events (id, type, severity, occurred_at, source, subject_type, subject_id,
                                           subject_name, actor_type, actor_id, data)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
           ON CONFLICT (tenant_id, id) DO NOTHING RETURNING seq""",
        ev["id"], ev["type"], ev["severity"], ev["occurred_at"], ev["source"], ev["subject_type"], ev["subject_id"],
        ev["subject_name"], ev["actor_type"], ev["actor_id"], ev["data"])
    return row is not None


async def events_after(seq: int, limit: int):
    return await get_pool().fetch(
        """SELECT e.*, t.slug AS tenant_slug FROM integration_events e JOIN tenants t ON t.id = e.tenant_id
            WHERE e.seq > $1 ORDER BY e.seq LIMIT $2""", seq, limit)


async def max_seq() -> int:
    return int(await get_pool().fetchval("SELECT COALESCE(max(seq), 0) FROM integration_events") or 0)


async def prune(days: int) -> None:
    await get_pool().execute(
        f"DELETE FROM integration_events WHERE created_at < NOW() - interval '{int(days)} days'")
    await get_pool().execute(
        f"""DELETE FROM webhook_deliveries WHERE status <> 'pending' AND created_at < NOW() - interval '{int(days)} days'""")


# ── Webhooki ───────────────────────────────────────────────────────────────────────────────────────────────

_EP_COLS = """id, name, url, enabled, event_types, min_severity, secret_last4, previous_secret_expires_at,
              consecutive_failures, disabled_reason, disabled_at, last_success_at, last_failure_at, created_at, updated_at,
              (SELECT count(*) FROM webhook_deliveries d WHERE d.endpoint_id = w.id AND d.status = 'pending') AS pending,
              (SELECT count(*) FROM webhook_deliveries d WHERE d.endpoint_id = w.id AND d.status = 'failed'
                  AND d.created_at > NOW() - interval '24 hours') AS failed_24h"""


async def list_endpoints():
    return await get_pool().fetch(f"SELECT {_EP_COLS} FROM webhook_endpoints w ORDER BY created_at")


async def get_endpoint(endpoint_id: str):
    return await get_pool().fetchrow(f"SELECT {_EP_COLS} FROM webhook_endpoints w WHERE id = $1", endpoint_id)


async def endpoint_secrets(endpoint_id: str):
    return await get_pool().fetchrow(
        """SELECT secret_encrypted, previous_secret_encrypted, previous_secret_expires_at
             FROM webhook_endpoints WHERE id = $1""", endpoint_id)


async def enabled_endpoints():
    return await get_pool().fetch("SELECT id, url, event_types, min_severity FROM webhook_endpoints WHERE enabled")


async def insert_endpoint(name: str, url: str, event_types: list[str], min_severity: str, secret_enc: str,
                          last4: str, created_by: str) -> str:
    return str(await get_pool().fetchval(
        """INSERT INTO webhook_endpoints (name, url, event_types, min_severity, secret_encrypted, secret_last4, created_by)
           VALUES ($1, $2, $3, $4, $5, $6, $7) RETURNING id""",
        name, url, event_types, min_severity, secret_enc, last4, created_by))


async def update_endpoint(endpoint_id: str, fields: dict[str, Any]) -> None:
    sets, params = [], []
    for col, val in fields.items():
        params.append(val)
        sets.append(f"{col} = ${len(params)}")
    if not sets:
        return
    params.append(endpoint_id)
    await get_pool().execute(
        f"UPDATE webhook_endpoints SET {', '.join(sets)}, updated_at = NOW() WHERE id = ${len(params)}", *params)


async def set_endpoint_enabled(endpoint_id: str, enabled: bool, reason: Optional[str]) -> None:
    await get_pool().execute(
        """UPDATE webhook_endpoints
              SET enabled = $2, disabled_reason = CASE WHEN $2 THEN NULL ELSE $3 END,
                  disabled_at = CASE WHEN $2 THEN NULL ELSE NOW() END,
                  consecutive_failures = CASE WHEN $2 THEN 0 ELSE consecutive_failures END, updated_at = NOW()
            WHERE id = $1""", endpoint_id, enabled, reason)


async def rotate_endpoint_secret(endpoint_id: str, new_enc: str, last4: str, overlap_hours: int) -> None:
    await get_pool().execute(
        f"""UPDATE webhook_endpoints
               SET previous_secret_encrypted = secret_encrypted,
                   previous_secret_expires_at = NOW() + interval '{int(overlap_hours)} hours',
                   secret_encrypted = $2, secret_last4 = $3, updated_at = NOW()
             WHERE id = $1""", endpoint_id, new_enc, last4)


async def delete_endpoint(endpoint_id: str) -> bool:
    return (await get_pool().execute("DELETE FROM webhook_endpoints WHERE id = $1", endpoint_id)).endswith("1")


async def insert_delivery(endpoint_id: str, event_id: str, event_type: str, payload: dict[str, Any],
                          is_test: bool = False) -> Optional[str]:
    row = await get_pool().fetchrow(
        """INSERT INTO webhook_deliveries (endpoint_id, event_id, event_type, payload, is_test)
           VALUES ($1, $2, $3, $4, $5) ON CONFLICT (endpoint_id, event_id) DO NOTHING RETURNING id""",
        endpoint_id, event_id, event_type, payload, is_test)
    return str(row["id"]) if row else None


async def claim_due(limit: int, lease_seconds: int):
    """Zajęcie zaległych dostarczeń (kilka replik API: SKIP LOCKED + dzierżawa locked_until)."""
    return await get_pool().fetch(
        f"""UPDATE webhook_deliveries d SET locked_until = NOW() + interval '{int(lease_seconds)} seconds',
                   first_attempt_at = COALESCE(d.first_attempt_at, NOW())
             WHERE d.id IN (
                   SELECT x.id FROM webhook_deliveries x JOIN webhook_endpoints w ON w.id = x.endpoint_id AND w.enabled
                    WHERE x.status = 'pending' AND x.next_attempt_at <= NOW()
                      AND (x.locked_until IS NULL OR x.locked_until < NOW())
                    ORDER BY x.next_attempt_at LIMIT $1 FOR UPDATE OF x SKIP LOCKED)
         RETURNING d.id, d.endpoint_id, d.event_id, d.event_type, d.payload, d.attempts, d.first_attempt_at""", limit)


async def endpoint_for_delivery(endpoint_id: str):
    return await get_pool().fetchrow(
        """SELECT id, name, url, enabled, consecutive_failures, secret_encrypted, previous_secret_encrypted,
                  previous_secret_expires_at
             FROM webhook_endpoints WHERE id = $1""", endpoint_id)


async def finish_delivery(delivery_id: str, *, status: str, attempts: int, next_attempt_at: Optional[datetime],
                          code: Optional[int], error: Optional[str], snippet: Optional[str]) -> None:
    await get_pool().execute(
        """UPDATE webhook_deliveries
              SET status = $2, attempts = $3, next_attempt_at = COALESCE($4, next_attempt_at), locked_until = NULL,
                  last_status_code = $5, last_error = $6, response_snippet = $7,
                  delivered_at = CASE WHEN $2 = 'delivered' THEN NOW() ELSE delivered_at END
            WHERE id = $1""", delivery_id, status, attempts, next_attempt_at, code, error, snippet)


async def endpoint_result(endpoint_id: str, ok: bool) -> int:
    """Wynik dostarczenia dla odbiorcy; zwraca liczbę kolejnych porażek po aktualizacji."""
    if ok:
        await get_pool().execute(
            """UPDATE webhook_endpoints SET consecutive_failures = 0, last_success_at = NOW() WHERE id = $1""",
            endpoint_id)
        return 0
    return int(await get_pool().fetchval(
        """UPDATE webhook_endpoints SET consecutive_failures = consecutive_failures + 1, last_failure_at = NOW()
            WHERE id = $1 RETURNING consecutive_failures""", endpoint_id) or 0)


async def list_deliveries(endpoint_id: str, limit: int):
    return await get_pool().fetch(
        """SELECT id, event_id, event_type, status, attempts, next_attempt_at, first_attempt_at, delivered_at,
                  last_status_code, last_error, response_snippet, is_test, created_at
             FROM webhook_deliveries WHERE endpoint_id = $1 ORDER BY created_at DESC LIMIT $2""", endpoint_id, limit)


async def retry_delivery(endpoint_id: str, delivery_id: str) -> bool:
    return (await get_pool().execute(
        """UPDATE webhook_deliveries SET status = 'pending', next_attempt_at = NOW(), locked_until = NULL,
                  first_attempt_at = NULL
            WHERE id = $1 AND endpoint_id = $2 AND status IN ('failed', 'pending', 'cancelled')""",
        delivery_id, endpoint_id)).endswith("1")


async def delivery_stats():
    return await get_pool().fetchrow(
        """SELECT (SELECT count(*) FROM webhook_endpoints) AS webhooks_total,
                  (SELECT count(*) FROM webhook_endpoints WHERE NOT enabled) AS webhooks_disabled,
                  (SELECT count(*) FROM webhook_deliveries WHERE status = 'pending') AS pending,
                  (SELECT count(*) FROM webhook_deliveries WHERE status = 'failed'
                      AND created_at > NOW() - interval '24 hours') AS failed_24h,
                  (SELECT count(*) FROM webhook_deliveries WHERE status = 'delivered'
                      AND delivered_at > NOW() - interval '24 hours') AS delivered_24h""")


# ── Konektory SIEM ─────────────────────────────────────────────────────────────────────────────────────────

_SIEM_COLS = """id, kind, enabled, config, secret_last4, event_types, min_severity, cursor_seq, last_success_at,
                last_error, last_error_at, consecutive_failures, sent_total, created_at, updated_at"""


async def get_connector(kind: str):
    return await get_pool().fetchrow(f"SELECT {_SIEM_COLS} FROM siem_connectors WHERE kind = $1", kind)


async def connector_secret(kind: str) -> Optional[str]:
    return await get_pool().fetchval("SELECT secret_encrypted FROM siem_connectors WHERE kind = $1", kind)


async def upsert_connector(kind: str, enabled: bool, config: dict[str, Any], secret_enc: Optional[str],
                           last4: Optional[str], event_types: Optional[list[str]], min_severity: str,
                           created_by: str, start_seq: int) -> str:
    return str(await get_pool().fetchval(
        """INSERT INTO siem_connectors (kind, enabled, config, secret_encrypted, secret_last4, event_types, min_severity,
                                        created_by, cursor_seq)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
           ON CONFLICT (tenant_id, kind) DO UPDATE
              SET enabled = EXCLUDED.enabled, config = EXCLUDED.config,
                  secret_encrypted = COALESCE(EXCLUDED.secret_encrypted, siem_connectors.secret_encrypted),
                  secret_last4 = COALESCE(EXCLUDED.secret_last4, siem_connectors.secret_last4),
                  event_types = EXCLUDED.event_types, min_severity = EXCLUDED.min_severity,
                  consecutive_failures = 0, last_error = NULL, last_error_at = NULL, updated_at = NOW()
           RETURNING id""",
        kind, enabled, config, secret_enc, last4, event_types, min_severity, created_by, start_seq))


async def set_connector_enabled(kind: str, enabled: bool) -> bool:
    return (await get_pool().execute(
        "UPDATE siem_connectors SET enabled = $2, updated_at = NOW() WHERE kind = $1", kind, enabled)).endswith("1")


async def enabled_connectors():
    return await get_pool().fetch(f"SELECT {_SIEM_COLS} FROM siem_connectors WHERE enabled")


async def connector_success(connector_id: str, cursor_seq: int, sent: int) -> None:
    await get_pool().execute(
        """UPDATE siem_connectors SET cursor_seq = GREATEST(cursor_seq, $2), sent_total = sent_total + $3,
                  last_success_at = NOW(), consecutive_failures = 0, last_error = NULL
            WHERE id = $1""", connector_id, cursor_seq, sent)


async def connector_failure(connector_id: str, error: str) -> None:
    await get_pool().execute(
        """UPDATE siem_connectors SET consecutive_failures = consecutive_failures + 1, last_error = $2,
                  last_error_at = NOW() WHERE id = $1""", connector_id, error[:500])


async def connector_cursor_only(connector_id: str, cursor_seq: int) -> None:
    await get_pool().execute(
        "UPDATE siem_connectors SET cursor_seq = GREATEST(cursor_seq, $2) WHERE id = $1", connector_id, cursor_seq)


# ── Dziennik zmian konfiguracji ────────────────────────────────────────────────────────────────────────────

async def audit(action: str, target_type: str, target_id: Optional[str], detail: dict[str, Any],
                actor_id: Optional[str]) -> None:
    await get_pool().execute(
        """INSERT INTO integration_audit (action, target_type, target_id, detail, actor_id) VALUES ($1, $2, $3, $4, $5)""",
        action, target_type, target_id, detail, actor_id)


async def audit_log(limit: int):
    return await get_pool().fetch(
        """SELECT a.id, a.action, a.target_type, a.target_id, a.detail, a.created_at,
                  COALESCE(u.full_name, u.email) AS actor_name
             FROM integration_audit a LEFT JOIN users u ON u.id = a.actor_id
            ORDER BY a.created_at DESC LIMIT $1""", limit)
