"""Підключення до PostgreSQL: асинхронний engine, пул з'єднань і фабрика сесій."""

from collections.abc import AsyncIterator
from typing import Final

from sqlalchemy import MetaData
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import get_settings

# Єдині правила іменування обмежень: міграції та моделі завжди генерують однакові імена.
NAMING_CONVENTION: Final = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    # Значення, згенеровані БД (created_at, updated_at), одразу повертаються через RETURNING,
    # тож після commit не потрібен додатковий SELECT.
    __mapper_args__ = {"eager_defaults": True}  # noqa: RUF012 — конвенція SQLAlchemy


_settings = get_settings()

# Primary: приймає всі записи (INSERT/UPDATE/DELETE, DDL) і строго консистентні читання.
engine = create_async_engine(
    _settings.database_url,
    pool_size=_settings.db_pool_size,
    max_overflow=_settings.db_max_overflow,
    pool_pre_ping=True,
    echo=_settings.db_echo,
    connect_args={"timeout": _settings.db_connect_timeout_seconds},
)

SessionFactory = async_sessionmaker(engine, expire_on_commit=False)

# ЛР6: Read Replica (hot standby, read-only). Окремий пул з'єднань: читання з eventual
# consistency йдуть сюди й розвантажують primary. None → топологія «Single Primary».
replica_engine = (
    create_async_engine(
        _settings.replica_url,
        pool_size=_settings.db_pool_size,
        max_overflow=_settings.db_max_overflow,
        pool_pre_ping=True,
        echo=_settings.db_echo,
        connect_args={"timeout": _settings.db_connect_timeout_seconds},
    )
    if _settings.replica_url and _settings.read_from_replica
    else None
)

ReplicaSessionFactory = async_sessionmaker(replica_engine, expire_on_commit=False) if replica_engine else None


async def get_session() -> AsyncIterator[AsyncSession]:
    """Сесія на primary без маршрутизації (скрипти, сід). Роутери використовують app.db_routing."""
    async with SessionFactory() as session:
        yield session
