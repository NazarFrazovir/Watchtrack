from dataclasses import dataclass
from typing import Annotated, Final

from fastapi import Depends, Header, Query
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.database import get_session
from app.errors import UnauthorizedError
from app.redis_client import get_redis
from app.schemas import ErrorResponse, SessionInfo
from app.services import sessions

SessionDep = Annotated[AsyncSession, Depends(get_session)]
RedisDep = Annotated[Redis, Depends(get_redis)]
Limit = Annotated[int, Query(ge=1, le=100, description="Розмір сторінки")]
Offset = Annotated[int, Query(ge=0, le=10_000, description="Зсув від початку")]

ERR_404: Final = {404: {"model": ErrorResponse, "description": "Ресурс не знайдено"}}
ERR_409: Final = {409: {"model": ErrorResponse, "description": "Конфлікт (дублікат)"}}
ERR_422: Final = {422: {"model": ErrorResponse, "description": "Невалідні дані або порушення бізнес-правила"}}
ERR_401: Final = {401: {"model": ErrorResponse, "description": "Немає або недійсний токен сесії"}}


def cache_bypass(
    x_cache_bypass: Annotated[
        bool, Header(description="ЛР4, лише на навчальному стенді: прочитати з БД в обхід кешу")
    ] = False,
) -> bool:
    """`X-Cache-Bypass: 1` — для порівняння «з кешем / без кешу» під навантаженням.

    Діє лише при ENABLE_LAB_ENDPOINTS=true: у продакшні клієнт не повинен мати змоги
    змусити сервер іти в БД (це був би простий спосіб перевантажити базу).
    """
    return x_cache_bypass and get_settings().enable_lab_endpoints


CacheBypass = Annotated[bool, Depends(cache_bypass)]

_bearer = HTTPBearer(auto_error=False, description="Токен з POST /api/v1/auth/login")


@dataclass(frozen=True)
class AuthContext:
    """Контекст автентифікації, відновлений зі спільного сховища на КОЖЕН запит.

    Живе рівно один запит: після відповіді нічого не залишається в пам'яті процесу.
    """

    token: str
    session: SessionInfo

    @property
    def user_id(self) -> int:
        return self.session.user_id


async def get_auth_context(
    redis: RedisDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> AuthContext:
    if credentials is None:
        raise UnauthorizedError("Missing bearer token")
    session = await sessions.resolve_session(redis, credentials.credentials)
    if session is None:
        raise UnauthorizedError("Session is invalid or expired")
    return AuthContext(token=credentials.credentials, session=session)


Auth = Annotated[AuthContext, Depends(get_auth_context)]
