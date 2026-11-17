"""AI recruiting for companies: brief -> role profile -> source -> AI interview ->
(optional) work task -> ranked shortlist -> final round.

Every candidate for an opening gets the same questions and is scored on the same
rubric, so scores are comparable. Grading runs in the worker (task kinds
grade_interview / grade_task) so a slow or rate-limited AI call never blocks a
web request, and retries on failure.

Network students keep the usual privacy line: the company sees first name, college,
year, skills and scores; email and resume unlock only when the student books a
final-round slot. Uploaded candidates came from the company, so it already has them.
"""

from __future__ import annotations

import csv
import io
import logging
import re
import secrets
from datetime import datetime, timezone

from sqlalchemy import select

from sonar import ai
from sonar.db import session_scope
from sonar.models import Company, Opening, Screening, User
from sonar.queue import enqueue
from sonar.services.outbox import notify
from sonar.settings import get_settings

log = logging.getLogger("sonar.recruiting")

STAGES = ["sourced", "invited", "interviewing", "interviewed", "task_sent", "task_submitted", "shortlisted", "rejected"]
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MAX_ANSWER = 4000


def now() -> datetime:
    return datetime.now(timezone.utc)


def link(sc: Screening) -> str:
    return f"{get_settings().base_url}/screen/{sc.token}"


# ---------------------------------------------------------------- brief -> profile

def apply_profile(o: Opening, prof: ai.RoleProfile) -> None:
    from sonar.ingest import INDIAN_CITIES, canonical_city

    o.title = prof.title[:300] or o.title
    o.role_category = prof.role_category
    o.job_type = prof.job_type
    o.cities = [c for c in (canonical_city(x) for x in prof.cities) if c in INDIAN_CITIES][:6]
    o.remote = prof.remote
    o.skills = [x.lower() for x in prof.skills][:15]
    o.profile = {
        "title": prof.title, "must_haves": prof.must_haves[:5], "nice_to_haves": prof.nice_to_haves[:4],
        "questions": prof.questions[:6], "rubric": [r.model_dump() for r in prof.rubric][:5],
        "task": prof.task.model_dump(),
    }


def opening_from_brief(s, company: Company, brief: str) -> Opening:
    o = Opening(company_id=company.id, title="New role", brief=brief.strip()[:8000], steps=["interview"])
    try:
        prof = ai.role_profile(o.brief, company.name)
    except Exception as e:  # AI down or rate-limited: fall back so the company isn't stuck
        log.warning("role profile failed, using template: %s", e)
        prof = ai._template_profile(o.brief)
    if not prof.cities:  # the no-AI template doesn't read cities; pick up any named in the brief
        from sonar.ingest import CITY_ALIASES, INDIAN_CITIES

        low = o.brief.lower()
        names = set(INDIAN_CITIES) | set(CITY_ALIASES)
        prof.cities = [c for c in names if re.search(rf"\b{re.escape(c.lower())}\b", low)]
    apply_profile(o, prof)
    s.add(o)
    s.flush()
    return o


# ---------------------------------------------------------------- sourcing

def _new_token() -> str:
    return secrets.token_urlsafe(24)


def invite_network(s, o: Opening, user_ids: list[int], fit: dict[int, int] | None = None) -> int:
    """Add network students to the pipeline and send each the AI interview."""
    added = 0
    for uid in user_ids:
        if s.scalars(select(Screening).where(Screening.opening_id == o.id, Screening.user_id == uid)).first():
            continue
        u = s.get(User, uid)
        if not u or not u.profile or not u.profile.visible_to_companies:
            continue
        sc = Screening(opening_id=o.id, user_id=uid, source="network", name=u.name, token=_new_token(),
                       stage="invited", fit_score=(fit or {}).get(uid))
        s.add(sc)
        s.flush()
        q = len(o.profile.get("questions", []))
        notify(s, uid, f"screen_invite:{sc.id}",
               f"{o.company.name} wants to interview you for {o.title}. You never applied.\n\n"
               f"It's a short written interview ({q} questions, about 15 minutes) you can do now on your phone. "
               "Everyone gets the same questions and is scored the same way.",
               links=[{"label": "Start interview", "url": link(sc)}],
               template_params=[f"{o.company.name} wants to interview you for {o.title}"])
        added += 1
    return added


def upload_candidates(s, o: Opening, text: str) -> tuple[int, int]:
    """Company's own applicants: one per line, 'name, email' or just an email. Returns (added, skipped)."""
    added = skipped = 0
    existing = {e for (e,) in s.execute(select(Screening.email).where(Screening.opening_id == o.id, Screening.email != ""))}
    for row in csv.reader(io.StringIO(text)):
        cells = [c.strip() for c in row if c.strip()]
        email = next((c.lower() for c in cells if EMAIL.match(c)), "")
        name = next((c for c in cells if not EMAIL.match(c)), "")
        if not email or email in existing:
            skipped += bool(cells)
            continue
        s.add(Screening(opening_id=o.id, source="uploaded", name=name[:200], email=email[:320],
                        token=_new_token(), stage="invited"))
        existing.add(email)
        added += 1
    return added, skipped


# ---------------------------------------------------------------- interview

def questions(sc: Screening) -> list[str]:
    return sc.opening.profile.get("questions", [])


def record_answer(s, sc: Screening, idx: int, answer: str, secs: int, pasted: bool) -> None:
    """Answers must arrive in order; re-posting an earlier one is ignored, so a
    double-submit or back-button can't rewrite history."""
    qs = questions(sc)
    if sc.stage not in ("invited", "interviewing") or idx != len(sc.answers) or idx >= len(qs):
        return
    if sc.interview_started_at is None:
        sc.interview_started_at = now()
    sc.stage = "interviewing"
    sc.answers = [*sc.answers, {"q": qs[idx], "a": answer.strip()[:MAX_ANSWER],
                                "secs": max(0, min(int(secs or 0), 3600)), "pasted": bool(pasted)}]
    if len(sc.answers) == len(qs):
        sc.stage = "interviewed"
        sc.interview_done_at = now()
        enqueue(s, "grade_interview", {"screening_id": sc.id}, dedupe_key=f"grade_interview:{sc.id}")


def grade_interview(screening_id: int) -> None:
    with session_scope() as s:
        sc = s.get(Screening, screening_id)
        if not sc or sc.stage != "interviewed" or sc.interview_score is not None:
            return
        profile, answers = sc.opening.profile, list(sc.answers)
    grade = ai.grade_interview(profile, answers)  # may raise: the task retries
    with session_scope() as s:
        sc = s.get(Screening, screening_id)
        if grade is None:
            sc.interview_report = {"summary": "AI grading is off. Read the answers and score by hand."}
            return
        sc.interview_score = max(0, min(100, grade.overall))
        sc.interview_report = grade.model_dump()
        _advance_after_interview(s, sc)


def _advance_after_interview(s, sc: Screening) -> None:
    o = sc.opening
    if sc.interview_score is None or sc.interview_score < o.pass_score:
        return  # stays 'interviewed' (below the bar): the company decides, and feedback goes out on reject
    if "assessment" in (o.steps or []):
        sc.stage = "task_sent"
        _tell(s, sc, f"screen_task:{sc.id}",
              f"You passed the interview for {o.title} at {o.company.name}. Next: a short task, the kind of "
              f"work you'd do in week one. {o.profile.get('task', {}).get('title', '')}",
              "Open the task")
    else:
        _shortlist(s, sc)


def submit_task(s, sc: Screening, answer: str) -> None:
    if sc.stage != "task_sent" or not answer.strip():
        return
    sc.task_answer = answer.strip()[:20000]
    sc.task_submitted_at = now()
    sc.stage = "task_submitted"
    enqueue(s, "grade_task", {"screening_id": sc.id}, dedupe_key=f"grade_task:{sc.id}")


def grade_task(screening_id: int) -> None:
    with session_scope() as s:
        sc = s.get(Screening, screening_id)
        if not sc or sc.stage != "task_submitted" or sc.task_score is not None:
            return
        profile, answer = sc.opening.profile, sc.task_answer
    grade = ai.grade_task(profile, answer)
    with session_scope() as s:
        sc = s.get(Screening, screening_id)
        if grade is None:
            sc.task_report = {"summary": "AI grading is off. Read the task and score by hand."}
            return
        sc.task_score = max(0, min(100, grade.score))
        sc.task_report = grade.model_dump()
        if (sc.total_score or 0) >= sc.opening.pass_score:
            _shortlist(s, sc)


def _shortlist(s, sc: Screening) -> None:
    sc.stage = "shortlisted"
    _tell(s, sc, f"screen_shortlist:{sc.id}",
          f"You're on {sc.opening.company.name}'s shortlist for {sc.opening.title}. "
          "If they want to meet you, you'll get slots to pick from here.", None)


def set_manual_score(s, sc: Screening, interview: int | None, task: int | None) -> None:
    """When AI grading is off or the company disagrees with it."""
    if interview is not None and sc.stage in ("interviewed", "task_sent", "task_submitted", "shortlisted"):
        sc.interview_score = max(0, min(100, interview))
        if sc.stage == "interviewed":
            _advance_after_interview(s, sc)
    if task is not None and sc.task_submitted_at:
        sc.task_score = max(0, min(100, task))
        if sc.stage == "task_submitted" and (sc.total_score or 0) >= sc.opening.pass_score:
            _shortlist(s, sc)


def shortlist(s, sc: Screening) -> None:
    if sc.stage in ("interviewed", "task_sent", "task_submitted"):
        _shortlist(s, sc)


def reject(s, sc: Screening, feedback: str = "") -> None:
    """Every rejected candidate gets a reason: the company's words, or feedback drafted
    from their own rubric scores."""
    if sc.stage == "rejected":
        return
    report = sc.task_report if sc.task_report.get("improve") else sc.interview_report
    sc.feedback = (feedback.strip() or ai.write_rejection_feedback(sc.opening.profile, report))[:3000]
    sc.stage = "rejected"
    _tell(s, sc, f"screen_reject:{sc.id}",
          f"{sc.opening.company.name} isn't moving forward with you for {sc.opening.title}.\n\n{sc.feedback}\n\n"
          "This doesn't count against you for other roles.", None)


def _tell(s, sc: Screening, key: str, text: str, label: str | None) -> None:
    """Network students hear in chat. Uploaded candidates see the same message on their link."""
    if sc.user_id:
        notify(s, sc.user_id, key, text, links=[{"label": label, "url": link(sc)}] if label else None)


def first_name(sc: Screening) -> str:
    return (sc.name or "Candidate").split(" ")[0]


def can_see_identity(s, sc: Screening) -> bool:
    if sc.source == "uploaded":
        return True
    from sonar.models import InterviewInvite

    inv = s.scalars(select(InterviewInvite).where(InterviewInvite.opening_id == sc.opening_id,
                                                  InterviewInvite.user_id == sc.user_id)).first()
    return bool(inv and inv.status == "booked")
