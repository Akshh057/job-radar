"""Score how well a job fits a job seeker. Pure function + two SQL entry points.

The score is deliberately explainable: each point comes with a reason the student
sees ("Bengaluru", "internship", "uses python, sql"). No model call per pair, so
matching a new job against every student is a single query plus arithmetic.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import delete, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, defer, joinedload

from sonar import tracks as kinds
from sonar import fields as job_fields
from sonar.fmt import indian_digits
from sonar.markets import CITY_TO_MARKET, effective_markets
from sonar.models import Job, Match, Profile, User
from sonar.queue import enqueue

MATCH_THRESHOLD = 50
NOTIFY_BATCH_DELAY = timedelta(seconds=60)  # gather jobs found close together into one message


@dataclass
class Fit:
    score: int
    reasons: list[str] = field(default_factory=list)
    blocked: Optional[str] = None


_ENTRY_TITLE = re.compile(r"\b(intern|internship|interns|fresher|freshers|trainee|graduate engineer trainee|"
                          r"campus|new grad|entry[- ]level|apprentice)\b", re.I)


def person_tracks(p: Profile) -> list[str]:
    """Their picked kinds of work, else what their resume shows (worked out once and kept)."""
    if not p.tracks and p.resume_text:
        p.tracks = kinds.infer_tracks(p.resume_text, p.resume_summary or "") or []
    return p.tracks or []


def entry_level(job: Job) -> bool:
    return (job.level in ("intern", "fresher") or job.job_type == "internship" or job.min_years == 0
            or bool(_ENTRY_TITLE.search(job.title or "")))


def score(job: Job, p: Profile) -> Fit:
    reasons: list[str] = []
    pts = 0

    # Hard blockers first. Experience comes from the person's pick or their resume. While it's
    # unknown we don't guess a level either way (the matches page asks them for it).
    known = p.experience_years is not None
    yrs = p.experience_years or 0
    if known and job.min_years is not None and job.min_years > yrs + 1:  # one year short is still worth a try
        return Fit(0, blocked=f"needs {job.min_years}+ years")
    if known and job.level == "experienced" and job.min_years is None and yrs < 2:
        return Fit(0, blocked="experienced hires only")
    if known and yrs >= 2 and entry_level(job):
        return Fit(0, blocked="entry-level role")
    jm = job.market or "india"
    wanted = set(effective_markets(p))
    in_market = jm in wanted or (job.remote and p.remote_ok and (jm == "global" or "global" in wanted))
    if not in_market:
        return Fit(0, blocked="outside India" if wanted == {"india"} else "outside your markets")
    if p.job_field and job_fields.of_job(job) != p.job_field:  # the person picked Tech only, or non-tech only
        return Fit(0, blocked="tech jobs only" if p.job_field == job_fields.TECH else "non-tech jobs only")
    why_not = kinds.blocked(job.title, job.role_category, person_tracks(p), p.hidden_words or [])
    if why_not:
        return Fit(0, blocked=why_not)
    if jm == "india" and p.min_stipend and job.stipend_max and job.stipend_max < p.min_stipend:
        return Fit(0, blocked="pays below your minimum")
    if p.job_types and job.job_type and job.job_type not in p.job_types:
        return Fit(0, blocked=f"{job.job_type.replace('_', ' ')} only")

    if p.roles:
        if job.role_category in p.roles:
            pts += 35
            reasons.append(job.role_category)
    else:
        pts += 15

    job_cities = set(job.cities or [])
    wanted_cities = {c for c in (p.cities or []) if CITY_TO_MARKET.get(c) == jm}
    if job_cities and wanted_cities and job_cities & wanted_cities:
        pts += 20
        reasons.append(", ".join(sorted(job_cities & wanted_cities)))
    elif job.remote and p.remote_ok:
        pts += 20
        reasons.append("remote")
    elif not job_cities and not job.remote:
        pts += 8  # location unknown: don't punish
    elif wanted_cities:
        return Fit(0, blocked="not in your cities")
    elif job_cities:
        pts += 12  # any city in a market the person picked
        reasons.append(", ".join(sorted(job_cities)[:2]))

    if job.job_type and job.job_type in (p.job_types or []):
        pts += 15
        reasons.append(job.job_type.replace("_", " "))
    elif not job.job_type:
        pts += 7

    if known and yrs < 2 and job.level in ("intern", "fresher"):
        pts += 10
        reasons.append("open to freshers" if job.level == "fresher" else "intern role")
    elif known and yrs >= 2 and (job.level == "experienced" or (job.min_years and job.min_years <= yrs + 1)):
        pts += 10
        reasons.append(f"fits your {yrs}+ years")

    overlap = sorted(set(s.lower() for s in job.skills or []) & set(s.lower() for s in p.skills or []))
    if overlap:
        pts += min(20, 5 * len(overlap))
        reasons.append("you know " + ", ".join(overlap[:3]))

    if job.stipend_min and p.min_stipend and job.stipend_min >= p.min_stipend:
        reasons.append(f"₹{indian_digits(job.stipend_min)}+/month")

    return Fit(min(pts, 100), reasons)


def _active_profiles_for(s: Session, job: Job):
    q = (
        select(Profile)
        .join(User, User.id == Profile.user_id)
        .where(User.alerts_paused.is_(False), Profile.resume_text != "")
    )
    conds = [Profile.roles == []]
    if job.role_category:
        conds.append(Profile.roles.contains([job.role_category]))
    if job.skills:
        conds.append(Profile.skills.overlap(job.skills))
    return s.scalars(q.where(or_(*conds)))


def _record(s: Session, user_id: int, job: Job, fit: Fit) -> bool:
    res = s.execute(
        insert(Match)
        .values(user_id=user_id, job_id=job.id, score=fit.score, reasons=fit.reasons, status="new")
        .on_conflict_do_nothing()
        .returning(Match.id)
    )
    # Not res.rowcount: an INSERT ... ON CONFLICT DO NOTHING that skips reports -1, which is truthy.
    return res.scalar() is not None


def match_job(s: Session, job_id: str) -> int:
    """New job → every student it fits. Returns number of new matches."""
    job = s.get(Job, job_id)
    if not job:
        return 0
    n = 0
    for p in _active_profiles_for(s, job):
        fit = score(job, p)
        if fit.blocked or fit.score < MATCH_THRESHOLD:
            continue
        if _record(s, p.user_id, job, fit):
            n += 1
            _after_match(s, p, job, fit)
    return n


BACKFILL_DAYS = 21  # a new or edited profile is matched against this much history
AUTO_APPLY_MAX_AGE = timedelta(days=2)  # never auto-send to old posts found by a backfill


def _recent_jobs(s: Session, days: float, limit: int = 4000):
    since = datetime.now(timezone.utc) - timedelta(days=days)
    return s.scalars(
        select(Job)
        .options(defer(Job.raw_text), defer(Job.search))
        .where(Job.posted_at >= since)
        .order_by(Job.posted_at.desc())
        .limit(limit)
    )


def match_user(s: Session, user_id: int, since_days: float = BACKFILL_DAYS) -> int:
    """New or edited profile → recent jobs that fit. Fast (no model calls), so pages can call it inline."""
    p = s.get(Profile, user_id)
    if not p or not p.resume_text:
        return 0
    prune_user(s, p)
    n = 0
    for job in _recent_jobs(s, since_days):
        fit = score(job, p)
        if fit.blocked or fit.score < MATCH_THRESHOLD:
            continue
        if _record(s, user_id, job, fit):
            n += 1
            _after_match(s, p, job, fit)
    return n


def prune_user(s: Session, p: Profile) -> int:
    """Drop open matches the profile no longer fits (say, they set 4 years and an intern role
    is still listed). Applied, skipped and referral rows stay."""
    stale = [m.id for m in s.scalars(select(Match).options(joinedload(Match.job)).where(
        Match.user_id == p.user_id, Match.status.in_(("new", "notified"))))
        if score(m.job, p).blocked]
    if stale:
        s.execute(delete(Match).where(Match.id.in_(stale)))
    return len(stale)


def _after_match(s: Session, p: Profile, job: Job, fit: Fit) -> None:
    enqueue(
        s, "notify_matches", {"user_id": p.user_id},
        run_at=datetime.now(timezone.utc) + NOTIFY_BATCH_DELAY,
        dedupe_key=f"notify_matches:{p.user_id}",
    )
    fresh = job.posted_at and job.posted_at >= datetime.now(timezone.utc) - AUTO_APPLY_MAX_AGE
    if p.apply_mode == "auto" and fit.score >= p.auto_apply_min_score and job.direct_email and fresh:
        enqueue(s, "auto_apply", {"user_id": p.user_id, "job_id": job.id},
                dedupe_key=f"auto_apply:{p.user_id}:{job.id}")


# Blocker text -> the profile setting a person can change. "needs N+ years" falls through to experience.
_BLOCK_GROUP = {"pays below your minimum": "stipend", "not in your cities": "cities",
                "outside India": "markets", "outside your markets": "markets",
                "experienced hires only": "experience", "entry-level role": "entry",
                "tech jobs only": "field", "non-tech jobs only": "field"}


@dataclass
class Explain:
    near: list  # (job, fit) pairs that passed every filter but scored under the match bar, best first
    blocked: dict  # stipend / cities / job_type / experience -> posts it removed, biggest first
    checked: int


def explain(s: Session, p: Profile, days: float = BACKFILL_DAYS, near_limit: int = 12,
            exclude: set | None = None) -> Explain:
    """Why a student has few matches: what each filter removed, and the closest posts that didn't make it."""
    near, blocked, checked = [], {}, 0
    for job in _recent_jobs(s, days):
        checked += 1
        if exclude and job.id in exclude:
            continue
        fit = score(job, p)
        if fit.blocked:
            key = (_BLOCK_GROUP.get(fit.blocked) or ("job_type" if fit.blocked.endswith(" only") else
                   "hidden" if fit.blocked.startswith("you hid") else
                   "kind" if fit.blocked.endswith(" role") or fit.blocked == "different kind of work" else "experience"))
            blocked[key] = blocked.get(key, 0) + 1
        elif p.roles and job.role_category not in p.roles and job.role_category not in ("", "other"):
            blocked["roles"] = blocked.get("roles", 0) + 1  # a sales post is never "close" for a software pick
        elif fit.score < MATCH_THRESHOLD and fit.score > 0:
            near.append((job, fit))
    near.sort(key=lambda jf: (-jf[1].score, -jf[0].posted_at.timestamp() if jf[0].posted_at else 0))
    return Explain(near[:near_limit], dict(sorted(blocked.items(), key=lambda kv: -kv[1])), checked)
