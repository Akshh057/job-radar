"""work out kinds of work again with the stricter rule

The first rule read "testing" in a skills list as QA work. Nobody has picked kinds
by hand yet (the setting shipped minutes before this), so clear them all; they're
worked out again from each resume on the next match.

Revision ID: b3f8d1a6e520
Revises: a9d2e6f4c813
Create Date: 2026-11-21 18:30:00

"""
from typing import Sequence, Union

from alembic import op


revision: str = 'b3f8d1a6e520'
down_revision: Union[str, Sequence[str], None] = 'a9d2e6f4c813'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("UPDATE profiles SET tracks = '{}'")


def downgrade() -> None:
    pass
