"""Каталог: фільми, серіали, сезони, серії.

ЛР4: читання сторінки тайтлу, сезону й каталогу йде через розподілений кеш (Cache-Aside),
а кожна операція запису ПІСЛЯ COMMIT інвалідує саме ті ключі, які вона робить застарілими.
"""

from types import MappingProxyType
from typing import Final, Literal

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.cache import (
    CATALOG_VERSION_KEY,
    TRENDING_VERSION_KEY,
    Cached,
    cache,
    catalog_list_key,
    season_key,
    title_key,
)
from app.config import get_settings
from app.errors import BusinessRuleError, ConflictError, NotFoundError
from app.models import Episode, Season, Title, TitleType, UserTitle, WatchStatus
from app.schemas import (
    EpisodeIn,
    SeasonIn,
    SeasonOut,
    SeasonSummary,
    TitleCreate,
    TitleDetails,
    TitleOut,
    TitlePage,
    TitleUpdate,
)

TitleSort = Literal["name", "-year", "year", "-created"]

# MappingProxyType — словник лише для читання: змінити його під час запиту неможливо.
_SORTS: Final = MappingProxyType(
    {
        "name": (Title.name.asc(), Title.id.asc()),
        "year": (Title.year.asc().nulls_last(), Title.id.asc()),
        "-year": (Title.year.desc().nulls_last(), Title.id.asc()),
        "-created": (Title.created_at.desc(), Title.id.desc()),
    }
)


def _build_season(data: SeasonIn) -> Season:
    return Season(
        number=data.number,
        name=data.name,
        release_date=data.release_date,
        episodes=[Episode(**e.model_dump()) for e in data.episodes],
    )


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def get_title_or_404(session: AsyncSession, title_id: int) -> Title:
    title = await session.get(Title, title_id)
    if title is None:
        raise NotFoundError(f"Title {title_id} not found")
    return title


async def create_title(session: AsyncSession, data: TitleCreate) -> TitleDetails:
    title = Title(
        **data.model_dump(exclude={"seasons"}),
        seasons=[_build_season(s) for s in data.seasons],
    )
    session.add(title)
    await session.commit()
    # Новий тайтл з'являється у списках каталогу → нова версія простору ключів списків.
    await cache.invalidate(bump=(CATALOG_VERSION_KEY,), reason=f"title {title.id} created")
    return await get_title_details(session, title.id)


async def list_titles(
    session: AsyncSession,
    *,
    title_type: TitleType | None,
    genre: str | None,
    year: int | None,
    query: str | None,
    sort: TitleSort,
    limit: int,
    offset: int,
) -> tuple[list[Title], int]:
    stmt = select(Title)
    if title_type is not None:
        stmt = stmt.where(Title.type == title_type)
    if genre:
        stmt = stmt.where(Title.genres.contains([genre.lower()]))
    if year is not None:
        stmt = stmt.where(Title.year == year)
    if query:
        pattern = f"%{_escape_like(query)}%"
        # Свідомо простий пошук: ILIKE '%...%' не використовує B-tree індекс (див. Bottleneck #3).
        stmt = stmt.where(
            or_(Title.name.ilike(pattern, escape="\\"), Title.original_name.ilike(pattern, escape="\\"))
        )

    total = await session.scalar(select(func.count()).select_from(stmt.subquery()))
    items = await session.scalars(stmt.order_by(*_SORTS[sort]).limit(limit).offset(offset))
    return list(items), total or 0


async def list_titles_cached(
    session: AsyncSession,
    *,
    title_type: TitleType | None,
    genre: str | None,
    year: int | None,
    query: str | None,
    sort: TitleSort,
    limit: int,
    offset: int,
    bypass: bool = False,
) -> Cached[TitlePage]:
    """Сторінка каталогу через кеш. Ключ = версія списків + хеш УСІХ параметрів запиту.

    Параметри нормалізуються (регістр, пробіли), щоб «Drama» і «drama » давали один ключ —
    результат БД для них однаковий (ILIKE і жанри в нижньому регістрі).
    """
    params = {
        "type": title_type.value if title_type else None,
        "genre": genre.strip().lower() if genre else None,
        "year": year,
        "q": " ".join(query.lower().split()) if query else None,
        "sort": sort,
        "limit": limit,
        "offset": offset,
    }

    async def load() -> TitlePage:
        items, total = await list_titles(
            session,
            title_type=title_type,
            genre=params["genre"],
            year=year,
            query=params["q"],
            sort=sort,
            limit=limit,
            offset=offset,
        )
        return TitlePage(
            items=[TitleOut.model_validate(t) for t in items], total=total, limit=limit, offset=offset
        )

    version = await cache.namespace_version(CATALOG_VERSION_KEY)
    return await cache.get_or_load(
        catalog_list_key(version or "-", params),
        TitlePage,
        load,
        get_settings().cache_ttl_catalog_seconds,
        entity="catalog",
        bypass=bypass or version is None,
    )


async def get_title_details_cached(
    session: AsyncSession, title_id: int, *, bypass: bool = False
) -> Cached[TitleDetails]:
    """Сторінка тайтлу через кеш (BN-3). 404 не кешується: NotFoundError проходить наскрізь."""
    return await cache.get_or_load(
        title_key(title_id),
        TitleDetails,
        lambda: get_title_details(session, title_id),
        get_settings().cache_ttl_title_seconds,
        entity="title",
        bypass=bypass,
    )


async def get_title_details(session: AsyncSession, title_id: int) -> TitleDetails:
    title = await get_title_or_404(session, title_id)

    seasons = await session.execute(
        select(Season.id, Season.number, Season.name, Season.release_date, func.count(Episode.id))
        .outerjoin(Episode, Episode.season_id == Season.id)
        .where(Season.title_id == title_id)
        .group_by(Season.id)
        .order_by(Season.number)
    )

    # Агрегати рахуються на кожен запит — це навмисне «вузьке місце» базової версії (Bottleneck #2).
    avg_rating, ratings_count, viewers_count = (
        await session.execute(
            select(
                func.avg(UserTitle.rating),
                func.count(UserTitle.rating),
                func.count().filter(UserTitle.status.in_([WatchStatus.WATCHING, WatchStatus.COMPLETED])),
            ).where(UserTitle.title_id == title_id)
        )
    ).one()

    return TitleDetails(
        **TitleOut.model_validate(title).model_dump(),
        seasons=[
            SeasonSummary(id=sid, number=num, name=name, release_date=rel, episodes_count=cnt)
            for sid, num, name, rel, cnt in seasons
        ],
        avg_rating=round(float(avg_rating), 2) if avg_rating is not None else None,
        ratings_count=ratings_count,
        viewers_count=viewers_count,
    )


async def update_title(session: AsyncSession, title_id: int, data: TitleUpdate) -> TitleDetails:
    title = await get_title_or_404(session, title_id)
    for field, value in data.model_dump(exclude_unset=True).items():
        setattr(title, field, value)
    await session.commit()
    # Змінилися поля тайтлу: його сторінка, рядок у списках каталогу і картка в трендах.
    await cache.invalidate(
        title_key(title_id),
        bump=(CATALOG_VERSION_KEY, TRENDING_VERSION_KEY),
        reason=f"title {title_id} updated",
    )
    return await get_title_details(session, title_id)


async def delete_title(session: AsyncSession, title_id: int) -> None:
    title = await get_title_or_404(session, title_id)
    season_numbers = list(await session.scalars(select(Season.number).where(Season.title_id == title_id)))
    await session.delete(title)
    await session.commit()
    await cache.invalidate(
        title_key(title_id),
        *(season_key(title_id, n) for n in season_numbers),
        bump=(CATALOG_VERSION_KEY, TRENDING_VERSION_KEY),
        reason=f"title {title_id} deleted",
    )


async def _get_season(session: AsyncSession, title_id: int, number: int) -> Season | None:
    return await session.scalar(
        select(Season)
        .options(selectinload(Season.episodes))
        .where(Season.title_id == title_id, Season.number == number)
    )


async def get_season(session: AsyncSession, title_id: int, number: int) -> Season:
    await get_title_or_404(session, title_id)
    season = await _get_season(session, title_id, number)
    if season is None:
        raise NotFoundError(f"Season {number} of title {title_id} not found")
    return season


async def get_season_cached(
    session: AsyncSession, title_id: int, number: int, *, bypass: bool = False
) -> Cached[SeasonOut]:
    async def load() -> SeasonOut:
        return SeasonOut.model_validate(await get_season(session, title_id, number))

    return await cache.get_or_load(
        season_key(title_id, number),
        SeasonOut,
        load,
        get_settings().cache_ttl_season_seconds,
        entity="season",
        bypass=bypass,
    )


async def add_season(session: AsyncSession, title_id: int, data: SeasonIn) -> Season:
    title = await get_title_or_404(session, title_id)
    if title.type is not TitleType.SERIES:
        raise BusinessRuleError("Seasons can only be added to series")
    if await _get_season(session, title_id, data.number) is not None:
        raise ConflictError(f"Season {data.number} already exists")

    season = _build_season(data)
    season.title_id = title_id
    session.add(season)
    await session.commit()
    # Сторінка тайтлу містить список сезонів. Сам сезон раніше не існував (404 не кешуємо),
    # але ключ видаляємо теж — на випадок, якщо сезон з цим номером колись видаляли.
    await cache.invalidate(
        title_key(title_id), season_key(title_id, data.number), reason=f"season added to {title_id}"
    )
    return await get_season(session, title_id, data.number)


async def add_episode(session: AsyncSession, title_id: int, season_number: int, data: EpisodeIn) -> Episode:
    """Вихід нової серії — саме ця подія запускає «пікову ніч прем'єри»."""
    season = await get_season(session, title_id, season_number)
    if any(e.number == data.number for e in season.episodes):
        raise ConflictError(f"Episode {data.number} already exists in season {season_number}")

    episode = Episode(season_id=season.id, **data.model_dump())
    session.add(episode)
    await session.commit()
    # Нова серія: змінився список серій сезону і episodes_count на сторінці тайтлу.
    await cache.invalidate(
        title_key(title_id), season_key(title_id, season_number), reason=f"episode added to {title_id}"
    )
    return episode
