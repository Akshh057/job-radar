"""Resume upload → text → structured profile."""

from __future__ import annotations

import io
import os
import re
from datetime import datetime, timezone
from typing import Optional

from pypdf import PdfReader

from sonar import ai
from sonar.ai import ROLE_CATEGORIES
from sonar.models import Profile, ResumeFile, User
from sonar.settings import get_settings

MAX_BYTES = 5 * 1024 * 1024


def pdf_text(data: bytes, max_pages: int = 6) -> str:
    reader = PdfReader(io.BytesIO(data))
    return "\n".join((page.extract_text() or "") for page in reader.pages[:max_pages]).strip()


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


_STATED_YEARS = re.compile(
    r"(\d{1,2}(?:\.\d)?)\s*\+?\s*(?:years?|yrs?)\b(?:\s+of)?(?:\s+\w+){0,3}?\s+(?:experience|exp)\b"
    r"|(?:experience|exp)\s*(?:of|:|-)?\s*(\d{1,2}(?:\.\d)?)\s*\+?\s*(?:years?|yrs?)\b", re.I)
_MONTHS = "jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec"
_RANGE = re.compile(
    rf"(?:({_MONTHS})[a-z]*\.?\s*)?((?:19|20)\d{{2}})\s*(?:-|–|—|to)\s*"
    rf"(?:(present|current|now|till date|date)|(?:({_MONTHS})[a-z]*\.?\s*)?((?:19|20)\d{{2}}))", re.I)


def estimate_years(text: str) -> Optional[int]:
    """Years of full-time work from resume text, without the AI: a stated "4+ years of experience",
    else the span of dated job ranges (lines mentioning internships or degrees are skipped)."""
    stated = [float(a or b) for a, b in _STATED_YEARS.findall(text or "")]
    stated = [y for y in stated if y <= 40]
    if stated:
        return int(max(stated))
    now = datetime.now(timezone.utc)
    months = lambda m: (["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
                        .index(m[:3].lower()) if m else 0)
    spans = []
    for line in (text or "").splitlines():
        if re.search(r"\bintern(ship)?\b|\b(b\.?tech|b\.?e|m\.?tech|b\.?sc|b\.?com|mba|degree|university|college|school|cgpa|gpa)\b",
                     line, re.I):
            continue
        for m1, y1, present, m2, y2 in _RANGE.findall(line):
            start = int(y1) * 12 + months(m1)
            end = now.year * 12 + now.month - 1 if present else int(y2) * 12 + months(m2)
            if 0 < end - start <= 40 * 12:
                spans.append((start, end))
    if not spans:
        return None
    total, cur_s, cur_e = 0, None, None
    for a, b in sorted(spans):  # merge overlaps so two jobs at once aren't counted twice
        if cur_e is None or a > cur_e:
            total += (cur_e - cur_s) if cur_e is not None else 0
            cur_s, cur_e = a, b
        else:
            cur_e = max(cur_e, b)
    total += cur_e - cur_s
    return total // 12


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
    """Fill empty profile fields and always refresh the resume-derived career_profile.

    User-picked preferences (roles, cities, etc.) are never overwritten when set,
    except career_profile — which always reflects what the resume actually says.
    """
    from sonar import career
    from sonar.tracks import TRACKS

    p = s.get(Profile, user_id)
    u = s.get(User, user_id)
    if not p or not p.resume_text:
        return
    parsed = ai.parse_resume(p.resume_text)
    if p.experience_years is None and (parsed is None or parsed.years_experience is None):
        p.experience_years = estimate_years(p.resume_text)
    if parsed is None:
        cp = career.analyze_resume(p.resume_text, p.resume_summary or "")
        p.career_profile = cp
        if not p.skills:
            p.skills = (cp.get("core_skills", []) + cp.get("secondary_skills", []))[:20]
        if not p.roles and cp.get("roles"):
            p.roles = cp["roles"]
        if (not p.tracks or p.tracks == ["web"]) and cp.get("tracks"):
            p.tracks = [t for t in cp["tracks"] if t in TRACKS]
        return
    p.resume_summary = parsed.summary
    cp = career.merge_ai_resume(p.resume_text, parsed, parsed.summary)
    p.career_profile = cp
    if not p.skills:
        p.skills = (cp.get("core_skills", []) + cp.get("secondary_skills", []))[:20] or [sk.lower() for sk in parsed.skills][:20]
    if not p.roles:
        p.roles = [r for r in parsed.suggested_roles if r in ROLE_CATEGORIES]
    if (not p.tracks or p.tracks == ["web"]) and cp.get("tracks"):
        p.tracks = [t for t in cp["tracks"] if t in TRACKS]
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
