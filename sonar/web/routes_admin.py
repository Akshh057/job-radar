"""/admin: one read-only page for the founders. Signups, applications sent, failures,
company leads and daily job supply, so problems show up here before students notice."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import re

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonar.ai import normalise_company
from sonar.db import get_db
from sonar.models import (
    AlertSubscription, Application, Company, CompanyLead, FeaturedSubmission, Job, LeadOutreach, Match, OAuthToken,
    OutboxMessage, Task, User,
)
from sonar.web.deps import flash, render, require_admin

router = APIRouter(prefix="/admin")

IST = ZoneInfo("Asia/Kolkata")

# Below this many new jobs in a day, the page flags supply as low (a scraper may be broken).
LOW_SUPPLY = 20


def _count(s: Session, stmt) -> int:
    return s.scalar(stmt) or 0


@router.get("")
def admin_home(request: Request, user: User = Depends(require_admin), s: Session = Depends(get_db)):
    now = datetime.now(IST)
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)  # midnight in India
    week = now - timedelta(days=7)

    def users_since(t):
        return _count(s, select(func.count()).select_from(User).where(User.created_at >= t))

    def sent_since(t):
        return _count(s, select(func.count()).select_from(Application).where(Application.sent_at >= t))

    stats = {
        "signups_today": users_since(today),
        "signups_week": users_since(week),
        "users_total": _count(s, select(func.count()).select_from(User)),
        "gmail_connected": _count(s, select(func.count(func.distinct(OAuthToken.user_id)))),
        "sent_today": sent_since(today),
        "sent_week": sent_since(week),
        "failed_week": _count(s, select(func.count()).select_from(Application).where(
            Application.status == "failed", Application.created_at >= week)),
        "jobs_today": _count(s, select(func.count()).select_from(Job).where(Job.created_at >= today)),
        "dead_tasks": _count(s, select(func.count()).select_from(Task).where(
            Task.status == "dead", Task.finished_at >= now - timedelta(days=1))),
        "dead_outbox": _count(s, select(func.count()).select_from(OutboxMessage).where(
            OutboxMessage.status == "dead", OutboxMessage.created_at >= now - timedelta(days=1))),
    }

    # New jobs per day for the last 7 days, split by source.
    day = func.date_trunc("day", func.timezone("Asia/Kolkata", Job.created_at))
    supply_rows = s.execute(select(day, Job.source, func.count()).where(Job.created_at >= today - timedelta(days=6))
                            .group_by(day, Job.source)).all()
    days = [(today - timedelta(days=i)).date() for i in range(7)]
    sources = sorted({r[1] for r in supply_rows})
    supply = {d: {src: 0 for src in sources} for d in days}
    for d, src, n in supply_rows:
        if d.date() in supply:
            supply[d.date()][src] = n

    ref_rows = s.execute(select(User.ref_source, func.count()).where(User.created_at >= week)
                         .group_by(User.ref_source).order_by(func.count().desc())).all()

    return render(request, "admin.html", {
        "user": user, "ist": IST, "stats": stats, "low_supply": LOW_SUPPLY,
        "days": days, "sources": sources, "supply": supply,
        "refs": [(r or "(direct)", n) for r, n in ref_rows],
        "signups": s.scalars(select(User).order_by(User.created_at.desc()).limit(20)).all(),
        "failed": s.execute(select(Application, User.email, Job.title, Job.company)
                            .join(User, User.id == Application.user_id).join(Job, Job.id == Application.job_id)
                            .where(Application.status == "failed")
                            .order_by(Application.created_at.desc()).limit(20)).all(),
        "dead": s.scalars(select(Task).where(Task.status == "dead").order_by(Task.finished_at.desc().nullslast())
                          .limit(20)).all(),
        "leads": s.scalars(select(CompanyLead).order_by(CompanyLead.created_at.desc()).limit(20)).all(),
        "featured": s.scalars(select(FeaturedSubmission).order_by(FeaturedSubmission.created_at.desc()).limit(20)).all(),
        "alert_subs": _count(s, select(func.count()).select_from(AlertSubscription)),
    })


# ---------------------------------------------------------------- company leads

# Companies that posted an entry-level India role in this window show up as leads.
LEAD_DAYS = 7
# A student counts as a match for a lead at or above this fit score.
LEAD_MIN_SCORE = 50

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[a-z]{2,}$", re.I)


def _first_name(name: str) -> str:
    first = (name or "").strip().split(" ")[0]
    if not (first.isalpha() and len(first) > 1):
        return ""
    return first.capitalize() if first.isupper() or first.islower() else first


def _pitch(job: Job, matched: int, sender: str) -> str:
    hi = f"Hi {_first_name(job.poster_name)}," if _first_name(job.poster_name) else "Hi,"
    students = (f"{matched} job seekers on HiringSonar already match it" if matched >= 3
                else "we have job seekers on HiringSonar looking for roles like this")
    sign = f"{sender}, HiringSonar" if sender else "HiringSonar"
    return (f"{hi}\n\nSaw that {job.company} is hiring for {job.title}. {students[0].upper()}{students[1:]}.\n\n"
            "If useful, we'll give them a short AI interview and send you the top 5, with the interview notes, "
            "within 48 hours. It's free for your first role.\n\n"
            f"Want me to set it up?\n\n{sign}\nhiringsonar.com")


def build_leads(s: Session, sender: str = "", limit: int = 40) -> list[dict]:
    """Companies hiring freshers or interns in India right now that we haven't contacted yet,
    with how many of our students match and a ready-to-send first message."""
    since = datetime.now(IST) - timedelta(days=LEAD_DAYS)
    jobs = s.scalars(select(Job).where(
        Job.created_at >= since, Job.market == "india", Job.company != "",
        or_(Job.level.in_(["intern", "fresher"]), Job.job_type == "internship"),
    ).order_by(Job.created_at.desc()).limit(3000)).all()
    done = set(s.scalars(select(LeadOutreach.company_key)))
    customers = {normalise_company(n) for n in s.scalars(select(Company.name))}

    by_company: dict[str, list[Job]] = {}
    for j in jobs:
        key = normalise_company(j.company)
        if key and key not in done and key not in customers and "hiringsonar" not in key:
            by_company.setdefault(key, []).append(j)

    all_ids = [j.id for js in by_company.values() for j in js]
    matched_rows = s.execute(select(Match.job_id, Match.user_id).where(
        Match.job_id.in_(all_ids), Match.score >= LEAD_MIN_SCORE)).all() if all_ids else []
    students_by_job: dict[str, set[int]] = {}
    for jid, uid in matched_rows:
        students_by_job.setdefault(jid, set()).add(uid)

    leads = []
    for key, js in by_company.items():
        matched = len(set().union(*(students_by_job.get(j.id, set()) for j in js)))
        # Prefer the post with a person behind it (someone to message), then the newest.
        main = next((j for j in js if j.poster_url or j.direct_email), js[0])
        email = main.direct_email or (main.apply_contact if _EMAIL.match(main.apply_contact or "") else "")
        leads.append({
            "key": key, "company": main.company, "job": main, "roles": len(js), "matched": matched,
            "email": email, "message": _pitch(main, matched, sender),
            "subject": f"Shortlist for your {main.title} opening",
        })
    leads.sort(key=lambda l: (-l["matched"], -l["job"].created_at.timestamp()))
    return leads[:limit]


@router.get("/leads")
def admin_leads(request: Request, user: User = Depends(require_admin), s: Session = Depends(get_db)):
    leads = build_leads(s, sender=_first_name(user.name))
    contacted = s.scalars(select(LeadOutreach).order_by(LeadOutreach.created_at.desc()).limit(30)).all()
    return render(request, "admin_leads.html", {
        "user": user, "ist": IST, "leads": leads, "contacted": contacted, "days": LEAD_DAYS})


@router.post("/leads/mark")
def admin_leads_mark(request: Request, company_key: str = Form(...), company: str = Form(""), job_id: str = Form(""),
                     status: str = Form("contacted"), user: User = Depends(require_admin), s: Session = Depends(get_db)):
    status = status if status in ("contacted", "skipped") else "contacted"
    job_id = job_id if job_id and s.get(Job, job_id) else None
    s.execute(insert(LeadOutreach).values(
        company_key=company_key[:200], company=company[:200], job_id=job_id, status=status, by_user_id=user.id,
        created_at=datetime.now(IST),
    ).on_conflict_do_update(index_elements=["company_key"], set_={"status": status, "by_user_id": user.id}))
    flash(request, f"{company or 'Company'} marked as {status}.")
    return RedirectResponse("/admin/leads", 303)
