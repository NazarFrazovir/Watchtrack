"""ЛР3: синтетичне навантаження для експериментів з балансуванням.

GET /api/v1/lab/work?cpu_ms=10&io_ms=0&slow_instance=api-3&slow_ms=200

* cpu_ms        — «спалити» CPU: блокує event loop, як справжній CPU-bound обробник
                  (один процес обслуговує ≈1000/cpu_ms запитів/с — видно ефект масштабування);
* io_ms         — асинхронне очікування (імітація запиту до зовнішнього сервісу);
* slow_instance / slow_ms — додаткова затримка лише на вказаному інстансі
                  (асиметричне навантаження без перезапуску контейнерів).

ЛР4: /lab/cache/stats (метрики кешу), DELETE /lab/cache (холодний старт).
ЛР5: /lab/env (специфікація середовища для звіту), /lab/db-stats (навантаження на БД і пул
     з'єднань — k6 опитує його щосекунди під час тесту, щоб знайти вузьке місце).

Увімкнено лише при ENABLE_LAB_ENDPOINTS=true. Жодного стану не зберігає.
"""

import asyncio
import os
import time
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Query
from redis.exceptions import RedisError
from sqlalchemy import text

from app.cache import KEY_PREFIX, METRICS_KEY, cache
from app.config import get_settings
from app.database import engine, replica_engine
from app.routers.common import SessionDep

router = APIRouter(prefix="/lab", tags=["lab (ЛР3–ЛР5, навчальний стенд)"])


def _burn_cpu(ms: int) -> None:
    deadline = time.perf_counter() + ms / 1000
    x = 0
    while time.perf_counter() < deadline:
        x += 1


@router.get("/work", summary="Синтетичний запит із заданим CPU/IO-навантаженням")
async def work(
    cpu_ms: Annotated[int, Query(ge=0, le=1000)] = 0,
    io_ms: Annotated[int, Query(ge=0, le=10_000)] = 0,
    slow_instance: Annotated[str | None, Query(max_length=64)] = None,
    slow_ms: Annotated[int, Query(ge=0, le=10_000)] = 0,
) -> dict:
    instance = get_settings().instance_id
    started = time.perf_counter()
    if cpu_ms:
        _burn_cpu(cpu_ms)
    delay = io_ms + (slow_ms if slow_instance == instance else 0)
    if delay:
        await asyncio.sleep(delay / 1000)
    return {
        "instance": instance,
        "cpu_ms": cpu_ms,
        "io_ms": io_ms,
        "slowed": slow_instance == instance and slow_ms > 0,
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
    }


# ---------------------------------- ЛР4: кеш ----------------------------------------


@router.get("/cache/stats", summary="ЛР4: метрики кешу (HIT/MISS/інвалідації) з усіх інстансів")
async def cache_stats() -> dict:
    """Лічильники спільні для всіх інстансів (HINCRBY у Redis-кеші) + стан самого Redis."""
    try:
        raw = await cache.redis.hgetall(METRICS_KEY)
        info = await cache.redis.info()
        keys = await cache.redis.dbsize()
    except RedisError as exc:
        return {"cache": "unavailable", "error": str(exc)}

    counters = {k: int(v) for k, v in raw.items()}
    entities = sorted({k.split(":")[0] for k in counters if ":" in k})
    per_entity = {}
    for entity in entities:
        lookups = counters.get(f"{entity}:lookups", 0)
        misses = counters.get(f"{entity}:misses", 0)
        hits = max(lookups - misses, 0)
        per_entity[entity] = {
            "lookups": lookups,
            "hits": hits,
            "misses": misses,
            "hit_ratio": round(hits / lookups, 3) if lookups else None,
        }
    return {
        "cache": "ok",
        "entities": per_entity,
        "invalidations": counters.get("invalidations", 0),
        "redis": {
            "keys": keys,
            "used_memory": info.get("used_memory_human"),
            "maxmemory": info.get("maxmemory_human"),
            "maxmemory_policy": info.get("maxmemory_policy"),
            "evicted_keys": info.get("evicted_keys"),
            "expired_keys": info.get("expired_keys"),
        },
    }


@router.delete("/cache", summary="ЛР4: очистити кеш (холодний старт для демонстрації). Метрики лишаються")
async def cache_flush() -> dict:
    deleted = 0
    try:
        async for key in cache.redis.scan_iter(match=f"{KEY_PREFIX}:*", count=500):
            if key != METRICS_KEY:
                deleted += await cache.redis.unlink(key)
    except RedisError as exc:
        return {"cache": "unavailable", "error": str(exc)}
    return {"cache": "ok", "deleted_keys": deleted}


@router.delete("/cache/metrics", summary="ЛР4: обнулити лічильники HIT/MISS")
async def cache_metrics_reset() -> dict:
    try:
        await cache.redis.delete(METRICS_KEY)
    except RedisError as exc:
        return {"cache": "unavailable", "error": str(exc)}
    return {"cache": "ok"}


# ------------------------------- ЛР5: навантажувальне тестування -------------------------------


def _read(path: str) -> str | None:
    try:
        return Path(path).read_text().strip()
    except OSError:
        return None


def _container_limits() -> dict:
    """Ліміти контейнера з cgroup v2 (docker compose deploy.resources.limits) і ресурси VM Docker."""
    cpu_max = _read("/sys/fs/cgroup/cpu.max")  # "100000 100000" → 1.0 CPU; "max 100000" → без ліміту
    cpus = None
    if cpu_max and not cpu_max.startswith("max"):
        quota, period = cpu_max.split()
        cpus = round(int(quota) / int(period), 2)
    mem_max = _read("/sys/fs/cgroup/memory.max")
    mem_limit_mb = int(mem_max) // 2**20 if mem_max and mem_max.isdigit() else None
    host_mem_mb = None
    meminfo = _read("/proc/meminfo") or ""
    for line in meminfo.splitlines():
        if line.startswith("MemTotal:"):
            host_mem_mb = int(line.split()[1]) // 1024
    return {
        "cpu_limit": cpus,
        "memory_limit_mb": mem_limit_mb,
        "host_cpus": os.cpu_count(),
        "host_memory_mb": host_mem_mb,
    }


@router.get("/env", summary="ЛР5: специфікація середовища (ресурси, пул з'єднань, БД, кеш)")
async def environment(session: SessionDep) -> dict:
    settings = get_settings()
    pg = (
        await session.execute(
            text(
                "SELECT current_setting('server_version'), current_setting('max_connections'), "
                "current_setting('shared_buffers'), current_setting('work_mem')"
            )
        )
    ).one()
    try:
        info = await cache.redis.info("memory")
        cache_state = {
            "status": "ok",
            "maxmemory": info.get("maxmemory_human"),
            "policy": info.get("maxmemory_policy"),
        }
    except RedisError:
        cache_state = {"status": "unavailable"}
    return {
        "instance": settings.instance_id,
        "container": _container_limits(),
        "web_concurrency": int(os.getenv("WEB_CONCURRENCY", "1")),
        "db_pool": {"pool_size": settings.db_pool_size, "max_overflow": settings.db_max_overflow},
        "postgres": {
            "version": pg[0],
            "max_connections": int(pg[1]),
            "shared_buffers": pg[2],
            "work_mem": pg[3],
        },
        "cache": cache_state,
        "cache_ttl_title_seconds": settings.cache_ttl_title_seconds,
        # ЛР6: топологія БД, на якій знято результат (для порівняння Single Primary vs Primary+Replica)
        "db_topology": "primary+replica" if replica_engine is not None else "single-primary",
    }


@router.get("/db-stats", summary="ЛР5–ЛР6: навантаження на primary і репліку, лаг реплікації (знімок)")
async def db_stats(session: SessionDep) -> dict:
    """Лічильники для пошуку вузького місця під час тесту (k6 опитує щосекунди).

    xacts / tuples — накопичувальні лічильники pg_stat_database (k6 рахує різницю → транзакцій/с);
    connections / active / lock_waits — поточний стан pg_stat_activity; pool_* — пул інстансу.
    ЛР6: replica_* — те саме для репліки (на hot standby pg_stat_database рахує читання, виконані
    на ній), replication_lag_* — наскільки репліка відстає від primary (pg_stat_replication).
    """
    row = (await session.execute(text(_ACTIVITY_SQL))).one()
    lag = (
        await session.execute(
            text(
                "SELECT max(pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn))::bigint, "
                "max(EXTRACT(EPOCH FROM replay_lag) * 1000) FROM pg_stat_replication"
            )
        )
    ).one()
    pool = engine.pool
    result = {
        "instance": get_settings().instance_id,
        "ts": time.time(),
        "xacts": int(row[0] or 0),
        "tuples": int(row[1] or 0),
        "connections": int(row[2]),
        "active": int(row[3]),
        "lock_waits": int(row[4]),
        "pool_checked_out": pool.checkedout(),
        "pool_size": pool.size(),
        "pool_overflow": max(pool.overflow(), 0),
        "replication_lag_bytes": int(lag[0]) if lag[0] is not None else None,
        "replication_lag_ms": round(float(lag[1]), 1) if lag[1] is not None else 0.0,
        "replica_status": "not configured" if replica_engine is None else "unavailable",
    }
    if replica_engine is not None:
        try:
            async with replica_engine.connect() as conn:
                r = (await conn.execute(text(_ACTIVITY_SQL))).one()
            result.update(
                replica_status="ok",
                replica_xacts=int(r[0] or 0),
                replica_tuples=int(r[1] or 0),
                replica_connections=int(r[2]),
                replica_active=int(r[3]),
                replica_pool_checked_out=replica_engine.pool.checkedout(),
            )
        except Exception:  # noqa: BLE001 — метрика допоміжна, відмова репліки — теж результат
            pass
    return result


_ACTIVITY_SQL = """
    WITH db AS (SELECT * FROM pg_stat_database WHERE datname = current_database())
    SELECT
      (SELECT xact_commit + xact_rollback FROM db),
      (SELECT tup_returned + tup_fetched FROM db),
      count(*) FILTER (WHERE backend_type = 'client backend'),
      count(*) FILTER (WHERE backend_type = 'client backend' AND state = 'active'
                       AND pid <> pg_backend_pid()),
      count(*) FILTER (WHERE wait_event_type = 'Lock')
    FROM pg_stat_activity
"""


# ------------------------------------ ЛР6: реплікація ------------------------------------


@router.get("/replication", summary="ЛР6: топологія і стан реплікації (primary, репліка, лаг, маршрутизація)")
async def replication_status() -> dict:
    out: dict = {"read_from_replica": get_settings().read_from_replica and replica_engine is not None}
    try:
        async with engine.connect() as conn:
            primary = (
                await conn.execute(
                    text(
                        "SELECT pg_is_in_recovery(), pg_current_wal_lsn()::text, current_setting('wal_level')"
                    )
                )
            ).one()
            standbys = (
                await conn.execute(
                    text(
                        """
                        SELECT application_name, client_addr::text, state, sync_state,
                               sent_lsn::text, write_lsn::text, flush_lsn::text, replay_lsn::text,
                               pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn)::bigint,
                               EXTRACT(EPOCH FROM replay_lag) * 1000
                        FROM pg_stat_replication
                        """
                    )
                )
            ).all()
        out["primary"] = {
            "status": "ok",
            "in_recovery": primary[0],
            "current_lsn": primary[1],
            "wal_level": primary[2],
            "standbys": [
                {
                    "application_name": s[0],
                    "client_addr": s[1],
                    "state": s[2],
                    "sync_state": s[3],
                    "sent_lsn": s[4],
                    "write_lsn": s[5],
                    "flush_lsn": s[6],
                    "replay_lsn": s[7],
                    "lag_bytes": s[8],
                    "replay_lag_ms": round(float(s[9]), 1) if s[9] is not None else 0.0,
                }
                for s in standbys
            ],
        }
    except Exception as exc:  # noqa: BLE001
        out["primary"] = {"status": "unavailable", "error": exc.__class__.__name__}
    if replica_engine is None:
        out["replica"] = {"status": "not configured"}
        return out
    try:
        async with replica_engine.connect() as conn:
            r = (
                await conn.execute(
                    text(
                        "SELECT pg_is_in_recovery(), pg_last_wal_receive_lsn()::text, "
                        "pg_last_wal_replay_lsn()::text, pg_last_xact_replay_timestamp()::text, "
                        "current_setting('recovery_min_apply_delay'), "
                        "current_setting('transaction_read_only')"
                    )
                )
            ).one()
        out["replica"] = {
            "status": "ok",
            "in_recovery": r[0],
            "receive_lsn": r[1],
            "replay_lsn": r[2],
            "last_replay_at": r[3],
            "apply_delay": r[4],
            "read_only": r[5],
        }
    except Exception as exc:  # noqa: BLE001
        out["replica"] = {"status": "unavailable", "error": exc.__class__.__name__}
    return out


@router.put(
    "/replication/delay", summary="ЛР6: штучна затримка застосування WAL на репліці (Replication Lag)"
)
async def replication_delay(ms: Annotated[int, Query(ge=0, le=60_000)]) -> dict:
    """recovery_min_apply_delay: репліка отримує WAL одразу, але застосовує зміни із затримкою.

    Так затримку реплікації можна відтворити детерміновано (у реальності вона виникає під
    навантаженням, через мережу чи довгі запити на репліці). 0 — вимкнути.
    """
    if replica_engine is None:
        return {"status": "replica not configured"}
    async with replica_engine.connect() as conn:
        conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
        await conn.execute(text(f"ALTER SYSTEM SET recovery_min_apply_delay = '{int(ms)}ms'"))
        await conn.execute(text("SELECT pg_reload_conf()"))
    return {"status": "ok", "recovery_min_apply_delay_ms": ms}
