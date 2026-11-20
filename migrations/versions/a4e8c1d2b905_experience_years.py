"""profile experience years; companies see a profile only after opting in

HiringSonar is for every job seeker, so matching needs each person's years of work.
New profiles are hidden from companies until the person ticks the box.

Revision ID: a4e8c1d2b905
Revises: f7c2b9d4e611
Create Date: 2026-11-20 23:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'a4e8c1d2b905'
down_revision: Union[str, Sequence[str], None] = 'f7c2b9d4e611'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('profiles', sa.Column('experience_years', sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column('profiles', 'experience_years')
