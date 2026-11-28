import os

from fastapi import APIRouter, status
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.config import get_settings
from app.routers.common import RedisDep, SessionDep

router = APIRouter(tags=["health"])


@router.get("/health", summary="Стан інстансу та його з'єднань із БД і Redis")
async def health(session: SessionDep, redis: RedisDep) -> JSONResponse:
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
