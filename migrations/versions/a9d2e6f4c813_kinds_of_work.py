"""kinds of tech work and hidden title words on profiles

"software" covered QA, SAP, embedded and hardware roles alike, so a full-stack
developer was matched to all of them. Profiles now hold the kinds of work they want
(filled from the resume when left empty) and words to hide.

Revision ID: a9d2e6f4c813
Revises: f1c7a3e9b240
Create Date: 2026-11-21 18:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = 'a9d2e6f4c813'
down_revision: Union[str, Sequence[str], None] = 'f1c7a3e9b240'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('profiles', sa.Column('tracks', postgresql.ARRAY(sa.String()), nullable=False, server_default='{}'))
    op.add_column('profiles', sa.Column('hidden_words', postgresql.ARRAY(sa.String()), nullable=False, server_default='{}'))


def downgrade() -> None:
    op.drop_column('profiles', 'hidden_words')
    op.drop_column('profiles', 'tracks')
