"""Every AI call in the product lives here (Google Gemini).

Cost model: the model reads each *job* once (extract_job) and each *resume* once
(parse_resume). Matching students to jobs is then plain SQL + scoring in
sonar/matching.py, so usage grows with the number of jobs, not jobs x students.
Writing calls (applications, referral asks, follow-ups) only run when a student
asks for that action.

We run on the Gemini free tier for now, so every call goes through a small
per-process rate limiter (AI_RPM). A 429 from Google raises, and the task queue
retries the task later with backoff.

When GEMINI_API_KEY is unset every function degrades to a heuristic or a
template, so the pipeline still runs end to end in development.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections import deque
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
        from google import genai

        _client = genai.Client(api_key=get_settings().gemini_api_key)
    return _client


def set_client(c) -> None:
    """Swap in a fake client (tests)."""
    global _client
    _client = c


class _RateLimiter:
    """Sliding one-minute window shared by all threads in this process."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._calls: deque[float] = deque()

    def wait(self, rpm: int) -> None:
        if rpm <= 0:
            return
        while True:
            with self._lock:
                now = time.monotonic()
                while self._calls and now - self._calls[0] >= 60:
                    self._calls.popleft()
                if len(self._calls) < rpm:
                    self._calls.append(now)
                    return
                sleep_for = 60 - (now - self._calls[0])
            time.sleep(max(sleep_for, 0.05))


_limiter = _RateLimiter()


def _parse(schema: type[BaseModel], system: str, user: str, writer: bool = False):
    """One structured call. `writer` picks the better (slower) model."""
    from google.genai import types

    s = get_settings()
    _limiter.wait(s.ai_rpm)
    resp = client().models.generate_content(
        model=s.ai_model_writer if writer else s.ai_model_fast,
        contents=user,
        config=types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            response_schema=schema,
            temperature=0.2 if not writer else 0.6,
        ),
    )
    parsed = resp.parsed
    if parsed is None:
        # Blocked by safety filters or the output didn't match the schema.
        raise ValueError("model returned no structured output")
    if isinstance(parsed, dict):
        parsed = schema.model_validate(parsed)
    return parsed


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
    scam_signals: list[str] = Field(
        default_factory=list,
        description="Signs this is a scam or fake listing: fees asked of candidates, earn-per-day pitches, "
                    "task schemes, guaranteed jobs, impersonated companies. Empty if none.",
    )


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
    return _parse(JobFields, _JOB_SYSTEM, user)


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
    return _parse(Email, _WRITER_SYSTEM, user, writer=True)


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
    return _parse(Email, _WRITER_SYSTEM, user, writer=True)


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
    return _parse(Email, _WRITER_SYSTEM, user, writer=True).body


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
    return _parse(TailoredResume, _WRITER_SYSTEM, user, writer=True)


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


# ---------------------------------------------------------------- AI recruiting (company side)

class RubricItem(BaseModel):
    name: str = Field(description="Short criterion name, e.g. 'Structured thinking'")
    good: str = Field(description="One sentence: what a strong answer shows")


class WorkTask(BaseModel):
    title: str
    prompt: str = Field(description="The task as given to the candidate: real day-one work, doable in 30-60 minutes, "
                                    "answered in text or a link")
    look_for: str = Field(description="What a strong submission includes")


class RoleProfile(BaseModel):
    title: str
    role_category: RoleCategory
    job_type: Literal["internship", "full_time"]
    cities: list[str]
    remote: bool
    skills: list[str] = Field(description="Up to 10 concrete skills, lowercase")
    must_haves: list[str] = Field(description="3-5 things a hire must show; skills or behaviours, not degrees")
    nice_to_haves: list[str] = Field(description="Up to 4")
    questions: list[str] = Field(description="Exactly 5 interview questions for a student or fresher, each answerable "
                                             "in writing in 3-5 minutes, testing the must-haves with real examples")
    rubric: list[RubricItem] = Field(description="Exactly 4 criteria used to score every candidate the same way")
    task: WorkTask


_RECRUITER_SYSTEM = (
    "You are a recruiter for early-career hiring in India. Companies describe a role the way they would to a "
    "colleague; you work out what actually matters. Candidates are students and fresh graduates, so judge "
    "potential and real examples, not years of experience or college brand. Be specific to this role."
)


def role_profile(brief: str, company: str = "") -> RoleProfile:
    if not get_settings().ai_enabled:
        return _template_profile(brief)
    user = f"Company: {company}\n\nThe company's brief:\n{brief[:6000]}"
    return _parse(RoleProfile, _RECRUITER_SYSTEM, user, writer=True)


class CriterionScore(BaseModel):
    name: str
    score: int = Field(description="1 (no evidence) to 5 (excellent, specific evidence)")
    evidence: str = Field(description="One sentence quoting or pointing to the answer")


class InterviewGrade(BaseModel):
    criteria: list[CriterionScore]
    overall: int = Field(description="0-100, consistent with the criteria scores")
    summary: str = Field(description="Three sentences for the hiring manager")
    strengths: list[str] = Field(description="Up to 3")
    improve: list[str] = Field(description="Up to 3 kind, specific things the candidate could do better")
    red_flags: list[str] = Field(description="E.g. answers that ignore the question, look copied or AI-generated, "
                                             "or contradict each other. Empty if none.")


def grade_interview(profile: dict, answers: list[dict]) -> Optional[InterviewGrade]:
    if not get_settings().ai_enabled:
        return None
    rubric = "\n".join(f"- {r['name']}: {r['good']}" for r in profile.get("rubric", []))
    qa = "\n\n".join(f"Q{i + 1}: {a['q']}\nA{i + 1} ({a.get('secs', 0)}s{', pasted' if a.get('pasted') else ''}): "
                     f"{a['a'][:3000]}" for i, a in enumerate(answers))
    user = (f"Role: {profile.get('title', '')}\nMust-haves: {', '.join(profile.get('must_haves', []))}\n\n"
            f"Score every candidate on exactly these criteria:\n{rubric}\n\nInterview:\n{qa}")
    return _parse(InterviewGrade, _RECRUITER_SYSTEM + " Score strictly and the same way for everyone.", user)


class TaskGrade(BaseModel):
    score: int = Field(description="0-100")
    summary: str = Field(description="Two sentences for the hiring manager")
    strengths: list[str]
    improve: list[str]


def grade_task(profile: dict, answer: str) -> Optional[TaskGrade]:
    if not get_settings().ai_enabled:
        return None
    task = profile.get("task", {})
    user = (f"Role: {profile.get('title', '')}\nTask: {task.get('prompt', '')}\n"
            f"A strong submission: {task.get('look_for', '')}\n\nSubmission:\n{answer[:12000]}")
    return _parse(TaskGrade, _RECRUITER_SYSTEM + " Grade the work as the hiring manager would.", user)


def write_rejection_feedback(profile: dict, report: dict) -> str:
    """Kind, specific feedback for a candidate who isn't moving forward."""
    good = report.get("strengths") or []
    better = report.get("improve") or []
    lines = [f"Thanks for doing the interview for {profile.get('title', 'the role')}."]
    if good:
        lines.append("What stood out: " + "; ".join(good[:2]) + ".")
    if better:
        lines.append("To get stronger for roles like this: " + "; ".join(better[:3]) + ".")
    return " ".join(lines)


_QUESTIONS_BY_ROLE = {
    "software": "Walk us through something you built. What was the hardest bug and how did you find it?",
    "data": "Tell us about a time you used data to answer a question. What did you find, and what changed because of it?",
    "product": "Pick an app you use every day. What one thing would you change, and how would you know it worked?",
    "design": "Walk us through one design you're proud of: the problem, two options you rejected, and why.",
    "marketing": "Describe something you promoted or wrote that people responded to. What did you try, and what happened?",
    "sales": "Tell us about a time you convinced someone who said no at first. What did you do differently?",
}


def _template_profile(brief: str) -> RoleProfile:
    low = brief.lower()
    role = next((r for r in _QUESTIONS_BY_ROLE if r in low), "other")
    first = re.split(r"[.\n!?]", brief.strip(), maxsplit=1)[0] if brief.strip() else "New role"
    first = re.sub(r"^(we need|we want|we're looking for|we are looking for|looking for|we're hiring|we are hiring|hiring|need|we)\s+((a|an)\s+)?", "", first, flags=re.I)
    first_line = re.split(r"\s+(in|for|who|to|at|with)\s+", first, maxsplit=1)[0].strip()[:80] or "New role"
    first_line = first_line[0].upper() + first_line[1:]
    return RoleProfile(
        title=first_line, role_category=role, job_type="internship" if "intern" in low else "full_time",
        cities=[], remote="remote" in low, skills=[],
        must_haves=["Clear written communication", "Owns work end to end", "Learns fast"],
        nice_to_haves=[],
        questions=[
            _QUESTIONS_BY_ROLE.get(role, "Tell us about the piece of work you're proudest of. What exactly was your part?"),
            "Why this role, and what do you want to learn in your first three months?",
            "Describe a time something went wrong in a project. What did you do next?",
            "Tell us about a time you had to learn something new quickly. How did you go about it?",
            "What would your teammates say you're best at, and what you should work on?",
        ],
        rubric=[RubricItem(name="Relevant evidence", good="Gives concrete examples that match the role"),
                RubricItem(name="Ownership", good="Says what they personally did and what changed because of it"),
                RubricItem(name="Communication", good="Clear, structured, answers the question asked"),
                RubricItem(name="Motivation", good="Specific reasons for this role and company")],
        task=WorkTask(title="A first-week task",
                      prompt="Write a one-page plan for your first two weeks in this role: what you'd learn, "
                             "who you'd talk to, and one small thing you'd ship.",
                      look_for="Specific, realistic steps tied to the role, not generic advice."),
    )
