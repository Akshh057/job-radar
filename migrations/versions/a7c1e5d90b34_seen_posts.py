"""Remembers every social post we have found, so each is read once.

Revision ID: a7c1e5d90b34
Revises: f2b8d4e7a015
Create Date: 2026-12-31 12:45:00.000000
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a7c1e5d90b34"
down_revision: Union[str, None] = "f2b8d4e7a015"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "seen_posts",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("source", sa.String(20), nullable=False),
        sa.Column("waiting", sa.Boolean(), nullable=False),
        sa.Column("raw", postgresql.JSONB(), nullable=True),
        sa.Column("tries", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_seen_posts_waiting", "seen_posts", ["waiting"])
    op.create_index("ix_seen_posts_seen_at", "seen_posts", ["seen_at"])


def downgrade() -> None:
    op.drop_table("seen_posts")
