import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.dependencies import require_roles
from app.modules.auth.models import Role, User
from app.modules.auth.permissions import ORG_ADMIN_ROLES
from app.modules.users.schemas import (
    ManagerOption,
    PasswordResetResponse,
    RoleOption,
    UserCreatedResponse,
    UserCreateRequest,
    UserDetailOut,
    UserUpdateRequest,
)
from app.modules.users.service import UserManagementService
from app.shared.database import get_db
from app.shared.utils import Page, PageParamsDep

router = APIRouter(prefix="/users", tags=["User Management"])


def get_service(
    db: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_roles(*ORG_ADMIN_ROLES))],
) -> UserManagementService:
    return UserManagementService(db, actor)


Service = Annotated[UserManagementService, Depends(get_service)]
Search = Annotated[str | None, Query(max_length=100)]


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"


# --- form dropdowns (declared before /{user_id} so they aren't parsed as ids)
@router.get("/roles", response_model=list[RoleOption], summary="Roles the current admin may assign")
async def role_options(service: Service):
    return service.role_options()


@router.get(
    "/manager-options",
    response_model=list[ManagerOption],
    summary="Active users that can be picked as reporting manager in an entity",
)
async def manager_options(
    service: Service,
    entity_id: uuid.UUID | None = Query(default=None, description="Required for super admin"),
    exclude_user_id: uuid.UUID | None = Query(default=None, description="Pass the user being edited"),
    search: Search = None,
):
    return await service.manager_options(entity_id, search=search, exclude_user_id=exclude_user_id)


# --- CRUD
@router.get("", response_model=Page[UserDetailOut], summary="List users (admin: own entity only)")
async def list_users(
    service: Service,
    params: PageParamsDep,
    entity_id: uuid.UUID | None = None,
    role: Role | None = None,
    is_active: bool | None = None,
    search: Search = None,
):
    return await service.list_users(params, entity_id=entity_id, role=role, is_active=is_active, search=search)


@router.post(
    "",
    response_model=UserCreatedResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create user (returns a one-time temporary password)",
)
async def create_user(body: UserCreateRequest, response: Response, service: Service):
    user, temp_password = await service.create_user(body)
    _no_store(response)
    return UserCreatedResponse(user=user, temporary_password=temp_password)


@router.get("/{user_id}", response_model=UserDetailOut, summary="Get one user")
async def get_user(user_id: uuid.UUID, service: Service):
    return await service.get_user(user_id)


@router.patch("/{user_id}", response_model=UserDetailOut, summary="Update user / activate / deactivate")
async def update_user(user_id: uuid.UUID, body: UserUpdateRequest, service: Service):
    return await service.update_user(user_id, body)


@router.post(
    "/{user_id}/reset-password",
    response_model=PasswordResetResponse,
    summary="Generate a new temporary password and log the user out everywhere",
)
async def reset_password(user_id: uuid.UUID, response: Response, service: Service):
    temp_password = await service.reset_password(user_id)
    _no_store(response)
    return PasswordResetResponse(temporary_password=temp_password)
