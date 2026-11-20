"""clean "TCS is hiring X" and "Multiple Job Openings" titles

Same as e8a4c2b7d913 with the wider rule (frozen copy of sonar.ingest.clean_title).

Revision ID: c5e2a8f7d104
Revises: b3f8d1a6e520
Create Date: 2026-11-21 20:00:00

"""
import re
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'c5e2a8f7d104'
down_revision: Union[str, Sequence[str], None] = 'b3f8d1a6e520'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _norm(name: str) -> str:
    n = (name or "").lower()
    n = re.sub(r"\b(pvt|private|ltd|limited|inc|llp|technologies|technology|labs|india)\b\.?", "", n)
    return re.sub(r"[^a-z0-9]+", "", n)


# Only strips filler that ends in punctuation, the end, or "at/for <company>", so
# "Hiring Manager Associate" keeps its title.
_HIRING_FILLER = re.compile(
    r"^\s*(?:urgent(?:ly)?\s+|now\s+|we['’]?re\s+|we\s+are\s+)?"
    r"(?:hiring\b(?:\s+(?:alert|now|update|openings?)\b)?|(?:jobs?|careers?)\s+(?:alert|update|openings?|opportunit(?:y|ies))\b)"
    r"(?=\s*(?:[!:|–—\-]|$|(?:at|for|in)\b))(?:\s+(?:at|for|in)\b)?\s*[!:|–—\-]*\s*", re.I)
_VAGUE_TITLE = re.compile(r"^\s*(?:multiple|various|many|several)\s+(?:job\s+)?(?:openings?|roles?|positions?|vacanc(?:y|ies))\b"
                          r"(?!\s*\()", re.I)
_TITLE_ROLE_WORDS = {
    "software": "Software", "data": "Data", "product": "Product", "design": "Design", "marketing": "Marketing",
    "growth": "Growth", "sales": "Sales", "business": "Business", "operations": "Operations", "finance": "Finance",
    "consulting": "Consulting", "hr": "HR", "content": "Content",
}


def clean_title(title: str, company: str = "", role_category: str = "") -> str:
    """'Hiring Alert!' or 'HIRING: Thermax' are not job titles. Drop the filler and the company's
    own name; if nothing is left, name the role from its category ('Software role')."""
    t = (title or "").strip()
    # "TCS is hiring Software Engineer" -> "Software Engineer"
    m = re.match(r"^.{1,60}?\s+(?:is|are)\s+(?:now\s+)?hiring\s+(?:for\s+)?(?:an?\s+)?(.+)$", t, re.I)
    if m:
        t = re.sub(r"\s+(?:company|team)$", "", m.group(1), flags=re.I)
    if _VAGUE_TITLE.match(t):
        t = ""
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
    conn = op.get_bind()
    for jid, title, company, role in conn.execute(sa.text(
            "SELECT id, title, company, role_category FROM jobs WHERE title <> ''")).all():
        new = clean_title(title, company or "", role or "")
        if new != title:
            conn.execute(sa.text("UPDATE jobs SET title = :t WHERE id = :id"), {"t": new, "id": jid})


def downgrade() -> None:
    pass
