"""When someone was told, once, that their account opens a contact free.

Revision ID: b9e2f6d17a48
Revises: a7d4e1c93b56
Create Date: 2026-12-23 02:00:00.000000
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b9e2f6d17a48"
down_revision: Union[str, None] = "a7d4e1c93b56"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("users", sa.Column("free_contact_email_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "free_contact_email_at")
