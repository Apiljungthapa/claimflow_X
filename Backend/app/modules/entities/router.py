import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.dependencies import require_roles
from app.modules.auth.models import Role, User
from app.modules.auth.permissions import ORG_ADMIN_ROLES
from app.modules.entities.schemas import EntityCreate, EntityOut, EntityUpdate
from app.modules.entities.service import EntityService
from app.modules.users.schemas import UserListItem
from app.modules.users.service import UserManagementService
from app.shared.database import get_db
from app.shared.utils import Page, PageParamsDep

router = APIRouter(prefix="/entities", tags=["Entities"])

OrgAdmin = Annotated[User, Depends(require_roles(*ORG_ADMIN_ROLES))]
SuperAdmin = Annotated[User, Depends(require_roles(Role.SUPER_ADMIN))]
DbSession = Annotated[AsyncSession, Depends(get_db)]


@router.get(
    "",
    response_model=Page[EntityOut],
    summary="List entities (super admin: all, admin: own entity) - also feeds the entity dropdown",
)
async def list_entities(
    actor: OrgAdmin,
    db: DbSession,
    params: PageParamsDep,
    search: Annotated[str | None, Query(max_length=100)] = None,
    is_active: bool | None = None,
):
    return await EntityService(db, actor).list_entities(params, search=search, is_active=is_active)


@router.post("", response_model=EntityOut, status_code=status.HTTP_201_CREATED, summary="Create entity (super admin)")
async def create_entity(body: EntityCreate, actor: SuperAdmin, db: DbSession):
    return await EntityService(db, actor).create_entity(body)


@router.get("/{entity_id}", response_model=EntityOut, summary="Get one entity")
async def get_entity(entity_id: uuid.UUID, actor: OrgAdmin, db: DbSession):
    return await EntityService(db, actor).get_entity(entity_id)


@router.get(
    "/{entity_id}/users",
    response_model=Page[UserListItem],
    summary="Users of an entity with role and reporting manager (admin: own entity only)",
)
async def list_entity_users(
    entity_id: uuid.UUID,
    actor: OrgAdmin,
    db: DbSession,
    params: PageParamsDep,
    role: Role | None = None,
    is_active: bool | None = None,
    search: Annotated[str | None, Query(max_length=100, description="Name, email or job title")] = None,
):
    return await UserManagementService(db, actor).list_entity_users(
        entity_id, params, role=role, is_active=is_active, search=search
    )


@router.patch(
    "/{entity_id}",
    response_model=EntityOut,
    summary="Update / activate / deactivate entity (super admin)",
)
async def update_entity(entity_id: uuid.UUID, body: EntityUpdate, actor: SuperAdmin, db: DbSession):
    return await EntityService(db, actor).update_entity(entity_id, body)
