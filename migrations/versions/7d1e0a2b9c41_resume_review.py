"""resume review on profiles

Revision ID: 7d1e0a2b9c41
Revises: 575ad351f311
Create Date: 2026-11-18 14:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = '7d1e0a2b9c41'
down_revision: Union[str, Sequence[str], None] = '575ad351f311'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('profiles', sa.Column('resume_review', postgresql.JSONB(astext_type=sa.Text()),
                                        nullable=False, server_default=sa.text("'{}'::jsonb")))
    op.add_column('profiles', sa.Column('resume_reviewed_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('profiles', 'resume_reviewed_at')
    op.drop_column('profiles', 'resume_review')
