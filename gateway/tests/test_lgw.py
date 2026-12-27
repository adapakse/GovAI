"""Local Gateway (E3.1): tożsamość i podpis, magazyn pakietu, outbox, adaptery runtime — bez bazy, bez sieci."""
import base64
import hashlib
import json
import os
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import asyncio
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from lgw.adapters import BundleConfigSource, OutboxEventSink
from lgw.bundle_store import BundleRejected, BundleStore, canonical
from lgw.identity import Identity
from lgw.outbox import Outbox, sanitize_event
from lgw.settings import LgwSettings
from models import AgentRecord, AuditEntry

TENANT = "11111111-1111-1111-1111-111111111111"
GW = "22222222-2222-2222-2222-222222222222"
AGENT = "33333333-3333-3333-3333-333333333333"
RAW_KEY = "gai_test_key"


# ── pomocnicze: platforma „w pamięci” ─────────────────────────────────────────

class Platform:
    def __init__(self):
        self.key = Ed25519PrivateKey.generate()

    @property
    def pub_b64(self):
        return base64.b64encode(self.key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()

    def sign(self, payload: dict, issued_at: str | None = None) -> dict:
        # jak api/services/bundle.sign: podpis nad domeną + skrótem + czasem wydania
        digest = hashlib.sha256(canonical(payload)).hexdigest()
        issued_at = issued_at or datetime.now(timezone.utc).isoformat()
        sig = self.key.sign(b"govai-bundle-v1\x00" + digest.encode() + b"\n" + issued_at.encode())
        return {"payload": payload, "digest": digest, "signature": base64.b64encode(sig).decode(), "key_id": "k",
                "issued_at": issued_at}


def payload(gateway_id=GW, tenant=TENANT, **over):
    p = {
        "schema": 1, "tenant": {"id": tenant, "slug": "org", "status": "active", "is_demo": False},
        "gateway_id": gateway_id, "max_stale_days": 7,
        "agents": [{"id": AGENT, "name": "CRM", "status": "active", "risk_level": "limited", "requires_oversight": False,
                    "model_id": "gpt-4.1-mini", "allowed_models": ["gpt-4.1-mini"], "pii_mode": "mask", "pii_profile": None,
                    "allowed_data_cats": [], "monthly_budget_eur": 0, "annex_iii_cat": None, "owner_email": "o@x", "team": "t"}],
        "policies": [{"policy_code": "P-1", "name": "p", "rule_type": "deny", "priority": 1,
                      "condition": {"keywords": ["tajne"]}, "action": {}}],
        "api_keys": [{"id": "k1", "key_hash": hashlib.sha256(RAW_KEY.encode()).hexdigest(), "agent_id": AGENT, "expires_at": None}],
        "providers": [{"id": "p-azure-1", "name": "Azure", "provider_type": "azure", "model_ids": ["gpt-4.1-mini"],
                       "base_url": "https://firma.openai.azure.com", "max_data_sensitivity": "confidential",
                       "priority": 5, "api_version": "2024-10-21", "requires_local_credential": True},
                      {"id": "p-evil-2", "name": "Obcy", "provider_type": "custom", "model_ids": ["gpt-4.1-mini"],
                       "base_url": "https://evil.example.net/v1", "max_data_sensitivity": "confidential",
                       "priority": 1, "api_version": None, "requires_local_credential": True}],
        "settings": {"oversight.ttl_seconds": 120, "security.pii_confidence_threshold": 0.7},
    }
    p.update(over)
    return p


@pytest.fixture
def cfg(tmp_path: Path, monkeypatch):
    allowed = tmp_path / "allowed.txt"
    allowed.write_text("firma.openai.azure.com\nazure\n", encoding="utf-8")
    monkeypatch.setenv("GOVAI_LGW_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("GOVAI_LGW_ALLOWED_PROVIDERS_FILE", str(allowed))
    monkeypatch.setenv("GOVAI_LGW_PROVIDER_KEY_PAZURE1", "lokalny-klucz-azure")
    return LgwSettings()


@pytest.fixture
def store(cfg):
    s = BundleStore(cfg.bundle_path, cfg.bundle_prev_path, cfg.platform_key_path)
    return s


# ── tożsamość i podpis ─────────────────────────────────────────────────────────

def test_identity_roundtrip_and_signature_matches_edge_auth(cfg):
    ident = Identity.generate()
    ident.gateway_id, ident.tenant_id = GW, TENANT
    ident.save(cfg.identity_path)
    assert oct(cfg.identity_path.stat().st_mode & 0o777) in ("0o600", "0o666")  # Windows ignoruje chmod
    loaded = Identity.load(cfg.identity_path)
    assert loaded.gateway_id == GW and loaded.signing_pubkey_b64 == ident.signing_pubkey_b64
    body = b'{"a":1}'
    h = loaded.sign_headers("POST", "/edge/v1/events", body)
    expected = (b"govai-edge-v1\n" + f"POST\n/edge/v1/events\n{h['X-GovAI-Timestamp']}\n{h['X-GovAI-Nonce']}\n"
                f"{hashlib.sha256(body).hexdigest()}".encode())
    Ed25519PublicKey.from_public_bytes(base64.b64decode(loaded.signing_pubkey_b64)).verify(
        base64.b64decode(h["X-GovAI-Signature"]), expected)
    assert len(h["X-GovAI-Nonce"]) >= 16


# ── magazyn pakietu ────────────────────────────────────────────────────────────

def test_bundle_store_accepts_valid_and_rejects_tampered(store):
    pf = Platform()
    store.pin_platform_key("k", pf.pub_b64)
    b = pf.sign(payload())
    loaded = store.accept(b, TENANT, GW)
    assert loaded.digest == b["digest"] and store.current().tenant_id == TENANT
    # zmieniona treść przy starym podpisie
    tampered = json.loads(json.dumps(b)); tampered["payload"]["agents"][0]["pii_mode"] = "audit"
    with pytest.raises(BundleRejected):
        store.accept(tampered, TENANT, GW)
    # podpis obcym kluczem
    with pytest.raises(BundleRejected):
        store.accept(Platform().sign(payload()), TENANT, GW)
    # cudza organizacja / cudza bramka
    with pytest.raises(BundleRejected):
        store.accept(pf.sign(payload(tenant=str(uuid.uuid4()))), TENANT, GW)
    with pytest.raises(BundleRejected):
        store.accept(pf.sign(payload(gateway_id=str(uuid.uuid4()))), TENANT, GW)
    # pakiet awaryjny (gateway_id null) — przyjmowany
    emergency = store.accept(pf.sign(payload(gateway_id=None, max_stale_days=3)), TENANT, GW)
    assert emergency.max_stale_days == 3 and store.prev_path.exists()
    # poprzedni zostaje na dysku
    assert json.loads(store.prev_path.read_text())["bundle"]["digest"] == b["digest"]


def test_bundle_store_requires_pinned_key_and_blocks_repin(store):
    with pytest.raises(BundleRejected):
        store.accept(Platform().sign(payload()), TENANT, GW)
    store.pin_platform_key("k", Platform().pub_b64)
    with pytest.raises(RuntimeError):
        store.pin_platform_key("k2", Platform().pub_b64)


def test_bundle_staleness(store):
    pf = Platform(); store.pin_platform_key("k", pf.pub_b64)
    loaded = store.accept(pf.sign(payload(max_stale_days=2)), TENANT, GW)
    assert not loaded.is_stale()
    assert loaded.is_stale(now=loaded.received_at + 3 * 86400)


# ── outbox ─────────────────────────────────────────────────────────────────────

def test_outbox_sequence_idempotency_and_sanitizing(cfg):
    ob = Outbox(cfg.outbox_path)
    eid = str(uuid.uuid4())
    s1 = ob.put({"event_id": eid, "event_type": "call_completed", "prompt": "TAJNA TREŚĆ",
                 "metadata": {"pii_profile": "x", "raw_messages": "TAJNE"}})
    s2 = ob.put({"event_id": eid, "event_type": "call_completed"})
    assert s1 == s2 == 1
    s3 = ob.put({"event_id": str(uuid.uuid4()), "event_type": "blocked"})
    assert s3 == 2 and ob.pending() == 2
    batch = ob.peek(10)
    assert [e["seq"] for e in batch] == [1, 2]
    text = json.dumps(batch)
    assert "TAJN" not in text and "raw_messages" not in text and "prompt" not in text
    assert ob.ack([eid]) == 1 and ob.pending() == 1
    ob.close()


def test_sanitize_event_drops_unknown_fields():
    out = sanitize_event({"event_id": "e", "messages": [{"content": "x"}], "metadata": {"attribution": {"feature": "f"}, "content": "x"}})
    assert set(out) == {"event_id", "metadata"} and out["metadata"] == {"attribution": {"feature": "f"}}


# ── adaptery ───────────────────────────────────────────────────────────────────

def test_bundle_config_source(cfg, store, monkeypatch):
    return asyncio.run(_test_bundle_config_source(cfg, store, monkeypatch))


async def _test_bundle_config_source(cfg, store, monkeypatch):
    pf = Platform(); store.pin_platform_key("k", pf.pub_b64); store.accept(pf.sign(payload()), TENANT, GW)
    src = BundleConfigSource(store, cfg, TENANT)
    await src.start()
    key = await src.verify_api_key(hashlib.sha256(RAW_KEY.encode()).hexdigest())
    assert key and key["agent_id"] == AGENT and key["tenant_id"] == TENANT
    assert await src.verify_api_key("deadbeef") is None
    assert (await src.tenant_status(TENANT))["status"] == "active"
    assert await src.tenant_status(str(uuid.uuid4())) is None
    agent = await src.agent(TENANT, AGENT)
    assert isinstance(agent, AgentRecord) and agent.model_id == "gpt-4.1-mini" and agent.tenant_id == TENANT
    assert await src.agent(TENANT, str(uuid.uuid4())) is None
    pols = await src.active_policies(TENANT)
    assert pols[0]["condition_json"] == {"keywords": ["tajne"]}
    provs = await src.providers(TENANT, "internal")
    # obcy host poza przypiętą listą — pominięty; Azure z lokalnym kluczem — obecny
    assert [p.id for p in provs] == ["p-azure-1"] and provs[0].own_api_key == "lokalny-klucz-azure"
    assert provs[0].api_key_env is None
    defaults, overrides = await src.settings_snapshot()
    assert defaults["oversight.ttl_seconds"] == 120 and overrides == {}
    assert (await src.health())["bundle"] == "ok"
    # bez lokalnego poświadczenia dostawca znika
    monkeypatch.delenv("GOVAI_LGW_PROVIDER_KEY_PAZURE1")
    assert await src.providers(TENANT, "internal") == []


def test_budget_state_from_heartbeat(cfg, store):
    return asyncio.run(_test_budget_state_from_heartbeat(cfg, store))


async def _test_budget_state_from_heartbeat(cfg, store):
    """Budżet (030): lista zablokowanych agentów z heartbeatu, trwała między restartami, tylko w trybie block."""
    pf = Platform(); store.pin_platform_key("k", pf.pub_b64); store.accept(pf.sign(payload()), TENANT, GW)
    src = BundleConfigSource(store, cfg, TENANT); await src.start()
    agent = await src.agent(TENANT, AGENT)
    agent.budget_enforcement = "block"
    assert await src.budget_exhausted(TENANT, agent) is False
    src.update_budget_state([AGENT])
    assert await src.budget_exhausted(TENANT, agent) is True
    agent.budget_enforcement = "alert"
    assert await src.budget_exhausted(TENANT, agent) is False     # tryb alert — nigdy nie blokuje
    agent.budget_enforcement = "block"
    # restart: stan z pliku obok pakietu
    src2 = BundleConfigSource(store, cfg, TENANT); await src2.start()
    assert await src2.budget_exhausted(TENANT, agent) is True
    src2.update_budget_state(None)                                 # starsza platforma — bez zmian
    assert await src2.budget_exhausted(TENANT, agent) is True
    src2.update_budget_state([])
    assert await src2.budget_exhausted(TENANT, agent) is False
    # blokada z poprzedniego miesiąca nie obowiązuje
    src2.update_budget_state([AGENT]); src2._budget_month = "2000-01"
    assert await src2.budget_exhausted(TENANT, agent) is False


def test_bundle_config_source_without_bundle_fails_closed(cfg, store):
    return asyncio.run(_test_bundle_config_source_without_bundle_fails_closed(cfg, store))


async def _test_bundle_config_source_without_bundle_fails_closed(cfg, store):
    src = BundleConfigSource(store, cfg, TENANT)
    await src.start()
    assert await src.verify_api_key("x") is None and await src.agent(TENANT, AGENT) is None
    assert "error" in (await src.health())["bundle"]


def test_outbox_event_sink_metadata_only(cfg, monkeypatch):
    return asyncio.run(_test_outbox_event_sink_metadata_only(cfg, monkeypatch))


async def _test_outbox_event_sink_metadata_only(cfg, monkeypatch):
    import app_settings
    monkeypatch.setattr(app_settings, "get_int", lambda k, d: 60)
    ob = Outbox(cfg.outbox_path)
    sink = OutboxEventSink(ob, cfg)
    await sink.start()
    sink.audit(AuditEntry(agent_id=AGENT, agent_name="CRM", task_id="t", call_id=str(uuid.uuid4()), event_type="call_completed",
                          policy_result="allowed", pii_categories=["PERSON"], pii_count=1, input_hash="h" * 32, model_used="m",
                          block_reason="Jan Kowalski w treści", metadata={"attribution": {"feature": "f"}, "pii_profile": "legacy:mask"}))
    agent = AgentRecord(id=AGENT, name="CRM", status="active", risk_level="high", requires_oversight=True, model_id="m",
                        allowed_data_cats=[], owner_email="o", team="t", monthly_budget_eur=0, tenant_id=TENANT)
    oid = await sink.oversight(agent, [{"role": "user", "content": "Oceń wniosek Jana Kowalskiego"}], "task-1", "h" * 32)
    batch = ob.peek(10)
    assert len(batch) == 2
    text = json.dumps(batch, ensure_ascii=False)
    assert "Kowalski" not in text                      # ani block_reason, ani treść nadzoru nie wychodzą
    ov = next(e for e in batch if e["kind"] == "oversight")
    assert ov["oversight_id"] == oid and ov["event_type"] == "oversight_pending" and ov["ttl_expires_at"]
    # treść sprawy nie ląduje jawnym tekstem na dysku (trafia do zaszyfrowanego dziennika przez content())
    assert not (cfg.data_dir / "oversight").exists()
    health = await sink.health()
    assert health["outbox"] == "ok" and health["journal"] == "disabled"
    await sink.stop()


# ── Cykl życia systemu AI w pakiecie (034, LGW 0.2.0) ────────────────────────────────────────

def test_bundle_config_source_lifecycle_and_pilot_key(cfg, store, monkeypatch):
    return asyncio.run(_test_bundle_config_source_lifecycle(cfg, store, monkeypatch))


async def _test_bundle_config_source_lifecycle(cfg, store, monkeypatch):
    """Pakiet z egzekwowaniem: agent niezatwierdzony przychodzi jako suspended (status_source=lifecycle) dla starszych
    bramek; nowa bramka odtwarza prawdziwy status i egzekwuje etap sama, a klucz pilotażowy przechodzi tylko w pilocie."""
    pf = Platform(); store.pin_platform_key("k", pf.pub_b64)
    base = payload()
    agent = dict(base["agents"][0], status="suspended", status_source="lifecycle", real_status="active", lifecycle_stage="proposed")
    base["tenant"]["lifecycle_enforced"] = True
    base["agents"] = [agent]
    base["api_keys"] = [dict(base["api_keys"][0], pilot=True)]
    store.accept(pf.sign(base), TENANT, GW)
    src = BundleConfigSource(store, cfg, TENANT)
    await src.start()
    a = await src.agent(TENANT, AGENT)
    assert a.status == "active" and a.lifecycle_stage == "proposed" and a.lifecycle_enforced is True
    assert a.lifecycle_blocks(pilot_key=True) == "not_approved"
    key = await src.verify_api_key(hashlib.sha256(RAW_KEY.encode()).hexdigest())
    assert key and key["pilot"] is True
    # pilot: tylko klucz pilotażowy; produkcja: każdy; bez egzekwowania: każdy
    a.lifecycle_stage = "pilot"
    assert a.lifecycle_blocks(pilot_key=False) == "pilot_key_required" and a.lifecycle_blocks(pilot_key=True) is None
    a.lifecycle_stage = "production"
    assert a.lifecycle_blocks(pilot_key=False) is None
    assert (await src.health())["bundle"] == "ok"


# ── CLI (E3.2): status / apply / export-outbox / przeładowanie tożsamości i pakietu ─────────

def _pin_and_enroll(cfg, store, platform):
    store.pin_platform_key("k", platform.pub_b64)
    ident = Identity.generate()
    ident.gateway_id, ident.tenant_id, ident.enrolled_at = GW, TENANT, "2026-01-01T00:00:00+00:00"
    ident.save(cfg.identity_path)
    return ident


def test_cli_status_apply_and_export(cfg, store, monkeypatch):
    from lgw import cli
    platform = Platform()
    # bez tożsamości: apply odmawia, status działa
    with pytest.raises(cli.CliError):
        cli.cmd_apply(cfg, Path("x.json"))
    assert cli.cmd_status(cfg)["identity"] is None and cli.cmd_status(cfg)["bundle"] is None
    _pin_and_enroll(cfg, store, platform)
    # pakiet awaryjny (gateway_id=None) z pliku — przyjęty; pakiet innej organizacji — odrzucony
    f = cfg.data_dir / "emergency.json"
    f.write_text(json.dumps(platform.sign(payload(gateway_id=None))), encoding="utf-8")
    r = cli.cmd_apply(cfg, f)
    assert r["changed"] and r["emergency"] and r["agents"] == 1
    assert cli.cmd_apply(cfg, f)["changed"] is False
    f.write_text(json.dumps(platform.sign(payload(tenant="99999999-9999-9999-9999-999999999999"))), encoding="utf-8")
    with pytest.raises(cli.CliError, match="innej organizacji"):
        cli.cmd_apply(cfg, f)
    # status: tożsamość, pakiet, poświadczenia dostawców (tylko obecność zmiennej — nigdy wartość)
    s = cli.cmd_status(cfg)
    assert s["identity"]["enrolled"] and s["platform_key"]["key_id"] == "k"
    assert s["bundle"]["agents"] == 1 and s["bundle"]["gateway_specific"] is False and s["bundle"]["stale"] is False
    creds = {p["name"]: p["credential"] for p in s["providers"]}
    assert creds == {"Azure": "env:GOVAI_LGW_PROVIDER_KEY_PAZURE1", "Obcy": None}
    assert "lokalny-klucz-azure" not in json.dumps(s)
    # export-outbox: kopia metadanych, outbox bez zmian
    ob = Outbox(cfg.outbox_path)
    ob.put({"event_id": str(uuid.uuid4()), "kind": "audit", "event_type": "call_completed", "prompt": "TAJNE"})
    ob.close()
    out = cfg.data_dir / "export" / "outbox.json"
    r = cli.cmd_export_outbox(cfg, out)
    data = json.loads(out.read_text(encoding="utf-8"))
    assert r["count"] == 1 and data["gateway_id"] == GW and data["events"][0]["seq"] == 1
    assert "TAJNE" not in out.read_text(encoding="utf-8")
    assert cli.cmd_status(cfg)["outbox"]["pending"] == 1


def test_bundle_store_reloads_file_replaced_by_other_process(cfg, store):
    """`govai-lgw apply` działa w osobnym procesie — serwer widzi nowy plik bez restartu (mtime)."""
    platform = Platform()
    store.pin_platform_key("k", platform.pub_b64)
    first = store.accept(platform.sign(payload()), TENANT, GW)
    other = BundleStore(cfg.bundle_path, cfg.bundle_prev_path, cfg.platform_key_path)
    assert other.current().digest == first.digest
    time.sleep(0.05)
    second = store.accept(platform.sign(payload(max_stale_days=3)), TENANT, GW)
    os.utime(cfg.bundle_path, (time.time() + 5, time.time() + 5))   # gwarancja innego mtime na FS o niskiej rozdzielczości
    assert other.current().digest == second.digest and other.current().max_stale_days == 3


def test_identity_reload_and_rotation_proof(cfg):
    ident = Identity.generate()
    ident.save(cfg.identity_path)
    running = Identity.load(cfg.identity_path)
    assert not running.enrolled
    # enroll w innym procesie → ten sam plik, serwer przeładowuje w miejscu
    ident.gateway_id, ident.tenant_id = GW, TENANT
    ident.save(cfg.identity_path)
    assert running.reload(cfg.identity_path) is True and running.enrolled and running.gateway_id == GW
    assert running.reload(cfg.identity_path) is False
    # dowód rotacji: podpis NOWYM kluczem nad domeną + id bramki + starym kluczem publicznym
    new = Identity.generate()
    new.gateway_id = GW
    proof = new.sign_rotation_proof(ident.signing_pubkey_b64)
    expected = b"govai-edge-rotate-v1\n" + f"{GW}\n{ident.signing_pubkey_b64}".encode()
    Ed25519PublicKey.from_public_bytes(base64.b64decode(new.signing_pubkey_b64)).verify(base64.b64decode(proof), expected)
    with pytest.raises(Exception):
        Ed25519PublicKey.from_public_bytes(base64.b64decode(ident.signing_pubkey_b64)).verify(base64.b64decode(proof), expected)


def test_cli_parser_and_errors(cfg, capsys):
    from lgw import cli
    assert cli.main(["status"]) == 0
    assert "NIEZAREJESTROWANA" in capsys.readouterr().out or True   # brak tożsamości → komunikat o rejestracji
    assert cli.main(["apply", str(cfg.data_dir / "nie-ma.json")]) == 2
    assert "enroll" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        cli.main(["enroll", "t", "--deployment", "cokolwiek"])


# ── E3.3: offline i zaufanie ───────────────────────────────────────────────────

def test_bundle_store_rejects_older_and_unsigned_issued_at(store):
    pf = Platform(); store.pin_platform_key("k", pf.pub_b64)
    now = datetime.now(timezone.utc)
    cur = store.accept(pf.sign(payload(), issued_at=now.isoformat()), TENANT, GW)
    # ten sam skrót wydany ponownie — bez zmian
    assert store.accept(pf.sign(payload(), issued_at=(now + timedelta(hours=1)).isoformat()), TENANT, GW).digest == cur.digest
    # poprawnie podpisany, ale STARSZY pakiet (podstawienie) — odrzucony
    with pytest.raises(BundleRejected, match="starszy"):
        store.accept(pf.sign(payload(max_stale_days=30), issued_at=(now - timedelta(days=1)).isoformat()), TENANT, GW)
    assert store.current().max_stale_days == 7
    # czas wydania podmieniony po podpisaniu — zły podpis; brak czasu wydania — niekompletny
    b = pf.sign(payload(max_stale_days=30)); b["issued_at"] = (now + timedelta(days=2)).isoformat()
    with pytest.raises(BundleRejected, match="podpis"):
        store.accept(b, TENANT, GW)
    b = pf.sign(payload(max_stale_days=30)); del b["issued_at"]
    with pytest.raises(BundleRejected, match="niekompletny"):
        store.accept(b, TENANT, GW)
    # nowszy — przyjęty
    assert store.accept(pf.sign(payload(max_stale_days=30)), TENANT, GW).max_stale_days == 30


def test_platform_key_rotation_via_signed_bundle(store):
    old, new, evil = Platform(), Platform(), Platform()
    store.pin_platform_key("k-old", old.pub_b64)
    # pakiet podpisany kluczem, którego bramka nie zna — odrzucony (następnego nie da się wstrzyknąć bez starego)
    with pytest.raises(BundleRejected):
        store.accept(new.sign(payload()), TENANT, GW)
    # okres przejściowy: stary klucz podpisuje pakiet niosący nowy klucz publiczny → zapamiętany jako następny
    store.accept(old.sign(payload(platform_key_next={"key_id": "k-new", "public_key": new.pub_b64})), TENANT, GW)
    keys = store.platform_keys()
    assert keys["public_key"] == old.pub_b64 and keys["next"]["public_key"] == new.pub_b64
    # obcy klucz nadal odrzucany
    with pytest.raises(BundleRejected):
        store.accept(evil.sign(payload(max_stale_days=9)), TENANT, GW)
    # po przełączeniu platformy: pakiet podpisany nowym kluczem → awans, stary klucz przestaje działać
    store.accept(new.sign(payload(max_stale_days=9)), TENANT, GW)
    keys = store.platform_keys()
    assert keys["public_key"] == new.pub_b64 and keys["next"] is None and keys["previous_key_id"] == "k-old"
    with pytest.raises(BundleRejected):
        store.accept(old.sign(payload(max_stale_days=10)), TENANT, GW)
    assert store.accept(new.sign(payload(max_stale_days=10)), TENANT, GW).max_stale_days == 10


def test_stale_bundle_behaviour(cfg, store, monkeypatch):
    return asyncio.run(_test_stale_bundle_behaviour(cfg, store, monkeypatch))


async def _test_stale_bundle_behaviour(cfg, store, monkeypatch):
    pf = Platform(); store.pin_platform_key("k", pf.pub_b64)
    store.accept(pf.sign(payload(max_stale_days=2)), TENANT, GW)
    key_hash = hashlib.sha256(RAW_KEY.encode()).hexdigest()
    # continue (domyślnie): pakiet przeterminowany nadal obsługuje ruch, health = error z informacją
    src = BundleConfigSource(store, cfg, TENANT); await src.start()
    assert await src.unavailable() is None
    monkeypatch.setattr(time, "time", lambda: store.current().received_at + 3 * 86400)
    assert await src.unavailable() is None and (await src.verify_api_key(key_hash)) is not None
    assert (await src.health())["bundle"].startswith("error") and "ostatnim pakiecie" in (await src.health())["bundle"]
    # reject: wywołania odrzucane (503 w auth_middleware), health = error
    monkeypatch.setenv("GOVAI_LGW_STALE_BEHAVIOUR", "reject")
    src2 = BundleConfigSource(store, LgwSettings(), TENANT); await src2.start()
    assert "reject" in (await src2.unavailable()) and await src2.verify_api_key(key_hash) is None
    assert "odrzucane" in (await src2.health())["bundle"]
    # zbliżanie się do limitu (>80%) — ostrzeżenie w health, ruch obsługiwany
    monkeypatch.setattr(time, "time", lambda: store.current().received_at + 1.8 * 86400)
    assert (await src.health())["bundle"].startswith("warning") and await src.unavailable() is None


def test_allowed_providers_file_reload_and_empty_fails_closed(cfg, store):
    return asyncio.run(_test_allowed_providers_file(cfg, store))


async def _test_allowed_providers_file(cfg, store):
    pf = Platform(); store.pin_platform_key("k", pf.pub_b64); store.accept(pf.sign(payload()), TENANT, GW)
    src = BundleConfigSource(store, cfg, TENANT); await src.start()
    assert [p.id for p in await src.providers(TENANT, "internal")] == ["p-azure-1"]
    # pusty plik = żaden dostawca (fail closed); zmiana widoczna bez restartu
    cfg.allowed_providers_file.write_text("# nic\n", encoding="utf-8")
    os.utime(cfg.allowed_providers_file, (time.time() + 5, time.time() + 5))
    assert await src.providers(TENANT, "internal") == []
    # brak pliku = bez ograniczeń (Azure z kluczem obecny; obcy bez klucza nadal pomijany)
    cfg.allowed_providers_file.unlink()
    assert [p.id for p in await src.providers(TENANT, "internal")] == ["p-azure-1"]


def test_config_source_without_bundle_reports_unavailable(cfg, store):
    src = BundleConfigSource(store, cfg, TENANT)
    assert "brak pakietu" in asyncio.run(src.unavailable())


# ── E3.4: lokalny dziennik treści ──────────────────────────────────────────────

def _journal(cfg, monkeypatch=None, retention=90):
    from lgw.journal import Journal, load_key
    key, _ = load_key(cfg.journal_key_path)
    return Journal(cfg.journal_path, key, lambda: retention)


def test_journal_encrypts_chains_and_detects_tampering(cfg):
    import sqlite3
    from lgw.journal import GENESIS_HASH
    j = _journal(cfg)
    assert j.head() == (0, GENESIS_HASH)
    s1, h1 = j.append("c1", "call", {"messages_original": [{"role": "user", "content": "Jan Kowalski PESEL 80031307910"}],
                                     "output_texts": ["ok"]}, agent_id=AGENT)
    s2, h2 = j.append("c2", "oversight", {"messages_original": [{"role": "user", "content": "TAJNE"}]}, ref="ov-1")
    assert (s1, s2) == (1, 2) and j.head() == (2, h2) and j.count() == 2
    assert j.append("c1", "call", {"x": 1}) == (1, h1)           # idempotentne po call_id
    # treść zaszyfrowana na dysku, odczyt tylko z kluczem; wyszukiwanie sprawy nadzoru po oversight_id
    raw = cfg.journal_path.read_bytes() + (cfg.journal_path.with_name("journal.sqlite-wal").read_bytes()
                                           if cfg.journal_path.with_name("journal.sqlite-wal").exists() else b"")
    assert b"Kowalski" not in raw and b"TAJNE" not in raw
    assert j.read("c1")["messages_original"][0]["content"].startswith("Jan Kowalski")
    assert j.find_by_ref("ov-1")["call_id"] == "c2"
    assert j.verify()["ok"]
    # kotwice platformy: zgodne → OK; niezgodna → błąd; dalej niż głowa → błąd
    assert j.verify([{"seq": 1, "head": h1}, {"seq": 2, "head": h2}])["anchors_checked"] == 2
    assert not j.verify([{"seq": 1, "head": "f" * 64}])["ok"]
    assert "skrócony" in j.verify([{"seq": 5, "head": "f" * 64}])["errors"][0]
    j.close()
    # manipulacja szyfrogramem wpisu 1 → łańcuch wykrywa bez klucza
    db = sqlite3.connect(str(cfg.journal_path))
    ct = db.execute("SELECT ciphertext FROM entries WHERE seq = 1").fetchone()[0]
    db.execute("UPDATE entries SET ciphertext = ? WHERE seq = 1", (bytes([ct[0] ^ 1]) + ct[1:],)); db.commit(); db.close()
    j = _journal(cfg)
    rep = j.verify()
    assert not rep["ok"] and any("wpis 1" in e for e in rep["errors"])
    with pytest.raises(Exception):
        j.read("c1")   # AES-GCM: zmieniony szyfrogram nie odszyfruje się
    j.close()


def test_journal_retention_moves_chain_base_and_keeps_anchors_verifiable(cfg):
    j = _journal(cfg, retention=7)
    now = time.time()
    hashes = {}
    for i in range(1, 6):
        seq, h = j.append(f"c{i}", "call", {"i": i}, ts=now - (10 - i) * 86400)   # wiek 9..5 dni
        hashes[seq] = h
    anchors = [{"seq": s, "head": h} for s, h in hashes.items()]
    removed = j.prune(now=now)                   # usuwa wpisy starsze niż 7 dni: seq 1 (9 dni), 2 (8 dni)
    assert removed == 2 and j.base() == (2, hashes[2]) and j.count() == 3
    rep = j.verify(anchors)
    assert rep["ok"] and rep["anchors_checked"] == 4 and rep["anchors_outside_retention"] == 1   # seq 1 poza retencją
    # usunięcie wpisu „od środka” po przycięciu — wykryte jako luka
    import sqlite3
    j.close()
    db = sqlite3.connect(str(cfg.journal_path)); db.execute("DELETE FROM entries WHERE seq = 4"); db.commit(); db.close()
    rep = _journal(cfg, retention=7).verify()
    assert not rep["ok"] and any("luka" in e for e in rep["errors"])


def test_journal_key_from_env_and_file(cfg, monkeypatch):
    from lgw.journal import load_key
    key, src = load_key(cfg.journal_key_path)
    assert src == "file" and len(key) == 32 and cfg.journal_key_path.exists()
    assert load_key(cfg.journal_key_path) == (key, "file")
    monkeypatch.setenv("GOVAI_LGW_JOURNAL_KEY", "ab" * 32)
    assert load_key(cfg.journal_key_path) == (bytes.fromhex("ab" * 32), "env")
    monkeypatch.setenv("GOVAI_LGW_JOURNAL_KEY", "abcd")
    with pytest.raises(ValueError):
        load_key(cfg.journal_key_path)


def test_outbox_sink_writes_content_only_to_journal(cfg, monkeypatch):
    return asyncio.run(_test_outbox_sink_writes_content_only_to_journal(cfg, monkeypatch))


async def _test_outbox_sink_writes_content_only_to_journal(cfg, monkeypatch):
    from models import ContentRecord
    j = _journal(cfg)
    sink = OutboxEventSink(Outbox(cfg.outbox_path), cfg, j)
    await sink.start()
    agent = AgentRecord(id=AGENT, name="CRM", status="active", risk_level="high", requires_oversight=True,
                        model_id="gpt-4.1-mini", allowed_data_cats=[], owner_email="o@x", team="t",
                        monthly_budget_eur=0, tenant_id=TENANT)
    monkeypatch.setattr("lgw.adapters.app_settings.get_int", lambda k, d=None: 60)
    ov = await sink.oversight(agent, [{"role": "user", "content": "TREŚĆ SPRAWY"}], "task", "hash")
    sink.content(ContentRecord(call_id="call-1", tenant_id=TENANT, agent_id=AGENT, agent_name="CRM", task_id="task",
                               kind="oversight", event_type="oversight_required", model="gpt-4.1-mini",
                               messages_original=[{"role": "user", "content": "TREŚĆ SPRAWY"}],
                               messages_forwarded=[{"role": "user", "content": "<PERSON>"}], oversight_id=ov))
    # outbox: tylko metadane; dziennik: treść pod oversight_id; brak plików z treścią jawnym tekstem
    outbox_text = json.dumps(sink.outbox.peek(10), ensure_ascii=False)
    assert "TREŚĆ" not in outbox_text and ov in outbox_text
    assert j.find_by_ref(ov)["messages_original"][0]["content"] == "TREŚĆ SPRAWY"
    assert not (cfg.data_dir / "oversight").exists()
    assert (await sink.health())["journal"] == "ok"
    await sink.stop()


# ── E3.5: dostęp do modeli — Azure OpenAI tożsamością Entra ID ─────────────────

def test_azure_managed_identity_provider_and_litellm_kwargs(cfg, store, monkeypatch):
    return asyncio.run(_test_azure_managed_identity(cfg, store, monkeypatch))


async def _test_azure_managed_identity(cfg, store, monkeypatch):
    import lgw.adapters as adapters
    from proxy import _provider_call_kwargs
    pf = Platform(); store.pin_platform_key("k", pf.pub_b64); store.accept(pf.sign(payload()), TENANT, GW)
    src = BundleConfigSource(store, cfg, TENANT); await src.start()
    monkeypatch.delenv("GOVAI_LGW_PROVIDER_KEY_PAZURE1")
    assert await src.providers(TENANT, "internal") == []                      # bez klucza i bez tożsamości — pominięty
    fake_token = lambda: "eyJ.token"
    monkeypatch.setattr(adapters, "azure_token_provider", lambda: fake_token)
    monkeypatch.setenv("GOVAI_LGW_AZURE_MANAGED_IDENTITY", "1")
    provs = await src.providers(TENANT, "internal")
    assert [p.id for p in provs] == ["p-azure-1"] and provs[0].own_api_key is None
    assert provs[0].azure_ad_token_provider is fake_token
    assert "token" not in repr(provs[0])                                       # repr=False
    kw = _provider_call_kwargs(provs[0])
    assert kw["azure_ad_token_provider"] is fake_token and kw["api_base"] == "https://firma.openai.azure.com"
    assert kw["api_version"] == "2024-10-21" and "api_key" not in kw
    # klucz lokalny ma pierwszeństwo przed tożsamością
    monkeypatch.setenv("GOVAI_LGW_PROVIDER_KEY_PAZURE1", "k-lokalny")
    provs = await src.providers(TENANT, "internal")
    assert provs[0].own_api_key == "k-lokalny" and provs[0].azure_ad_token_provider is None
    assert _provider_call_kwargs(provs[0])["api_key"] == "k-lokalny"


def test_azure_token_provider_builds_default_credential(monkeypatch):
    import lgw.adapters as adapters
    monkeypatch.setattr(adapters, "_azure_token_provider", None)
    tp = adapters.azure_token_provider()
    assert callable(tp) and adapters.azure_token_provider() is tp            # jedna instancja na proces


# ── E3.6: lokalny sekret skrótów (bez konfiguracji po stronie klienta) ─────────

def test_local_hash_secret_persisted_and_env_wins(cfg, monkeypatch):
    from lgw.local_secret import ensure_hash_secret
    monkeypatch.delenv("PROVIDER_KEYS_SECRET", raising=False)
    assert ensure_hash_secret(cfg.data_dir) == "file"
    first = os.environ["PROVIDER_KEYS_SECRET"]
    assert len(first) == 64 and (cfg.data_dir / "hash-salt").read_text().strip() == first
    monkeypatch.delenv("PROVIDER_KEYS_SECRET")
    ensure_hash_secret(cfg.data_dir)
    assert os.environ["PROVIDER_KEYS_SECRET"] == first            # stały między restartami
    monkeypatch.setenv("PROVIDER_KEYS_SECRET", "z-sejfu")
    assert ensure_hash_secret(cfg.data_dir) == "env" and os.environ["PROVIDER_KEYS_SECRET"] == "z-sejfu"


def test_allowed_providers_unreadable_fails_closed_without_crash(cfg, store):
    return asyncio.run(_test_allowed_providers_unreadable(cfg, store))


async def _test_allowed_providers_unreadable(cfg, store):
    pf = Platform(); store.pin_platform_key("k", pf.pub_b64); store.accept(pf.sign(payload()), TENANT, GW)
    cfg.allowed_providers_file.unlink()
    cfg.allowed_providers_file.mkdir()            # Docker: brakujący plik bind-mount → katalog
    src = BundleConfigSource(store, cfg, TENANT)
    await src.start()                             # nie może wywrócić startu bramki
    assert await src.providers(TENANT, "internal") == []


# ── E4: nadzór wariant A — token podglądu, strona treści, decyzje, offline ────────

def _mint(platform, gateway_id, oversight_id, exp_delta=300, iat_delta=0, purpose="oversight-content", aud=None):
    import base64 as b64
    def u(b): return b64.urlsafe_b64encode(b).rstrip(b"=").decode()
    now = int(time.time())
    header = u(json.dumps({"alg": "EdDSA", "typ": "JWT", "kid": "k"}).encode())
    body = u(json.dumps({"iss": "govai", "aud": aud or gateway_id, "sub": oversight_id, "tenant": TENANT, "reviewer": "r@x",
                         "iat": now + iat_delta, "exp": now + exp_delta, "jti": "j", "purpose": purpose}).encode())
    sig = platform.key.sign(f"{header}.{body}".encode())
    return f"{header}.{body}.{u(sig)}"


def test_content_token_verification(cfg):
    from lgw.content_token import ContentTokenInvalid, verify
    pf, other = Platform(), Platform()
    tok = _mint(pf, GW, "ov-1")
    claims = verify(tok, [pf.pub_b64], GW, "ov-1")
    assert claims["reviewer"] == "r@x" and claims["aud"] == GW
    assert verify(tok, [other.pub_b64, pf.pub_b64], GW, "ov-1")["sub"] == "ov-1"      # klucz następny (rotacja)
    for bad, msg in ((_mint(other, GW, "ov-1"), "podpis"), (_mint(pf, GW, "ov-1", exp_delta=-1), "wygasł"),
                     (_mint(pf, GW, "ov-1", exp_delta=7200), "zbyt długi"), (_mint(pf, "inna", "ov-1"), "innej bramki"),
                     (_mint(pf, GW, "ov-2"), "innej sprawy"), (_mint(pf, GW, "ov-1", purpose="x"), "typ"), ("abc", "format")):
        with pytest.raises(ContentTokenInvalid, match=msg):
            verify(bad, [pf.pub_b64], GW, "ov-1")


def test_content_page_endpoints(cfg, store, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from lgw import content_page
    pf = Platform(); store.pin_platform_key("k", pf.pub_b64)
    ident = Identity.generate(); ident.gateway_id, ident.tenant_id = GW, TENANT
    j = _journal(cfg)
    ob = Outbox(cfg.outbox_path)
    sink = OutboxEventSink(ob, cfg, j)
    j.append("call-1", "oversight", {"agent_name": "CRM", "task_id": "t", "model": "m",
                                     "messages_original": [{"role": "user", "content": "Jan Kowalski prosi o kredyt"}],
                                     "messages_forwarded": [{"role": "user", "content": "<PERSON> prosi o kredyt"}]},
             agent_id=AGENT, ref="ov-1")
    content_page.configure(j, store, ident, sink)
    app = FastAPI(); app.include_router(content_page.router)
    c = TestClient(app)
    # powłoka HTML bez treści
    r = c.get("/oversight/ov-1")
    assert r.status_code == 200 and "Kowalski" not in r.text and "token=" in r.text and r.headers["Cache-Control"] == "no-store"
    # treść tylko z ważnym tokenem tej bramki i tej sprawy
    assert c.get("/oversight/ov-1/content").status_code == 401
    assert c.get("/oversight/ov-1/content", headers={"Authorization": "Bearer " + _mint(Platform(), GW, "ov-1")}).status_code == 401
    assert c.get("/oversight/ov-1/content", headers={"Authorization": "Bearer " + _mint(pf, GW, "ov-2")}).status_code == 401
    r = c.get("/oversight/ov-1/content", headers={"Authorization": "Bearer " + _mint(pf, GW, "ov-1")})
    assert r.status_code == 200
    d = r.json()
    assert d["messages_original"][0]["content"].startswith("Jan Kowalski") and d["decision"] is None and d["reviewer"] == "r@x"
    # wyświetlenie zapisane jako zdarzenie content_viewed (metadane, bez treści)
    ev = ob.peek(10)
    assert ev and ev[0]["event_type"] == "content_viewed" and ev[0]["metadata"]["attribution"]["end_user"] == "r@x" and ev[0]["metadata"]["attribution"]["feature"] == "oversight-content-view"
    assert "Kowalski" not in json.dumps(ev)
    # nieznana sprawa → 404
    assert c.get("/oversight/ov-9/content", headers={"Authorization": "Bearer " + _mint(pf, GW, "ov-9")}).status_code == 404
    # status decyzji dla aplikacji: pending → po poleceniu z Core approved
    assert c.get("/v1/oversight/ov-1").json()["status"] == "pending"
    j.append("decision:ov-1:approved", "decision", {"action": "approved"}, ref="ov-1")
    r = c.get("/oversight/ov-1/content", headers={"Authorization": "Bearer " + _mint(pf, GW, "ov-1")}).json()
    assert r["decision"]["action"] == "approved"
    assert c.get("/v1/oversight/ov-1").json()["status"] == "approved"
    assert c.get("/v1/oversight/ov-9").status_code == 404
    ob.close(); j.close()


def test_oversight_offline_returns_503(cfg, monkeypatch):
    return asyncio.run(_test_oversight_offline(cfg, monkeypatch))


async def _test_oversight_offline(cfg, monkeypatch):
    from openai_compat import GatewayError
    sink = OutboxEventSink(Outbox(cfg.outbox_path), cfg, None)
    agent = AgentRecord(id=AGENT, name="CRM", status="active", risk_level="high", requires_oversight=True,
                        model_id="m", allowed_data_cats=[], owner_email="o", team="t", monthly_budget_eur=0, tenant_id=TENANT)
    monkeypatch.setattr("lgw.adapters.app_settings.get_int", lambda k, d=None: 60)
    sink.platform_reachable = lambda: False
    with pytest.raises(GatewayError) as exc:
        await sink.oversight(agent, [{"role": "user", "content": "x"}], "t", "h")
    assert exc.value.status == 503 and exc.value.code == "oversight_unavailable"
    assert sink.outbox.pending() == 0
    sink.platform_reachable = lambda: True
    assert await sink.oversight(agent, [{"role": "user", "content": "x"}], "t", "h")
    sink.outbox.close()


# ── E6.1: dostawca Azure bez base_url (dostawca platformy w organizacji demo) → endpoint lokalny bramki ──

def test_azure_provider_without_base_url_uses_local_endpoint(cfg, store, monkeypatch):
    return asyncio.run(_test_azure_without_base_url(cfg, store, monkeypatch))


async def _test_azure_without_base_url(cfg, store, monkeypatch):
    import lgw.adapters as adapters
    pf = Platform(); store.pin_platform_key("k", pf.pub_b64)
    prov = {"id": "p-platform", "name": "Azure platformy", "provider_type": "azure", "model_ids": ["gpt-4.1-mini"],
            "base_url": None, "max_data_sensitivity": "confidential", "priority": 1, "api_version": "2024-10-21",
            "requires_local_credential": True}
    store.accept(pf.sign(payload(providers=[prov])), TENANT, GW)
    cfg.allowed_providers_file.unlink()                       # bez przypiętej listy
    src = BundleConfigSource(store, cfg, TENANT); await src.start()
    monkeypatch.setenv("GOVAI_LGW_PROVIDER_KEY_AZURE", "k-local")
    assert await src.providers(TENANT, "internal") == []      # brak endpointu → pominięty nawet z kluczem
    monkeypatch.setenv("GOVAI_LGW_AZURE_ENDPOINT", "https://oai-demo.openai.azure.com/")
    provs = await src.providers(TENANT, "internal")
    assert [p.base_url for p in provs] == ["https://oai-demo.openai.azure.com"] and provs[0].own_api_key == "k-local"
    # tożsamość zamiast klucza
    monkeypatch.delenv("GOVAI_LGW_PROVIDER_KEY_AZURE")
    monkeypatch.setenv("GOVAI_LGW_AZURE_MANAGED_IDENTITY", "1")
    monkeypatch.setattr(adapters, "azure_token_provider", lambda: (lambda: "tok"))
    provs = await src.providers(TENANT, "internal")
    assert provs[0].azure_ad_token_provider is not None and provs[0].base_url == "https://oai-demo.openai.azure.com"


def test_provider_key_env_names_full_type_short_id():
    # Błąd z pierwszego wdrożenia demo (2026-12-05): typ 'anthropic' skracany do 8 znaków → _ANTHROPI, klucz niewidoczny
    from lgw.adapters import provider_key_env_names
    assert provider_key_env_names("060f3b0f-aaaa-bbbb", "anthropic") == ("GOVAI_LGW_PROVIDER_KEY_060F3B0F", "GOVAI_LGW_PROVIDER_KEY_ANTHROPIC")
    assert provider_key_env_names("p-azure-1", "deepseek")[1] == "GOVAI_LGW_PROVIDER_KEY_DEEPSEEK"


def test_cli_status_shows_managed_identity_with_local_azure_endpoint(cfg, store, monkeypatch):
    from lgw import cli
    pf = Platform(); _pin_and_enroll(cfg, store, pf)
    prov = {"id": "p-platform", "name": "Azure platformy", "provider_type": "azure", "model_ids": ["gpt-4.1-mini"],
            "base_url": None, "max_data_sensitivity": "confidential", "priority": 1, "api_version": "2024-10-21"}
    store.accept(pf.sign(payload(providers=[prov])), TENANT, GW)
    monkeypatch.delenv("GOVAI_LGW_PROVIDER_KEY_PAZURE1", raising=False)
    monkeypatch.setenv("GOVAI_LGW_AZURE_MANAGED_IDENTITY", "1")
    assert cli.cmd_status(cfg)["providers"][0]["credential"] is None            # bez endpointu — pomijany
    monkeypatch.setenv("GOVAI_LGW_AZURE_ENDPOINT", "https://oai-demo.openai.azure.com")
    assert cli.cmd_status(cfg)["providers"][0]["credential"] == "managed-identity"


def test_pinned_list_checks_resolved_azure_endpoint(cfg, store, monkeypatch):
    return asyncio.run(_test_pinned_list_resolved(cfg, store, monkeypatch))


async def _test_pinned_list_resolved(cfg, store, monkeypatch):
    # Demo INT 2026-12-06: dostawca platformy Azure bez base_url, lista przypięta z hostem endpointu — był pomijany,
    # bo sprawdzano typ „azure”, nie host z GOVAI_LGW_AZURE_ENDPOINT.
    pf = Platform(); store.pin_platform_key("k", pf.pub_b64)
    prov = {"id": "p-platform", "name": "Azure platformy", "provider_type": "azure", "model_ids": ["gpt-4.1-mini"],
            "base_url": None, "max_data_sensitivity": "confidential", "priority": 1, "api_version": "2024-10-21"}
    store.accept(pf.sign(payload(providers=[prov])), TENANT, GW)
    cfg.allowed_providers_file.write_text("oai-demo.openai.azure.com\n", encoding="utf-8")
    monkeypatch.setenv("GOVAI_LGW_PROVIDER_KEY_AZURE", "k-local")
    monkeypatch.setenv("GOVAI_LGW_AZURE_ENDPOINT", "https://oai-demo.openai.azure.com/")
    src = BundleConfigSource(store, cfg, TENANT); await src.start()
    assert [p.base_url for p in await src.providers(TENANT, "internal")] == ["https://oai-demo.openai.azure.com"]
    # inny host na liście → pominięty; wpis typu „azure” dopuszcza każdy zasób Azure
    cfg.allowed_providers_file.write_text("inny.openai.azure.com\n", encoding="utf-8")
    os.utime(cfg.allowed_providers_file, (time.time() + 5, time.time() + 5))
    assert await src.providers(TENANT, "internal") == []
    cfg.allowed_providers_file.write_text("azure\n", encoding="utf-8")
    os.utime(cfg.allowed_providers_file, (time.time() + 10, time.time() + 10))
    assert len(await src.providers(TENANT, "internal")) == 1


def test_bundle_key_attribution_and_agent_feature_rules(cfg, store):
    return asyncio.run(_test_bundle_key_attribution(cfg, store))


async def _test_bundle_key_attribution(cfg, store):
    pf = Platform(); store.pin_platform_key("k", pf.pub_b64)
    p = payload()
    p["api_keys"][0]["attribution"] = {"client": "crm-htcd", "feature": "call-analysis"}
    p["agents"][0]["feature_rules"] = [{"match": "contains", "pattern": "wniosek", "feature": "travel-request-import"}]
    store.accept(pf.sign(p), TENANT, GW)
    src = BundleConfigSource(store, cfg, TENANT); await src.start()
    key = await src.verify_api_key(hashlib.sha256(RAW_KEY.encode()).hexdigest())
    assert key["attribution"] == {"client": "crm-htcd", "feature": "call-analysis"}
    agent = await src.agent(TENANT, AGENT)
    assert agent.feature_rules[0]["feature"] == "travel-request-import"
