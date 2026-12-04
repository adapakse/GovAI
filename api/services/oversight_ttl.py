"""
Eskalacja przeterminowanych spraw nadzoru (plan local-gateway, E2.4).

Dotąd robiła to bramka hostowana (gateway/oversight.py: ttl_monitor_loop) — Local Gateway nie może,
bo decyzje nadzoru są w platformie, a bramki u klientów nie mają dostępu do bazy. Pętla działa więc
w API: co `intervals.ttl_monitor_seconds` zmienia sprawy pending z minionym TTL na escalated (tryb
platformy, ponad organizacjami) i publikuje zdarzenie live feed na kanał organizacji sprawy.
Jedna instancja eskaluje — bramka hostowana ma pętlę wyłączoną (gateway/runtime.py).
"""
from __future__ import annotations

import asyncio
import json
import logging

from database import platform_db
from repositories import oversight_repository as oversight_repo
from services import settings_service

logger = logging.getLogger(__name__)


async def escalate_once(redis) -> int:
    """Jedno przejście — zwraca liczbę eskalowanych spraw (testowalne bez pętli)."""
    async with platform_db():
        rows = await oversight_repo.escalate_expired()
    for row in rows:
        logger.warning("Sprawa nadzoru przeterminowana i eskalowana: id=%s organizacja=%s", row["id"], row["tenant_id"])
        if redis is not None:
            try:
                await redis.publish(
                    f"tenant:{row['tenant_id']}:oversight:escalated",
                    json.dumps({"oversight_id": str(row["id"]), "agent_id": str(row["agent_id"]),
                                "task_id": row["task_id"]}),
                )
            except Exception:
                logger.exception("Nie udało się opublikować eskalacji %s", row["id"])
    return len(rows)


async def ttl_loop(redis) -> None:
    while True:
        try:
            await escalate_once(redis)
        except Exception:
            logger.exception("Błąd pętli eskalacji TTL nadzoru")
        await asyncio.sleep(settings_service.get_int("intervals.ttl_monitor_seconds", 60))
