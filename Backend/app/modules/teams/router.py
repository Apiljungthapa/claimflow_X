import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.dependencies import require_roles
from app.modules.auth.models import Role, User
from app.modules.teams.schemas import (
    EligiblePerson,
    MatchPeopleIn,
    MatchPeopleOut,
    TeamDetail,
    TeamIn,
    TeamPatch,
    TeamRow,
    TeamsOverview,
)
from app.modules.teams.service import TeamService
from app.shared.database import get_db

router = APIRouter(prefix="/teams", tags=["Teams"])


def service(
    actor: Annotated[User, Depends(require_roles(Role.SUPER_ADMIN))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> TeamService:
    return TeamService(db, actor)


Svc = Annotated[TeamService, Depends(service)]
EntityFilter = Annotated[uuid.UUID | None, Query(description="'All entities' = omit")]


@router.get("", response_model=list[TeamRow], summary="Teams table (search team, lead or member)")
async def list_teams(
    svc: Svc,
    entity_id: EntityFilter = None,
    search: Annotated[str | None, Query(max_length=100)] = None,
    is_active: bool | None = None,
    member_id: Annotated[uuid.UUID | None, Query(description="Teams this user is in (Users page 'Teams' column)")] = None,
):
    return await svc.list(entity_id=entity_id, search=search, is_active=is_active, member_id=member_id)


@router.get("/overview", response_model=TeamsOverview, summary="Entity tabs with team counts + employees not in any team")
async def overview(svc: Svc, entity_id: EntityFilter = None):
    return await svc.overview(entity_id)


@router.get("/eligible-people", response_model=list[EligiblePerson], summary="'Add people': entity employees / managers not in the team")
async def eligible_people(
    svc: Svc,
    entity_id: uuid.UUID,
    team_id: Annotated[uuid.UUID | None, Query(description="Leave out current members of this team")] = None,
    search: Annotated[str | None, Query(max_length=100)] = None,
):
    return await svc.eligible(entity_id, team_id=team_id, search=search)


@router.post("/match-people", response_model=MatchPeopleOut, summary="'Bulk import': match pasted emails / names (nothing is saved)")
async def match_people(body: MatchPeopleIn, svc: Svc):
    return await svc.match_people(body)


@router.post("", response_model=TeamDetail, status_code=status.HTTP_201_CREATED, summary="＋ New team (with members)")
async def create_team(body: TeamIn, svc: Svc):
    return await svc.create(body)


@router.get("/{team_id}", response_model=TeamDetail, summary="Team editor: details, members, past members")
async def get_team(team_id: uuid.UUID, svc: Svc):
    return await svc.get(team_id)


@router.put("/{team_id}", response_model=TeamDetail, summary="Save changes (whole team; member_ids = current members)")
async def save_team(team_id: uuid.UUID, body: TeamIn, svc: Svc):
    return await svc.update(team_id, body)


@router.patch("/{team_id}", response_model=TeamDetail, summary="Active / hidden toggle")
async def patch_team(team_id: uuid.UUID, body: TeamPatch, svc: Svc):
    return await svc.patch(team_id, body)


@router.delete("/{team_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete a team never used on claims")
async def delete_team(team_id: uuid.UUID, svc: Svc):
    await svc.delete(team_id)
