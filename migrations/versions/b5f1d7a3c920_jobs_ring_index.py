"""Finds the next open job of the same market and role by id, for the links at the foot of every job page.

Built without blocking writes: the loaders and the site keep working meanwhile.

Revision ID: b5f1d7a3c920
Revises: a4e7c1d8b562
"""

from alembic import op

revision = "b5f1d7a3c920"
down_revision = "a4e7c1d8b562"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS ix_jobs_ring")  # a build cut short leaves an unusable one
        op.execute("CREATE INDEX CONCURRENTLY ix_jobs_ring ON jobs (market, role_category, id) WHERE rank > 0 AND NOT is_repeat")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_jobs_ring")
