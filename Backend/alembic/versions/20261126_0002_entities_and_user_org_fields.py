"""entities table + user org fields (job title, entity, reporting manager)

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-26
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: Union[str, None] = "0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "entities",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(150), nullable=False),
        sa.Column("code", sa.String(20), nullable=True),
        sa.Column("description", sa.String(500), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_entities"),
    )
    op.create_index("ix_entities_code", "entities", ["code"], unique=True)
    op.create_index("uq_entities_name_lower", "entities", [sa.text("lower(name)")], unique=True)

    op.add_column("users", sa.Column("job_title", sa.String(100), nullable=True))
    op.add_column("users", sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column("users", sa.Column("reporting_manager_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column(
        "users",
        sa.Column("must_change_password", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_foreign_key(
        "fk_users_entity_id_entities", "users", "entities", ["entity_id"], ["id"], ondelete="RESTRICT"
    )
    op.create_foreign_key(
        "fk_users_reporting_manager_id_users",
        "users",
        "users",
        ["reporting_manager_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_users_entity_id", "users", ["entity_id"])
    op.create_index("ix_users_reporting_manager_id", "users", ["reporting_manager_id"])


def downgrade() -> None:
    op.drop_index("ix_users_reporting_manager_id", table_name="users")
    op.drop_index("ix_users_entity_id", table_name="users")
    op.drop_constraint("fk_users_reporting_manager_id_users", "users", type_="foreignkey")
    op.drop_constraint("fk_users_entity_id_entities", "users", type_="foreignkey")
    op.drop_column("users", "must_change_password")
    op.drop_column("users", "reporting_manager_id")
    op.drop_column("users", "entity_id")
    op.drop_column("users", "job_title")
    op.drop_table("entities")
