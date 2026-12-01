import os

from fastapi import APIRouter, status
from fastapi.responses import JSONResponse

from app.cache import cache
from app.config import get_settings
from app.db_routing import probe_nodes
from app.routers.common import RedisDep

router = APIRouter(tags=["health"])


@router.get("/health/live", summary="Liveness: процес живий і відповідає (без перевірки залежностей)")
async def liveness() -> dict:
    # Використовується Docker healthcheck. Не перевіряє БД: якщо впала БД, перезапуск
    # інстансу не допоможе, а лише створить «шторм» рестартів.
    return {"status": "alive", "instance": get_settings().instance_id, "pid": os.getpid()}


@router.get("/health", summary="Readiness: чи готовий інстанс приймати трафік (primary, репліка, Redis, кеш)")
async def health(redis: RedisDep) -> JSONResponse:
    """Readiness-check для балансувальника (HAProxy: option httpchk GET /health, щосекунди).

    ЛР6: вузол корисний, поки доступний ХОЧА Б ОДИН вузол БД:
      * primary + replica   → 200 "ok"            (read-write, читання розвантажені на репліку);
      * лише primary        → 200 "degraded"      (усе читання на primary — Primary Fallback);
      * лише replica        → 200 "read-only"     (записи → 503 read_only_mode, читання працюють);
      * жодного             → 503 "down"          (HAProxy знімає вузол з ротації).
    Заодно оновлює circuit breaker'и вузлів БД, тож про відмову інстанс дізнається за ~1 с.
    """
    nodes = await probe_nodes()
    try:
        await redis.ping()
        redis_state = "ok"
    except Exception:  # noqa: BLE001 — health-check має відповісти, а не впасти
        redis_state = "unavailable"
    # Кеш — необов'язкова залежність (ЛР4): на код відповіді не впливає.
    cache_state = "ok" if await cache.ping() else "unavailable (direct DB reads)"

    primary_ok = nodes["primary"] == "ok"
    replica_ok = nodes["replica"] == "ok"
    replica_expected = nodes["replica"] != "not configured" and get_settings().read_from_replica
    if primary_ok and (replica_ok or not replica_expected) and redis_state == "ok":
        state = "ok"
    elif primary_ok or replica_ok:
        state = "read-only" if not primary_ok else "degraded"
    else:
        state = "down"
    return JSONResponse(
        status_code=status.HTTP_200_OK if primary_ok or replica_ok else status.HTTP_503_SERVICE_UNAVAILABLE,
        content={
            "status": state,
            "instance": get_settings().instance_id,
            "pid": os.getpid(),
            "database": nodes["primary"],
            "replica": nodes["replica"] if replica_expected else "not used (single primary)",
            "mode": "read-write" if primary_ok else ("read-only" if replica_ok else "unavailable"),
            "redis": redis_state,
            "cache": cache_state,
        },
    )
