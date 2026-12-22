"""Email job alerts anyone can ask for: which page, confirmed when, last sent when.

Revision ID: d2a6c8f4b713
Revises: c9f5b3e1a704
Create Date: 2026-12-22 22:00:00.000000
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d2a6c8f4b713"
down_revision: Union[str, None] = "c9f5b3e1a704"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    for col in ("confirm_sent_at", "confirmed_at", "stopped_at", "last_sent_at"):
        op.add_column("alert_subscriptions", sa.Column(col, TS, nullable=True))
    op.add_column("alert_subscriptions", sa.Column("country", sa.String(8), nullable=False, server_default=""))
    op.add_column("alert_subscriptions", sa.Column("ref_source", sa.String(100), nullable=False, server_default=""))
    # Harvey (the legal AI company) was given a department store's logo: look it up again.
    op.execute("UPDATE company_logos SET image = NULL, mime = '', domain = '', checked_at = NULL "
               "WHERE company_key = 'harvey' AND domain LIKE 'harveyn%'")


def downgrade() -> None:
    for col in ("ref_source", "country", "last_sent_at", "stopped_at", "confirmed_at", "confirm_sent_at"):
        op.drop_column("alert_subscriptions", col)
