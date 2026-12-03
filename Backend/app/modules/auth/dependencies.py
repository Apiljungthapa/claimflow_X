import uuid
from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import OAuth2PasswordBearer
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.modules.auth.models import Role, User
from app.modules.auth.repository import UserRepository
from app.modules.auth.service import AuthService, ClientInfo
from app.shared.cache import get_redis
from app.shared.database import get_db
from app.shared.exceptions import ForbiddenError, UnauthorizedError
from app.shared.security import TokenError, decode_access_token

oauth2_scheme = OAuth2PasswordBearer(tokenUrl=f"{settings.API_V1_PREFIX}/auth/token", auto_error=False)

DbSession = Annotated[AsyncSession, Depends(get_db)]


def get_auth_service(db: DbSession, redis: Annotated[Redis, Depends(get_redis)]) -> AuthService:
    return AuthService(db, redis)


def get_client_info(request: Request) -> ClientInfo:
    # Behind a reverse proxy run uvicorn with --proxy-headers --forwarded-allow-ips=<proxy ip>
    ip = request.client.host if request.client else "unknown"
    return ClientInfo(ip=ip, user_agent=request.headers.get("user-agent"))


async def get_current_user(
    db: DbSession, token: Annotated[str | None, Depends(oauth2_scheme)]
) -> User:
    if not token:
        raise UnauthorizedError()
    try:
        payload = decode_access_token(token)
        user_id = uuid.UUID(payload["sub"])
    except (TokenError, ValueError) as exc:
        raise UnauthorizedError(str(exc) if isinstance(exc, TokenError) else "Invalid token") from exc

    user = await UserRepository(db).get_by_id(user_id)
    if user is None or not user.is_active:
        raise UnauthorizedError("User not found or inactive")
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]
AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]
ClientInfoDep = Annotated[ClientInfo, Depends(get_client_info)]


def require_roles(*roles: Role) -> Callable:
    """Usage: dependencies=[Depends(require_roles(Role.SUPER_ADMIN))]"""

    async def checker(user: CurrentUser) -> User:
        if user.role not in roles:
            raise ForbiddenError()
        return user

    return checker
