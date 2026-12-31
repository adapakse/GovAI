"""Złożenie trybu LGW: tożsamość, magazyn pakietu, outbox, adaptery, łącznik. Wywoływane z main.py."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional

import app_settings
import runtime
from lgw import content_page
from lgw.adapters import BundleConfigSource, OutboxEventSink
from lgw.bundle_store import BundleStore
from lgw.connector import GATEWAY_VERSION, Connector
from lgw.identity import Identity
from lgw.journal import Journal, load_key
from lgw.outbox import Outbox
from lgw.settings import settings as cfg

logger = logging.getLogger(__name__)

_connector: Optional[Connector] = None
_watch_task: Optional[asyncio.Task] = None


def build() -> tuple[BundleConfigSource, OutboxEventSink, Connector, Identity]:
    identity = Identity.load(cfg.identity_path) or Identity.generate()
    if not cfg.identity_path.exists():
        identity.save(cfg.identity_path)
        logger.warning("Local Gateway: nowa tożsamość (niezarejestrowana) — uruchom: govai-lgw enroll <token>")
    store = BundleStore(cfg.bundle_path, cfg.bundle_prev_path, cfg.platform_key_path)
    outbox = Outbox(cfg.outbox_path)
    config = BundleConfigSource(store, cfg, identity.tenant_id)
    journal = open_journal(cfg) if cfg.journal_enabled else None
    events = OutboxEventSink(outbox, cfg, journal)
    # Nadzór offline (E4.2): bez łączności z platformą nikt nie podejmie decyzji — agent wymagający nadzoru
    # dostaje 503 zamiast sprawy, która i tak przeterminuje się w kolejce.
    events.platform_reachable = lambda: bool(connector.last_ok) and time.time() - connector.last_ok < max(3 * cfg.heartbeat_seconds, 30)

    async def on_bundle() -> None:
        await app_settings.load()      # parametry z nowego pakietu

    async def on_command(cmd: dict) -> dict:
        name, params = cmd.get("command"), cmd.get("params") or {}
        if name == "reload":
            await connector.fetch_bundle(); await app_settings.load(); return {"reloaded": True}
        if name == "flush":
            return {"flushed": await connector.flush_events(), "pending": outbox.pending()}
        if name == "set_log_level":
            logging.getLogger().setLevel(params.get("level", "INFO")); return {"level": params.get("level")}
        if name == "diagnostics":
            b = store.current()
            return {"version": GATEWAY_VERSION, "bundle": b.digest[:16] if b else None, "bundle_age_days": round(b.age_days(), 2) if b else None,
                    "outbox_pending": outbox.pending(), "outbox_bytes": outbox.size_bytes(),
                    "journal_entries": journal.count() if journal else None,
                    "journal_head_seq": journal.head()[0] if journal else None,
                    "last_ok": connector.last_ok, "last_error": connector.last_error}
        if name == "restart":
            # Proces bezstanowy: zakończenie = restart przez orkiestrator (compose restart: always / K8s)
            import os, signal
            os.kill(os.getpid(), signal.SIGTERM); return {"restarting": True}
        if name == "discovery_scan":
            # Odkrywanie systemów AI (3c): skan na żądanie z panelu — tylko gdy klient włączył odkrywanie
            if not cfg.discovery_enabled:
                return {"ignored": "discovery_disabled"}
            return await connector.run_discovery()
        if name == "oversight_decision":
            # Decyzja recenzenta z Core (E4.2) — do lokalnego dziennika (podgląd i GET /v1/oversight/{id}).
            oid, action = str(params.get("oversight_id") or ""), str(params.get("action") or "")
            if not oid or action not in ("approved", "rejected", "escalated", "expired"):
                return {"ignored": "bad params"}
            if journal:
                journal.append(f"decision:{oid}:{action}", "decision", {"action": action}, ref=oid)
            return {"recorded": action}
        return {"ignored": name}

    connector = Connector(cfg, identity, store, outbox, on_bundle=on_bundle, on_command=on_command, journal=journal,
                          on_heartbeat=lambda res: config.update_budget_state(res.get("budget_blocked")))
    content_page.configure(journal, store, identity, events)
    return config, events, connector, identity


def open_journal(cfg) -> Journal:
    """Dziennik treści; retencja: zmienna klienta → parametr z pakietu (panel) → 90 dni."""
    key, _source = load_key(cfg.journal_key_path)
    return Journal(cfg.journal_path, key,
                   lambda: cfg.journal_retention_days or app_settings.get_int("gateway.journal_retention_days", 90),
                   cfg.journal_max_bytes)


async def start() -> None:
    global _connector, _watch_task
    config, events, connector, identity = build()
    runtime.use(config, events)
    _connector = connector
    if identity.enrolled:
        _start_connector(connector, identity)
    else:
        logger.warning("Local Gateway niezarejestrowana — łącznik nieaktywny; działa tylko pakiet awaryjny z dysku")
        _watch_task = asyncio.create_task(_await_enrollment(connector, identity))


def _start_connector(connector: Connector, identity: Identity) -> None:
    connector.start()
    logger.info("Local Gateway %s (organizacja %s) — łącznik uruchomiony → %s",
                identity.gateway_id, identity.tenant_id, cfg.platform_url)


async def _await_enrollment(connector: Connector, identity: Identity) -> None:
    """`govai-lgw enroll` działa w osobnym procesie i zapisuje tożsamość na dysk — serwer podchwytuje
    ją bez restartu."""
    while True:
        await asyncio.sleep(5)
        identity.reload(cfg.identity_path)
        if identity.enrolled:
            _start_connector(connector, identity)
            return


async def stop() -> None:
    if _watch_task:
        _watch_task.cancel()
    if _connector:
        await _connector.stop()
