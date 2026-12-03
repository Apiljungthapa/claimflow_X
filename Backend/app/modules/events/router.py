import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.dependencies import CurrentUser
from app.modules.events.schemas import (
    EventCreate,
    EventDetailOut,
    EventOut,
    EventUpdate,
    ParticipantsSet,
    TagBudgetOut,
    TagBudgetUpsert,
)
from app.modules.events.service import EventService, TagBudgetService
from app.shared.database import get_db
from app.shared.utils import Page, PageParamsDep

DbSession = Annotated[AsyncSession, Depends(get_db)]

events_router = APIRouter(prefix="/events", tags=["Events & Participants"])
budgets_router = APIRouter(prefix="/budgets", tags=["Budgets"])


@events_router.get("", response_model=Page[EventOut], summary="List group events (employees: only their own)")
async def list_events(
    user: CurrentUser,
    db: DbSession,
    params: PageParamsDep,
    entity_id: uuid.UUID | None = None,
    category_id: uuid.UUID | None = None,
    tag_id: uuid.UUID | None = None,
    is_active: bool | None = None,
    search: Annotated[str | None, Query(max_length=100)] = None,
):
    return await EventService(db, user).list_events(
        params, entity_id=entity_id, category_id=category_id, tag_id=tag_id, is_active=is_active, search=search
    )


@events_router.post(
    "", response_model=EventDetailOut, status_code=status.HTTP_201_CREATED,
    summary="Create event with participants (manager / finance / admin / super admin)",
)
async def create_event(body: EventCreate, user: CurrentUser, db: DbSession):
    return await EventService(db, user).create_event(body)


@events_router.get("/{event_id}", response_model=EventDetailOut, summary="Event with participants")
async def get_event(event_id: uuid.UUID, user: CurrentUser, db: DbSession):
    return await EventService(db, user).get_event(event_id)


@events_router.patch("/{event_id}", response_model=EventDetailOut, summary="Update / cancel event (organiser or super admin)")
async def update_event(event_id: uuid.UUID, body: EventUpdate, user: CurrentUser, db: DbSession):
    return await EventService(db, user).update_event(event_id, body)


@events_router.put(
    "/{event_id}/participants", response_model=EventDetailOut,
    summary="Replace the participant list (organiser or super admin)",
)
async def set_participants(event_id: uuid.UUID, body: ParticipantsSet, user: CurrentUser, db: DbSession):
    return await EventService(db, user).set_participants(event_id, body.user_ids)


@budgets_router.get("", response_model=list[TagBudgetOut], summary="Per-person budgets by entity & tag")
async def list_budgets(
    user: CurrentUser, db: DbSession, entity_id: uuid.UUID | None = None, category_id: uuid.UUID | None = None
):
    return await TagBudgetService(db, user).list(entity_id, category_id)


@budgets_router.put("", response_model=TagBudgetOut, summary="Set per-person budget for an entity + tag (create or update)")
async def upsert_budget(body: TagBudgetUpsert, user: CurrentUser, db: DbSession):
    return await TagBudgetService(db, user).upsert(body)


@budgets_router.delete("/{budget_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Remove a budget")
async def delete_budget(budget_id: uuid.UUID, user: CurrentUser, db: DbSession):
    await TagBudgetService(db, user).delete(budget_id)
