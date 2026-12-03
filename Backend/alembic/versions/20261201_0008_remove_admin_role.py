"""remove ADMIN role (roles are now SUPER_ADMIN, MANAGER, FINANCE, EMPLOYEE)

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-01 00:00:00
"""
from typing import Sequence, Union

from alembic import op

revision: str = '0008'
down_revision: Union[str, None] = '0007'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Former entity admins become super admins so they keep access to management screens.
    op.execute("UPDATE users SET role = 'SUPER_ADMIN' WHERE role = 'ADMIN'")


def downgrade() -> None:
    # Which super admins used to be ADMIN is not recorded, so nothing is reverted.
    pass
