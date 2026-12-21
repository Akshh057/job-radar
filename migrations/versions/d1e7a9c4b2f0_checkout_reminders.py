"""Checkout reminder emails: when one was sent, and who opted out.

Revision ID: d1e7a9c4b2f0
Revises: c8f4a2e1d903
Create Date: 2026-12-21 06:00:00.000000
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d1e7a9c4b2f0"
down_revision: Union[str, None] = "c8f4a2e1d903"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("payments", sa.Column("reminded_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("email_opt_out", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("users", "email_opt_out")
    op.drop_column("payments", "reminded_at")
