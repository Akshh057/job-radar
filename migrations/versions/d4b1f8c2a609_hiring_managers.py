"""hiring_managers: cached team-lead / hiring-manager contacts verified via SMTP or API

Revision ID: d4b1f8c2a609
Revises: a3d7f1c9e520
Create Date: 2026-12-07 20:58:00

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d4b1f8c2a609"
down_revision: Union[str, Sequence[str], None] = "a3d7f1c9e520"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "hiring_managers",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("company_key", sa.String(120), nullable=False),
        sa.Column("team_key", sa.String(40), nullable=False),
        sa.Column("company", sa.String(200), nullable=False, server_default=""),
        sa.Column("domain", sa.String(200), nullable=False, server_default=""),
        sa.Column("name", sa.String(200), nullable=False, server_default=""),
        sa.Column("title", sa.String(300), nullable=False, server_default=""),
        sa.Column("linkedin_url", sa.String(500), nullable=False, server_default=""),
        sa.Column("email", sa.String(320), nullable=False, server_default=""),
        sa.Column("verify_status", sa.String(20), nullable=False, server_default="none"),
        sa.Column("source", sa.String(40), nullable=False, server_default="none"),
        sa.Column("checked_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("company_key", "team_key", name="uq_hiring_manager_company_team"),
    )
    op.create_index("ix_hiring_managers_company_key", "hiring_managers", ["company_key"])


def downgrade() -> None:
    op.drop_index("ix_hiring_managers_company_key", table_name="hiring_managers")
    op.drop_table("hiring_managers")
