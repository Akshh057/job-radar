"""Email sign-in codes.

Revision ID: e5b2c8d1f7a3
Revises: d1e7a9c4b2f0
Create Date: 2026-12-21 14:30:00.000000
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e5b2c8d1f7a3"
down_revision: Union[str, None] = "d1e7a9c4b2f0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "login_codes",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_login_codes_email", "login_codes", ["email"])


def downgrade() -> None:
    op.drop_index("ix_login_codes_email", table_name="login_codes")
    op.drop_table("login_codes")
