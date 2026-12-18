"""Add expression index on company slug + posted_at DESC for /hiring/{company_slug}

Revision ID: a7c9e2f4b810
Revises: f2a8c4e1b907
Create Date: 2026-12-18 14:30:00

"""
from typing import Sequence, Union

from alembic import op

revision: str = "a7c9e2f4b810"
down_revision: Union[str, Sequence[str], None] = "f2a8c4e1b907"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_jobs_company_slug ON jobs "
        "(trim(regexp_replace(lower(company), '[^a-z0-9]+', '-', 'g'), '-'), posted_at DESC)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_jobs_company_slug")
