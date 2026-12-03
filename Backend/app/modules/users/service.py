import logging
import re
import secrets
import uuid

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.models import Role, User
from app.modules.auth.permissions import (
    assignable_roles,
    can_manage_user,
    can_view_user,
    ensure_can_assign,
    is_super_admin,
    scoped_entity_id,
)
from app.modules.auth.repository import RefreshTokenRepository
from app.modules.entities.repository import EntityRepository
from app.modules.users.repository import UserAdminRepository
from app.modules.users.schemas import (
    ManagerOption,
    RoleOption,
    UserCreateRequest,
    UserDetailOut,
    UserListItem,
    UserUpdateRequest,
)
from app.shared.exceptions import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from app.shared.security import hash_password
from app.shared.utils import Page, PageParams

logger = logging.getLogger(__name__)

MAX_MANAGER_CHAIN_DEPTH = 50


def generate_temporary_password() -> str:
    return secrets.token_urlsafe(12)  # 16 chars, ~96 bits


class UserManagementService:
    def __init__(self, db: AsyncSession, actor: User):
        self.db = db
        self.actor = actor
        self.users = UserAdminRepository(db)
        self.entities = EntityRepository(db)
        self.tokens = RefreshTokenRepository(db)

    # ------------------------------------------------------------- lookups
    def role_options(self) -> list[RoleOption]:
        return [RoleOption(value=r, label=r.value.replace("_", " ").title()) for r in assignable_roles(self.actor)]

    async def manager_options(
        self, entity_id: uuid.UUID | None, *, search: str | None, exclude_user_id: uuid.UUID | None
    ) -> list[ManagerOption]:
        entity_id = self._resolve_entity_scope(entity_id, required=True)
        users = await self.users.manager_options(entity_id, search=search, exclude_id=exclude_user_id, limit=50)
        return [ManagerOption.model_validate(u) for u in users]

    async def list_users(
        self,
        params: PageParams,
        *,
        entity_id: uuid.UUID | None,
        role: Role | None,
        is_active: bool | None,
        search: str | None,
    ) -> Page[UserDetailOut]:
        entity_id = self._resolve_entity_scope(entity_id, required=False)
        items, total = await self.users.list(
            params, entity_id=entity_id, role=role, is_active=is_active, search=search
        )
        return Page[UserDetailOut].build([UserDetailOut.model_validate(u) for u in items], total, params)

    async def list_entity_users(
        self,
        entity_id: uuid.UUID,
        params: PageParams,
        *,
        role: Role | None,
        is_active: bool | None,
        search: str | None,
    ) -> Page[UserListItem]:
        scope = scoped_entity_id(self.actor)
        if (scope is not None and entity_id != scope) or await self.entities.get(entity_id) is None:
            raise NotFoundError("Entity not found")
        items, total = await self.users.list(
            params, entity_id=entity_id, role=role, is_active=is_active, search=search
        )
        return Page[UserListItem].build([UserListItem.model_validate(u) for u in items], total, params)

    async def get_user(self, user_id: uuid.UUID) -> UserDetailOut:
        user = await self.users.get_detail(user_id)
        if user is None or not can_view_user(self.actor, user):
            raise NotFoundError("User not found")
        return UserDetailOut.model_validate(user)

    # -------------------------------------------------------------- create
    async def create_user(self, data: UserCreateRequest) -> tuple[UserDetailOut, str]:
        ensure_can_assign(self.actor, data.role)

        entity_id = self._resolve_entity_scope(data.entity_id, required=data.role != Role.SUPER_ADMIN)
        if entity_id:
            await self._ensure_active_entity(entity_id)
        if data.reporting_manager_id:
            await self._validate_manager(data.reporting_manager_id, entity_id=entity_id, user_id=None)

        if await self.users.email_taken(data.email):
            raise ConflictError("A user with this email already exists")

        temp_password = generate_temporary_password()
        user = User(
            email=data.email,
            username=await self._unique_username(data.email),
            full_name=data.full_name,
            job_title=data.job_title,
            role=data.role,
            entity_id=entity_id,
            reporting_manager_id=data.reporting_manager_id,
            hashed_password=hash_password(temp_password),
            must_change_password=True,
            is_active=True,
        )
        await self.users.add(user)
        await self._commit()
        logger.info("user_created id=%s role=%s entity=%s by=%s", user.id, user.role.value, entity_id, self.actor.id)
        return await self.get_user(user.id), temp_password

    # -------------------------------------------------------------- update
    async def update_user(self, user_id: uuid.UUID, data: UserUpdateRequest) -> UserDetailOut:
        user = await self._get_manageable(user_id)
        changes = data.model_dump(exclude_unset=True)
        # These fields can't be cleared with null
        for field in ("full_name", "role", "is_active"):
            if field in changes and changes[field] is None:
                changes.pop(field)

        is_self = user.id == self.actor.id
        if is_self and {"role", "is_active", "entity_id"} & changes.keys():
            raise ForbiddenError("You cannot change your own role, entity or active status")

        new_role: Role = changes.get("role", user.role)
        if "role" in changes:
            ensure_can_assign(self.actor, new_role)

        new_entity_id = user.entity_id
        if "entity_id" in changes:
            if not is_super_admin(self.actor):
                if changes["entity_id"] != user.entity_id:
                    raise ForbiddenError("Only a super admin can move users between entities")
            else:
                new_entity_id = changes["entity_id"]
        if new_entity_id is None and new_role != Role.SUPER_ADMIN:
            raise BadRequestError("entity_id is required for this role")

        entity_changed = new_entity_id != user.entity_id
        if entity_changed:
            if new_entity_id:
                await self._ensure_active_entity(new_entity_id)
            if await self.users.has_direct_reports(user.id):
                raise ConflictError("Reassign this user's direct reports before moving them to another entity")
            if "reporting_manager_id" not in changes:
                changes["reporting_manager_id"] = None  # old manager belongs to the old entity

        if changes.get("reporting_manager_id"):
            await self._validate_manager(changes["reporting_manager_id"], entity_id=new_entity_id, user_id=user.id)

        if entity_changed or new_role != user.role:
            from app.modules.teams.service import detach_user  # teams imports users' models

            await detach_user(self.db, user, entity_id=new_entity_id, role=new_role)

        for field in ("full_name", "job_title", "role", "reporting_manager_id", "is_active"):
            if field in changes:
                setattr(user, field, changes[field])
        user.entity_id = new_entity_id

        if changes.get("is_active") is False:
            await self.tokens.revoke_all_for_user(user.id)  # kick out of every session

        await self._commit()
        logger.info("user_updated id=%s by=%s fields=%s", user.id, self.actor.id, sorted(changes))
        return await self.get_user(user.id)

    async def reset_password(self, user_id: uuid.UUID) -> str:
        user = await self._get_manageable(user_id)
        if user.id == self.actor.id:
            raise BadRequestError("Use change-password to change your own password")
        temp_password = generate_temporary_password()
        user.hashed_password = hash_password(temp_password)
        user.must_change_password = True
        await self.tokens.revoke_all_for_user(user.id)
        await self.db.commit()
        logger.info("user_password_reset id=%s by=%s", user.id, self.actor.id)
        return temp_password

    # ------------------------------------------------------------- helpers
    def _resolve_entity_scope(self, requested: uuid.UUID | None, *, required: bool) -> uuid.UUID | None:
        """Admins are pinned to their own entity; super admins pick any (or none for listing)."""
        scope = scoped_entity_id(self.actor)
        if scope is not None:
            if requested is not None and requested != scope:
                raise ForbiddenError("You can only manage users in your own entity")
            return scope
        if required and requested is None:
            raise BadRequestError("entity_id is required")
        return requested

    async def _ensure_active_entity(self, entity_id: uuid.UUID) -> None:
        entity = await self.entities.get(entity_id)
        if entity is None:
            raise NotFoundError("Entity not found")
        if not entity.is_active:
            raise BadRequestError("Entity is inactive")

    async def _get_manageable(self, user_id: uuid.UUID) -> User:
        user = await self.users.get(user_id)
        if user is None or not can_view_user(self.actor, user):
            raise NotFoundError("User not found")
        if not can_manage_user(self.actor, user):
            raise ForbiddenError("You are not allowed to modify this user")
        return user

    async def _validate_manager(
        self, manager_id: uuid.UUID, *, entity_id: uuid.UUID | None, user_id: uuid.UUID | None
    ) -> None:
        if user_id and manager_id == user_id:
            raise BadRequestError("A user cannot report to themselves")
        manager = await self.users.get(manager_id)
        if manager is None or not can_view_user(self.actor, manager):
            raise NotFoundError("Reporting manager not found")
        if not manager.is_active:
            raise BadRequestError("Reporting manager is inactive")
        if manager.entity_id != entity_id:
            raise BadRequestError("Reporting manager must belong to the same entity")

        if user_id:  # walk up the chain: the user must not already be above the new manager
            current, depth = manager.reporting_manager_id, 0
            while current and depth < MAX_MANAGER_CHAIN_DEPTH:
                if current == user_id:
                    raise BadRequestError("This would create a circular reporting line")
                current, depth = await self.users.manager_of(current), depth + 1

    async def _unique_username(self, email: str) -> str:
        base = re.sub(r"[^a-z0-9_.-]", "", email.split("@", 1)[0].lower())[:40]
        base = base if len(base) >= 3 else f"{base}user"
        if not await self.users.username_taken(base):
            return base
        for _ in range(10):
            candidate = f"{base}{secrets.randbelow(10_000):04d}"
            if not await self.users.username_taken(candidate):
                return candidate
        return f"{base}{secrets.token_hex(4)}"

    async def _commit(self) -> None:
        try:
            await self.db.commit()
        except IntegrityError as exc:  # e.g. concurrent create with the same email
            await self.db.rollback()
            raise ConflictError("A user with this email or username already exists") from exc
