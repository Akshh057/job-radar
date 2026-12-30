"""Finds jobs by the words in their title, for the job title pages (US jobs: 5 seconds without it, 0.2 with it).

Revision ID: f2b8d4e7a015
Revises: e6a3c9b1f472
Create Date: 2026-12-30 17:00:00.000000
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "f2b8d4e7a015"
down_revision: Union[str, None] = "e6a3c9b1f472"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    with op.get_context().autocommit_block():  # jobs keep arriving while it is built
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS ix_jobs_title_words")  # a build cut short leaves an unusable one
        op.execute("CREATE INDEX CONCURRENTLY ix_jobs_title_words ON jobs USING gin (title gin_trgm_ops)")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS ix_jobs_title_words")
