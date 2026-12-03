"""claim numbers (XP-1001...) and claim activity log

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-01 00:00:01
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0009'
down_revision: Union[str, None] = '0008'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # --- claim numbers: existing claims are numbered in submission order
    op.execute("CREATE SEQUENCE expense_claim_no_seq START WITH 1001")
    op.add_column('expense_claims', sa.Column('claim_no', sa.Integer(), nullable=True))
    op.execute(
        "UPDATE expense_claims c SET claim_no = n.no FROM ("
        " SELECT id, nextval('expense_claim_no_seq') AS no FROM ("
        "  SELECT id FROM expense_claims ORDER BY submitted_at, created_at, id) ordered"
        ") n WHERE c.id = n.id"
    )
    op.alter_column('expense_claims', 'claim_no', nullable=False,
                    server_default=sa.text("nextval('expense_claim_no_seq')"))
    op.execute("ALTER SEQUENCE expense_claim_no_seq OWNED BY expense_claims.claim_no")
    op.create_unique_constraint(op.f('uq_expense_claims_claim_no'), 'expense_claims', ['claim_no'])

    # --- activity log
    op.create_table(
        'claim_activities',
        sa.Column('claim_id', sa.UUID(), nullable=False),
        sa.Column('actor_id', sa.UUID(), nullable=True),
        sa.Column('action', sa.Enum('SUBMITTED', 'RESUBMITTED', 'APPROVED', 'PARTIALLY_APPROVED', 'REVISION_REQUESTED',
                                    'REJECTED', 'FINANCE_VERIFIED', 'POSTED_TO_TIGG', 'PAID',
                                    name='claim_action', native_enum=False, length=30), nullable=False),
        sa.Column('note', sa.String(length=1000), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('id', sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(['actor_id'], ['users.id'], name=op.f('fk_claim_activities_actor_id_users'), ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['claim_id'], ['expense_claims.id'], name=op.f('fk_claim_activities_claim_id_expense_claims'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_claim_activities')),
    )
    op.create_index(op.f('ix_claim_activities_claim_id'), 'claim_activities', ['claim_id'], unique=False)
    op.create_index(op.f('ix_claim_activities_actor_id'), 'claim_activities', ['actor_id'], unique=False)
    op.create_index(op.f('ix_claim_activities_created_at'), 'claim_activities', ['created_at'], unique=False)
    # every existing claim was at least submitted
    op.execute(
        "INSERT INTO claim_activities (id, claim_id, actor_id, action, created_at) "
        "SELECT gen_random_uuid(), id, claimant_id, 'SUBMITTED', submitted_at FROM expense_claims"
    )


def downgrade() -> None:
    op.drop_index(op.f('ix_claim_activities_created_at'), table_name='claim_activities')
    op.drop_index(op.f('ix_claim_activities_actor_id'), table_name='claim_activities')
    op.drop_index(op.f('ix_claim_activities_claim_id'), table_name='claim_activities')
    op.drop_table('claim_activities')
    op.drop_constraint(op.f('uq_expense_claims_claim_no'), 'expense_claims', type_='unique')
    op.drop_column('expense_claims', 'claim_no')
    op.execute("DROP SEQUENCE IF EXISTS expense_claim_no_seq")
