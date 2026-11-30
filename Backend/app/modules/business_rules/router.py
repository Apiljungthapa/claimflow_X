import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.dependencies import CurrentUser, require_roles
from app.modules.auth.models import User
from app.modules.auth.permissions import ORG_ADMIN_ROLES
from app.modules.business_rules.schemas import BusinessRulesOut, BusinessRulesUpdate
from app.modules.business_rules.service import BusinessRulesService
from app.shared.database import get_db

router = APIRouter(prefix="/business-rules", tags=["Business Rules"])

DbSession = Annotated[AsyncSession, Depends(get_db)]
EntityParam = Annotated[
    uuid.UUID | None,
    Query(description="Required for super admin. Everyone else always gets their own entity."),
]


@router.get("", response_model=BusinessRulesOut, summary="Get submission & approval rules (any logged-in user)")
async def get_business_rules(user: CurrentUser, db: DbSession, entity_id: EntityParam = None):
    return await BusinessRulesService(db, user).get(entity_id)


@router.put("", response_model=BusinessRulesOut, summary="Save submission & approval rules (admin / super admin)")
async def update_business_rules(
    body: BusinessRulesUpdate,
    actor: Annotated[User, Depends(require_roles(*ORG_ADMIN_ROLES))],
    db: DbSession,
    entity_id: EntityParam = None,
):
    return await BusinessRulesService(db, actor).update(entity_id, body)
