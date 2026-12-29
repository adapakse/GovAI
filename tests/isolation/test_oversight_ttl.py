"""
Eskalacja przeterminowanych spraw nadzoru w API (E2.4): sprawa org A z minionym TTL → escalated,
zdarzenie na kanale A, org B nietknięta; sprawa z przyszłym TTL zostaje pending.
"""
from __future__ import annotations

import asyncio
import json
import uuid

import websockets

from conftest import WS_URL, admin_fetch, admin_val, wait_for


def _insert_case(org, ttl_sql: str) -> str:
    oid = str(uuid.uuid4())
    admin_fetch(
        f"""INSERT INTO oversight_queue (id, tenant_id, agent_id, task_id, decision_type, agent_decision,
                                         status, ttl_expires_at)
            VALUES ($1, $2, $3, $4, 'llm_call', 'test ttl', 'pending', {ttl_sql})""",
        uuid.UUID(oid), uuid.UUID(org.id), uuid.UUID(org.agent_id), f"ttl-{oid[:8]}")
    return oid


def test_expired_case_is_escalated_only_in_its_org(org_a, org_b):
    ids: dict[str, str] = {}

    async def scenario():
        received = []
        stop = asyncio.Event()
        ws = await websockets.connect(f"{WS_URL}/ws/live-feed")
        await ws.send(json.dumps({"type": "auth", "token": org_a.token}))
        assert json.loads(await asyncio.wait_for(ws.recv(), timeout=5)) == {"type": "ready"}
        # sprawy wstawiamy dopiero po "ready" (subskrypcja aktywna) — inaczej pętla TTL mogła je eskalować,
        # zanim kanał słuchał, i test gubił zdarzenie (niestabilny w CI)
        ids["expired_a"] = await asyncio.to_thread(_insert_case, org_a, "NOW() - INTERVAL '1 minute'")
        ids["future_a"] = await asyncio.to_thread(_insert_case, org_a, "NOW() + INTERVAL '1 hour'")
        ids["expired_b"] = await asyncio.to_thread(_insert_case, org_b, "NOW() - INTERVAL '1 minute'")
        async with ws:
            async def collect():
                while not stop.is_set():
                    try:
                        received.append(json.loads(await asyncio.wait_for(ws.recv(), timeout=0.5)))
                    except asyncio.TimeoutError:
                        continue
                    except websockets.ConnectionClosed:
                        return
            task = asyncio.create_task(collect())
            # pętla API działa co intervals.ttl_monitor_seconds (60 s domyślnie) — czekamy do 75 s
            await asyncio.to_thread(
                wait_for, "SELECT 1 FROM oversight_queue WHERE id = $1 AND status = 'escalated'",
                uuid.UUID(ids["expired_a"]), timeout=75.0)
            await asyncio.sleep(2.0)
            stop.set()
            await task
        return received

    try:
        received = asyncio.run(scenario())
        expired_a, future_a, expired_b = ids["expired_a"], ids["future_a"], ids["expired_b"]
        assert admin_val("SELECT status::text FROM oversight_queue WHERE id = $1", uuid.UUID(expired_a)) == "escalated"
        assert admin_val("SELECT status::text FROM oversight_queue WHERE id = $1", uuid.UUID(future_a)) == "pending"
        # B też eskalowana (pętla jest ponad organizacjami), ale zdarzenie B nie trafia do A
        assert admin_val("SELECT status::text FROM oversight_queue WHERE id = $1", uuid.UUID(expired_b)) == "escalated"
        mine = [e for e in received if e.get("type") == "oversight:escalated"]
        assert any((e.get("payload") or {}).get("oversight_id") == expired_a for e in mine), received
        assert not any(expired_b in json.dumps(e) for e in received), "A dostał eskalację sprawy B"
    finally:
        admin_fetch("DELETE FROM oversight_queue WHERE id = ANY($1::uuid[])",
                    [uuid.UUID(x) for x in ids.values()])
