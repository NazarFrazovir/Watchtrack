"""ЛР4: розподілений кеш (Cache-Aside) в окремому Redis, спільному для всіх інстансів API.

Чому окремий Redis, а не той самий, що для сесій (ЛР2):
  * сесії — це СТАН: їх не можна втрачати (AOF, noeviction);
  * кеш — це КОПІЯ даних з PostgreSQL: його можна втратити будь-коли (без persistence),
    а при нестачі пам'яті він сам витісняє найменш популярні ключі (allkeys-lfu).
  Різні вимоги до надійності й витіснення → різні інстанси Redis.

Схема ключів (детермінована, без колізій):
    wt:v1:<domain>:<entity>:<id>[:<params>]
    wt:v1:catalog:title:2                         — сторінка тайтлу
    wt:v1:catalog:season:2:1                      — сезон 1 тайтлу 2
    wt:v1:catalog:list:<ver>:<sha1(params)[:16]>  — сторінка каталогу з фільтрами
    wt:v1:stats:trending:<ver>:d7:l10:tall        — тренди
  `v1` — версія формату даних: зміна схеми відповіді → v2, і старі ключі просто «зникають» за TTL.
  <ver> — версія простору ключів (namespace version) для списків: мутація змінює ver,
  і ВСІ сторінки каталогу стають недосяжними одним SET (замість пошуку й видалення тисяч ключів).

Алгоритм get_or_load (Cache-Aside / Lazy Loading):
  1. GET ключа → є значення: HIT, БД не чіпаємо.
  2. Немає: MISS → беремо короткий lock (SET NX PX), читаємо з БД, кладемо з TTL (+jitter).
     Інші запити до того самого ключа в цей момент не йдуть у БД, а чекають, доки
     переможець покладе значення (захист від Cache Stampede / Thundering Herd).
  3. Redis недоступний: BYPASS → читаємо напряму з БД (Graceful Degradation).
     Circuit breaker: після помилки N секунд навіть не пробуємо Redis, щоб кожен запит
     не чекав таймаут з'єднання.
"""

import asyncio
import contextlib
import hashlib
import json
import logging
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Final, Literal, TypeVar

from fastapi import Response
from pydantic import BaseModel
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.config import get_settings

CacheStatus = Literal["HIT", "MISS", "BYPASS"]
M = TypeVar("M", bound=BaseModel)

KEY_PREFIX: Final = "wt:v1"
METRICS_KEY: Final = f"{KEY_PREFIX}:metrics:cache"

logger = logging.getLogger("watchtrack.cache")


# ------------------------------------ Ключі ------------------------------------------


def params_hash(params: dict) -> str:
    """Стабільний хеш параметрів запиту: однаковий набір → однаковий ключ, незалежно від порядку."""
    canonical = json.dumps(params, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha1(canonical.encode()).hexdigest()[:16]  # не криптографія — лише ключ


def title_key(title_id: int) -> str:
    return f"{KEY_PREFIX}:catalog:title:{title_id}"


def season_key(title_id: int, number: int) -> str:
    return f"{KEY_PREFIX}:catalog:season:{title_id}:{number}"


CATALOG_VERSION_KEY: Final = f"{KEY_PREFIX}:catalog:list:ver"
TRENDING_VERSION_KEY: Final = f"{KEY_PREFIX}:stats:trending:ver"


def catalog_list_key(version: str, params: dict) -> str:
    return f"{KEY_PREFIX}:catalog:list:{version}:{params_hash(params)}"


def trending_key(version: str, days: int, limit: int, title_type: str) -> str:
    return f"{KEY_PREFIX}:stats:trending:{version}:d{days}:l{limit}:t{title_type}"


# ------------------------------------ Результат --------------------------------------


@dataclass(frozen=True)
class Cached[T]:
    value: T
    status: CacheStatus
    key: str

    def apply_headers(self, response: Response) -> T:
        """Заголовки для демонстрації: звідки прийшли дані і за яким ключем."""
        response.headers["X-Cache"] = self.status
        response.headers["X-Cache-Key"] = self.key
        return self.value


# ------------------------------------- Клієнт ----------------------------------------


class CacheClient:
    """Обгортка над Redis-кешем: Cache-Aside, TTL з jitter, захист від stampede, circuit breaker.

    Атрибут `_open_until` — технічний стан процесу (як пул з'єднань), а не бізнес-дані:
    від нього залежить лише ШЛЯХ запиту (Redis чи одразу БД), а не результат — джерело
    правди завжди PostgreSQL. Тому інстанси лишаються взаємозамінними (ЛР2).
    """

    def __init__(self, redis: Redis, *, retry_seconds: float, jitter: float) -> None:
        self.redis = redis
        self.retry_seconds = retry_seconds
        self.jitter = jitter
        self._open_until = 0.0  # circuit breaker: до цього моменту Redis не чіпаємо

    # ---------- circuit breaker ----------

    @property
    def available(self) -> bool:
        return time.monotonic() >= self._open_until

    def _trip(self, exc: Exception, action: str) -> None:
        if self.available:
            logger.warning(
                "Cache unavailable (%s: %s) → BYPASS, direct DB reads for %.0fs",
                action,
                exc.__class__.__name__,
                self.retry_seconds,
            )
        self._open_until = time.monotonic() + self.retry_seconds

    def _recovered(self) -> None:
        if self._open_until:
            logger.info("Cache is back online")
            self._open_until = 0.0

    def ttl_with_jitter(self, ttl: int) -> int:
        """±jitter до TTL: ключі, покладені одночасно, не протухають одночасно (Cache Avalanche)."""
        spread = int(ttl * self.jitter)
        return max(1, ttl + random.randint(-spread, spread))

    # ---------- читання ----------

    async def get_or_load(
        self,
        key: str,
        model: type[M],
        loader: Callable[[], Awaitable[M]],
        ttl: int,
        *,
        entity: str,
        bypass: bool = False,
    ) -> Cached[M]:
        """Cache-Aside: HIT → з Redis; MISS → з БД + SET з TTL; Redis лежить → BYPASS (з БД)."""
        if bypass or not self.available:
            return Cached(await loader(), "BYPASS", key)

        try:
            async with self.redis.pipeline(transaction=False) as pipe:
                pipe.get(key)
                pipe.hincrby(METRICS_KEY, f"{entity}:lookups", 1)
                cached, _ = await pipe.execute()
            self._recovered()
        except RedisError as exc:
            self._trip(exc, "GET")
            return Cached(await loader(), "BYPASS", key)

        if cached is not None:
            logger.debug("HIT %s", key)
            return Cached(model.model_validate_json(cached), "HIT", key)

        return await self._load_on_miss(key, model, loader, ttl, entity)

    async def _load_on_miss(
        self, key: str, model: type[M], loader: Callable[[], Awaitable[M]], ttl: int, entity: str
    ) -> Cached[M]:
        settings = get_settings()
        lock_key = f"{key}:lock"
        try:
            got_lock = await self.redis.set(
                lock_key, settings.instance_id, nx=True, px=settings.cache_lock_ttl_ms
            )
        except RedisError as exc:
            self._trip(exc, "LOCK")
            return Cached(await loader(), "BYPASS", key)

        if not got_lock:
            # Хтось (можливо, інший інстанс) уже рахує це значення. Чекаємо його результат
            # замість того, щоб усім разом піти в БД (Thundering Herd).
            waited = await self._wait_for_value(key, model, settings.cache_lock_wait_ms)
            if waited is not None:
                logger.debug("HIT (coalesced) %s", key)
                return Cached(waited, "HIT", key)
            # Не дочекалися (переможець повільний або впав) — читаємо самі, але не кешуємо:
            # значення покладе власник lock'а.
            logger.info("MISS %s (lock busy, read DB without storing)", key)
            return Cached(await loader(), "MISS", key)

        try:
            started = time.perf_counter()
            value = await loader()
            db_ms = (time.perf_counter() - started) * 1000
            ttl_final = self.ttl_with_jitter(ttl)
            try:
                async with self.redis.pipeline(transaction=False) as pipe:
                    pipe.set(key, value.model_dump_json(), ex=ttl_final)
                    pipe.hincrby(METRICS_KEY, f"{entity}:misses", 1)
                    await pipe.execute()
            except RedisError as exc:
                self._trip(exc, "SET")
            logger.info("MISS %s → DB %.1f ms, stored with TTL %ss", key, db_ms, ttl_final)
            return Cached(value, "MISS", key)
        finally:
            await self._safe(self.redis.delete(lock_key))

    async def _wait_for_value(self, key: str, model: type[M], wait_ms: int) -> M | None:
        step = 0.02
        deadline = time.monotonic() + wait_ms / 1000
        while time.monotonic() < deadline:
            await asyncio.sleep(step)
            try:
                cached = await self.redis.get(key)
            except RedisError as exc:
                self._trip(exc, "GET")
                return None
            if cached is not None:
                return model.model_validate_json(cached)
        return None

    async def namespace_version(self, version_key: str) -> str | None:
        """Поточна версія простору ключів (для списків). None — Redis недоступний."""
        if not self.available:
            return None
        try:
            version = await self.redis.get(version_key)
            if version is None:
                # Перший запит або ключ витіснено: нова унікальна версія (час у нс), щоб
                # ніколи не повернутися до старої версії й не віддати застарілі сторінки.
                fresh = str(time.time_ns())
                previous = await self.redis.set(version_key, fresh, nx=True, get=True)
                version = previous or fresh
            self._recovered()
            return version
        except RedisError as exc:
            self._trip(exc, "GET version")
            return None

    # ---------- інвалідація ----------

    async def invalidate(self, *keys: str, bump: tuple[str, ...] = (), reason: str = "") -> None:
        """Явна інвалідація після COMMIT: видалити ключі та/або змінити версію простору ключів.

        Виконується ЗАВЖДИ, навіть коли breaker відкритий: запис рідкісний, а пропущена
        інвалідація = застарілі дані аж до TTL. Помилка не ламає запит (дані в БД уже збережені).
        """
        if not keys and not bump:
            return
        try:
            async with self.redis.pipeline(transaction=False) as pipe:
                if keys:
                    pipe.unlink(*keys)
                for version_key in bump:
                    pipe.set(version_key, str(time.time_ns()))
                pipe.hincrby(METRICS_KEY, "invalidations", 1)
                await pipe.execute()
            self._recovered()
            bumped = f" bump {' '.join(bump)}" if bump else ""
            logger.info("INVALIDATE %s%s (%s)", " ".join(keys), bumped, reason)
        except RedisError as exc:
            # Найгірший наслідок: застарілі дані до кінця TTL (якщо Redis «блимнув», а не перезапустився;
            # після перезапуску кеш порожній — persistence вимкнено навмисно).
            logger.warning("INVALIDATE failed for %s: %s — stale data possible up to TTL", keys or bump, exc)
            self._trip(exc, "INVALIDATE")

    # ---------- службове ----------

    async def ping(self) -> bool:
        try:
            await self.redis.ping()
            self._recovered()
            return True
        except RedisError as exc:
            self._trip(exc, "PING")
            return False

    async def _safe(self, coro: Awaitable) -> None:
        with contextlib.suppress(RedisError):
            await coro


_settings = get_settings()

cache_redis = Redis.from_url(
    _settings.cache_url,
    decode_responses=True,
    socket_timeout=_settings.cache_timeout_seconds,
    socket_connect_timeout=_settings.cache_timeout_seconds,
    health_check_interval=30,
)

cache = CacheClient(
    cache_redis, retry_seconds=_settings.cache_retry_seconds, jitter=_settings.cache_ttl_jitter
)
