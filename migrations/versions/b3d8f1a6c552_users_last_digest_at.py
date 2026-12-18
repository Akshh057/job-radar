"""users.last_digest_at for the free plan's daily digest of matches

Revision ID: b3d8f1a6c552
Revises: a7c9e2f4b810
Create Date: 2026-12-18 20:00:00

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b3d8f1a6c552"
down_revision: Union[str, Sequence[str], None] = "a7c9e2f4b810"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("last_digest_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "last_digest_at")
