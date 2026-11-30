from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, Response, status
from fastapi.security import OAuth2PasswordRequestForm

from app.core.config import settings
from app.modules.auth.dependencies import AuthServiceDep, ClientInfoDep, CurrentUser
from app.modules.auth.schemas import ChangePasswordRequest, LoginRequest, LoginResponse, TokenResponse, UserOut
from app.modules.auth.service import AuthResult

router = APIRouter(prefix="/auth", tags=["Auth"])

RefreshCookie = Annotated[str | None, Cookie(alias=settings.REFRESH_COOKIE_NAME, include_in_schema=False)]
COOKIE_PATH = f"{settings.API_V1_PREFIX}/auth"  # cookie is only sent to auth endpoints


def _set_refresh_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=settings.REFRESH_COOKIE_NAME,
        value=token,
        max_age=settings.REFRESH_TOKEN_EXPIRE_DAYS * 24 * 3600,
        httponly=True,  # not readable by JavaScript -> safe from XSS theft
        secure=settings.REFRESH_COOKIE_SECURE,
        samesite=settings.REFRESH_COOKIE_SAMESITE,
        domain=settings.REFRESH_COOKIE_DOMAIN,
        path=COOKIE_PATH,
    )


def _clear_refresh_cookie(response: Response) -> None:
    response.delete_cookie(
        key=settings.REFRESH_COOKIE_NAME,
        path=COOKIE_PATH,
        domain=settings.REFRESH_COOKIE_DOMAIN,
        secure=settings.REFRESH_COOKIE_SECURE,
        httponly=True,
        samesite=settings.REFRESH_COOKIE_SAMESITE,
    )


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"


def _login_response(result: AuthResult, response: Response) -> LoginResponse:
    _set_refresh_cookie(response, result.refresh_token)
    _no_store(response)
    return LoginResponse(
        access_token=result.access_token,
        expires_in=result.expires_in,
        user=UserOut.model_validate(result.user),
    )


@router.post("/login", response_model=LoginResponse, summary="Log in with email or username")
async def login(body: LoginRequest, response: Response, service: AuthServiceDep, client: ClientInfoDep):
    result = await service.login(body.identifier, body.password, client)
    return _login_response(result, response)


@router.post(
    "/token",
    response_model=TokenResponse,
    summary="OAuth2 password flow (used by Swagger 'Authorize' button)",
)
async def token(
    form: Annotated[OAuth2PasswordRequestForm, Depends()],
    response: Response,
    service: AuthServiceDep,
    client: ClientInfoDep,
):
    result = await service.login(form.username.strip().lower(), form.password, client)
    return _login_response(result, response)


@router.post("/refresh", response_model=TokenResponse, summary="Get a new access token")
async def refresh(response: Response, service: AuthServiceDep, client: ClientInfoDep, refresh_token: RefreshCookie = None):
    result = await service.refresh(refresh_token, client)
    _set_refresh_cookie(response, result.refresh_token)
    _no_store(response)
    return TokenResponse(access_token=result.access_token, expires_in=result.expires_in)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT, summary="Log out this session")
async def logout(response: Response, service: AuthServiceDep, refresh_token: RefreshCookie = None):
    await service.logout(refresh_token)
    _clear_refresh_cookie(response)


@router.post("/logout-all", status_code=status.HTTP_204_NO_CONTENT, summary="Log out from all devices")
async def logout_all(response: Response, user: CurrentUser, service: AuthServiceDep):
    await service.logout_all(user.id)
    _clear_refresh_cookie(response)


@router.get("/me", response_model=UserOut, summary="Current logged-in user")
async def me(user: CurrentUser):
    return user


@router.post(
    "/change-password",
    response_model=TokenResponse,
    summary="Change own password (also required after an admin-issued temporary password)",
)
async def change_password(
    body: ChangePasswordRequest, response: Response, user: CurrentUser, service: AuthServiceDep, client: ClientInfoDep
):
    result = await service.change_password(user, body.current_password, body.new_password, client)
    _set_refresh_cookie(response, result.refresh_token)
    _no_store(response)
    return TokenResponse(access_token=result.access_token, expires_in=result.expires_in)
