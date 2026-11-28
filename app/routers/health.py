import os

from fastapi import APIRouter, status
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.config import get_settings
from app.routers.common import RedisDep, SessionDep

router = APIRouter(tags=["health"])


@router.get("/health/live", summary="Liveness: процес живий і відповідає (без перевірки залежностей)")
async def liveness() -> dict:
    # Використовується Docker healthcheck. Не перевіряє БД: якщо впала БД, перезапуск
    # інстансу не допоможе, а лише створить «шторм» рестартів.
    return {"status": "alive", "instance": get_settings().instance_id, "pid": os.getpid()}


@router.get("/health", summary="Readiness: чи готовий інстанс приймати трафік (БД, Redis)")
async def health(session: SessionDep, redis: RedisDep) -> JSONResponse:
    """Readiness-check для балансувальника (HAProxy: option httpchk GET /health).

    503 → HAProxy виключає вузол з пулу; 200 → повертає.
    """
    try:
        await session.execute(text("SELECT 1"))
        database = "ok"
    except Exception:  # noqa: BLE001 — health-check має відповісти, а не впасти
        database = "unavailable"
    try:
        await redis.ping()
        redis_state = "ok"
    except Exception:  # noqa: BLE001
        redis_state = "unavailable"

    # Без БД інстанс марний (503 → балансувальник/оркестратор знімає його з ротації).
    # Без Redis — працює частково: каталог доступний, сесії ні (degraded).
    healthy = database == "ok"
    return JSONResponse(
        status_code=status.HTTP_200_OK if healthy else status.HTTP_503_SERVICE_UNAVAILABLE,
        content={
            "status": "ok" if healthy and redis_state == "ok" else ("degraded" if healthy else "down"),
            "instance": get_settings().instance_id,
            "pid": os.getpid(),
            "database": database,
            "redis": redis_state,
        },
    )
