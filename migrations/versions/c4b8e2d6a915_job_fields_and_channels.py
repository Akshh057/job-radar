"""job fields (tech / other), per-channel posting, profile field choice

jobs.field holds sonar.fields' answer ('tech' | 'other'); '' until the scheduler fills it.
jobs.posted_channels records which Telegram channels a job went to, so each job is posted
at most once per channel. Jobs already posted went to the one channel there was, which
is now the tech channel. profiles.job_field is the person's pick: '' any, tech, other.

Revision ID: c4b8e2d6a915
Revises: a3d9c5e1f720
Create Date: 2026-12-07 12:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = 'c4b8e2d6a915'
down_revision: Union[str, Sequence[str], None] = 'a3d9c5e1f720'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("field", sa.String(10), nullable=False, server_default=""))
    op.add_column("jobs", sa.Column("posted_channels", postgresql.ARRAY(sa.String()), nullable=False,
                                    server_default="{}"))
    op.create_index("ix_jobs_field", "jobs", ["field"])
    op.add_column("profiles", sa.Column("job_field", sa.String(10), nullable=False, server_default=""))
    op.get_bind().execute(sa.text("UPDATE jobs SET posted_channels = '{tech}' WHERE posted_to_channel"))


def downgrade() -> None:
    op.drop_column("profiles", "job_field")
    op.drop_index("ix_jobs_field", table_name="jobs")
    op.drop_column("jobs", "posted_channels")
    op.drop_column("jobs", "field")
