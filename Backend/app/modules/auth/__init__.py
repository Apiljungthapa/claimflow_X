"""
Auth module — public interface.
Other modules must import from here only, e.g.:
    from app.modules.auth import CurrentUser, Role, require_roles
"""

from app.modules.auth.dependencies import CurrentUser, get_current_user, require_roles
from app.modules.auth.models import Role, User
from app.modules.auth.router import router

__all__ = ["router", "CurrentUser", "get_current_user", "require_roles", "Role", "User"]
