"""Клієнт Redis — зовнішнього спільного сховища стану (сесії, кеш, лічильники).

Сам об'єкт клієнта — це пул TCP-з'єднань конкретного процесу (як і пул БД):
інфраструктурний ресурс без бізнес-даних. Усі дані живуть у Redis і однаково
доступні будь-якому інстансу.
"""

from redis.asyncio import Redis

from app.config import get_settings

_settings = get_settings()

redis = Redis.from_url(
    _settings.redis_url,
    decode_responses=True,
    socket_timeout=_settings.redis_timeout_seconds,
    socket_connect_timeout=_settings.redis_timeout_seconds,
    health_check_interval=30,
)


async def get_redis() -> Redis:
    """FastAPI-залежність."""
    return redis
