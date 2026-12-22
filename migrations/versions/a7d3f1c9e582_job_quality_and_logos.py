"""Job quality (rank, experience, repeats) and company logos.

Revision ID: a7d3f1c9e582
Revises: e5b2c8d1f7a3
Create Date: 2026-12-22 14:00:00.000000
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a7d3f1c9e582"
down_revision: Union[str, None] = "e5b2c8d1f7a3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Defaults are constants, so Postgres adds these without rewriting the table.
    op.add_column("jobs", sa.Column("rank", sa.SmallInteger(), nullable=False, server_default="2"))
    op.add_column("jobs", sa.Column("exp_years", sa.SmallInteger(), nullable=True))
    op.add_column("jobs", sa.Column("group_key", sa.String(length=300), nullable=False, server_default=""))
    op.add_column("jobs", sa.Column("is_repeat", sa.Boolean(), nullable=False, server_default="false"))
    op.add_column("jobs", sa.Column("quality_v", sa.SmallInteger(), nullable=False, server_default="0"))
    op.create_index("ix_jobs_group_key", "jobs", ["group_key"])
    op.create_index("ix_jobs_quality_v", "jobs", ["quality_v"])
    op.create_table(
        "company_logos",
        sa.Column("company_key", sa.String(length=120), primary_key=True),
        sa.Column("company", sa.String(length=200), nullable=False, server_default=""),
        sa.Column("source_url", sa.String(length=1000), nullable=False, server_default=""),
        sa.Column("domain", sa.String(length=200), nullable=False, server_default=""),
        sa.Column("image", sa.LargeBinary(), nullable=True),
        sa.Column("mime", sa.String(length=40), nullable=False, server_default=""),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("company_logos")
    op.drop_index("ix_jobs_quality_v", table_name="jobs")
    op.drop_index("ix_jobs_group_key", table_name="jobs")
    for c in ("quality_v", "is_repeat", "group_key", "exp_years", "rank"):
        op.drop_column("jobs", c)
