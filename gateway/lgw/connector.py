"""
Łącznik Local Gateway ↔ platforma (projekt §6, D3): wyłącznie połączenia wychodzące, HTTPS, każde
żądanie podpisane kluczem bramki. Trzy pętle: pakiet (ETag), polecenia, zdarzenia; plus heartbeat.
Błędy łączności nie zatrzymują bramki — działa na ostatnim pakiecie (D4), outbox rośnie.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from typing import Awaitable, Callable, Optional

import httpx

from lgw.bundle_store import BundleRejected, BundleStore
from lgw.identity import Identity
from lgw.journal import Journal
from lgw.outbox import Outbox
from lgw.settings import LgwSettings

logger = logging.getLogger(__name__)

# Wersja wydania wpisywana przy budowie obrazu (release-lgw.yml → ARG LGW_VERSION); lokalnie/dev „0.2.0”.
# 0.2.0: etap cyklu życia systemu AI w pakiecie, odmowa agent_not_approved, klucze pilotażowe (krok 1e).
# 0.5.0: odkrywanie systemów AI w Azure klienta (3c) — skan tożsamością klienta, do platformy tylko metadane.
# 0.5.1: wdrożenia modeli przez ARM (Resource Graph ich nie indeksuje), uwierzytelnianie kluczem domyślnie „włączone”.
GATEWAY_VERSION = os.environ.get("GOVAI_LGW_VERSION", "0.5.1")


class Connector:
    def __init__(self, cfg: LgwSettings, identity: Identity, store: BundleStore, outbox: Outbox,
                 on_bundle: Optional[Callable[[], Awaitable[None]]] = None,
                 on_command: Optional[Callable[[dict], Awaitable[dict]]] = None,
                 journal: Optional[Journal] = None,
                 on_heartbeat: Optional[Callable[[dict], None]] = None):
        self.cfg, self.identity, self.store, self.outbox, self.journal = cfg, identity, store, outbox, journal
        self.on_bundle, self.on_command, self.on_heartbeat = on_bundle, on_command, on_heartbeat
        self._client = httpx.AsyncClient(base_url=cfg.platform_url, timeout=30.0)
        self._tasks: list[asyncio.Task] = []
        self.last_ok: Optional[float] = None
        self.last_error: Optional[str] = None

    # ── żądania podpisane ──────────────────────────────────────────────────────

    def _path(self, suffix: str) -> str:
        # Ścieżka w podpisie = ścieżka widziana przez API (za edge: /api/edge/v1/… → API widzi /edge/v1/…)
        return "/edge/v1" + suffix

    async def _request(self, method: str, suffix: str, body: Optional[dict] = None, headers: Optional[dict] = None,
                       params: Optional[dict] = None):
        raw = json.dumps(body).encode() if body is not None else b""
        h = self.identity.sign_headers(method, self._path(suffix), raw)   # podpis obejmuje ścieżkę bez query
        if body is not None:
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        r = await self._client.request(method, self._path(suffix), content=raw if body is not None else None,
                                       headers=h, params=params)
        if r.status_code == 401:
            raise PermissionError("platforma odrzuciła podpis bramki (unieważniona? zły czas?)")
        return r

    # ── rejestracja ────────────────────────────────────────────────────────────

    async def enroll(self, token: str, deployment_kind: str) -> dict:
        key = await self._client.get("/edge/v1/bundle-key")
        key.raise_for_status()
        k = key.json()
        r = await self._client.post("/edge/v1/enroll", json={
            "token": token, "signing_pubkey": self.identity.signing_pubkey_b64,
            "encryption_pubkey": self.identity.encryption_pubkey_b64,
            "deployment_kind": deployment_kind, "gateway_version": GATEWAY_VERSION})
        if r.status_code != 200:
            raise RuntimeError(f"rejestracja odrzucona ({r.status_code})")
        data = r.json()
        self.identity.gateway_id, self.identity.tenant_id = data["gateway_id"], data["tenant_id"]
        self.identity.enrolled_at = data["enrolled_at"]
        self.identity.save(self.cfg.identity_path)
        self.store.pin_platform_key(k["key_id"], k["public_key"])
        return data

    async def rotate_identity(self, new_identity: Identity) -> None:
        """Rotacja kluczy bramki (CLI `rotate-identity`): żądanie podpisane STARYM kluczem niesie nowe
        klucze publiczne i dowód posiadania nowego klucza. Po sukcesie nowa tożsamość trafia na dysk,
        stara do identity.prev.json (odzyskanie, gdyby zapis się nie powiódł)."""
        new_identity.gateway_id, new_identity.tenant_id = self.identity.gateway_id, self.identity.tenant_id
        new_identity.enrolled_at = self.identity.enrolled_at
        r = await self._request("POST", "/rotate-key", {
            "signing_pubkey": new_identity.signing_pubkey_b64,
            "encryption_pubkey": new_identity.encryption_pubkey_b64,
            "proof": new_identity.sign_rotation_proof(self.identity.signing_pubkey_b64)})
        if r.status_code != 200:
            raise RuntimeError(f"rotacja odrzucona: HTTP {r.status_code}")
        self.identity.save(self.cfg.identity_path.with_name("identity.prev.json"))
        new_identity.save(self.cfg.identity_path)
        self.identity.reload(self.cfg.identity_path)

    # ── pętle ──────────────────────────────────────────────────────────────────

    async def fetch_bundle(self) -> bool:
        cur = self.store.current()
        headers = {"If-None-Match": f'"{cur.digest}"'} if cur else {}
        r = await self._request("GET", "/bundle", headers=headers)
        if r.status_code == 304:
            self._ok(); return False
        if r.status_code != 200:
            raise RuntimeError(f"pakiet: HTTP {r.status_code}")
        try:
            self.store.accept(r.json(), self.identity.tenant_id, self.identity.gateway_id)
        except BundleRejected as exc:
            logger.error("Pakiet odrzucony: %s — zostaję na poprzednim", exc)
            return False
        self._ok()
        if self.on_bundle:
            await self.on_bundle()
        return True

    async def flush_events(self) -> int:
        batch = self.outbox.peek(self.cfg.events_batch_size)
        if not batch:
            return 0
        r = await self._request("POST", "/events", {"events": batch})
        if r.status_code == 422:
            # Platforma odrzuciła partię (np. nieznany agent) — nie blokujemy kolejki w nieskończoność:
            # odkładamy problematyczne zdarzenia do pliku i usuwamy z outboxu.
            self._quarantine(batch, r.text[:500])
            self.outbox.ack([e["event_id"] for e in batch])
            return 0
        if r.status_code != 200:
            raise RuntimeError(f"zdarzenia: HTTP {r.status_code}")
        self.outbox.ack([e["event_id"] for e in batch])
        self._ok()
        res = r.json()
        if res.get("gaps"):
            logger.warning("Platforma zgłasza luki w sekwencji: %s", res["gaps"])
        return int(res.get("imported", 0))

    async def poll_commands(self) -> int:
        r = await self._request("GET", "/commands")
        if r.status_code != 200:
            raise RuntimeError(f"polecenia: HTTP {r.status_code}")
        self._ok()
        n = 0
        for cmd in r.json().get("commands", []):
            result, ok = {}, True
            try:
                if self.on_command:
                    result = await self.on_command(cmd) or {}
            except Exception as exc:
                ok, result = False, {"error": type(exc).__name__}
            await self._request("POST", f"/commands/{cmd['id']}/ack", {"ok": ok, "result": result})
            n += 1
        return n

    async def heartbeat(self) -> dict:
        cur = self.store.current()
        body = {"gateway_version": GATEWAY_VERSION, "bundle_digest": cur.digest if cur else None,
                "outbox_pending": self.outbox.pending(), "discovery": self.discovery_state()}
        if self.journal:
            seq, head = self.journal.head()
            if seq > 0:
                body["journal_head"] = {"seq": seq, "head": head}   # kotwica łańcucha — bez treści
        r = await self._request("POST", "/heartbeat", body)
        if r.status_code != 200:
            raise RuntimeError(f"heartbeat: HTTP {r.status_code}")
        self._ok()
        res = r.json()
        if res.get("journal_anchor") in ("conflict", "regressed"):
            logger.error("Platforma zgłasza niezgodność kotwicy dziennika treści (%s) — lokalny dziennik mógł zostać "
                         "zmieniony; uruchom: govai-lgw verify-journal", res["journal_anchor"])
        if self.on_heartbeat:
            try:
                self.on_heartbeat(res)
            except Exception:
                logger.exception("Obsługa odpowiedzi heartbeatu nie powiodła się")
        return res

    # ── odkrywanie systemów AI (3c) ──────────────────────────────────────────

    def discovery_state(self) -> dict:
        """Stan odkrywania do heartbeatu — bez zakresów (identyfikatory subskrypcji zostają u klienta)."""
        last = self.outbox.get_meta("discovery_last_run")
        return {"enabled": bool(self.cfg.discovery_enabled), "scopes": len([x for x in self.cfg.discovery_scopes.split(",") if x.strip()]),
                "last_run": float(last) if last else None}

    async def run_discovery(self, scanner=None) -> dict:
        """Skan + zapis do kolejki wysyłki + wysyłka. Błędy wysyłki nie gubią wyniku (plik oczekujący)."""
        from lgw import discovery
        if scanner is None:
            scanner = discovery.AzureResourceGraphScanner(discovery.parse_scopes(self.cfg.discovery_scopes))
        result = await scanner.scan()
        parts = discovery.to_parts(result)
        self.cfg.discovery_pending_path.write_text(json.dumps(parts, ensure_ascii=False), encoding="utf-8")
        self.outbox.set_meta("discovery_last_run", str(time.time()))
        sent = await self.flush_discovery()
        return {"resources": result.get("resources") and len(result["resources"]) or 0,
                "errors": len(result.get("errors") or []), "sent_parts": sent}

    async def flush_discovery(self) -> int:
        """Wysyła oczekujące części wyniku odkrywania (POST /edge/v1/discovery); po sukcesie usuwa plik."""
        p = self.cfg.discovery_pending_path
        if not p.exists():
            return 0
        parts = json.loads(p.read_text(encoding="utf-8"))
        for part in parts:
            r = await self._request("POST", "/discovery", part)
            if r.status_code == 422:
                logger.error("Platforma odrzuciła wynik odkrywania (%s) — porzucam przebieg", r.text[:200])
                break
            if r.status_code != 200:
                raise RuntimeError(f"odkrywanie: HTTP {r.status_code}")
        p.unlink(missing_ok=True)
        self._ok()
        return len(parts)

    async def _discovery_tick(self) -> None:
        """Pętla: najpierw dosłanie oczekujących, potem skan według harmonogramu."""
        await self.flush_discovery()
        hours = self.cfg.discovery_interval_hours
        if not self.cfg.discovery_enabled or hours <= 0:
            return
        last = self.outbox.get_meta("discovery_last_run")
        if last is None or time.time() - float(last) >= hours * 3600:
            await self.run_discovery()

    async def fetch_anchors(self, after_seq: int = 0) -> list[dict]:
        r = await self._request("GET", "/journal-anchors", params={"after_seq": after_seq})
        if r.status_code != 200:
            raise RuntimeError(f"kotwice: HTTP {r.status_code}")
        return r.json().get("anchors", [])

    def start(self) -> None:
        self._tasks = [
            asyncio.create_task(self._loop("pakiet", self.fetch_bundle, self.cfg.bundle_poll_seconds)),
            asyncio.create_task(self._loop("zdarzenia", self.flush_events, self.cfg.events_flush_seconds)),
            asyncio.create_task(self._loop("polecenia", self.poll_commands, self.cfg.bundle_poll_seconds)),
            asyncio.create_task(self._loop("heartbeat", self.heartbeat, self.cfg.heartbeat_seconds)),
        ]
        if self.cfg.discovery_enabled or self.cfg.discovery_pending_path.exists():
            self._tasks.append(asyncio.create_task(self._loop("odkrywanie", self._discovery_tick, 600)))

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        await self._client.aclose()

    async def _loop(self, name: str, fn, interval: int) -> None:
        backoff = interval
        while True:
            try:
                await fn()
                backoff = interval
            except PermissionError as exc:
                self.last_error = str(exc)
                # Klucze mógł podmienić `govai-lgw rotate-identity` w osobnym procesie — przeładowanie z dysku.
                if self.identity.reload(self.cfg.identity_path):
                    logger.info("[%s] tożsamość przeładowana z dysku po odrzuceniu podpisu", name)
                    backoff = interval
                else:
                    logger.error("[%s] %s", name, exc)
                    backoff = min(backoff * 2, 3600)
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                logger.warning("[%s] brak łączności z platformą: %s — ponowienie za %ds", name, self.last_error, backoff)
                backoff = min(backoff * 2, 900)
            await asyncio.sleep(backoff)

    def _ok(self) -> None:
        self.last_ok, self.last_error = time.time(), None

    def _quarantine(self, batch: list[dict], reason: str) -> None:
        p = self.cfg.data_dir / "quarantine"
        p.mkdir(parents=True, exist_ok=True)
        f = p / f"{int(time.time())}.json"
        f.write_text(json.dumps({"reason": reason, "events": batch}, ensure_ascii=False), encoding="utf-8")
        logger.error("Platforma odrzuciła partię %d zdarzeń (%s) — zapisano w %s", len(batch), reason[:120], f)
