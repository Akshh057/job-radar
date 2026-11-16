"""Every Claude call in the product lives here.

Cost model: Claude reads each *job* once (extract_job) and each *resume* once
(parse_resume). Matching students to jobs is then plain SQL + scoring in
sonar/matching.py, so cost grows with the number of jobs, not jobs x students.
Writing calls (applications, referral asks, follow-ups) only run when a student
asks for that action.

When ANTHROPIC_API_KEY is unset every function degrades to a heuristic or a
template, so the pipeline still runs end to end in development.
"""

from __future__ import annotations

import logging
import re
from typing import Literal, Optional

from pydantic import BaseModel, Field

from sonar.settings import get_settings

log = logging.getLogger("sonar.ai")

ROLE_CATEGORIES = [
    "software", "data", "product", "design", "marketing", "growth", "sales",
    "business", "operations", "finance", "consulting", "hr", "content", "other",
]
RoleCategory = Literal[
    "software", "data", "product", "design", "marketing", "growth", "sales",
    "business", "operations", "finance", "consulting", "hr", "content", "other",
]

_client = None


def client():
    global _client
    if _client is None:
        import anthropic

        _client = anthropic.Anthropic(api_key=get_settings().anthropic_api_key, max_retries=3)
    return _client


def set_client(c) -> None:
    """Swap in a fake client (tests)."""
    global _client
    _client = c


def _parse(schema: type[BaseModel], system: str, user: str, effort: str = "low", max_tokens: int = 4000):
    s = get_settings()
    resp = client().messages.parse(
        model=s.ai_model,
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content": user}],
        output_format=schema,
        output_config={"effort": effort},
    )
    if resp.stop_reason == "refusal":
        raise ValueError("model declined the request")
    return resp.parsed_output


# ---------------------------------------------------------------- jobs

class JobFields(BaseModel):
    is_job_opening: bool = Field(description="False for rants, advice posts, job-seeker posts, or 'open to work' posts")
    title: str
    company: str = Field(description="Hiring company. Empty if unknown; never the poster's own name")
    role_category: RoleCategory
    job_type: Literal["internship", "full_time", "contract", "unknown"]
    level: Literal["intern", "fresher", "experienced", "unknown"]
    min_years: Optional[int] = Field(default=None, description="Minimum years of experience asked for")
    cities: list[str] = Field(description="Indian or global city names, canonical spelling e.g. Bengaluru, Gurugram")
    remote: bool
    skills: list[str] = Field(description="Up to 8 concrete skills/tools, lowercase")
    stipend_min_inr_month: Optional[int] = None
    stipend_max_inr_month: Optional[int] = None
    pay_text: str = Field(default="", description="Pay as written in the post, if any")
    apply_email: str = ""
    apply_link: str = ""
    summary: str = Field(description="Two plain sentences: what the role is and who should apply")


_JOB_SYSTEM = (
    "You read social media posts (LinkedIn, X, Hacker News) and pull out a structured job "
    "opening. Posts are noisy: hashtags, emoji, the poster's name repeated. Only report what "
    "the post says; leave fields empty rather than guessing. Convert any stipend to INR per "
    "month (LPA salaries: divide by 12). A post asking for referrals or announcing a new job is "
    "not an opening."
)


def extract_job(raw_text: str, poster_name: str = "", poster_headline: str = "", url: str = "") -> Optional[JobFields]:
    if not get_settings().ai_enabled:
        return None
    user = f"Poster: {poster_name}\nPoster headline: {poster_headline}\nURL: {url}\n\nPost:\n{raw_text[:8000]}"
    return _parse(JobFields, _JOB_SYSTEM, user, effort="low")


# ---------------------------------------------------------------- resumes

class ResumeProfile(BaseModel):
    name: str
    email: str = ""
    college: str = ""
    degree: str = ""
    grad_year: Optional[int] = None
    skills: list[str] = Field(description="Up to 20 skills/tools, lowercase")
    suggested_roles: list[RoleCategory] = Field(description="1-3 role categories this person fits best")
    summary: str = Field(description="Three sentences in third person: background, strongest work, what they want")


def parse_resume(resume_text: str) -> Optional[ResumeProfile]:
    if not get_settings().ai_enabled or not resume_text.strip():
        return None
    return _parse(
        ResumeProfile,
        "You turn a student's resume text into a structured profile. Report only what is written.",
        resume_text[:20000],
        effort="low",
    )


# ---------------------------------------------------------------- writing

class Email(BaseModel):
    subject: str
    body: str


_WRITER_SYSTEM = (
    "You write short, specific emails for Indian college students and fresh graduates, sent "
    "from their own Gmail. Plain text, no markdown, no emoji, under 140 words. Mention one or "
    "two concrete things from the resume that fit the role. Never invent experience, numbers, "
    "or links that are not in the resume. Sign with the student's first name."
)


def write_application(student: dict, job: dict) -> Email:
    if not get_settings().ai_enabled:
        return _template_application(student, job)
    user = (
        f"Write an application email to the person who posted this opening.\n\n"
        f"Role: {job['title']} at {job['company'] or 'their company'}\n"
        f"Poster: {job.get('poster_name') or 'the hiring team'}\n"
        f"Post: {job['raw_text'][:3000]}\n\n"
        f"Student: {student['name']}\nResume:\n{student['resume_text'][:6000]}\n\n"
        "Say the resume is attached."
    )
    return _parse(Email, _WRITER_SYSTEM, user, effort="medium")


def write_referral_ask(student: dict, job: dict, referrer: dict) -> Email:
    if not get_settings().ai_enabled:
        return _template_referral(student, job, referrer)
    user = (
        f"Write a referral request to {referrer['name']} ({referrer.get('headline', '')}), who "
        f"posted publicly that they give referrals at {job['company']}.\n"
        f"Their post: {referrer.get('post_url', '')}\n"
        f"Role: {job['title']} — {job.get('post_url', '')}\n\n"
        f"Student: {student['name']}\nResume:\n{student['resume_text'][:6000]}\n\n"
        "Reference their post, keep it easy to say yes to, and say the resume is attached."
    )
    return _parse(Email, _WRITER_SYSTEM, user, effort="medium")


def write_followup(student: dict, job: dict, original_body: str, n: int) -> str:
    if not get_settings().ai_enabled:
        return (
            f"Hi,\n\nFollowing up on my application for the {job['title']} role. "
            f"I'm still very interested and happy to share anything else that helps.\n\n"
            f"Thanks,\n{student['name'].split(' ')[0]}"
        )
    user = (
        f"Write follow-up #{n} (2-3 sentences) to this application that got no reply.\n\n"
        f"Original email:\n{original_body}\n\nRole: {job['title']} at {job['company']}"
    )
    return _parse(Email, _WRITER_SYSTEM, user, effort="low").body


class TailoredResume(BaseModel):
    headline: str = Field(description="One-line headline for this role")
    bullets: list[str] = Field(description="4-6 rewritten resume bullets, strongest first, all true to the resume")
    missing_skills: list[str] = Field(description="Skills the post asks for that the resume does not show")


def tailor_resume(student: dict, job: dict) -> Optional[TailoredResume]:
    if not get_settings().ai_enabled:
        return None
    user = (
        f"Rewrite this student's resume bullets to fit the role. Reorder and reword only; never "
        f"add anything not in the resume.\n\nRole post:\n{job['raw_text'][:3000]}\n\n"
        f"Resume:\n{student['resume_text'][:8000]}"
    )
    return _parse(TailoredResume, _WRITER_SYSTEM, user, effort="medium")


# ---------------------------------------------------------------- templates (no-AI fallback)

def _first(name: str) -> str:
    return (name or "").strip().split(" ")[0] or "there"


def _template_application(student: dict, job: dict) -> Email:
    company = job.get("company") or "your team"
    greeting = f"Hi {_first(job.get('poster_name', ''))}," if job.get("poster_name") else "Hi,"
    skills = ", ".join((student.get("skills") or [])[:3])
    body = (
        f"{greeting}\n\nI saw your post about the {job['title']} role at {company} and would love to be "
        f"considered. "
        + (f"I've been working with {skills}. " if skills else "")
        + "My resume is attached.\n\nThanks for your time,\n"
        + _first(student["name"])
    )
    return Email(subject=f"Application: {job['title']} — {student['name']}", body=body)


def _template_referral(student: dict, job: dict, referrer: dict) -> Email:
    body = (
        f"Hi {_first(referrer.get('name', ''))},\n\nI saw your post offering referrals at {job['company']}. "
        f"I'm applying for the {job['title']} role ({job.get('post_url', '')}) and would be grateful for a "
        f"referral if my profile looks like a fit. My resume is attached.\n\nThank you,\n{_first(student['name'])}"
    )
    return Email(subject=f"Referral request: {job['title']} at {job['company']}", body=body)


def normalise_company(name: str) -> str:
    n = (name or "").lower()
    n = re.sub(r"\b(pvt|private|ltd|limited|inc|llp|technologies|technology|labs|india)\b\.?", "", n)
    return re.sub(r"[^a-z0-9]+", "", n)
