"""Resume upload → text → structured profile."""

from __future__ import annotations

import io
import os
import uuid

from pypdf import PdfReader

from sonar import ai
from sonar.ai import ROLE_CATEGORIES
from sonar.models import Profile, User
from sonar.settings import get_settings

MAX_BYTES = 5 * 1024 * 1024


def pdf_text(data: bytes) -> str:
    reader = PdfReader(io.BytesIO(data))
    return "\n".join((page.extract_text() or "") for page in reader.pages[:6]).strip()


def store(user_id: int, data: bytes) -> str:
    if len(data) > MAX_BYTES:
        raise ValueError("Resume must be under 5 MB")
    if not data.startswith(b"%PDF"):
        raise ValueError("Upload a PDF")
    folder = os.path.join(get_settings().upload_dir, "resumes", str(user_id))
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"{uuid.uuid4().hex}.pdf")
    with open(path, "wb") as f:
        f.write(data)
    return path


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
    if u and not u.name and parsed.name:
        u.name = parsed.name[:200]
