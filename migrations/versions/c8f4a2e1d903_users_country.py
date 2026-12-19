"""Store CF-IPCountry ISO code on users for US/India/global analytics.

Revision ID: c8f4a2e1d903
Revises: b3d8f1a6c552
Create Date: 2026-12-20 04:00:00.000000
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c8f4a2e1d903"
down_revision: Union[str, None] = "b3d8f1a6c552"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("users", sa.Column("country", sa.String(length=8), nullable=False, server_default=""))


def downgrade() -> None:
    op.drop_column("users", "country")
