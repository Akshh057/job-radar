"""job dedupe key and rate limit counters

Revision ID: b81e4d2c7a90
Revises: 9a3c5e7f1b20
Create Date: 2026-11-18 18:30:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b81e4d2c7a90'
down_revision: Union[str, Sequence[str], None] = '9a3c5e7f1b20'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('jobs', sa.Column('dedupe_key', sa.String(length=300), nullable=False, server_default=''))
    op.create_index('ix_jobs_dedupe', 'jobs', ['dedupe_key', 'posted_at'])
    op.create_table(
        'rate_limits',
        sa.Column('key', sa.String(length=200), nullable=False),
        sa.Column('window_start', sa.DateTime(timezone=True), nullable=False),
        sa.Column('count', sa.Integer(), nullable=False, server_default='0'),
        sa.PrimaryKeyConstraint('key', 'window_start'),
    )
    # Backfill keys for existing jobs, using the same normaliser the app uses.
    from sonar.ingest import dedupe_key
    conn = op.get_bind()
    rows = conn.execute(sa.text("SELECT id, company, title FROM jobs")).fetchall()
    for id_, company, title in rows:
        conn.execute(sa.text("UPDATE jobs SET dedupe_key = :k WHERE id = :i"),
                     {"k": dedupe_key(company, title), "i": id_})


def downgrade() -> None:
    op.drop_table('rate_limits')
    op.drop_index('ix_jobs_dedupe', table_name='jobs')
    op.drop_column('jobs', 'dedupe_key')
