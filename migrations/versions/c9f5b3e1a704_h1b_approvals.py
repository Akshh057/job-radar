"""How many H-1B petitions the company got approved last year.

Revision ID: c9f5b3e1a704
Revises: b8e4a2d0f693
Create Date: 2026-12-22 19:00:00.000000
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c9f5b3e1a704"
down_revision: Union[str, None] = "b8e4a2d0f693"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("h1b", sa.Integer(), nullable=False, server_default="0"))


def downgrade() -> None:
    op.drop_column("jobs", "h1b")
