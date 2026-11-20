"""follow-ups wait for the person's OK; store our own Message-ID

Gmail is now send-only (no gmail.metadata), so we can't see replies or read the
first message's Message-ID. We set the header ourselves and ask before each follow-up.

Revision ID: d6b3f9a1c247
Revises: a4e8c1d2b905
Create Date: 2026-11-21 12:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'd6b3f9a1c247'
down_revision: Union[str, Sequence[str], None] = 'a4e8c1d2b905'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('applications', sa.Column('rfc_message_id', sa.String(length=300), nullable=False, server_default=''))
    op.add_column('applications', sa.Column('followup_asked_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('applications', 'followup_asked_at')
    op.drop_column('applications', 'rfc_message_id')
