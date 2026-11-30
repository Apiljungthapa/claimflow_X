"""
Role-based access policy for organisation management (entities + users).

    SUPER_ADMIN  - all entities, all users, can assign any role (incl. ADMIN / SUPER_ADMIN)
    ADMIN        - only their own entity; can create/edit EMPLOYEE, MANAGER, FINANCE users
    others       - no access to management endpoints
"""
import uuid

from app.modules.auth.models import Role, User
from app.shared.exceptions import ForbiddenError

ORG_ADMIN_ROLES = (Role.SUPER_ADMIN, Role.ADMIN)

ASSIGNABLE_ROLES: dict[Role, tuple[Role, ...]] = {
    Role.SUPER_ADMIN: (Role.EMPLOYEE, Role.MANAGER, Role.FINANCE, Role.ADMIN, Role.SUPER_ADMIN),
    Role.ADMIN: (Role.EMPLOYEE, Role.MANAGER, Role.FINANCE),
}


def is_super_admin(actor: User) -> bool:
    return actor.role == Role.SUPER_ADMIN


def assignable_roles(actor: User) -> tuple[Role, ...]:
    return ASSIGNABLE_ROLES.get(actor.role, ())


def ensure_can_assign(actor: User, role: Role) -> None:
    if role not in assignable_roles(actor):
        raise ForbiddenError(f"You are not allowed to assign the {role.value} role")


def scoped_entity_id(actor: User) -> uuid.UUID | None:
    """None = no restriction (super admin). Otherwise the only entity the actor may touch."""
    if is_super_admin(actor):
        return None
    if actor.entity_id is None:
        raise ForbiddenError("Your account is not assigned to an entity")
    return actor.entity_id


def can_view_user(actor: User, target: User) -> bool:
    return is_super_admin(actor) or (actor.entity_id is not None and target.entity_id == actor.entity_id)


def can_manage_user(actor: User, target: User) -> bool:
    if is_super_admin(actor):
        return True
    return can_view_user(actor, target) and target.role in assignable_roles(actor)
