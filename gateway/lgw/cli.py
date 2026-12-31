"""
CLI Local Gateway (`govai-lgw`, plan E3.2). Działa na tym samym wolumenie danych co serwer bramki
(zwykle: `docker compose exec lgw govai-lgw …` / `kubectl exec … -- govai-lgw …`). Nigdy nie wypisuje
treści zapytań ani sekretów — tylko stan, identyfikatory i skróty.

  enroll <token> [--deployment …]   rejestracja w platformie (jednorazowy token z panelu „Bramki”)
  status [--json]                   tożsamość, pakiet, outbox, poświadczenia dostawców (obecność)
  apply <bundle.json>               pakiet awaryjny z pliku (podpisany kluczem platformy)
  export-outbox <plik>              kopia oczekujących zdarzeń (metadane) — bez usuwania z outboxu
  rotate-identity                   nowe klucze bramki; stare przestają działać natychmiast
  diagnostics [--out plik]          zrzut diagnostyczny bez treści (do zgłoszenia do GOVai)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import httpx

from lgw.adapters import azure_identity_enabled, provider_key_env_names
from lgw.bundle_store import BundleRejected, BundleStore
from lgw.connector import GATEWAY_VERSION, Connector
from lgw.identity import Identity
from lgw.journal import Journal
from lgw.outbox import Outbox
from lgw.settings import LgwSettings

DEPLOYMENT_KINDS = ("vm-compose", "k8s-helm", "other")


class CliError(Exception):
    pass


def _store(cfg: LgwSettings) -> BundleStore:
    return BundleStore(cfg.bundle_path, cfg.bundle_prev_path, cfg.platform_key_path)


def _identity(cfg: LgwSettings, create: bool = False) -> Identity:
    ident = Identity.load(cfg.identity_path)
    if ident:
        return ident
    if not create:
        raise CliError(f"brak tożsamości bramki ({cfg.identity_path}) — najpierw: govai-lgw enroll <token>")
    ident = Identity.generate()
    ident.save(cfg.identity_path)
    return ident


def _platform_key(cfg: LgwSettings) -> Optional[dict]:
    if not cfg.platform_key_path.exists():
        return None
    return json.loads(cfg.platform_key_path.read_text(encoding="utf-8"))


# ── enroll ─────────────────────────────────────────────────────────────────────

async def cmd_enroll(cfg: LgwSettings, token: str, deployment: str, force: bool) -> dict:
    ident = _identity(cfg, create=True)
    if ident.enrolled and not force:
        raise CliError(f"bramka już zarejestrowana jako {ident.gateway_id} — ponowna rejestracja wymaga --force "
                       "(i unieważnienia starej bramki w panelu)")
    if ident.enrolled and force:
        # Nowa rejestracja = nowa tożsamość; stara do identity.prev.json, klucz platformy przypinany na nowo.
        ident.save(cfg.identity_path.with_name("identity.prev.json"))
        ident = Identity.generate()
        ident.save(cfg.identity_path)
        if cfg.platform_key_path.exists():
            os.replace(cfg.platform_key_path, cfg.platform_key_path.with_name("platform-key.prev.json"))
    store, outbox = _store(cfg), Outbox(cfg.outbox_path)
    conn = Connector(cfg, ident, store, outbox)
    try:
        data = await conn.enroll(token, deployment)
        got_bundle = await conn.fetch_bundle()
    finally:
        await conn.stop()
        outbox.close()
    b = store.current()
    return {"gateway_id": data["gateway_id"], "tenant_id": data["tenant_id"], "platform": cfg.platform_url,
            "bundle": b.digest[:16] if b else None, "bundle_fetched": got_bundle}


# ── status ─────────────────────────────────────────────────────────────────────

def cmd_status(cfg: LgwSettings) -> dict:
    ident = Identity.load(cfg.identity_path)
    store = _store(cfg)
    b = store.current()
    key = _platform_key(cfg)
    out: dict[str, Any] = {
        "version": GATEWAY_VERSION, "platform": cfg.platform_url, "data_dir": str(cfg.data_dir),
        "identity": None if not ident else {
            "enrolled": ident.enrolled, "gateway_id": ident.gateway_id, "tenant_id": ident.tenant_id,
            "enrolled_at": ident.enrolled_at, "signing_pubkey": ident.signing_pubkey_b64},
        "platform_key": None if not key else {"key_id": key.get("key_id"), "pinned_at": _iso(key.get("pinned_at")),
                                              "next_key_id": (key.get("next") or {}).get("key_id")},
        "bundle": None,
        "outbox": None,
        "providers": [],
        "quarantine_files": _count(cfg.data_dir / "quarantine"),
        "journal": _journal_status(cfg),
    }
    if b:
        p = b.payload
        # Cykl życia (0.2.0): czy organizacja egzekwuje etapy i ilu agentów bramka odrzuci jako niezatwierdzonych
        agents = p.get("agents") or []
        out["lifecycle"] = {
            "enforced": bool((p.get("tenant") or {}).get("lifecycle_enforced")),
            "not_approved_agents": sum(1 for a in agents if a.get("status_source") == "lifecycle"),
            "pilot_agents": sum(1 for a in agents if a.get("lifecycle_stage") == "pilot"),
        }
        out["bundle"] = {
            "digest": b.digest, "issued_at": b.issued_at, "received_at": _iso(b.received_at),
            "age_days": round(b.age_days(), 2), "max_stale_days": b.max_stale_days, "stale": b.is_stale(),
            "stale_behaviour": cfg.stale_behaviour, "gateway_specific": p.get("gateway_id") is not None,
            "tenant_status": (p.get("tenant") or {}).get("status"),
            "agents": len(p.get("agents", [])), "api_keys": len(p.get("api_keys", [])),
            "policies": len(p.get("policies", [])), "providers": len(p.get("providers", [])),
            "previous_kept": cfg.bundle_prev_path.exists(),
        }
        for prov in p.get("providers", []):
            by_id, by_type = provider_key_env_names(prov["id"], prov["provider_type"])
            # jak w adapterze: endpoint z panelu albo lokalny GOVAI_LGW_AZURE_ENDPOINT (dostawca platformy w demo)
            has_endpoint = bool(prov.get("base_url") or os.environ.get("GOVAI_LGW_AZURE_ENDPOINT"))
            managed = prov["provider_type"] == "azure" and azure_identity_enabled() and has_endpoint
            out["providers"].append({
                "name": prov["name"], "type": prov["provider_type"], "models": len(prov.get("model_ids", [])),
                "credential": ("env:" + by_id if os.environ.get(by_id) else "env:" + by_type if os.environ.get(by_type)
                               else "managed-identity" if managed else None),
                "expected_env": by_id,
            })
    if cfg.outbox_path.exists():
        ob = Outbox(cfg.outbox_path)
        try:
            out["outbox"] = {"pending": ob.pending(), "bytes": ob.size_bytes(), "max_bytes": cfg.outbox_max_bytes}
        finally:
            ob.close()
    return out


def _print_status(s: dict) -> None:
    ident, b, ob = s["identity"], s["bundle"], s["outbox"]
    print(f"GOVai Local Gateway {s['version']}  →  {s['platform']}")
    if not ident:
        print("Tożsamość:   brak (serwer utworzy ją przy starcie; rejestracja: govai-lgw enroll <token>)")
    elif not ident["enrolled"]:
        print("Tożsamość:   utworzona, NIEZAREJESTROWANA — govai-lgw enroll <token>")
    else:
        print(f"Tożsamość:   bramka {ident['gateway_id']}  organizacja {ident['tenant_id']}  (od {ident['enrolled_at']})")
    pk = s["platform_key"]
    nxt = f" (rotacja w toku, następny: {pk['next_key_id']})" if pk and pk.get("next_key_id") else ""
    print(f"Klucz platformy: {'przypięty, id ' + pk['key_id'] + nxt if pk else 'BRAK'}")
    if not b:
        print("Pakiet:      BRAK — wywołania odrzucane")
    else:
        flag = "  PRZETERMINOWANY" if b["stale"] else ""
        print(f"Pakiet:      {b['digest'][:16]}…  wydany {b['issued_at'][:19]}, wiek {b['age_days']} dnia "
              f"(limit {b['max_stale_days']}, po limicie: {b['stale_behaviour']}){flag}")
        print(f"             agentów {b['agents']}, kluczy API {b['api_keys']}, polityk {b['policies']}, "
              f"dostawców {b['providers']}, organizacja: {b['tenant_status']}")
    for p in s["providers"]:
        cred = p["credential"] or f"BRAK poświadczenia (oczekiwane {p['expected_env']}) — dostawca pomijany"
        print(f"  dostawca   {p['name']} [{p['type']}], modeli {p['models']}: {cred}")
    if ob:
        pct = 100 * ob["bytes"] / ob["max_bytes"] if ob["max_bytes"] else 0
        print(f"Outbox:      oczekujących {ob['pending']}, {ob['bytes']} B ({pct:.1f}% limitu)")
    if s["quarantine_files"]:
        print(f"Kwarantanna: {s['quarantine_files']} plików odrzuconych partii — zgłoś do GOVai")
    j = s["journal"]
    if not j["enabled"]:
        print("Dziennik:    WYŁĄCZONY (GOVAI_LGW_JOURNAL=0) — treść wywołań nie jest zapisywana")
    elif j.get("error"):
        print(f"Dziennik:    błąd — {j['error']}")
    else:
        print(f"Dziennik:    wpisów {j['entries']}, głowa seq {j['head_seq']} ({j['head_hash'][:16]}…), podstawa seq {j['base_seq']}, "
              f"{j['bytes']} B, retencja {j['retention_days']} dni, klucz: {j['key_source']}")


def _journal_status(cfg: LgwSettings) -> dict:
    if not cfg.journal_enabled:
        return {"enabled": False}
    try:
        j = _journal(cfg)
    except Exception as exc:
        return {"enabled": True, "error": f"{type(exc).__name__}: {exc}"[:200]}
    try:
        head_seq, head_hash = j.head()
        base_seq, _ = j.base()
        return {"enabled": True, "entries": j.count(), "head_seq": head_seq, "head_hash": head_hash, "base_seq": base_seq,
                "bytes": j.size_bytes(), "retention_days": j.retention_days(), "key_source": _key_source(cfg)}
    finally:
        j.close()


def _key_source(cfg: LgwSettings) -> str:
    return "env" if os.environ.get("GOVAI_LGW_JOURNAL_KEY") else "plik"


def _journal(cfg: LgwSettings) -> Journal:
    from lgw.boot import open_journal
    return open_journal(cfg)


# ── verify-journal ─────────────────────────────────────────────────────────────

async def cmd_verify_journal(cfg: LgwSettings, offline: bool) -> dict:
    if not cfg.journal_enabled:
        raise CliError("dziennik treści jest wyłączony (GOVAI_LGW_JOURNAL=0)")
    ident = Identity.load(cfg.identity_path)
    anchors: Optional[list[dict]] = None
    source = "lokalnie"
    if not offline and ident and ident.enrolled:
        store, outbox = _store(cfg), Outbox(cfg.outbox_path)
        conn = Connector(cfg, ident, store, outbox)
        try:
            anchors = await conn.fetch_anchors(0)
            source = f"platforma ({len(anchors)} kotwic)"
        except Exception as exc:
            source = f"lokalnie — kotwice niedostępne: {type(exc).__name__}"
        finally:
            await conn.stop()
            outbox.close()
    j = _journal(cfg)
    try:
        report = j.verify(anchors)
    finally:
        j.close()
    report["anchors_source"] = source
    return report


# ── apply ──────────────────────────────────────────────────────────────────────

def cmd_apply(cfg: LgwSettings, path: Path) -> dict:
    ident = _identity(cfg)
    try:
        bundle = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise CliError(f"nie można odczytać {path}: {exc.strerror}")
    except json.JSONDecodeError as exc:
        raise CliError(f"{path}: to nie jest poprawny JSON ({exc.msg})")
    if not isinstance(bundle, dict):
        raise CliError(f"{path}: to nie jest pakiet konfiguracji")
    if "bundle" in bundle and "payload" not in bundle:   # format bundle.json z dysku (opakowany)
        bundle = bundle["bundle"]
    if not {"payload", "digest", "signature"} <= set(bundle):
        raise CliError(f"{path}: brak pól pakietu (payload, digest, signature)")
    store = _store(cfg)
    before = store.current()
    try:
        loaded = store.accept(bundle, ident.tenant_id, ident.gateway_id)
    except BundleRejected as exc:
        raise CliError(f"pakiet odrzucony: {exc}")
    return {"digest": loaded.digest, "changed": not before or before.digest != loaded.digest,
            "agents": len(loaded.payload.get("agents", [])), "emergency": loaded.payload.get("gateway_id") is None}


# ── export-outbox ──────────────────────────────────────────────────────────────

def cmd_export_outbox(cfg: LgwSettings, out: Path) -> dict:
    ident = Identity.load(cfg.identity_path)
    if not cfg.outbox_path.exists():
        raise CliError("brak outboxu")
    ob = Outbox(cfg.outbox_path)
    try:
        events = ob.peek(10 ** 7)
    finally:
        ob.close()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"gateway_id": ident.gateway_id if ident else None, "exported_at": _iso(time.time()),
                               "count": len(events), "events": events}, ensure_ascii=False), encoding="utf-8")
    os.chmod(out, 0o600)
    return {"file": str(out), "count": len(events)}


# ── rotate-identity ────────────────────────────────────────────────────────────

async def cmd_rotate(cfg: LgwSettings) -> dict:
    ident = _identity(cfg)
    if not ident.enrolled:
        raise CliError("bramka niezarejestrowana — rotacja nie ma czego podmieniać")
    old_pub = ident.signing_pubkey_b64
    store, outbox = _store(cfg), Outbox(cfg.outbox_path)
    conn = Connector(cfg, ident, store, outbox)
    try:
        await conn.rotate_identity(Identity.generate())
    finally:
        await conn.stop()
        outbox.close()
    return {"gateway_id": ident.gateway_id, "old_signing_pubkey": old_pub, "new_signing_pubkey": ident.signing_pubkey_b64}


# ── discover (3c) ──────────────────────────────────────────────────────────────

async def cmd_discover(cfg: LgwSettings, dry_run: bool, scopes: Optional[str]) -> dict:
    """Skan zasobów AI w Azure klienta. --dry-run: wynik tylko lokalnie (klient widzi, co wyszłoby do platformy)."""
    from lgw import discovery
    raw = scopes if scopes is not None else cfg.discovery_scopes
    try:
        parsed = discovery.parse_scopes(raw)
    except ValueError as exc:
        raise CliError(str(exc))
    if not parsed:
        raise CliError("brak zakresów — ustaw GOVAI_LGW_DISCOVERY_SCOPES albo podaj --scopes")
    scanner = discovery.AzureResourceGraphScanner(parsed)
    if dry_run:
        result = await scanner.scan()
        return {"dry_run": True, "parts": discovery.to_parts(result)}
    ident = _identity(cfg)
    if not ident.enrolled:
        raise CliError("bramka niezarejestrowana — użyj --dry-run albo najpierw enroll")
    store, outbox = _store(cfg), Outbox(cfg.outbox_path)
    conn = Connector(cfg, ident, store, outbox)
    try:
        return dict(await conn.run_discovery(scanner), dry_run=False)
    finally:
        await conn.stop()
        outbox.close()


# ── diagnostics ────────────────────────────────────────────────────────────────

async def cmd_diagnostics(cfg: LgwSettings) -> dict:
    status = cmd_status(cfg)
    diag: dict[str, Any] = {
        "generated_at": _iso(time.time()), "python": platform.python_version(), "os": platform.platform(),
        "settings": {"bundle_poll_seconds": cfg.bundle_poll_seconds, "events_flush_seconds": cfg.events_flush_seconds,
                     "events_batch_size": cfg.events_batch_size, "heartbeat_seconds": cfg.heartbeat_seconds,
                     "stale_behaviour": cfg.stale_behaviour, "outbox_max_bytes": cfg.outbox_max_bytes,
                     "allowed_providers_file": str(cfg.allowed_providers_file),
                     "allowed_providers_present": cfg.allowed_providers_file.exists()},
        "status": status, "disk": None, "platform_reachable": None, "server_health": None,
    }
    try:
        du = shutil.disk_usage(cfg.data_dir)
        diag["disk"] = {"free_bytes": du.free, "total_bytes": du.total}
    except OSError:
        pass
    async with httpx.AsyncClient(timeout=10.0) as client:
        t0 = time.monotonic()
        try:
            r = await client.get(cfg.platform_url + "/edge/v1/bundle-key")
            diag["platform_reachable"] = {"http": r.status_code, "latency_ms": int((time.monotonic() - t0) * 1000),
                                          "key_id": r.json().get("key_id") if r.status_code == 200 else None}
        except Exception as exc:
            diag["platform_reachable"] = {"error": f"{type(exc).__name__}: {exc}"[:200]}
        try:
            r = await client.get("http://127.0.0.1:8001/health")
            diag["server_health"] = r.json()
        except Exception as exc:
            diag["server_health"] = {"error": type(exc).__name__}
    return diag


# ── pomocnicze ─────────────────────────────────────────────────────────────────

def _iso(ts: Optional[float]) -> Optional[str]:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat() if ts else None


def _count(d: Path) -> int:
    return sum(1 for _ in d.glob("*.json")) if d.exists() else 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="govai-lgw", description="GOVai Local Gateway — narzędzie administracyjne")
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("enroll", help="rejestracja bramki w platformie")
    e.add_argument("token")
    e.add_argument("--deployment", choices=DEPLOYMENT_KINDS, default="vm-compose")
    e.add_argument("--force", action="store_true", help="nowa tożsamość mimo istniejącej rejestracji")
    s = sub.add_parser("status", help="stan bramki")
    s.add_argument("--json", action="store_true")
    a = sub.add_parser("apply", help="pakiet awaryjny z pliku")
    a.add_argument("file", type=Path)
    x = sub.add_parser("export-outbox", help="kopia oczekujących zdarzeń do pliku")
    x.add_argument("file", type=Path)
    sub.add_parser("rotate-identity", help="rotacja kluczy bramki")
    v = sub.add_parser("verify-journal", help="weryfikacja łańcucha skrótów dziennika treści (z kotwicami platformy)")
    v.add_argument("--offline", action="store_true", help="bez pobierania kotwic z platformy")
    o = sub.add_parser("discover", help="odkrywanie zasobów AI w Azure (tożsamość klienta, do platformy tylko metadane)")
    o.add_argument("--dry-run", action="store_true", help="tylko wypisz wynik, nic nie wysyłaj do platformy")
    o.add_argument("--scopes", help="nadpisanie GOVAI_LGW_DISCOVERY_SCOPES (po przecinku)")
    d = sub.add_parser("diagnostics", help="zrzut diagnostyczny (bez treści)")
    d.add_argument("--out", type=Path)
    return p


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = LgwSettings()
    try:
        if args.cmd == "enroll":
            r = asyncio.run(cmd_enroll(cfg, args.token, args.deployment, args.force))
            print(f"Zarejestrowano bramkę {r['gateway_id']} (organizacja {r['tenant_id']}) w {r['platform']}")
            print(f"Pakiet konfiguracji: {r['bundle'] + '…' if r['bundle'] else 'nie pobrano'}")
            print("Działający serwer bramki podchwyci rejestrację w ciągu kilku sekund.")
        elif args.cmd == "status":
            s = cmd_status(cfg)
            print(json.dumps(s, ensure_ascii=False, indent=2)) if args.json else _print_status(s)
        elif args.cmd == "apply":
            r = cmd_apply(cfg, args.file)
            print(f"Pakiet {r['digest'][:16]}… {'zastosowany' if r['changed'] else 'już był aktywny'} "
                  f"({'awaryjny' if r['emergency'] else 'dla tej bramki'}, agentów {r['agents']})")
        elif args.cmd == "export-outbox":
            r = cmd_export_outbox(cfg, args.file)
            print(f"Zapisano {r['count']} zdarzeń (metadane) do {r['file']}; outbox bez zmian")
        elif args.cmd == "rotate-identity":
            r = asyncio.run(cmd_rotate(cfg))
            print(f"Klucze bramki {r['gateway_id']} zrotowane; nowy klucz publiczny: {r['new_signing_pubkey']}")
            print("Działający serwer przeładuje tożsamość przy najbliższym żądaniu do platformy.")
        elif args.cmd == "verify-journal":
            r = asyncio.run(cmd_verify_journal(cfg, args.offline))
            print(f"Dziennik: wpisów {r['entries']}, łańcuch seq {r['base_seq']}→{r['head_seq']}, głowa {r['head_hash'][:16]}…")
            print(f"Kotwice: {r['anchors_source']}; sprawdzone {r['anchors_checked']}, poza retencją {r['anchors_outside_retention']}")
            for e in r["errors"]:
                print(f"  BŁĄD: {e}")
            print("Wynik: " + ("INTEGRALNOŚĆ POTWIERDZONA" if r["ok"] else "NIEZGODNOŚĆ — dziennik mógł zostać zmieniony"))
            return 0 if r["ok"] else 1
        elif args.cmd == "discover":
            r = asyncio.run(cmd_discover(cfg, args.dry_run, args.scopes))
            if r["dry_run"]:
                print(json.dumps(r["parts"], ensure_ascii=False, indent=2))
                print("(dry-run — nic nie wysłano do platformy)", file=sys.stderr)
            else:
                print(f"Odkrywanie: zasobów {r['resources']}, błędów zakresów {r['errors']}, wysłano części {r['sent_parts']}")
        elif args.cmd == "diagnostics":
            r = asyncio.run(cmd_diagnostics(cfg))
            text = json.dumps(r, ensure_ascii=False, indent=2)
            if args.out:
                args.out.write_text(text, encoding="utf-8")
                print(f"Zrzut diagnostyczny: {args.out}")
            else:
                print(text)
        return 0
    except CliError as exc:
        print(f"błąd: {exc}", file=sys.stderr)
        return 2
    except (RuntimeError, PermissionError, httpx.HTTPError) as exc:
        print(f"błąd: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
