"""mark applications that auto-apply sent, so people can see what went out for them

Revision ID: a3d7f1c9e520
Revises: e2f9a4b7c103
Create Date: 2026-12-07 15:40:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a3d7f1c9e520"
down_revision: Union[str, Sequence[str], None] = "e2f9a4b7c103"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("auto", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("applications", "auto")
