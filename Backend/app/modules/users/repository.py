import uuid

from sqlalchemy import Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.modules.auth.models import Role, User
from app.shared.utils import PageParams, like_pattern


def _with_relations(stmt: Select) -> Select:
    return stmt.options(selectinload(User.entity), selectinload(User.reporting_manager))


class UserAdminRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get(self, user_id: uuid.UUID) -> User | None:
        return await self.db.get(User, user_id)

    async def get_detail(self, user_id: uuid.UUID) -> User | None:
        stmt = _with_relations(select(User).where(User.id == user_id)).execution_options(populate_existing=True)
        return (await self.db.execute(stmt)).scalar_one_or_none()

    async def email_taken(self, email: str) -> bool:
        return (await self.db.execute(select(User.id).where(User.email == email).limit(1))).first() is not None

    async def username_taken(self, username: str) -> bool:
        stmt = select(User.id).where(User.username == username).limit(1)
        return (await self.db.execute(stmt)).first() is not None

    async def has_direct_reports(self, user_id: uuid.UUID) -> bool:
        stmt = select(User.id).where(User.reporting_manager_id == user_id).limit(1)
        return (await self.db.execute(stmt)).first() is not None

    async def manager_of(self, user_id: uuid.UUID) -> uuid.UUID | None:
        stmt = select(User.reporting_manager_id).where(User.id == user_id)
        return (await self.db.execute(stmt)).scalar_one_or_none()

    async def add(self, user: User) -> User:
        self.db.add(user)
        await self.db.flush()
        return user

    async def list(
        self,
        params: PageParams,
        *,
        entity_id: uuid.UUID | None = None,
        role: Role | None = None,
        is_active: bool | None = None,
        search: str | None = None,
    ) -> tuple[list[User], int]:
        stmt = select(User)
        if entity_id:
            stmt = stmt.where(User.entity_id == entity_id)
        if role:
            stmt = stmt.where(User.role == role)
        if is_active is not None:
            stmt = stmt.where(User.is_active.is_(is_active))
        if search:
            p = like_pattern(search)
            stmt = stmt.where(
                or_(
                    User.full_name.ilike(p, escape="\\"),
                    User.email.ilike(p, escape="\\"),
                    User.job_title.ilike(p, escape="\\"),
                )
            )

        total = (await self.db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
        stmt = _with_relations(stmt).order_by(User.created_at.desc()).offset(params.offset).limit(params.page_size)
        return list((await self.db.execute(stmt)).scalars()), total

    async def manager_options(
        self, entity_id: uuid.UUID, *, search: str | None, exclude_id: uuid.UUID | None, limit: int
    ) -> list[User]:
        stmt = select(User).where(User.entity_id == entity_id, User.is_active.is_(True))
        if exclude_id:
            stmt = stmt.where(User.id != exclude_id)
        if search:
            p = like_pattern(search)
            stmt = stmt.where(or_(User.full_name.ilike(p, escape="\\"), User.email.ilike(p, escape="\\")))
        stmt = stmt.order_by(User.full_name).limit(limit)
        return list((await self.db.execute(stmt)).scalars())
