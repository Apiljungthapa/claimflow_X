"""teams and team members

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-02 00:00:00
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0010'
down_revision: Union[str, None] = '0009'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'teams',
        sa.Column('entity_id', sa.UUID(), nullable=False),
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('lead_id', sa.UUID(), nullable=True),
        sa.Column('cost_center', sa.String(length=30), nullable=True),
        sa.Column('is_active', sa.Boolean(), nullable=False),
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['entity_id'], ['entities.id'], name=op.f('fk_teams_entity_id_entities'), ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['lead_id'], ['users.id'], name=op.f('fk_teams_lead_id_users'), ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_teams')),
    )
    op.create_index(op.f('ix_teams_entity_id'), 'teams', ['entity_id'], unique=False)
    op.create_index(op.f('ix_teams_lead_id'), 'teams', ['lead_id'], unique=False)
    op.create_index('uq_teams_entity_name_lower', 'teams', ['entity_id', sa.text('lower(name)')], unique=True)

    op.create_table(
        'team_members',
        sa.Column('team_id', sa.UUID(), nullable=False),
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('joined_on', sa.Date(), server_default=sa.text('CURRENT_DATE'), nullable=False),
        sa.Column('left_on', sa.Date(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('id', sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(['team_id'], ['teams.id'], name=op.f('fk_team_members_team_id_teams'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_team_members_user_id_users'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_team_members')),
    )
    op.create_index(op.f('ix_team_members_team_id'), 'team_members', ['team_id'], unique=False)
    op.create_index(op.f('ix_team_members_user_id'), 'team_members', ['user_id'], unique=False)
    op.create_index('uq_team_members_current', 'team_members', ['team_id', 'user_id'], unique=True,
                    postgresql_where=sa.text('left_on IS NULL'))


def downgrade() -> None:
    op.drop_index('uq_team_members_current', table_name='team_members', postgresql_where=sa.text('left_on IS NULL'))
    op.drop_index(op.f('ix_team_members_user_id'), table_name='team_members')
    op.drop_index(op.f('ix_team_members_team_id'), table_name='team_members')
    op.drop_table('team_members')
    op.drop_index('uq_teams_entity_name_lower', table_name='teams')
    op.drop_index(op.f('ix_teams_lead_id'), table_name='teams')
    op.drop_index(op.f('ix_teams_entity_id'), table_name='teams')
    op.drop_table('teams')
