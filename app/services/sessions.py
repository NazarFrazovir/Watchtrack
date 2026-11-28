"""Централізоване сховище сесій у Redis.

Ключ:    session:<sha256(token)>
Значення: JSON {"user_id", "created_at", "created_by"}
TTL:     ковзний — продовжується атомарно при кожному читанні (GETEX).

Жоден інстанс не тримає сесії у своїй пам'яті, тому:
  * вхід через api-1, а наступний запит через api-2 — працює без sticky sessions;
  * падіння інстансу не «розлогінює» користувачів;
  * logout на одному вузлі одразу діє на всіх.
"""

from datetime import UTC, datetime

from redis.asyncio import Redis

from app.config import get_settings
from app.schemas import SessionInfo
from app.security import new_session_token, token_fingerprint

SESSION_PREFIX = "session:"


def _key(token: str) -> str:
    return SESSION_PREFIX + token_fingerprint(token)


async def create_session(redis: Redis, user_id: int) -> str:
    settings = get_settings()
    token = new_session_token()
    info = SessionInfo(user_id=user_id, created_at=datetime.now(UTC), created_by=settings.instance_id)
    await redis.set(_key(token), info.model_dump_json(), ex=settings.session_ttl_seconds)
    return token


async def resolve_session(redis: Redis, token: str) -> SessionInfo | None:
    """Читає сесію і продовжує її TTL однією атомарною командою."""
    raw = await redis.getex(_key(token), ex=get_settings().session_ttl_seconds)
    return SessionInfo.model_validate_json(raw) if raw else None


async def session_ttl(redis: Redis, token: str) -> int:
    return max(await redis.ttl(_key(token)), 0)


async def delete_session(redis: Redis, token: str) -> bool:
    return bool(await redis.delete(_key(token)))
