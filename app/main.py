"""Точка входу FastAPI-застосунку WatchTrack."""

import asyncio
import logging
import os
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError

from app.cache import cache_redis
from app.config import get_settings
from app.db_routing import after_request, close_engines, is_connection_failure, node_breaker
from app.errors import register_exception_handlers
from app.redis_client import redis
from app.routers import auth, health, lab, me, titles, tracking, users

settings = get_settings()
logging.basicConfig(
    level=settings.log_level,
    format=f"%(asctime)s [{settings.instance_id}] %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("watchtrack")


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    logger.info(
        "Instance %s (pid %s) started; synthetic delay %s ms; lab endpoints %s",
        settings.instance_id,
        os.getpid(),
        settings.synthetic_delay_ms,
        "on" if settings.enable_lab_endpoints else "off",
    )
    yield
    # Graceful shutdown: закриваємо пули з'єднань. Бізнес-стану в пам'яті немає — зберігати нічого.
    await redis.aclose()
    await cache_redis.aclose()
    await close_engines()


app = FastAPI(
    title="WatchTrack API",
    version="0.6.0",
    description=(
        "Трекер фільмів і серіалів. ЛР2: stateless-архітектура — сесії, кеш і лічильники винесено в Redis, "
        "кожен інстанс взаємозамінний. Заголовок X-Instance-ID показує, який вузол обробив запит. "
        "ЛР4: розподілений кеш (Cache-Aside) для каталогу й трендів, заголовки X-Cache / X-Cache-Key."
    ),
    lifespan=lifespan,
)
register_exception_handlers(app)


@app.middleware("http")
async def instance_headers(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    """X-Instance-ID — який вузол обробив запит; X-Worker-PID — який процес усередині нього."""
    started = time.perf_counter()
    if settings.synthetic_delay_ms and request.url.path.startswith("/api/"):
        # ЛР3: імітація деградованого (повільного) вузла. /health не уповільнюється —
        # вузол «живий», але повільний: саме такий випадок і має обробляти Least Connections.
        await asyncio.sleep(settings.synthetic_delay_ms / 1000)
    response = await call_next(request)
    # ЛР6: після запису — LSN для Read-After-Write (до відправлення відповіді), заголовки X-DB-*.
    await after_request(request, response.headers)
    response.headers["X-Instance-ID"] = settings.instance_id
    response.headers["X-Worker-PID"] = str(os.getpid())
    response.headers["X-Process-Time-Ms"] = f"{(time.perf_counter() - started) * 1000:.1f}"
    return response


async def _db_node_failed(request: Request, exc: Exception) -> JSONResponse:
    """ЛР6: вузол БД упав посеред запиту (з'єднання беруться ліниво для кешованих читань).

    Позначаємо вузол недоступним (наступні запити підуть на інший) і повертаємо контрольовану
    помилку 503 замість 500 — backend-сервіс не падає.
    """
    route = getattr(request.state, "db_route", None)
    if route is None or not is_connection_failure(exc):
        logger.exception("Unhandled error", exc_info=exc)
        return JSONResponse(
            status_code=500, content={"error": {"code": "internal_error", "message": "Internal server error"}}
        )
    node_breaker(route.node).trip(exc)
    return JSONResponse(
        status_code=503,
        headers={"Retry-After": "1", "X-DB-Node": route.node},
        content={
            "error": {"code": "database_unavailable", "message": f"DB node {route.node} is unavailable"}
        },
    )


app.add_exception_handler(OSError, _db_node_failed)
app.add_exception_handler(DBAPIError, _db_node_failed)

api_v1 = APIRouter(prefix="/api/v1")
api_v1.include_router(auth.router)
api_v1.include_router(me.router)
api_v1.include_router(users.router)
api_v1.include_router(titles.router)
api_v1.include_router(tracking.router)
if settings.enable_lab_endpoints:
    api_v1.include_router(lab.router)

app.include_router(health.router)
app.include_router(api_v1)
