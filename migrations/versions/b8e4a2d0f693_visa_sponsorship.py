"""Visa sponsorship: what a job says, and whether a person needs it.

Revision ID: b8e4a2d0f693
Revises: a7d3f1c9e582
Create Date: 2026-12-22 16:00:00.000000
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b8e4a2d0f693"
down_revision: Union[str, None] = "a7d3f1c9e582"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("visa", sa.String(length=3), nullable=False, server_default=""))
    op.add_column("profiles", sa.Column("needs_visa", sa.Boolean(), nullable=False, server_default="false"))


def downgrade() -> None:
    op.drop_column("profiles", "needs_visa")
    op.drop_column("jobs", "visa")
