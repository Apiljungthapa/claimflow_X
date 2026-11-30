import logging
import uuid

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.models import User
from app.modules.auth.permissions import is_super_admin, scoped_entity_id
from app.modules.entities.models import Entity
from app.modules.entities.repository import EntityRepository
from app.modules.entities.schemas import EntityCreate, EntityOut, EntityUpdate
from app.shared.exceptions import ConflictError, ForbiddenError, NotFoundError
from app.shared.utils import Page, PageParams

logger = logging.getLogger(__name__)


class EntityService:
    def __init__(self, db: AsyncSession, actor: User):
        self.db = db
        self.actor = actor
        self.repo = EntityRepository(db)

    async def list_entities(self, params: PageParams, *, search: str | None, is_active: bool | None) -> Page[EntityOut]:
        items, total = await self.repo.list(
            params, only_id=scoped_entity_id(self.actor), search=search, is_active=is_active
        )
        counts = await self.repo.user_counts([e.id for e in items])
        return Page[EntityOut].build([self._out(e, counts.get(e.id, 0)) for e in items], total, params)

    async def get_entity(self, entity_id: uuid.UUID) -> EntityOut:
        entity = await self._get_visible(entity_id)
        counts = await self.repo.user_counts([entity.id])
        return self._out(entity, counts.get(entity.id, 0))

    async def create_entity(self, data: EntityCreate) -> EntityOut:
        self._ensure_super_admin()
        await self._ensure_unique(data.name, data.code)
        entity = Entity(
            name=data.name, code=data.code, description=data.description, cost_center=data.cost_center,
            legal_name=data.legal_name, address=data.address, is_active=True
        )
        await self.repo.add(entity)
        await self._commit()
        await self.db.refresh(entity)  # load server-side defaults (created_at/updated_at)
        logger.info("entity_created id=%s by=%s", entity.id, self.actor.id)
        return self._out(entity, 0)

    async def update_entity(self, entity_id: uuid.UUID, data: EntityUpdate) -> EntityOut:
        self._ensure_super_admin()
        entity = await self._get_visible(entity_id)
        changes = data.model_dump(exclude_unset=True)
        if "name" in changes and changes["name"] is None:
            changes.pop("name")  # name can't be cleared
        if "is_active" in changes and changes["is_active"] is None:
            changes.pop("is_active")

        await self._ensure_unique(changes.get("name"), changes.get("code"), exclude_id=entity.id)
        for field, value in changes.items():
            setattr(entity, field, value)
        await self._commit()
        await self.db.refresh(entity)
        logger.info("entity_updated id=%s by=%s fields=%s", entity.id, self.actor.id, sorted(changes))
        return await self.get_entity(entity.id)

    # ---------------------------------------------------------------- helpers
    def _ensure_super_admin(self) -> None:
        if not is_super_admin(self.actor):
            raise ForbiddenError("Only a super admin can create or modify entities")

    async def _get_visible(self, entity_id: uuid.UUID) -> Entity:
        scope = scoped_entity_id(self.actor)
        entity = await self.repo.get(entity_id)
        if entity is None or (scope is not None and entity.id != scope):
            raise NotFoundError("Entity not found")
        return entity

    async def _ensure_unique(self, name: str | None, code: str | None, *, exclude_id: uuid.UUID | None = None) -> None:
        if name and await self.repo.name_taken(name, exclude_id=exclude_id):
            raise ConflictError("An entity with this name already exists")
        if code and await self.repo.code_taken(code, exclude_id=exclude_id):
            raise ConflictError("An entity with this code already exists")

    async def _commit(self) -> None:
        try:
            await self.db.commit()
        except IntegrityError as exc:  # lost a race with a concurrent insert
            await self.db.rollback()
            raise ConflictError("An entity with this name or code already exists") from exc

    @staticmethod
    def _out(entity: Entity, user_count: int) -> EntityOut:
        out = EntityOut.model_validate(entity)
        out.user_count = user_count
        return out
