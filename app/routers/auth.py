from fastapi import APIRouter, Response, status

from app.config import get_settings
from app.db_routing import StrongSession
from app.errors import NotFoundError
from app.routers.common import ERR_401, Auth, RedisDep
from app.schemas import ErrorResponse, LoginRequest, LoginResponse, MeResponse, UserOut
from app.services import auth as auth_service
from app.services import sessions
from app.services.users import get_user_or_404

router = APIRouter(prefix="/auth", tags=["auth (sessions in Redis)"])


@router.post(
    "/login",
    response_model=LoginResponse,
    responses={**ERR_401, 429: {"model": ErrorResponse, "description": "Забагато невдалих спроб"}},
    summary="Вхід: створює сесію в Redis і повертає bearer-токен",
)
async def login(data: LoginRequest, db: StrongSession, redis: RedisDep) -> LoginResponse:
    user, token = await auth_service.login(db, redis, data.username, data.password)
    settings = get_settings()
    return LoginResponse(
        access_token=token,
        expires_in=settings.session_ttl_seconds,
        user=UserOut.model_validate(user),
        issued_by=settings.instance_id,
    )


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERR_401,
    summary="Вихід: видаляє сесію зі спільного сховища (діє на всіх інстансах)",
)
async def logout(auth: Auth, redis: RedisDep) -> Response:
    await sessions.delete_session(redis, auth.token)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/me",
    response_model=MeResponse,
    responses=ERR_401,
    summary="Поточний користувач і дані сесії (показує, який інстанс видав сесію і який обробив запит)",
)
async def me(auth: Auth, db: StrongSession, redis: RedisDep) -> MeResponse:
    try:
        user = await get_user_or_404(db, auth.user_id)
    except NotFoundError:
        # Користувача видалили, а сесія ще жива — прибираємо її.
        await sessions.delete_session(redis, auth.token)
        raise
    return MeResponse(
        user=UserOut.model_validate(user),
        session=auth.session,
        session_expires_in=await sessions.session_ttl(redis, auth.token),
        served_by=get_settings().instance_id,
    )
