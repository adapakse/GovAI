"""
Outbox zdarzeń (projekt §7): trwały bufor metadanych audytu/nadzoru w SQLite (WAL), numerowany
sekwencyjnie; wpisy usuwane dopiero po potwierdzeniu importu przez platformę. Treść zapytań i
odpowiedzi nigdy tu nie trafia — zapisujemy wyłącznie pola z listy dozwolonych (ta sama lista co
api/routers/edge.py; platforma i tak odrzuca resztę).
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

AUDIT_FIELDS = {
    "event_id", "seq", "kind", "time", "agent_id", "agent_name", "task_id", "event_type", "policy_result",
    "policy_id", "pii_categories", "pii_count", "input_hash", "output_hash", "model_used", "latency_ms",
    "tokens_in", "tokens_out", "cost_eur", "block_reason_code", "block_reason_params", "data_sensitivity",
    "provider_id", "metadata", "oversight_id", "decision_type", "ttl_expires_at",
}
METADATA_FIELDS = {
    "attribution", "has_images", "pii_mode", "pii_profile", "pii_actions", "pii_shadow", "pii_shadow_would_block",
    "oversight_id", "output_pii", "http_status", "block_reason_code", "block_reason_params",
    "api_dialect", "deployment", "stream", "routed_from_agent", "routed_to_agent", "pii_new",
}


def sanitize_event(event: dict[str, Any]) -> dict[str, Any]:
    """Twarda lista pól — nic poza metadanymi nie wychodzi z sieci klienta."""
    out = {k: v for k, v in event.items() if k in AUDIT_FIELDS}
    meta = event.get("metadata") or {}
    out["metadata"] = {k: v for k, v in meta.items() if k in METADATA_FIELDS}
    return out


class Outbox:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS outbox (
                   seq INTEGER PRIMARY KEY AUTOINCREMENT,
                   event_id TEXT NOT NULL UNIQUE,
                   body TEXT NOT NULL,
                   created_at REAL NOT NULL DEFAULT (unixepoch('subsec'))
               )""")
        self._conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")

    def put(self, event: dict[str, Any]) -> int:
        """Zapisuje zdarzenie (po oczyszczeniu); zwraca seq. Idempotentne po event_id."""
        clean = sanitize_event(event)
        with self._lock:
            # Duplikat sprawdzany przed INSERT: AUTOINCREMENT zużywa numer nawet przy INSERT OR IGNORE,
            # a sekwencja ma być ciągła (platforma liczy luki jako utratę zdarzeń).
            row = self._conn.execute("SELECT seq FROM outbox WHERE event_id = ?", (clean["event_id"],)).fetchone()
            if row:
                return int(row[0])
            cur = self._conn.execute(
                "INSERT INTO outbox (event_id, body) VALUES (?, ?)",
                (clean["event_id"], json.dumps(clean, ensure_ascii=False, default=str)))
            return int(cur.lastrowid)

    def peek(self, limit: int) -> list[dict[str, Any]]:
        """Najstarsze zdarzenia do wysyłki — z seq wstawionym do treści (sekwencja platformy)."""
        with self._lock:
            rows = self._conn.execute("SELECT seq, body FROM outbox ORDER BY seq LIMIT ?", (limit,)).fetchall()
        out = []
        for seq, body in rows:
            ev = json.loads(body)
            ev["seq"] = seq
            out.append(ev)
        return out

    def ack(self, event_ids: list[str]) -> int:
        if not event_ids:
            return 0
        with self._lock:
            placeholders = ",".join("?" * len(event_ids))
            cur = self._conn.execute(f"DELETE FROM outbox WHERE event_id IN ({placeholders})", event_ids)
        return cur.rowcount

    def pending(self) -> int:
        with self._lock:
            return int(self._conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0])

    def size_bytes(self) -> int:
        try:
            return self.path.stat().st_size + (self.path.with_name(self.path.name + "-wal").stat().st_size
                                               if self.path.with_name(self.path.name + "-wal").exists() else 0)
        except OSError:
            return 0

    def get_meta(self, key: str) -> Optional[str]:
        with self._lock:
            row = self._conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))

    def close(self) -> None:
        self._conn.close()
