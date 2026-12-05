"""
Lokalny dziennik treści Local Gateway (projekt §7, D11; plan E3.4). Treść wywołań (oryginalne wiadomości,
wiadomości przekazane modelowi, odpowiedź) zostaje w sieci klienta: SQLite (WAL) na wolumenie danych,
każdy wpis zaszyfrowany AES-256-GCM kluczem klienta (GOVAI_LGW_JOURNAL_KEY albo plik journal.key 0600).

Integralność bez ujawniania treści: wpisy tworzą łańcuch skrótów
    h_n = SHA-256("govai-journal-v1" ‖ h_{n-1} ‖ seq ‖ call_id ‖ czas ‖ SHA-256(nonce ‖ szyfrogram)),
liczony po szyfrogramie — weryfikacja nie wymaga klucza. Bramka wysyła do platformy w heartbeacie tylko
„kotwicę” (seq, h_n); `govai-lgw verify-journal` przelicza łańcuch i porównuje z kotwicami platformy, więc
podmiana, usunięcie lub dopisanie wpisu wstecz jest wykrywalne. Retencja (dni) ustala klient — po usunięciu
starych wpisów łańcuch zaczyna się od zapamiętanej podstawy (base_seq, base_hash); kotwice starsze niż
podstawa są poza retencją.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

logger = logging.getLogger(__name__)

GENESIS_HASH = "0" * 64
_DOMAIN = b"govai-journal-v1"


def entry_hash(prev_hash: str, seq: int, call_id: str, ts: float, nonce: bytes, ciphertext: bytes) -> str:
    inner = hashlib.sha256(nonce + ciphertext).hexdigest()
    return hashlib.sha256(b"\n".join([_DOMAIN, prev_hash.encode(), str(seq).encode(), call_id.encode(),
                                       f"{ts:.6f}".encode(), inner.encode()])).hexdigest()


def load_key(key_path: Path) -> tuple[bytes, str]:
    """Klucz szyfrowania dziennika: GOVAI_LGW_JOURNAL_KEY (32 bajty hex, np. z sejfu klienta) albo plik
    na wolumenie (generowany przy pierwszym użyciu, 0600). Zwraca (klucz, źródło)."""
    env = os.environ.get("GOVAI_LGW_JOURNAL_KEY", "").strip()
    if env:
        key = bytes.fromhex(env)
        if len(key) != 32:
            raise ValueError("GOVAI_LGW_JOURNAL_KEY musi mieć 32 bajty (64 znaki hex)")
        return key, "env"
    if key_path.exists():
        return bytes.fromhex(key_path.read_text(encoding="utf-8").strip()), "file"
    key = secrets.token_bytes(32)
    key_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = key_path.with_suffix(".tmp")
    tmp.write_text(key.hex(), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, key_path)
    logger.warning("Dziennik treści: wygenerowano klucz szyfrowania %s — zabezpiecz jego kopię; bez niego treść "
                   "dziennika jest nieodczytywalna", key_path)
    return key, "file"


class Journal:
    def __init__(self, path: Path, key: bytes, retention_days: Callable[[], int], max_bytes: int = 10 * 1024 ** 3):
        self.path, self._aead, self.retention_days, self.max_bytes = path, AESGCM(key), retention_days, max_bytes
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS entries (
                   seq INTEGER PRIMARY KEY,
                   call_id TEXT NOT NULL UNIQUE,
                   kind TEXT NOT NULL,
                   agent_id TEXT,
                   ref TEXT,                         -- np. oversight_id
                   time REAL NOT NULL,
                   nonce BLOB NOT NULL,
                   ciphertext BLOB NOT NULL,
                   prev_hash TEXT NOT NULL,
                   entry_hash TEXT NOT NULL
               )""")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_entries_ref ON entries (ref)")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_entries_time ON entries (time)")
        self._conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
        for k, v in (("base_seq", "0"), ("base_hash", GENESIS_HASH), ("head_seq", "0"), ("head_hash", GENESIS_HASH)):
            self._conn.execute("INSERT OR IGNORE INTO meta (key, value) VALUES (?, ?)", (k, v))
        self._appends_since_prune = 0
        self._last_prune = time.time()   # retencja: co 200 wpisów albo co godzinę (pierwsze po godzinie od startu)

    # ── meta ──────────────────────────────────────────────────────────────────

    def _meta(self, key: str) -> str:
        return self._conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()[0]

    def head(self) -> tuple[int, str]:
        with self._lock:
            return int(self._meta("head_seq")), self._meta("head_hash")

    def base(self) -> tuple[int, str]:
        with self._lock:
            return int(self._meta("base_seq")), self._meta("base_hash")

    def count(self) -> int:
        with self._lock:
            return int(self._conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0])

    def size_bytes(self) -> int:
        total = 0
        for p in (self.path, self.path.with_name(self.path.name + "-wal")):
            try:
                total += p.stat().st_size
            except OSError:
                pass
        return total

    # ── zapis / odczyt ─────────────────────────────────────────────────────────

    def append(self, call_id: str, kind: str, record: dict[str, Any], agent_id: Optional[str] = None,
               ref: Optional[str] = None, ts: Optional[float] = None) -> tuple[int, str]:
        """Dopisuje zaszyfrowany wpis na koniec łańcucha; idempotentne po call_id. Zwraca (seq, hash)."""
        ts = ts or time.time()
        plaintext = json.dumps(record, ensure_ascii=False, default=str).encode("utf-8")
        nonce = secrets.token_bytes(12)
        ciphertext = self._aead.encrypt(nonce, plaintext, call_id.encode())
        with self._lock:
            row = self._conn.execute("SELECT seq, entry_hash FROM entries WHERE call_id = ?", (call_id,)).fetchone()
            if row:
                return int(row[0]), row[1]
            head_seq, head_hash = int(self._meta("head_seq")), self._meta("head_hash")
            seq = head_seq + 1
            h = entry_hash(head_hash, seq, call_id, ts, nonce, ciphertext)
            self._conn.execute("BEGIN")
            try:
                self._conn.execute(
                    "INSERT INTO entries (seq, call_id, kind, agent_id, ref, time, nonce, ciphertext, prev_hash, entry_hash) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (seq, call_id, kind, agent_id, ref, ts, nonce, ciphertext, head_hash, h))
                self._conn.execute("UPDATE meta SET value = ? WHERE key = 'head_seq'", (str(seq),))
                self._conn.execute("UPDATE meta SET value = ? WHERE key = 'head_hash'", (h,))
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
            self._appends_since_prune += 1
        if self._appends_since_prune >= 200 or time.time() - self._last_prune > 3600:
            self.prune()
        return seq, h

    def _decrypt(self, row) -> dict[str, Any]:
        seq, call_id, kind, agent_id, ref, ts, nonce, ciphertext = row
        data = json.loads(self._aead.decrypt(nonce, ciphertext, call_id.encode()))
        return {"seq": seq, "call_id": call_id, "kind": kind, "agent_id": agent_id, "ref": ref, "time": ts, **data}

    def read(self, call_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT seq, call_id, kind, agent_id, ref, time, nonce, ciphertext FROM entries WHERE call_id = ?",
                (call_id,)).fetchone()
        return self._decrypt(row) if row else None

    def find_by_ref(self, ref: str, kind: Optional[str] = None) -> Optional[dict[str, Any]]:
        """Np. treść sprawy nadzoru po oversight_id (podgląd w sieci klienta — E4.1); kind zawęża rodzaj wpisu
        (oversight = treść sprawy, decision = decyzja recenzenta z platformy)."""
        with self._lock:
            if kind:
                row = self._conn.execute(
                    "SELECT seq, call_id, kind, agent_id, ref, time, nonce, ciphertext FROM entries WHERE ref = ? AND kind = ? "
                    "ORDER BY seq DESC LIMIT 1", (ref, kind)).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT seq, call_id, kind, agent_id, ref, time, nonce, ciphertext FROM entries WHERE ref = ? "
                    "ORDER BY seq DESC LIMIT 1", (ref,)).fetchone()
        return self._decrypt(row) if row else None

    def find_by_ref_kind(self, ref: str, kind: str) -> Optional[dict[str, Any]]:
        return self.find_by_ref(ref, kind)

    # ── retencja ───────────────────────────────────────────────────────────────

    def prune(self, now: Optional[float] = None) -> int:
        """Usuwa wpisy starsze niż retencja i przesuwa podstawę łańcucha na ostatni usunięty wpis
        (jego skrót zostaje — kotwice od tej podstawy pozostają weryfikowalne)."""
        days = max(1, int(self.retention_days()))
        cutoff = (now or time.time()) - days * 86400
        with self._lock:
            self._last_prune, self._appends_since_prune = time.time(), 0
            last = self._conn.execute(
                "SELECT seq, entry_hash FROM entries WHERE time < ? ORDER BY seq DESC LIMIT 1", (cutoff,)).fetchone()
            if not last:
                return 0
            self._conn.execute("BEGIN")
            try:
                cur = self._conn.execute("DELETE FROM entries WHERE seq <= ?", (int(last[0]),))
                self._conn.execute("UPDATE meta SET value = ? WHERE key = 'base_seq'", (str(last[0]),))
                self._conn.execute("UPDATE meta SET value = ? WHERE key = 'base_hash'", (last[1],))
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
        if cur.rowcount:
            logger.info("Dziennik treści: usunięto %d wpisów starszych niż %d dni (podstawa łańcucha: seq %s)",
                        cur.rowcount, days, last[0])
        return cur.rowcount

    # ── weryfikacja ────────────────────────────────────────────────────────────

    def verify(self, anchors: Optional[list[dict[str, Any]]] = None) -> dict[str, Any]:
        """Przelicza łańcuch od podstawy i porównuje z głową oraz (opcjonalnie) kotwicami platformy
        [{seq, head}]. Bez klucza — po szyfrogramach. Zwraca raport bez treści."""
        errors: list[str] = []
        with self._lock:
            base_seq, prev = int(self._meta("base_seq")), self._meta("base_hash")
            head_seq, head_hash = int(self._meta("head_seq")), self._meta("head_hash")
            rows = self._conn.execute(
                "SELECT seq, call_id, time, nonce, ciphertext, prev_hash, entry_hash FROM entries ORDER BY seq").fetchall()
        wanted = {int(a["seq"]) for a in (anchors or [])}
        hashes: dict[int, str] = {base_seq: prev}
        expected = base_seq + 1
        for seq, call_id, ts, nonce, ciphertext, prev_hash, h in rows:
            if seq != expected:
                errors.append(f"luka w sekwencji: oczekiwano {expected}, jest {seq}")
                expected = seq
            if prev_hash != prev:
                errors.append(f"wpis {seq}: poprzedni skrót nie zgadza się z łańcuchem")
            if entry_hash(prev, seq, call_id, ts, nonce, ciphertext) != h:
                errors.append(f"wpis {seq}: skrót nie zgadza się z treścią (wpis zmieniony)")
            prev = h
            if seq in wanted:
                hashes[seq] = h
            expected = seq + 1
        if (expected - 1) != head_seq or prev != head_hash:
            errors.append(f"głowa łańcucha ({head_seq}) nie zgadza się z wpisami (ostatni {expected - 1})")
        checked = outside = 0
        for a in anchors or []:
            seq, head = int(a["seq"]), a["head"]
            if seq < base_seq:
                outside += 1
                continue
            if seq > head_seq:
                errors.append(f"kotwica platformy seq {seq} jest dalej niż lokalna głowa {head_seq} — dziennik skrócony?")
                continue
            checked += 1
            if hashes.get(seq) != head:
                errors.append(f"kotwica platformy seq {seq} nie zgadza się z lokalnym łańcuchem")
        return {"ok": not errors, "entries": len(rows), "base_seq": base_seq, "head_seq": head_seq,
                "head_hash": head_hash, "anchors_checked": checked, "anchors_outside_retention": outside,
                "errors": errors}

    def close(self) -> None:
        self._conn.close()
