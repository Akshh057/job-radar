"""Hidden-job contacts opened free, one per account.

Revision ID: a7d4e1c93b56
Revises: e3b7d9a5c824
Create Date: 2026-12-23 01:30:00.000000
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a7d4e1c93b56"
down_revision: Union[str, None] = "e3b7d9a5c824"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "contact_opens",
        sa.Column("user_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("job_id", sa.String(32), sa.ForeignKey("jobs.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_contact_opens_job_id", "contact_opens", ["job_id"])


def downgrade() -> None:
    op.drop_table("contact_opens")
