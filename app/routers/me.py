"""Ендпоінти поточного користувача. Ідентичність береться з сесії в Redis (Authorization: Bearer),
а не з URL чи пам'яті інстансу — тому будь-який вузол може обробити будь-який запит."""

from typing import Annotated

from fastapi import APIRouter, Query, Response, status

from app.db_routing import MeWriteSession, ReadYourWritesSession
from app.models import WatchStatus
from app.routers.common import ERR_401, ERR_404, ERR_422, Auth, Limit, Offset
from app.schemas import Progress, UserStats, UserTitleOut, UserTitlePage, UserTitleUpsert, WatchResult
from app.services import stats as stats_service
from app.services import tracking as tracking_service

router = APIRouter(prefix="/me", tags=["me (session-based)"], responses=ERR_401)


@router.get("/titles", response_model=UserTitlePage, summary="Мої списки")
async def my_titles(
    auth: Auth,
    db: ReadYourWritesSession,
    status_filter: Annotated[WatchStatus | None, Query(alias="status")] = None,
    limit: Limit = 20,
    offset: Offset = 0,
) -> UserTitlePage:
    items, total = await tracking_service.list_user_titles(db, auth.user_id, status_filter, limit, offset)
    return UserTitlePage(
        items=[UserTitleOut.model_validate(i) for i in items], total=total, limit=limit, offset=offset
    )


@router.put(
    "/titles/{title_id}",
    response_model=UserTitleOut,
    responses={201: {"model": UserTitleOut, "description": "Додано у список"}, **ERR_404, **ERR_422},
    summary="Встановити статус і оцінку",
)
async def upsert_my_title(
    title_id: int, data: UserTitleUpsert, auth: Auth, db: MeWriteSession, response: Response
) -> UserTitleOut:
    result, created = await tracking_service.upsert_user_title(db, auth.user_id, title_id, data)
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return result


@router.delete(
    "/titles/{title_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERR_404,
    summary="Прибрати тайтл зі списку",
)
async def remove_my_title(title_id: int, auth: Auth, db: MeWriteSession) -> Response:
    await tracking_service.remove_user_title(db, auth.user_id, title_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/titles/{title_id}/progress", response_model=Progress, responses=ERR_404, summary="Мій прогрес")
async def my_progress(title_id: int, auth: Auth, db: ReadYourWritesSession) -> Progress:
    return await tracking_service.get_progress(db, auth.user_id, title_id)


@router.post(
    "/episodes/{episode_id}/watch",
    response_model=WatchResult,
    responses={201: {"model": WatchResult, "description": "Серію відмічено"}, **ERR_404},
    summary="Відмітити серію (ідемпотентно) — ключовий stateless-сценарій ЛР2",
)
async def watch_episode(episode_id: int, auth: Auth, db: MeWriteSession, response: Response) -> WatchResult:
    result = await tracking_service.mark_episode(db, auth.user_id, episode_id)
    response.status_code = status.HTTP_201_CREATED if result.episodes_marked else status.HTTP_200_OK
    return result


@router.delete(
    "/episodes/{episode_id}/watch", response_model=Progress, responses=ERR_404, summary="Зняти відмітку"
)
async def unwatch_episode(episode_id: int, auth: Auth, db: MeWriteSession) -> Progress:
    return await tracking_service.unmark_episode(db, auth.user_id, episode_id)


@router.post(
    "/seasons/{season_id}/watch",
    response_model=WatchResult,
    responses={201: {"model": WatchResult, "description": "Відмічено нові серії"}, **ERR_404},
    summary="Відмітити весь сезон",
)
async def watch_season(season_id: int, auth: Auth, db: MeWriteSession, response: Response) -> WatchResult:
    result = await tracking_service.mark_season(db, auth.user_id, season_id)
    response.status_code = status.HTTP_201_CREATED if result.episodes_marked else status.HTTP_200_OK
    return result


@router.get("/stats", response_model=UserStats, summary="Моя статистика")
async def my_stats(auth: Auth, db: ReadYourWritesSession) -> UserStats:
    return await stats_service.get_user_stats(db, auth.user_id)
