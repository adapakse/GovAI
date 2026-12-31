"""
Klient Redis bramki odporny na połączenia zerwane w czasie bezczynności.

Redis działa na VM danych (10.50.2.10) za siecią Container Apps. Połączenie bezczynne przez kilka minut potrafi
zniknąć bez RST: pierwsze polecenie po przerwie czekało wtedy na timeout TCP (minuty — „aplikacja budzi się
po bezczynności”), a połączenie z zamkniętym transportem wracało do puli i psuło kolejne polecenia
(RuntimeError „the handler is closed”, PROD 28–31.12.2026; w bramce publikacja nadzoru i audytu). Dlatego:
- keepalive TCP co 30 s utrzymuje połączenie i wykrywa martwe w ok. 1 min,
- health check (PING przed poleceniem na połączeniu bezczynnym dłużej niż 30 s) odnawia je przed użyciem,
- błąd połączenia, timeout albo zamknięty transport (RuntimeError uvloop) rozłącza połączenie i ponawia polecenie.
"""
from __future__ import annotations

import socket

import redis.asyncio as aioredis
from redis.asyncio.retry import Retry
from redis.backoff import ExponentialBackoff
from redis.exceptions import ConnectionError as RedisConnectionError, TimeoutError as RedisTimeoutError

HEALTH_CHECK_INTERVAL_S = 30
CONNECT_TIMEOUT_S = 5
RETRIES = 3


def _keepalive_options() -> dict[int, int]:
    """Keepalive po 30 s bezczynności, próby co 10 s, rozłączenie po 3 nieudanych (opcje tylko w Linuksie)."""
    options: dict[int, int] = {}
    for name, value in (("TCP_KEEPIDLE", 30), ("TCP_KEEPINTVL", 10), ("TCP_KEEPCNT", 3)):
        if hasattr(socket, name):
            options[getattr(socket, name)] = value
    return options


async def create_redis(url: str) -> aioredis.Redis:
    return await aioredis.from_url(
        url,
        decode_responses=True,
        health_check_interval=HEALTH_CHECK_INTERVAL_S,
        socket_connect_timeout=CONNECT_TIMEOUT_S,
        socket_keepalive=True,
        socket_keepalive_options=_keepalive_options(),
        retry=Retry(ExponentialBackoff(cap=1, base=0.1), RETRIES),
        retry_on_error=[RedisConnectionError, RedisTimeoutError, RuntimeError],
    )
