"""Конфігурація застосунку. Усі значення можна перевизначити змінними середовища.

Налаштування незмінні після старту процесу (frozen), тому кешування get_settings()
не є «станом» — це однакова для всіх інстансів конфігурація (категорія Ephemeral / Local Safe).
"""

import socket
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", frozen=True)

    app_name: str = "WatchTrack"
    # Ідентифікатор вузла: задається в docker-compose (api-1, api-2), інакше — hostname контейнера.
    instance_id: str = Field(default_factory=socket.gethostname)

    database_url: str = "postgresql+asyncpg://watchtrack:watchtrack@localhost:5432/watchtrack"
    db_pool_size: int = 10
    db_max_overflow: int = 10
    db_echo: bool = False

    redis_url: str = "redis://localhost:6379/0"
    redis_timeout_seconds: float = 1.0

    session_ttl_seconds: int = 24 * 60 * 60  # ковзний TTL: продовжується при кожному запиті
    trending_cache_ttl_seconds: int = 60
    login_max_failures: int = 5
    login_lockout_seconds: int = 15 * 60

    log_level: str = "INFO"

    # ЛР3: інструменти експериментів з балансуванням.
    # Ендпоінт /api/v1/lab/* (синтетичне навантаження) — лише для навчального стенду.
    enable_lab_endpoints: bool = False
    # Штучна затримка кожного /api-запиту на ЦЬОМУ інстансі: імітація «повільного» вузла.
    # Це конфігурація (задається при старті), а не стан — інстанс лишається stateless.
    synthetic_delay_ms: int = Field(default=0, ge=0, le=10_000)


@lru_cache
def get_settings() -> Settings:
    return Settings()
