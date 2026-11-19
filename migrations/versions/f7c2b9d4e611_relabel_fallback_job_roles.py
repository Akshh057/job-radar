"""relabel roles of jobs saved without Gemini

The no-AI fallback used to label every LinkedIn post "software", so sales, HR and
finance posts showed up for students who picked software. Relabel those rows from
their titles, and drop open matches made from the wrong label (new matching runs
when the student next opens their matches).

The keyword list is a frozen copy of sonar.ingest._ROLE_WORDS as of this change, so
this migration gives the same result even if that list changes later.

Revision ID: f7c2b9d4e611
Revises: e5d1a7c3b812
Create Date: 2026-11-20 21:00:00

"""
import re
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'f7c2b9d4e611'
down_revision: Union[str, Sequence[str], None] = 'e5d1a7c3b812'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ROLE_WORDS = [
    ("hr", r"\b(hr|human resources?|talent acquisition|recruit(er|ers|ment|ing)?|people ops)\b|hrintern|hrexecutive"),
    ("sales", r"\b(sales|business ?development|bde|bdm|account executive|inside sales|pre-?sales)\b|businessdevelopment"),
    ("finance", r"\b(finance|financial|accounting|accountant|audit|auditor|tax|treasury|investment banking)\b"),
    ("marketing", r"\b(marketing|brand|seo|social media|performance marketing)\b|digitalmarketing"),
    ("operations", r"\b(operations|supply ?chain|logistics|procurement)\b|supplychain"),
    ("content", r"\b(content|writer|editor|copywriter|copy ?writing)\b"),
    ("consulting", r"\b(consultant|consulting|strategy)\b"),
    ("design", r"\b(ui|ux|ui/ux|product designer|graphic designer|designer|visual design)\b"),
    ("product", r"\b(product manager|product management|apm|product analyst)\b"),
    ("data", r"\b(data|analyst|analytics|machine learning|business intelligence|bi)\b"),
    ("software", r"\b(software|developer|sde|backend|back-end|frontend|front-end|full ?stack|devops|qa|"
                 r"programmer|web developer|android|ios|engineer|engineering|java|python)\b"),
    ("growth", r"\bgrowth\b"),
]


def _guess(text: str) -> str:
    low = (text or "").lower()
    return next((r for r, rx in _ROLE_WORDS if re.search(rx, low)), "")


def upgrade() -> None:
    conn = op.get_bind()
    rows = conn.execute(sa.text(
        "SELECT id, title, raw_text, role_category FROM jobs WHERE ai_extracted = false AND is_hidden = true"
    )).all()
    changed = []
    for jid, title, raw_text, old in rows:
        new = _guess(title) or _guess((raw_text or "")[:600]) or "other"
        if new != old:
            conn.execute(sa.text("UPDATE jobs SET role_category = :r WHERE id = :id"), {"r": new, "id": jid})
            changed.append(jid)
    if changed:
        conn.execute(sa.text(
            "DELETE FROM matches WHERE job_id = ANY(:ids) AND status IN ('new', 'notified')"
        ), {"ids": changed})


def downgrade() -> None:
    pass  # the old labels were wrong; nothing to restore
