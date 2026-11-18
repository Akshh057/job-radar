"""resume files stored in postgres

Revision ID: 9a3c5e7f1b20
Revises: 7d1e0a2b9c41
Create Date: 2026-11-18 15:30:00

Moves any resumes still on local disk into the new table, so web and worker processes
on separate hosts can all read them.
"""
import os
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '9a3c5e7f1b20'
down_revision: Union[str, Sequence[str], None] = '7d1e0a2b9c41'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'resume_files',
        sa.Column('user_id', sa.BigInteger(), sa.ForeignKey('users.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('data', sa.LargeBinary(), nullable=False),
        sa.Column('uploaded_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    conn = op.get_bind()
    rows = conn.execute(sa.text("SELECT user_id, resume_path FROM profiles WHERE resume_path <> '' AND resume_path NOT LIKE 'db:%'")).all()
    for user_id, path in rows:
        if not os.path.exists(path):
            continue
        with open(path, 'rb') as f:
            data = f.read()
        conn.execute(sa.text("INSERT INTO resume_files (user_id, data) VALUES (:u, :d) ON CONFLICT (user_id) DO NOTHING"),
                     {"u": user_id, "d": data})
        conn.execute(sa.text("UPDATE profiles SET resume_path = :p WHERE user_id = :u"), {"p": f"db:{user_id}", "u": user_id})


def downgrade() -> None:
    op.drop_table('resume_files')
