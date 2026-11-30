import logging
import uuid

from sqlalchemy import delete, exists, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.modules.auth.models import Role, User
from app.modules.auth.permissions import is_super_admin, scoped_entity_id
from app.modules.entities.repository import EntityRepository
from app.modules.entities.schemas import EntityBrief
from app.modules.events.models import Event, EventParticipant, TagBudget
from app.modules.events.schemas import (
    EventCreate,
    EventDetailOut,
    EventOut,
    EventUpdate,
    Named,
    ParticipantOut,
    TagBudgetOut,
    TagBudgetUpsert,
)
from app.modules.expense.models import BudgetType, ExpenseCategory, ExpenseClaim, ExpenseTag
from app.modules.expense.service import category_enabled_for_entity
from app.shared.exceptions import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from app.shared.utils import Page, PageParams, like_pattern

logger = logging.getLogger(__name__)

EVENT_ORGANISER_ROLES = (Role.MANAGER, Role.FINANCE, Role.ADMIN, Role.SUPER_ADMIN)
BUDGET_ROLES = (Role.FINANCE, Role.ADMIN, Role.SUPER_ADMIN)


async def resolve_entity(db: AsyncSession, actor: User, requested: uuid.UUID | None) -> uuid.UUID:
    """Non-super-admins are pinned to their entity; super admin must name one that exists."""
    scope = scoped_entity_id(actor)
    if scope is not None:
        if requested is not None and requested != scope:
            raise NotFoundError("Entity not found")
        return scope
    if requested is None:
        raise BadRequestError("entity_id is required")
    if await EntityRepository(db).get(requested) is None:
        raise NotFoundError("Entity not found")
    return requested


def _event_options():
    return (
        selectinload(Event.entity),
        selectinload(Event.tag).selectinload(ExpenseTag.category),
        selectinload(Event.created_by),
    )


class EventService:
    def __init__(self, db: AsyncSession, actor: User):
        self.db = db
        self.actor = actor

    # ------------------------------------------------------------- reads
    async def list_events(
        self,
        params: PageParams,
        *,
        entity_id: uuid.UUID | None,
        category_id: uuid.UUID | None,
        tag_id: uuid.UUID | None,
        is_active: bool | None,
        search: str | None,
    ) -> Page[EventOut]:
        scope = scoped_entity_id(self.actor)
        if scope is not None and entity_id is not None and entity_id != scope:
            raise NotFoundError("Entity not found")
        entity_id = scope or entity_id

        stmt = select(Event).join(ExpenseTag, ExpenseTag.id == Event.tag_id)
        if entity_id:
            stmt = stmt.where(Event.entity_id == entity_id)
        if self.actor.role == Role.EMPLOYEE:  # employees only see events they're part of
            stmt = stmt.where(
                exists().where(EventParticipant.event_id == Event.id, EventParticipant.user_id == self.actor.id)
            )
        if category_id:
            stmt = stmt.where(ExpenseTag.category_id == category_id)
        if tag_id:
            stmt = stmt.where(Event.tag_id == tag_id)
        if is_active is not None:
            stmt = stmt.where(Event.is_active.is_(is_active))
        if search:
            stmt = stmt.where(Event.name.ilike(like_pattern(search), escape="\\"))

        total = (await self.db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
        stmt = (
            stmt.options(*_event_options())
            .order_by(Event.start_date.desc(), Event.name)
            .offset(params.offset)
            .limit(params.page_size)
        )
        events = list((await self.db.execute(stmt)).scalars())
        counts = await self._participant_counts([e.id for e in events])
        return Page[EventOut].build([self._out(e, counts.get(e.id, 0)) for e in events], total, params)

    async def get_event(self, event_id: uuid.UUID) -> EventDetailOut:
        event = await self._load(event_id, with_participants=True)
        self._ensure_visible(event)
        participants = sorted((p.user for p in event.participants), key=lambda u: u.full_name.lower())
        if self.actor.role == Role.EMPLOYEE and self.actor.id not in {u.id for u in participants}:
            raise NotFoundError("Event not found")
        base = self._out(event, len(participants))
        return EventDetailOut(**base.model_dump(), participants=[ParticipantOut.model_validate(u) for u in participants])

    # ------------------------------------------------------------ writes
    async def create_event(self, data: EventCreate) -> EventDetailOut:
        if self.actor.role not in EVENT_ORGANISER_ROLES:
            raise ForbiddenError("You are not allowed to create events")
        entity_id = await resolve_entity(self.db, self.actor, data.entity_id)
        await self._ensure_active_tag(data.tag_id, entity_id)
        await self._validate_participants(data.participant_ids, entity_id)

        event = Event(
            entity_id=entity_id,
            tag_id=data.tag_id,
            name=data.name,
            description=data.description,
            start_date=data.start_date,
            end_date=data.end_date,
            is_active=True,
            created_by_id=self.actor.id,
        )
        self.db.add(event)
        await self.db.flush()
        self.db.add_all(EventParticipant(event_id=event.id, user_id=uid) for uid in data.participant_ids)
        await self.db.commit()
        logger.info("event_created id=%s entity=%s by=%s", event.id, entity_id, self.actor.id)
        return await self.get_event(event.id)

    async def update_event(self, event_id: uuid.UUID, data: EventUpdate) -> EventDetailOut:
        event = await self._get_editable(event_id)
        changes = data.model_dump(exclude_unset=True)
        for key in ("name", "tag_id", "start_date", "is_active"):
            if key in changes and changes[key] is None:
                changes.pop(key)

        if "tag_id" in changes and changes["tag_id"] != event.tag_id:
            await self._ensure_active_tag(changes["tag_id"], event.entity_id)
            if await self._has_claims(event.id):
                raise ConflictError("Cannot change the tag of an event that already has claims")
        start = changes.get("start_date", event.start_date)
        end = changes.get("end_date", event.end_date)
        if end and end < start:
            raise BadRequestError("end_date cannot be before start_date")

        for key, value in changes.items():
            setattr(event, key, value)
        await self.db.commit()
        return await self.get_event(event.id)

    async def set_participants(self, event_id: uuid.UUID, user_ids: list[uuid.UUID]) -> EventDetailOut:
        event = await self._get_editable(event_id)
        await self._validate_participants(user_ids, event.entity_id)
        await self.db.execute(delete(EventParticipant).where(EventParticipant.event_id == event.id))
        self.db.add_all(EventParticipant(event_id=event.id, user_id=uid) for uid in user_ids)
        await self.db.commit()
        logger.info("event_participants_set id=%s count=%s by=%s", event.id, len(user_ids), self.actor.id)
        return await self.get_event(event.id)

    # ----------------------------------------------------------- helpers
    async def _load(self, event_id: uuid.UUID, *, with_participants: bool = False) -> Event:
        stmt = select(Event).where(Event.id == event_id).options(*_event_options())
        if with_participants:
            stmt = stmt.options(selectinload(Event.participants).selectinload(EventParticipant.user))
        event = (await self.db.execute(stmt.execution_options(populate_existing=True))).scalar_one_or_none()
        if event is None:
            raise NotFoundError("Event not found")
        return event

    def _ensure_visible(self, event: Event) -> None:
        scope = scoped_entity_id(self.actor)
        if scope is not None and event.entity_id != scope:
            raise NotFoundError("Event not found")

    async def _get_editable(self, event_id: uuid.UUID) -> Event:
        event = await self._load(event_id)
        self._ensure_visible(event)
        if self.actor.role not in (Role.ADMIN, Role.SUPER_ADMIN) and event.created_by_id != self.actor.id:
            raise ForbiddenError("Only the organiser or an admin can edit this event")
        return event

    async def _ensure_active_tag(self, tag_id: uuid.UUID, entity_id: uuid.UUID) -> None:
        tag = await self.db.get(ExpenseTag, tag_id)
        if tag is None or not tag.is_active or not await category_enabled_for_entity(self.db, tag.category_id, entity_id):
            raise NotFoundError("Tag not found")

    async def _validate_participants(self, user_ids: list[uuid.UUID], entity_id: uuid.UUID) -> None:
        if not user_ids:
            return
        stmt = select(User.id).where(User.id.in_(user_ids), User.entity_id == entity_id, User.is_active.is_(True))
        found = set((await self.db.execute(stmt)).scalars())
        missing = [str(u) for u in user_ids if u not in found]
        if missing:
            raise BadRequestError(f"Participants must be active users of the event's entity: {', '.join(missing[:5])}")

    async def _participant_counts(self, event_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
        if not event_ids:
            return {}
        stmt = (
            select(EventParticipant.event_id, func.count())
            .where(EventParticipant.event_id.in_(event_ids))
            .group_by(EventParticipant.event_id)
        )
        return dict((await self.db.execute(stmt)).all())

    async def _has_claims(self, event_id: uuid.UUID) -> bool:
        stmt = select(ExpenseClaim.id).where(ExpenseClaim.event_id == event_id).limit(1)
        return (await self.db.execute(stmt)).first() is not None

    @staticmethod
    def _out(event: Event, participant_count: int) -> EventOut:
        return EventOut(
            id=event.id,
            name=event.name,
            description=event.description,
            entity=EntityBrief.model_validate(event.entity),
            category=Named.model_validate(event.tag.category),
            tag=Named.model_validate(event.tag),
            start_date=event.start_date,
            end_date=event.end_date,
            is_active=event.is_active,
            participant_count=participant_count,
            created_by=Named(id=event.created_by.id, name=event.created_by.full_name) if event.created_by else None,
            created_at=event.created_at,
        )


class TagBudgetService:
    """Budget for an entity + tag (per person or per event, from the category). Finance, admin (own entity), super admin."""

    def __init__(self, db: AsyncSession, actor: User):
        self.db = db
        self.actor = actor
        if actor.role not in BUDGET_ROLES:
            raise ForbiddenError("You are not allowed to manage budgets")

    async def list(self, entity_id: uuid.UUID | None, category_id: uuid.UUID | None) -> list[TagBudgetOut]:
        scope = scoped_entity_id(self.actor)
        if scope is not None and entity_id is not None and entity_id != scope:
            raise NotFoundError("Entity not found")
        entity_id = scope or entity_id

        stmt = select(TagBudget).join(ExpenseTag, ExpenseTag.id == TagBudget.tag_id).options(
            selectinload(TagBudget.tag).selectinload(ExpenseTag.category)
        )
        if entity_id:
            stmt = stmt.where(TagBudget.entity_id == entity_id)
        if category_id:
            stmt = stmt.where(ExpenseTag.category_id == category_id)
        rows = (await self.db.execute(stmt.order_by(TagBudget.entity_id, ExpenseTag.name))).scalars()
        return [self._out(b) for b in rows]

    async def upsert(self, data: TagBudgetUpsert) -> TagBudgetOut:
        entity_id = await resolve_entity(self.db, self.actor, data.entity_id)
        tag = await self.db.get(ExpenseTag, data.tag_id)
        if tag is None:
            raise NotFoundError("Tag not found")
        category = await self.db.get(ExpenseCategory, tag.category_id)
        if not await category_enabled_for_entity(self.db, category.id, entity_id):
            raise BadRequestError("This entity does not use the tag's category")
        if category.budget_type == BudgetType.NONE:
            raise BadRequestError("This category has no budget (tags only). Change its budget type first.")
        stmt = insert(TagBudget).values(
            id=uuid.uuid4(),
            entity_id=entity_id,
            tag_id=data.tag_id,
            amount=data.amount,
            updated_by_id=self.actor.id,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=[TagBudget.entity_id, TagBudget.tag_id],
            set_={"amount": data.amount, "updated_by_id": self.actor.id, "updated_at": func.now()},
        ).returning(TagBudget.id)
        budget_id = (await self.db.execute(stmt)).scalar_one()
        await self.db.commit()
        logger.info("tag_budget_set entity=%s tag=%s amount=%s by=%s", entity_id, tag.id, data.amount, self.actor.id)
        return await self._get_out(budget_id)

    async def delete(self, budget_id: uuid.UUID) -> None:
        budget = await self.db.get(TagBudget, budget_id)
        scope = scoped_entity_id(self.actor)
        if budget is None or (scope is not None and budget.entity_id != scope):
            raise NotFoundError("Budget not found")
        await self.db.delete(budget)
        await self.db.commit()

    async def _get_out(self, budget_id: uuid.UUID) -> TagBudgetOut:
        stmt = (
            select(TagBudget)
            .where(TagBudget.id == budget_id)
            .options(selectinload(TagBudget.tag).selectinload(ExpenseTag.category))
            .execution_options(populate_existing=True)
        )
        return self._out((await self.db.execute(stmt)).scalar_one())

    @staticmethod
    def _out(b: TagBudget) -> TagBudgetOut:
        return TagBudgetOut(
            id=b.id,
            entity_id=b.entity_id,
            category=Named.model_validate(b.tag.category),
            tag=Named.model_validate(b.tag),
            budget_type=b.tag.category.budget_type,
            amount=b.amount,
            updated_at=b.updated_at,
        )

