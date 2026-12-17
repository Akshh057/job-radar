"""Add composite index on jobs(role_category, posted_at DESC) for job detail similar-roles query

Revision ID: f2a8c4e1b907
Revises: e9c4a1b7d320
Create Date: 2026-12-17 12:30:00

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f2a8c4e1b907"
down_revision: Union[str, Sequence[str], None] = "e9c4a1b7d320"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_jobs_role_posted",
        "jobs",
        ["role_category", sa.text("posted_at DESC")],
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_index("ix_jobs_role_posted", table_name="jobs", if_exists=True)
