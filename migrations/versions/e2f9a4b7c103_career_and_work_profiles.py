"""add career_profile to profiles and work_profile to jobs for holistic resume matching

Splits the coarse 'web' track into frontend / backend / fullstack and stores structured
career work, domains, and core vs secondary skills extracted from each resume and job.

Revision ID: e2f9a4b7c103
Revises: c4b8e2d6a915
Create Date: 2026-11-25 16:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "e2f9a4b7c103"
down_revision: Union[str, Sequence[str], None] = "c4b8e2d6a915"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "profiles",
        sa.Column("career_profile", postgresql.JSONB(), nullable=False, server_default="{}"),
    )
    op.add_column(
        "jobs",
        sa.Column("work_profile", postgresql.JSONB(), nullable=False, server_default="{}"),
    )
    # Profiles that only held the old lumped 'web' track are cleared so the next match
    # re-infers frontend vs backend vs fullstack directly from their resume work history.
    op.execute("UPDATE profiles SET tracks = '{}' WHERE tracks = ARRAY['web']::varchar[]")


def downgrade() -> None:
    op.drop_column("jobs", "work_profile")
    op.drop_column("profiles", "career_profile")
