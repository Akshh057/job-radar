"""referrers must work at the company and offer referrals; clean "Hiring Alert!" titles

Referrers used to be anyone whose post mentioned the company and "refer", which caught
people listing other companies' jobs and saying they can't refer. None of the saved
rows were checked, so unsent asks to them and the rows themselves are removed; the
next search re-finds real ones.

Job titles like "Hiring Alert!" or "HIRING: Thermax" are cleaned with a frozen copy
of sonar.ingest.clean_title as of this change.

Revision ID: e8a4c2b7d913
Revises: d6b3f9a1c247
Create Date: 2026-11-21 14:00:00

"""
import re
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'e8a4c2b7d913'
down_revision: Union[str, Sequence[str], None] = 'd6b3f9a1c247'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _norm(name: str) -> str:
    n = (name or "").lower()
    n = re.sub(r"\b(pvt|private|ltd|limited|inc|llp|technologies|technology|labs|india)\b\.?", "", n)
    return re.sub(r"[^a-z0-9]+", "", n)


_HIRING_FILLER = re.compile(
    r"^\s*(?:urgent(?:ly)?\s+|now\s+|we['’]?re\s+|we\s+are\s+)?"
    r"(?:hiring\b(?:\s+(?:alert|now|update|openings?)\b)?|(?:jobs?|careers?)\s+(?:alert|update|openings?|opportunit(?:y|ies))\b)"
    r"(?=\s*(?:[!:|–—\-]|$|(?:at|for|in)\b))(?:\s+(?:at|for|in)\b)?\s*[!:|–—\-]*\s*", re.I)
_TITLE_ROLE_WORDS = {
    "software": "Software", "data": "Data", "product": "Product", "design": "Design", "marketing": "Marketing",
    "growth": "Growth", "sales": "Sales", "business": "Business", "operations": "Operations", "finance": "Finance",
    "consulting": "Consulting", "hr": "HR", "content": "Content",
}


def clean_title(title: str, company: str = "", role_category: str = "") -> str:
    """'Hiring Alert!' or 'HIRING: Thermax' are not job titles. Drop the filler and the company's
    own name; if nothing is left, name the role from its category ('Software role')."""
    t = (title or "").strip()
    for _ in range(3):
        stripped = _HIRING_FILLER.sub("", t, count=1).strip()
        if stripped == t:
            break
        t = stripped
    key = _norm(company)
    parts = [p.strip(" !.:-") for p in re.split(r"\s*[|–—]\s*", t)]
    parts = [p for p in parts if p and (not key or _norm(p) != key)]
    t = " – ".join(parts).strip(" !.:-")
    if len(t) >= 3:
        return t[:300]
    word = _TITLE_ROLE_WORDS.get(role_category, "")
    return f"{word} role" if word else "Open role"



def upgrade() -> None:
    op.add_column('referrers', sa.Column('evidence', sa.String(length=400), nullable=False, server_default=''))
    conn = op.get_bind()
    conn.execute(sa.text(
        "DELETE FROM referral_requests WHERE status IN ('draft', 'manual') "
        "AND referrer_id IN (SELECT id FROM referrers WHERE evidence = '')"))
    conn.execute(sa.text(
        "DELETE FROM referrers r WHERE evidence = '' "
        "AND NOT EXISTS (SELECT 1 FROM referral_requests q WHERE q.referrer_id = r.id)"))
    for jid, title, company, role in conn.execute(sa.text(
            "SELECT id, title, company, role_category FROM jobs")).all():
        new = clean_title(title, company or "", role or "")
        if new != (title or ""):
            conn.execute(sa.text("UPDATE jobs SET title = :t WHERE id = :id"), {"t": new, "id": jid})


def downgrade() -> None:
    op.drop_column('referrers', 'evidence')
