"""ЛР6: Read/Write Separation на рівні Data Access Layer (Multi-Pool Manager).

Два пули з'єднань (app.database): primary — для записів і строгих читань, replica — для
читань, яким досить eventual consistency. Кожен ендпоінт декларує, якої консистентності він
потребує, через тип залежності, а роутер вирішує, на який вузол піти:

    Consistency          Куди                                                     Приклади
    -------------------  -------------------------------------------------------  ----------------------------
    WRITE                лише primary; primary недоступний → 503 read_only_mode    POST/PUT/PATCH/DELETE
    STRONG               лише primary                                             вхід, /auth/me
    READ_YOUR_WRITES     репліка, якщо вона вже відтворила записи ЦЬОГО            /me/titles, прогрес,
                         користувача (звірка LSN), інакше primary                  /me/stats
    EVENTUAL             репліка; primary — лише якщо репліка недоступна           публічні профілі й списки,
                         (Primary Fallback)                                        тренди, звіти
    PRIMARY_PREFERRED    primary; репліка — лише якщо primary недоступний          заповнення кешу каталогу
                         (Read-Only Mode)

Read-After-Write Consistency (Session Sticky Routing + LSN verification):
    після запису користувача middleware кладе в Redis  rw:lsn:user:<id> = LSN primary  (TTL 30 с);
    поки ключ живий, його READ_YOUR_WRITES-читання перевіряють pg_last_wal_replay_lsn() репліки:
    репліка вже відтворила цей LSN → читаємо з неї, ще ні → з primary. Ключ у Redis, а не в
    пам'яті процесу, тож правило діє на будь-якому інстансі (stateless, ЛР2).

Кожна відповідь має заголовки  X-DB-Node: primary|replica  і  X-DB-Route: <причина>.
"""

import contextlib
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Final

from fastapi import Depends, Request
from redis.exceptions import RedisError
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cache import cache
from app.config import get_settings
from app.database import ReplicaSessionFactory, SessionFactory, engine, replica_engine
from app.errors import DatabaseUnavailableError, ReadOnlyModeError
from app.redis_client import redis
from app.routers.common import Auth, CacheBypass

logger = logging.getLogger("watchtrack.db")

RYW_PREFIX: Final = "rw:lsn:user:"
PRIMARY_LSN_SQL: Final = text("SELECT pg_wal_lsn_diff(pg_current_wal_lsn(), '0/0')::bigint")
REPLAY_LSN_SQL: Final = text("SELECT pg_wal_lsn_diff(pg_last_wal_replay_lsn(), '0/0')::bigint")

# Помилки, що означають «вузол недоступний» (зупинений контейнер, обрив, таймаут з'єднання).
CONNECTION_ERRORS: Final = (OSError, ConnectionError, InterfaceError, OperationalError)


class Consistency(StrEnum):
    WRITE = "write"
    STRONG = "strong"
    READ_YOUR_WRITES = "read-your-writes"
    EVENTUAL = "eventual"
    PRIMARY_PREFERRED = "primary-preferred"


# ------------------------------------ Стан вузлів ------------------------------------


class NodeBreaker:
    """Circuit breaker вузла БД: після помилки з'єднання N секунд вузол не пробуємо.

    Технічний стан процесу (як пул з'єднань), не бізнес-дані: впливає лише на маршрут запиту.
    Health check HAProxy (/health щосекунди) перевіряє обидва вузли, тож breaker кожного
    інстансу дізнається про відмову вузла приблизно за 1 с, ще до запитів користувачів.
    """

    def __init__(self, name: str, configured: bool) -> None:
        self.name = name
        self.configured = configured
        self._down_until = 0.0

    @property
    def available(self) -> bool:
        return self.configured and time.monotonic() >= self._down_until

    def trip(self, exc: BaseException) -> None:
        if time.monotonic() >= self._down_until:
            logger.warning("DB node %s unavailable (%s) → rerouting", self.name, exc.__class__.__name__)
        self._down_until = time.monotonic() + get_settings().db_node_retry_seconds

    def recovered(self) -> None:
        if self._down_until:
            logger.info("DB node %s is back", self.name)
            self._down_until = 0.0


primary_node = NodeBreaker("primary", configured=True)
replica_node = NodeBreaker("replica", configured=replica_engine is not None)


def node_breaker(node: str) -> NodeBreaker:
    return primary_node if node == "primary" else replica_node


# ---------------------------------------- LSN ----------------------------------------


async def primary_lsn() -> int:
    async with engine.connect() as conn:
        return int(await conn.scalar(PRIMARY_LSN_SQL))


async def replica_replay_lsn(session: AsyncSession) -> int:
    return int(await session.scalar(REPLAY_LSN_SQL) or 0)


async def remember_write(user_id: int) -> None:
    """Після COMMIT: LSN, який мусить відтворити репліка, перш ніж цей користувач читатиме з неї."""
    try:
        lsn = await primary_lsn()
        await redis.set(f"{RYW_PREFIX}{user_id}", lsn, ex=get_settings().read_your_writes_ttl_seconds)
    except (RedisError, *CONNECTION_ERRORS) as exc:
        logger.warning("Read-your-writes marker not stored for user %s: %s", user_id, exc)


async def required_lsn(user_id: int) -> int | None:
    """LSN останнього запису користувача (None — записів за TTL не було). Помилка Redis → -1 (на primary)."""
    try:
        value = await redis.get(f"{RYW_PREFIX}{user_id}")
    except RedisError:
        return -1
    return int(value) if value is not None else None


# ------------------------------------- Маршрут --------------------------------------


@dataclass
class Route:
    node: str  # primary | replica
    reason: str


def _plan(consistency: Consistency) -> list[tuple[str, str]]:
    """Порядок вузлів і причина для кожного варіанта."""
    if consistency in (Consistency.WRITE, Consistency.STRONG):
        return [("primary", consistency.value)]
    if consistency is Consistency.PRIMARY_PREFERRED:
        return [("primary", "primary-preferred"), ("replica", "primary-down:read-only")]
    # EVENTUAL і READ_YOUR_WRITES: спершу репліка, потім primary (Primary Fallback)
    return [("replica", consistency.value), ("primary", "replica-down:fallback")]


def _factory(node: str) -> async_sessionmaker | None:
    return SessionFactory if node == "primary" else ReplicaSessionFactory


async def open_session(
    request: Request, consistency: Consistency, *, user_id: int | None = None, eager: bool = True
) -> AsyncSession:
    """Сесія на вибраному вузлі. eager=True — одразу бере з'єднання, щоб при відмові вузла
    прозоро перейти на інший (fallback) ще до виконання запиту ендпоінта."""
    if not get_settings().read_from_replica or not replica_node.configured:
        plan = (
            [("primary", "single-primary")]
            if consistency is not Consistency.WRITE
            else [("primary", "write")]
        )
    else:
        plan = _plan(consistency)

    last_error: BaseException | None = None
    for i, (node, reason) in enumerate(plan):
        breaker = node_breaker(node)
        factory = _factory(node)
        is_last = i == len(plan) - 1
        # Вузол із відкритим breaker'ом пропускаємо, якщо є запасний; останній варіант пробуємо
        # завжди — можливо, вузол уже піднявся (з'єднання з упалим вузлом відмовляє швидко).
        if factory is None or (not breaker.available and not is_last):
            continue
        session = factory()
        try:
            if eager:
                await session.connection()
                if node == "replica" and consistency is Consistency.READ_YOUR_WRITES and user_id is not None:
                    need = await required_lsn(user_id)
                    if need == -1:
                        # Redis недоступний: не знаємо, чи писав користувач → безпечніше primary.
                        await session.close()
                        return await _primary_for_ryw(request, reason="read-your-writes:marker-unknown")
                    if need is not None:
                        replayed = await replica_replay_lsn(session)
                        if replayed < need:
                            # Репліка ще не відтворила запис користувача → читаємо з primary.
                            await session.close()
                            return await _primary_for_ryw(request, lag_bytes=need - replayed)
                        reason = "read-your-writes:replica-caught-up"
            breaker.recovered()
        except CONNECTION_ERRORS as exc:
            breaker.trip(exc)
            await session.close()
            last_error = exc
            continue
        request.state.db_route = Route(node, reason)
        if consistency is Consistency.WRITE:
            _track_commits(request, session)
        return session

    if consistency is Consistency.WRITE:
        raise ReadOnlyModeError(
            "Primary database is unavailable: the service is in read-only mode"
        ) from last_error
    if consistency is Consistency.STRONG:
        raise DatabaseUnavailableError(
            "Primary database is unavailable: this operation needs strongly consistent data"
        ) from last_error
    raise DatabaseUnavailableError("Database is unavailable, retry later") from last_error


async def _primary_for_ryw(request: Request, lag_bytes: int = 0, reason: str | None = None) -> AsyncSession:
    session = SessionFactory()
    try:
        await session.connection()
        primary_node.recovered()
    except CONNECTION_ERRORS as exc:
        primary_node.trip(exc)
        await session.close()
        raise DatabaseUnavailableError(
            "Primary is unavailable and the replica is behind your last write"
        ) from exc
    request.state.db_route = Route("primary", reason or f"read-your-writes:replica-behind-{lag_bytes}B")
    return session


def _track_commits(request: Request, session: AsyncSession) -> None:
    """Позначає запит як «записав дані» після успішного COMMIT (для Read-After-Write)."""

    def after_commit(_session) -> None:
        request.state.db_wrote = True

    event.listen(session.sync_session, "after_commit", after_commit)


# ------------------------------ FastAPI-залежності ------------------------------


async def _write_session(request: Request) -> AsyncIterator[AsyncSession]:
    user_id = request.path_params.get("user_id")
    if user_id is not None:
        request.state.rw_user_id = int(user_id)
    session = await open_session(request, Consistency.WRITE)
    async with session:
        yield session


async def _me_write_session(request: Request, auth: Auth) -> AsyncIterator[AsyncSession]:
    request.state.rw_user_id = auth.user_id
    session = await open_session(request, Consistency.WRITE)
    async with session:
        yield session


async def _strong_session(request: Request) -> AsyncIterator[AsyncSession]:
    session = await open_session(request, Consistency.STRONG)
    async with session:
        yield session


async def _ryw_session(request: Request, auth: Auth) -> AsyncIterator[AsyncSession]:
    session = await open_session(request, Consistency.READ_YOUR_WRITES, user_id=auth.user_id)
    async with session:
        yield session


async def _eventual_session(request: Request) -> AsyncIterator[AsyncSession]:
    session = await open_session(request, Consistency.EVENTUAL)
    async with session:
        yield session


async def _cached_eventual_session(request: Request) -> AsyncIterator[AsyncSession]:
    """Тренди: eventual, а з'єднання береться лише при MISS (HIT кешу БД не чіпає)."""
    session = await open_session(request, Consistency.EVENTUAL, eager=False)
    async with session:
        yield session


async def _catalog_session(request: Request, bypass: CacheBypass) -> AsyncIterator[AsyncSession]:
    """Каталог (сторінка тайтлу, сезон, списки) — читання через кеш ЛР4.

    Результат, який ляже в кеш, читаємо з PRIMARY: MISS трапляється саме після інвалідації,
    тобто одразу після запису, коли репліка найімовірніше ще відстає. Кеш, заповнений зі
    застарілої репліки, віддавав би старі дані аж до TTL (300 с). Якщо ж кеш недоступний або
    обійдений (X-Cache-Bypass) — нічого не кешується, і читання йде на репліку (eventual).
    """
    uncached = bypass or not cache.available
    consistency = Consistency.EVENTUAL if uncached else Consistency.PRIMARY_PREFERRED
    # Без кешу запит у БД гарантований → з'єднання одразу (прозорий fallback при відмові вузла).
    # З кешем — ліниво: HIT не має чіпати БД узагалі (інакше кожен запит робив би pre-ping).
    session = await open_session(request, consistency, eager=uncached)
    async with session:
        yield session


WriteSession = Annotated[AsyncSession, Depends(_write_session)]
MeWriteSession = Annotated[AsyncSession, Depends(_me_write_session)]
StrongSession = Annotated[AsyncSession, Depends(_strong_session)]
ReadYourWritesSession = Annotated[AsyncSession, Depends(_ryw_session)]
EventualSession = Annotated[AsyncSession, Depends(_eventual_session)]
CachedEventualSession = Annotated[AsyncSession, Depends(_cached_eventual_session)]
CatalogSession = Annotated[AsyncSession, Depends(_catalog_session)]


# --------------------------------- Middleware-хук ---------------------------------


async def after_request(request: Request, headers) -> None:
    """Викликається з middleware ДО відправлення відповіді клієнту:
    фіксує LSN запису (Read-After-Write) і додає заголовки маршруту."""
    if getattr(request.state, "db_wrote", False) and getattr(request.state, "rw_user_id", None):
        await remember_write(request.state.rw_user_id)
    route: Route | None = getattr(request.state, "db_route", None)
    if route:
        headers["X-DB-Node"] = route.node
        headers["X-DB-Route"] = route.reason


async def probe_nodes() -> dict:
    """Для /health: перевірка обох вузлів і оновлення breaker'ів (щосекунди від HAProxy)."""
    result = {}
    for node, eng in (("primary", engine), ("replica", replica_engine)):
        if eng is None:
            result[node] = "not configured"
            continue
        try:
            async with eng.connect() as conn:
                await conn.execute(text("SELECT 1"))
            node_breaker(node).recovered()
            result[node] = "ok"
        except (*CONNECTION_ERRORS, DBAPIError) as exc:
            node_breaker(node).trip(exc)
            result[node] = "unavailable"
    return result


def is_connection_failure(exc: BaseException) -> bool:
    if isinstance(exc, DBAPIError):
        return (
            bool(exc.connection_invalidated) or isinstance(exc.orig, OSError) or "connect" in str(exc).lower()
        )
    return isinstance(exc, OSError | ConnectionError)


async def close_engines() -> None:
    await engine.dispose()
    if replica_engine is not None:
        with contextlib.suppress(Exception):
            await replica_engine.dispose()
