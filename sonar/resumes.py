"""Resume upload → text → structured profile."""

from __future__ import annotations

import io
import os
from datetime import datetime, timezone
from typing import Optional

from pypdf import PdfReader

from sonar import ai
from sonar.ai import ROLE_CATEGORIES
from sonar.models import Profile, ResumeFile, User
from sonar.settings import get_settings

MAX_BYTES = 5 * 1024 * 1024


def pdf_text(data: bytes) -> str:
    reader = PdfReader(io.BytesIO(data))
    return "\n".join((page.extract_text() or "") for page in reader.pages[:6]).strip()


def store(s, user_id: int, data: bytes) -> str:
    """Validate and save the PDF. Returns the reference kept in Profile.resume_path."""
    if len(data) > MAX_BYTES:
        raise ValueError("Resume must be under 5 MB")
    if not data.startswith(b"%PDF"):
        raise ValueError("Upload a PDF")
    row = s.get(ResumeFile, user_id)
    if row:
        row.data, row.uploaded_at = data, datetime.now(timezone.utc)
    else:
        s.add(ResumeFile(user_id=user_id, data=data))
    s.flush()
    return f"db:{user_id}"


def read(s, ref: str) -> Optional[bytes]:
    """The PDF behind a Profile.resume_path reference, or None."""
    if not ref:
        return None
    if ref.startswith("db:"):
        row = s.get(ResumeFile, int(ref[3:]))
        return bytes(row.data) if row else None
    if os.path.exists(ref):  # resumes uploaded before they moved into the database
        with open(ref, "rb") as f:
            return f.read()
    return None


def apply_parsed(s, user_id: int) -> None:
    """Fill empty profile fields from the resume. Never overwrites what the student set."""
    p = s.get(Profile, user_id)
    u = s.get(User, user_id)
    if not p or not p.resume_text:
        return
    parsed = ai.parse_resume(p.resume_text)
    if parsed is None:
        if not p.skills:
            words = {w.strip(".,()").lower() for w in p.resume_text.split()}
            common = ["python", "sql", "excel", "java", "javascript", "react", "figma", "tableau",
                      "power bi", "c++", "machine learning", "marketing", "seo", "canva", "node"]
            p.skills = [c for c in common if c in words]
        return
    p.resume_summary = parsed.summary
    if not p.skills:
        p.skills = [s.lower() for s in parsed.skills][:20]
    if not p.roles:
        p.roles = [r for r in parsed.suggested_roles if r in ROLE_CATEGORIES]
    if not p.college:
        p.college = parsed.college[:200]
    if not p.degree:
        p.degree = parsed.degree[:200]
    if not p.grad_year and parsed.grad_year:
        p.grad_year = parsed.grad_year
    if p.experience_years is None and parsed.years_experience is not None:
        p.experience_years = max(0, min(parsed.years_experience, 40))
    if u and not u.name and parsed.name:
        u.name = parsed.name[:200]
