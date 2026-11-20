"""re-read resumes that have no years of experience

experience_years was added on 20 Nov; resumes uploaded before that were never read
for it, so matching treated those people as freshers. Queue a resume read for each
(it fills the years, then matching runs again and drops entry-level roles).

Revision ID: f1c7a3e9b240
Revises: e8a4c2b7d913
Create Date: 2026-11-21 16:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'f1c7a3e9b240'
down_revision: Union[str, Sequence[str], None] = 'e8a4c2b7d913'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.get_bind().execute(sa.text("""
        INSERT INTO tasks (kind, payload, status, run_at, attempts, max_attempts, last_error, dedupe_key, created_at)
        SELECT 'parse_resume', jsonb_build_object('user_id', user_id), 'queued', now(), 0, 5, '',
               'parse_resume:' || user_id, now()
        FROM profiles WHERE experience_years IS NULL AND resume_text <> ''
        ON CONFLICT DO NOTHING
    """))


def downgrade() -> None:
    pass
