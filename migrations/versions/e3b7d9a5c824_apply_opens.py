"""Company apply links opened on the free plan, to count a few a week.

Revision ID: e3b7d9a5c824
Revises: d2a6c8f4b713
Create Date: 2026-12-22 23:30:00.000000
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e3b7d9a5c824"
down_revision: Union[str, None] = "d2a6c8f4b713"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "apply_opens",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("user_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True),
        sa.Column("visitor", sa.String(32), nullable=False, server_default=""),
        sa.Column("job_id", sa.String(32), sa.ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_apply_opens_user", "apply_opens", ["user_id", "created_at"])
    op.create_index("ix_apply_opens_visitor", "apply_opens", ["visitor", "created_at"])
    op.create_index("ix_apply_opens_job_id", "apply_opens", ["job_id"])


def downgrade() -> None:
    op.drop_table("apply_opens")
