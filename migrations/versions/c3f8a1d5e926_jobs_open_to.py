"""Which countries a remote job is open to.

Revision ID: c3f8a1d5e926
Revises: b9e2f6d17a48
Create Date: 2026-12-27 17:00:00.000000
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c3f8a1d5e926"
down_revision: Union[str, None] = "b9e2f6d17a48"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("open_to", sa.ARRAY(sa.String()), nullable=False, server_default="{}"))
    op.create_index("ix_jobs_open_to", "jobs", ["open_to"], postgresql_using="gin")


def downgrade() -> None:
    op.drop_index("ix_jobs_open_to", table_name="jobs")
    op.drop_column("jobs", "open_to")
