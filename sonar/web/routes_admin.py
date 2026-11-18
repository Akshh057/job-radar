"""/admin: one read-only page for the founders. Signups, applications sent, failures,
company leads and daily job supply, so problems show up here before students notice."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonar.db import get_db
from sonar.models import Application, CompanyLead, Job, OAuthToken, OutboxMessage, Task, User
from sonar.web.deps import render, require_admin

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
    })
