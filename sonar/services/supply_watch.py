"""Tell the admins when hiring posts stop coming in.

Hidden jobs (hiring posts on LinkedIn and X) are what people pay for, and they come through
scrapers that can break quietly: a search that starts returning nothing, a blocked IP, a
library that stops working. Every half hour the scheduler asks when the newest post from
each source was saved. If that is longer ago than STALL_ALERT_HOURS (X gets twice as long,
it is quieter), each admin with a linked Telegram or WhatsApp chat gets one message for
that stall, with the scraper's last error if it had one. When posts flow again and stop
again later, that is a new stall and a new message.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonar.models import Job, Task, User
from sonar.services.outbox import notify
from sonar.settings import get_settings

log = logging.getLogger("sonar.supply_watch")

SOURCES = {"linkedin": ("LinkedIn", 1.0), "x": ("X", 2.0)}


def _admins(s: Session) -> list[User]:
    emails = get_settings().admin_email_set
    if not emails:
        return []
    return list(s.scalars(select(User).where(func.lower(User.email).in_(emails))))


def stalled_sources(s: Session, now: Optional[datetime] = None) -> list[dict]:
    """Sources whose newest saved post is older than the alert threshold."""
    hours = get_settings().stall_alert_hours
    if hours <= 0:
        return []
    now = now or datetime.now(timezone.utc)
    out = []
    for source, (label, factor) in SOURCES.items():
        last = s.scalar(select(func.max(Job.created_at)).where(Job.is_hidden.is_(True), Job.source == source))
        if last is None:
            continue  # never ran here: nothing to compare with
        gap = now - last
        if gap < timedelta(hours=hours * factor):
            continue
        err = s.scalar(select(Task.last_error).where(Task.kind == f"scrape_{source}", Task.last_error != "")
                       .order_by(Task.id.desc()).limit(1)) or ""
        out.append({"source": source, "label": label, "last": last, "hours": int(gap.total_seconds() // 3600),
                    "error": err.strip().splitlines()[-1][:200] if err.strip() else ""})
    return out


def check(s: Session, now: Optional[datetime] = None) -> int:
    """Alert the admins about each new stall. Returns how many messages were queued."""
    stalls = stalled_sources(s, now)
    if not stalls:
        return 0
    admins = _admins(s)
    sent = 0
    for st in stalls:
        text = (f"HiringSonar: no new {st['label']} hiring posts for {st['hours']} hours. "
                f"The last one was saved {st['last']:%d %b, %H:%M} UTC.")
        if st["error"]:
            text += f"\nLast scraper error: {st['error']}"
        log.warning(text.replace("\n", " "))
        key = f"stall:{st['source']}:{st['last'].isoformat()}"  # one message per stall
        for admin in admins:
            if notify(s, admin.id, key, text):
                sent += 1
    if stalls and not sent:
        log.warning("hiring posts have stalled but no admin has a linked chat (ADMIN_EMAILS + Telegram)")
    return sent
