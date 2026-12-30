"""When someone bought Starter, the plan paid for once.

Revision ID: e6a3c9b1f472
Revises: b5f1d7a3c920
Create Date: 2026-12-30 16:00:00.000000
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e6a3c9b1f472"
down_revision: Union[str, None] = "b5f1d7a3c920"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("users", sa.Column("starter_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "starter_at")
