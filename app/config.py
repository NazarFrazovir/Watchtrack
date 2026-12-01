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
    # Скільки чекати на з'єднання з вузлом БД. Без ліміту asyncpg чекає 60 с, і впалий вузол
    # «вішає» запити замість швидкої відмови (fail fast → fallback / read-only mode).
    db_connect_timeout_seconds: float = 2.0

    # ЛР6: репліка PostgreSQL (hot standby) і розділення читання/запису.
    # REPLICA_URL не задано або READ_FROM_REPLICA=false → топологія «Single Primary»: усе на primary.
    replica_url: str | None = None
    read_from_replica: bool = True
    # Після помилки з'єднання з вузлом стільки секунд він вважається недоступним (circuit breaker).
    db_node_retry_seconds: float = 5.0
    # Read-After-Write: скільки секунд після запису користувача його читання перевіряють,
    # чи репліка вже відтворила його зміни (за LSN). Верхня межа очікуваного replication lag.
    read_your_writes_ttl_seconds: int = 30

    redis_url: str = "redis://localhost:6379/0"
    redis_timeout_seconds: float = 1.0

    session_ttl_seconds: int = 24 * 60 * 60  # ковзний TTL: продовжується при кожному запиті

    # ЛР4: розподілений кеш — ОКРЕМИЙ Redis (без persistence, allkeys-lfu), спільний для всіх інстансів.
    cache_url: str = "redis://localhost:6379/1"
    # Кеш має відповідати за частки мілісекунди; якщо ні — швидше піти в БД, ніж чекати.
    cache_timeout_seconds: float = 0.25
    # Circuit breaker: після помилки Redis стільки секунд читаємо одразу з БД (не чекаємо таймаутів).
    cache_retry_seconds: float = 5.0
    # TTL (Time-To-Live) за типом даних — див. README, розділ 9.4.
    cache_ttl_title_seconds: int = 300  # сторінка тайтлу: явна інвалідація + TTL як страховка
    cache_ttl_season_seconds: int = 600  # сезон: змінюється лише при виході нової серії
    cache_ttl_catalog_seconds: int = 120  # сторінки каталогу: багато комбінацій фільтрів → коротший TTL
    trending_cache_ttl_seconds: int = 60  # тренди: eventual consistency, оновлюються лише за TTL
    cache_ttl_jitter: float = Field(default=0.1, ge=0, le=0.5)  # ±10% до TTL проти Cache Avalanche
    # Захист від Cache Stampede: lock на перерахунок ключа і скільки інші запити чекають на результат.
    cache_lock_ttl_ms: int = 3000
    cache_lock_wait_ms: int = 300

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
