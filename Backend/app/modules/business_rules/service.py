import logging
import uuid

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.modules.auth.models import User
from app.modules.auth.permissions import ORG_ADMIN_ROLES, scoped_entity_id
from app.modules.business_rules.models import DEFAULT_RULES, BusinessRules
from app.modules.business_rules.schemas import BusinessRulesOut, BusinessRulesUpdate
from app.modules.entities.repository import EntityRepository
from app.shared.exceptions import BadRequestError, ForbiddenError, NotFoundError

logger = logging.getLogger(__name__)


async def get_effective_rules(db: AsyncSession, entity_id: uuid.UUID) -> BusinessRulesOut:
    """
    Rules for an entity (saved values, or defaults).
    Public helper for other modules, e.g. expense submission / approval validation.
    """
    stmt = (
        select(BusinessRules)
        .where(BusinessRules.entity_id == entity_id)
        .options(selectinload(BusinessRules.updated_by))
        .execution_options(populate_existing=True)
    )
    row = (await db.execute(stmt)).scalar_one_or_none()
    if row is None:
        return BusinessRulesOut(entity_id=entity_id, is_default=True, **DEFAULT_RULES)
    return BusinessRulesOut(
        entity_id=entity_id,
        is_default=False,
        claim_within_days=row.claim_within_days,
        block_future_dates=row.block_future_dates,
        allow_partial_approval=row.allow_partial_approval,
        require_comment_for_partial_revision_reject=row.require_comment_for_partial_revision_reject,
        updated_at=row.updated_at,
        updated_by=row.updated_by,
    )


class BusinessRulesService:
    def __init__(self, db: AsyncSession, actor: User):
        self.db = db
        self.actor = actor

    async def get(self, entity_id: uuid.UUID | None) -> BusinessRulesOut:
        """Any user may read their own entity's rules (the claim form needs them)."""
        return await get_effective_rules(self.db, await self._resolve_entity(entity_id))

    async def update(self, entity_id: uuid.UUID | None, data: BusinessRulesUpdate) -> BusinessRulesOut:
        if self.actor.role not in ORG_ADMIN_ROLES:
            raise ForbiddenError("Only super admins can change business rules")
        entity_id = await self._resolve_entity(entity_id)

        values = data.model_dump()
        stmt = insert(BusinessRules).values(entity_id=entity_id, updated_by_id=self.actor.id, **values)
        stmt = stmt.on_conflict_do_update(
            index_elements=[BusinessRules.entity_id],
            set_={**values, "updated_by_id": self.actor.id, "updated_at": func.now()},
        )
        await self.db.execute(stmt)  # upsert: first save creates the row
        await self.db.commit()
        logger.info("business_rules_updated entity=%s by=%s values=%s", entity_id, self.actor.id, values)
        return await get_effective_rules(self.db, entity_id)

    async def _resolve_entity(self, requested: uuid.UUID | None) -> uuid.UUID:
        scope = scoped_entity_id(self.actor)  # None for super admin; raises if user has no entity
        if scope is not None:
            if requested is not None and requested != scope:
                raise NotFoundError("Entity not found")
            return scope
        if requested is None:
            raise BadRequestError("entity_id is required")
        if await EntityRepository(self.db).get(requested) is None:
            raise NotFoundError("Entity not found")
        return requested
