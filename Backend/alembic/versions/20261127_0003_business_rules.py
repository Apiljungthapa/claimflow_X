"""business_rules table (per-entity submission & approval rules)

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-27
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: Union[str, None] = "0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "business_rules",
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("claim_within_days", sa.Integer(), nullable=True),
        sa.Column("block_future_dates", sa.Boolean(), nullable=False),
        sa.Column("allow_partial_approval", sa.Boolean(), nullable=False),
        sa.Column("require_comment_for_partial_revision_reject", sa.Boolean(), nullable=False),
        sa.Column("updated_by_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "claim_within_days IS NULL OR claim_within_days > 0",
            name="ck_business_rules_claim_within_days_positive",
        ),
        sa.ForeignKeyConstraint(
            ["entity_id"], ["entities.id"], name="fk_business_rules_entity_id_entities", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["updated_by_id"], ["users.id"], name="fk_business_rules_updated_by_id_users", ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("entity_id", name="pk_business_rules"),
    )


def downgrade() -> None:
    op.drop_table("business_rules")
