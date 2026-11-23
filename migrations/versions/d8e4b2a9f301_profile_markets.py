"""add markets array to profiles for multi-market matching

Revision ID: d8e4b2a9f301
Revises: c5e2a8f7d104
Create Date: 2026-11-24 01:44:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "d8e4b2a9f301"
down_revision: Union[str, Sequence[str], None] = "c5e2a8f7d104"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "profiles",
        sa.Column("markets", postgresql.ARRAY(sa.String()), nullable=False, server_default="{}"),
    )


def downgrade() -> None:
    op.drop_column("profiles", "markets")
