import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.dependencies import CurrentUser
from app.modules.new_claim.schemas import CategoryChoiceOut, NewClaimFormOut, TeamChoice
from app.modules.new_claim.service import NewClaimService
from app.shared.database import get_db

router = APIRouter(prefix="/new-claim", tags=["Employee: New claim"])
DbSession = Annotated[AsyncSession, Depends(get_db)]


@router.get("/categories", response_model=CategoryChoiceOut,
            summary="'Choose category': my entity's categories (tags, field count, last used)")
async def choose_category(user: CurrentUser, db: DbSession):
    return await NewClaimService(db, user).categories()


@router.get("/categories/{category_id}", response_model=NewClaimFormOut,
            summary="Open a category: the form fields the super admin built, tags with my budget, letterhead, checklist")
async def category_form(category_id: uuid.UUID, user: CurrentUser, db: DbSession):
    return await NewClaimService(db, user).form(category_id)


@router.get("/teams", response_model=list[TeamChoice],
            summary="'Pick a team': my entity's teams with members and pre-filled amounts")
async def pick_team(
    user: CurrentUser,
    db: DbSession,
    category_id: uuid.UUID | None = None,
    tag_id: Annotated[uuid.UUID | None, Query(description="With a tag, members get the per-person / per-event amount")] = None,
    search: Annotated[str | None, Query(max_length=100)] = None,
):
    return await NewClaimService(db, user).teams(category_id, tag_id, search)
