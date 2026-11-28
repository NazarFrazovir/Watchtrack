"""Вхід користувача з захистом від перебору паролів.

Лічильник невдалих спроб — у Redis (INCR + EXPIRE), а не в dict процесу:
інакше зловмисник мав би N×ліміт спроб при N інстансах за балансувальником.
"""

import asyncio

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.errors import TooManyRequestsError, UnauthorizedError
from app.models import User
from app.security import DUMMY_PASSWORD_HASH, verify_password
from app.services import sessions

FAIL_PREFIX = "login_fail:"


def _fail_key(username: str) -> str:
    return FAIL_PREFIX + username.lower()


async def login(db: AsyncSession, redis: Redis, username: str, password: str) -> tuple[User, str]:
    settings = get_settings()
    fail_key = _fail_key(username)

    failures = int(await redis.get(fail_key) or 0)
    if failures >= settings.login_max_failures:
        retry_after = await redis.ttl(fail_key)
        raise TooManyRequestsError("Too many failed login attempts, try again later", retry_after)

    user = await db.scalar(select(User).where(User.username == username))
    stored_hash = user.password_hash if user and user.password_hash else DUMMY_PASSWORD_HASH
    password_ok = await asyncio.to_thread(verify_password, password, stored_hash)

    if user is None or user.password_hash is None or not password_ok:
        # INCR атомарний: паралельні невдалі спроби на різних інстансах рахуються точно.
        async with redis.pipeline(transaction=True) as pipe:
            pipe.incr(fail_key)
            pipe.expire(fail_key, settings.login_lockout_seconds, nx=True)
            await pipe.execute()
        raise UnauthorizedError("Invalid username or password")

    await redis.delete(fail_key)
    token = await sessions.create_session(redis, user.id)
    return user, token
