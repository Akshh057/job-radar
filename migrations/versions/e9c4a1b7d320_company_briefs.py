"""company_briefs: cached, source-grounded company funding, YC batch, product & ATS board context

Revision ID: e9c4a1b7d320
Revises: d4b1f8c2a609
Create Date: 2026-12-09 01:00:00

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e9c4a1b7d320"
down_revision: Union[str, Sequence[str], None] = "d4b1f8c2a609"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "company_briefs",
        sa.Column("company_key", sa.String(120), primary_key=True),
        sa.Column("company", sa.String(200), nullable=False, server_default=""),
        sa.Column("website", sa.String(500), nullable=False, server_default=""),
        sa.Column("product", sa.String(500), nullable=False, server_default=""),
        sa.Column("yc_batch", sa.String(30), nullable=False, server_default=""),
        sa.Column("funding_stage", sa.String(60), nullable=False, server_default=""),
        sa.Column("funding_amount", sa.String(60), nullable=False, server_default=""),
        sa.Column("funding_date", sa.String(40), nullable=False, server_default=""),
        sa.Column("investors", postgresql.ARRAY(sa.String()), nullable=False, server_default="{}"),
        sa.Column("tech_stack", postgresql.ARRAY(sa.String()), nullable=False, server_default="{}"),
        sa.Column("source_url", sa.String(1000), nullable=False, server_default=""),
        sa.Column("source_urls", postgresql.ARRAY(sa.String()), nullable=False, server_default="{}"),
        sa.Column("ats_board", sa.String(200), nullable=False, server_default=""),
        sa.Column("is_recently_funded", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("checked_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_company_briefs_is_recently_funded", "company_briefs", ["is_recently_funded"])
    op.create_index(
        "ix_jobs_direct_email_posted",
        "jobs",
        [sa.text("posted_at DESC")],
        postgresql_where=sa.text("direct_email <> ''"),
    )


def downgrade() -> None:
    op.drop_index("ix_jobs_direct_email_posted", table_name="jobs")
    op.drop_index("ix_company_briefs_is_recently_funded", table_name="company_briefs")
    op.drop_table("company_briefs")
