"""How many company apply links someone on the free plan may open: FREE_APPLY_LINKS_PER_WEEK in any 7 days.

Every job stays free to find and read, and anyone can open a few apply links without an account
(Google's job listings need a way to apply). After that, Pro opens the rest. A job opened once
stays open for the week. Links go through /jobs/{id}/go, which counts them here.

Signed-in people are counted by account; everyone else by a random id in their session cookie,
which signing in or out keeps, so doing either doesn't start a new allowance. A job page hands out
that id; /go without one leads back to the job page, so scripts can't collect links straight from /go.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from sonar.models import ApplyOpen, Job, User
from sonar.services import contact
from sonar.settings import get_settings

WEEK = timedelta(days=7)
VISITOR = "visitor"  # session key


@dataclass
class Allowance:
    limit: int
    left: int
    opened: bool  # this job was already opened this week: opening it again is free
    next_at: Optional[datetime]  # when one comes back, if none are left

    @property
    def locked(self) -> bool:
        return not self.opened and self.left <= 0


def allowance(s: Session, user: Optional[User], visitor: str, job: Job) -> Optional[Allowance]:
    """What's left this week, or None when this person or job has no limit."""
    if not contact.metered(user, job):
        return None
    limit = get_settings().free_apply_links_per_week
    who = [ApplyOpen.user_id == user.id] if user is not None else []
    if visitor:
        who.append(ApplyOpen.visitor == visitor)
    first: dict[str, datetime] = {}
    if who:
        for jid, at in s.execute(select(ApplyOpen.job_id, ApplyOpen.created_at).where(
                or_(*who), ApplyOpen.created_at > datetime.now(timezone.utc) - WEEK).order_by(ApplyOpen.created_at)):
            first.setdefault(jid, at)
    left = max(0, limit - len(first))
    # One comes back when enough of the oldest opens are a week old.
    next_at = sorted(first.values())[len(first) - limit] + WEEK if left == 0 else None
    return Allowance(limit, left, job.id in first, next_at)


def record(s: Session, user: Optional[User], visitor: str, job: Job) -> None:
    s.add(ApplyOpen(user_id=user.id if user else None, visitor=visitor, job_id=job.id))


def visitor_id(session: dict[str, Any]) -> str:
    """This browser's id, made the first time it opens a job page with an apply link."""
    if not session.get(VISITOR):
        session[VISITOR] = secrets.token_urlsafe(12)
    return session[VISITOR]


def clear_session(session: dict[str, Any]) -> None:
    """Empty the session, keeping only this browser's id."""
    vid = session.get(VISITOR)
    session.clear()
    if vid:
        session[VISITOR] = vid
