"""One email to people who signed up before accounts opened a hidden-job contact free (23 Dec 2026).

The owner approved the text and asked for it to go out as fast as possible. Each person gets it once,
newest sign-ups first, in the daytime in India (where nearly all of them are). Resend's free plan sends
100 emails a day in all, sign-in codes included, so FREE_CONTACT_EMAILS_PER_DAY stays under that. Nobody who opted
out, has Pro, or already used the free contact gets it. FREE_CONTACT_EMAILS_PER_DAY=0 stops it.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlencode

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonar.models import Application, Job, User
from sonar.services import contact, mailer
from sonar.settings import get_settings

log = logging.getLogger("sonar.free_contact_email")
LAUNCHED = datetime(2026, 12, 22, 18, 52, tzinfo=timezone.utc)  # later sign-ups see it on the site
HOURS_UTC = range(4, 13)  # 9:30am to 6:30pm in India
PER_RUN = 100  # as many as the day's limit allows, in one go
GAP_SECONDS = 0.6  # stay under Resend's requests-per-second limit


def jobs_url(s: Session, user: User) -> str:
    """Hidden jobs of the kind they first applied to, else all of them."""
    from sonar.web.routes_discover import ROLES

    first = s.execute(select(Job.role_category, Job.market).join(Application, Application.job_id == Job.id)
                      .where(Application.user_id == user.id).order_by(Application.created_at, Application.id).limit(1)).first()
    q = {}
    if first and first.role_category in ROLES:
        q["role"] = first.role_category
    if first and first.market == "india":
        q["market"] = "india"
    q |= {"utm_source": "email", "utm_medium": "once", "utm_campaign": "free-contact"}
    return f"{get_settings().base_url.rstrip('/')}/hidden-jobs?{urlencode(q)}"


def compose(s: Session, user: User) -> dict:
    st = get_settings()
    first = (user.name or "").split(" ")[0].strip() or "there"
    unsub = f"{st.base_url.rstrip('/')}/email/unsubscribe?t={mailer.unsubscribe_token(user.id)}"
    who = "\n".join(x for x in (st.app_name, st.email_postal_address) if x)
    text = (f"Hi {first},\n\n"
            f"You signed up to {st.app_name} to reach the person behind a job post. Until now that needed Pro. "
            "Now your account opens one contact free: who posted the job, and their email or the original post.\n\n"
            f"Pick a job posted recently:\n{jobs_url(s, user)}\n\n"
            "If you'd rather have new jobs come to you, most job pages now offer a free weekly email of "
            "similar jobs. Enter your address there.\n\n"
            f"{who}\n\n"
            f"You got this one email because you have a {st.app_name} account. Stop emails: {unsub}\n")
    return {"subject": "One hidden job contact is free on your account", "text": text, "unsubscribe_url": unsub}


def waiting(s: Session, limit: Optional[int] = None) -> list[User]:
    """Who is still to get it, newest sign-ups first."""
    rows = s.scalars(select(User).where(
        User.role == "student", User.email.is_not(None), User.email != "", User.email_opt_out.is_(False),
        User.free_contact_email_at.is_(None), User.created_at < LAUNCHED).order_by(User.created_at.desc(), User.id.desc()))
    out = []
    for u in rows:
        if contact.free_left(u) > 0:
            out.append(u)
            if limit and len(out) >= limit:
                break
    return out


def send_some(now: Optional[datetime] = None) -> int:
    from sonar.db import session_scope
    from sonar.web.ratelimit import hit

    now = now or datetime.now(timezone.utc)
    per_day = get_settings().free_contact_emails_per_day
    if not mailer.enabled() or per_day <= 0 or now.hour not in HOURS_UTC:
        return 0
    with session_scope() as s:
        ids = [u.id for u in waiting(s, PER_RUN)]
    sent = 0
    for uid in ids:
        with session_scope() as s:
            user = s.get(User, uid, with_for_update=True)
            if not user or user.free_contact_email_at or user.email_opt_out:
                continue
            if hit("mail:free-contact", per_day, 86400, now=now):
                break
            mail = compose(s, user)
            try:
                mailer.send(user.email, mail["subject"], mail["text"], unsubscribe_url=mail["unsubscribe_url"])
            except mailer.MailError as e:
                log.warning("free contact email to user %s failed: %s", uid, e)
                break  # try again next run
            user.free_contact_email_at = now  # saved on its own, so a later failure never sends it twice
            sent += 1
        time.sleep(GAP_SECONDS)  # after the row is saved and unlocked
    if sent:
        log.info("sent %d free contact emails", sent)
    return sent
