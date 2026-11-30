import uuid

from sqlalchemy import Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.models import User
from app.modules.entities.models import Entity
from app.shared.utils import PageParams, like_pattern


class EntityRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get(self, entity_id: uuid.UUID) -> Entity | None:
        return await self.db.get(Entity, entity_id)

    async def name_taken(self, name: str, *, exclude_id: uuid.UUID | None = None) -> bool:
        stmt = select(Entity.id).where(func.lower(Entity.name) == name.lower())
        if exclude_id:
            stmt = stmt.where(Entity.id != exclude_id)
        return (await self.db.execute(stmt.limit(1))).first() is not None

    async def code_taken(self, code: str, *, exclude_id: uuid.UUID | None = None) -> bool:
        stmt = select(Entity.id).where(Entity.code == code)
        if exclude_id:
            stmt = stmt.where(Entity.id != exclude_id)
        return (await self.db.execute(stmt.limit(1))).first() is not None

    async def add(self, entity: Entity) -> Entity:
        self.db.add(entity)
        await self.db.flush()
        return entity

    async def user_counts(self, entity_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
        if not entity_ids:
            return {}
        stmt = (
            select(User.entity_id, func.count(User.id))
            .where(User.entity_id.in_(entity_ids))
            .group_by(User.entity_id)
        )
        return {eid: count for eid, count in (await self.db.execute(stmt)).all()}

    async def list(
        self,
        params: PageParams,
        *,
        only_id: uuid.UUID | None = None,
        search: str | None = None,
        is_active: bool | None = None,
    ) -> tuple[list[Entity], int]:
        stmt: Select = select(Entity)
        if only_id:
            stmt = stmt.where(Entity.id == only_id)
        if is_active is not None:
            stmt = stmt.where(Entity.is_active.is_(is_active))
        if search:
            pattern = like_pattern(search)
            stmt = stmt.where(or_(Entity.name.ilike(pattern, escape="\\"), Entity.code.ilike(pattern, escape="\\")))

        total = (await self.db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
        rows = await self.db.execute(stmt.order_by(Entity.name).offset(params.offset).limit(params.page_size))
        return list(rows.scalars()), total
