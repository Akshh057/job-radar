"""invite a friend, and company lead outreach

Revision ID: e5d1a7c3b812
Revises: b81e4d2c7a90
Create Date: 2026-11-19 12:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'e5d1a7c3b812'
down_revision: Union[str, Sequence[str], None] = 'b81e4d2c7a90'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('users', sa.Column('invite_code', sa.String(length=16), nullable=True))
    op.create_unique_constraint('uq_users_invite_code', 'users', ['invite_code'])
    op.add_column('users', sa.Column('invited_by_id', sa.BigInteger(), nullable=True))
    op.create_foreign_key('fk_users_invited_by', 'users', 'users', ['invited_by_id'], ['id'], ondelete='SET NULL')
    op.create_index('ix_users_invited_by_id', 'users', ['invited_by_id'])
    op.add_column('users', sa.Column('invite_rewarded', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column('users', sa.Column('bonus_applies', sa.Integer(), nullable=False, server_default='0'))
    op.create_table(
        'lead_outreach',
        sa.Column('company_key', sa.String(length=200), nullable=False),
        sa.Column('company', sa.String(length=200), nullable=False, server_default=''),
        sa.Column('job_id', sa.String(length=32), sa.ForeignKey('jobs.id', ondelete='SET NULL'), nullable=True),
        sa.Column('status', sa.String(length=20), nullable=False, server_default='contacted'),
        sa.Column('by_user_id', sa.BigInteger(), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint('company_key'),
    )


def downgrade() -> None:
    op.drop_table('lead_outreach')
    op.drop_column('users', 'bonus_applies')
    op.drop_column('users', 'invite_rewarded')
    op.drop_index('ix_users_invited_by_id', table_name='users')
    op.drop_constraint('fk_users_invited_by', 'users', type_='foreignkey')
    op.drop_column('users', 'invited_by_id')
    op.drop_constraint('uq_users_invite_code', 'users', type_='unique')
    op.drop_column('users', 'invite_code')
