"""regional pricing: record user country and monotonic Gmail send count, USD payments default

Revision ID: c7e2b9a4d108
Revises: a3d7f1c9e520
Create Date: 2026-12-07 20:25:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c7e2b9a4d108"
down_revision: Union[str, Sequence[str], None] = "a3d7f1c9e520"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("users", sa.Column("country", sa.String(2), nullable=False, server_default=""))
    op.add_column("users", sa.Column("sends_used", sa.Integer(), nullable=False, server_default="0"))
    op.execute(
        "UPDATE users u SET sends_used = COALESCE(a.n, 0) "
        "FROM (SELECT user_id, COUNT(*) AS n FROM applications WHERE gmail_message_id <> '' GROUP BY user_id) a "
        "WHERE u.id = a.user_id"
    )
    op.alter_column("payments", "currency", server_default="USD")


def downgrade() -> None:
    op.alter_column("payments", "currency", server_default="INR")
    op.drop_column("users", "sends_used")
    op.drop_column("users", "country")
