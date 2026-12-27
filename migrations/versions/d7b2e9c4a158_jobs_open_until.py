"""Until when a job is known to be open, from its feed or the employer's own page.

Revision ID: d7b2e9c4a158
Revises: c3f8a1d5e926
Create Date: 2026-12-27 19:00:00.000000
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d7b2e9c4a158"
down_revision: Union[str, None] = "c3f8a1d5e926"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("open_until", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_jobs_open_until", "jobs", ["open_until"])


def downgrade() -> None:
    op.drop_index("ix_jobs_open_until", table_name="jobs")
    op.drop_column("jobs", "open_until")
