"""What the product *does* for a student: alert, apply, refer, follow up, book interviews.

Called from chat button taps, the web dashboard, and queue handlers, so every function
takes a Session and leaves commit to the caller (except the Gmail send paths, which
need a committed "sending" marker before talking to Google; see send_application).
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import joinedload

from sonar import ai
from sonar.db import session_scope
from sonar.matching import AUTO_APPLY_MAX_AGE  # never auto-send to a post older than this
from sonar.models import (
    Application, InterviewInvite, Job, Match, Opening, Profile, ReferralRequest, Referrer, Task, User,
)
from sonar.queue import PermanentError, enqueue
from sonar.services import gmail
from sonar.services import plans
from sonar.services.outbox import notify
from sonar.settings import get_settings

log = logging.getLogger("sonar.actions")


def now() -> datetime:
    return datetime.now(timezone.utc)


def _student(s, user_id: int) -> dict:
    u = s.get(User, user_id)
    p = s.get(Profile, user_id)
    return {
        "name": u.name if u else "",
        "email": u.email if u else "",
        "resume_text": p.resume_text if p else "",
        "resume_path": p.resume_path if p else "",
        "skills": p.skills if p else [],
        "career_profile": (p.career_profile or {}) if p else {},
    }


def _job(job: Job) -> dict:
    return {c: getattr(job, c) for c in (
        "id", "title", "company", "raw_text", "summary", "skills", "work_profile",
        "poster_name", "post_url", "direct_email", "apply_contact")}


def _dash(path: str = "") -> str:
    return f"{get_settings().base_url}/app{path}"


def _age(job: Job) -> str:
    mins = int((now() - job.posted_at).total_seconds() // 60)
    if mins < 60:
        return f"{mins} min old"
    if mins < 1440:
        return f"{mins // 60}h old"
    return f"{mins // 1440}d old"


# ---------------------------------------------------------------- alerts

def notify_matches(s, user_id: int, max_items: int = 3, digest: bool = False, key_suffix: str = "") -> int:
    user = s.get(User, user_id)
    if not user or user.alerts_paused:
        return 0
    rows = s.scalars(
        select(Match).where(Match.user_id == user_id, Match.status == "new")
        .order_by(Match.score.desc(), Match.created_at.desc()).with_for_update(skip_locked=True)
    ).all()
    if not rows:
        return 0
    if digest:
        day = now().strftime("%Y-%m-%d")
        n = len(rows)
        notify(s, user_id, f"digest:{user_id}:{day}",
               f"Your daily matches: {n} new {'job' if n == 1 else 'jobs'}."
               + (f" The best {max_items} are below." if n > max_items else ""))
    from sonar.services import contact

    for m in rows[:max_items]:
        job = m.job
        shown = contact.view(job, user)  # free plan: no poster contact in the alert
        where = "not on any job portal" if job.is_hidden else job.source
        text = (
            f"{job.company or 'A company'} is hiring: {job.title}\n"
            f"{job.location or 'Location not stated'} · {_age(job)} · {where}\n"
            + (f"Why you: {', '.join(m.reasons)}\n" if m.reasons else "")
            + f"\n{shown.summary[:300]}"
        )
        base_url = get_settings().base_url
        # WhatsApp shows the first three; Telegram shows all.
        if shown.contact_locked:
            buttons = ([{"label": "Write application", "data": f"a:{job.id}"}] if job.has_email else []) + [
                {"label": "Get a referral", "data": f"r:{job.id}"},
                {"label": "Skip", "data": f"s:{job.id}"},
            ]
            links = [
                {"label": "See the job", "url": f"{base_url}/jobs/{job.id}"},
                {"label": "See the contact free", "url": f"{base_url}/jobs/{job.id}/contact"} if contact.free_left(user)
                else {"label": "Unlock contact (Pro)", "url": f"{base_url}/app/settings?next=/jobs/{job.id}#plan"},
            ]
        else:
            buttons = (
                [{"label": "Apply for me", "data": f"af:{job.id}"},
                 {"label": "Apply with me", "data": f"a:{job.id}"}] if job.direct_email else []
            ) + [
                {"label": "Get a referral", "data": f"r:{job.id}"},
                {"label": "Skip", "data": f"s:{job.id}"},
            ]
            links = [{"label": "Open post" if job.is_hidden else "Open listing",
                      # Chat has no sign-in, so a counted link goes to the job page, which shows what's left.
                      "url": f"{base_url}/jobs/{job.id}" if contact.metered(user, job) else shown.post_url or f"{base_url}/jobs/{job.id}"}]
        msg_key = f"match:{m.id}:{key_suffix}" if key_suffix else f"match:{m.id}"
        notify(s, user_id, msg_key, text, buttons, links=links,
               template_params=[f"{job.title} at {job.company or 'a company'} ({_age(job)})"])
        m.status = "notified"
        m.notified_at = now()
    if len(rows) > max_items:
        notify(s, user_id, f"more:{user_id}:{rows[max_items].id}",
               f"+{len(rows) - max_items} more matches waiting.", links=[{"label": "See all", "url": _dash()}])
        for m in rows[max_items:]:
            m.status = "notified"
            m.notified_at = now()
    if digest:
        notify(s, user_id, f"digest-pro:{user_id}:{now():%Y-%m-%d}",
               "Hiring posts fill up fast. With Pro you get each match the minute it's posted, "
               "often before anyone else has replied.", links=[{"label": "Get Pro", "url": _dash("/settings#plan")}])
    return min(len(rows), max_items)


def send_trial_nudges(s, at: Optional[datetime] = None) -> int:
    """Remind trial users on Telegram/WhatsApp right before their trial ends, and once after it expires."""
    at = at or now()
    rows = s.scalars(
        select(User).where(
            User.plan == "trial",
            User.plan_until.is_not(None),
            User.alerts_paused.is_(False),
            User.plan_until >= at - timedelta(hours=72),
            User.plan_until <= at + timedelta(hours=24),
        )
    ).all()
    sent = 0
    for u in rows:
        if u.plan_until > at:
            if notify(s, u.id, f"trial-ending:{u.id}",
                      "Your Pro trial ends tomorrow. Keep instant alerts and hidden job contacts — "
                      "one payment, never renews.",
                      links=[{"label": "Get Pro", "url": _dash("/settings#plan")}]):
                sent += 1
        else:
            if notify(s, u.id, f"trial-ended:{u.id}",
                      "Your Pro trial ended. Alerts are back to one daily digest and hidden contacts are locked. "
                      "Upgrade anytime to turn instant alerts back on.",
                      links=[{"label": "Get Pro", "url": _dash("/settings#plan")}]):
                sent += 1
    return sent


def send_digests(s, at: Optional[datetime] = None) -> int:
    """Send today's digest to free users whose morning it is. Runs a few times an hour; each
    person gets one a day because last_digest_at must be 20+ hours old."""
    at = at or now()
    send_trial_nudges(s, at=at)
    st = get_settings()
    if st.free_alerts != "digest":
        return 0
    has_new = select(Match.id).where(Match.user_id == User.id, Match.status == "new").exists()
    rows = s.execute(
        select(User, Profile.markets).join(Profile, Profile.user_id == User.id)
        .where(User.alerts_paused.is_(False), has_new,
               or_(User.last_digest_at.is_(None), User.last_digest_at < at - timedelta(hours=20)))
    ).all()
    sent = 0
    for user, markets in rows:
        if plans.instant_alerts(user) or plans.digest_hour(markets) != at.hour:
            continue
        user.last_digest_at = at
        if notify_matches(s, user.id, max_items=st.digest_max_items, digest=True):
            sent += 1
    return sent


# ---------------------------------------------------------------- applications

def prepare_application(s, user_id: int, job_id: str) -> Application:
    """Create (or return) the application draft for this job."""
    existing = s.scalars(select(Application).where(
        Application.user_id == user_id, Application.job_id == job_id)).first()
    if existing:
        return existing
    job = s.get(Job, job_id)
    if not job:
        raise PermanentError("job not found")
    student = _student(s, user_id)
    app = Application(user_id=user_id, job_id=job_id)
    if job.direct_email:
        from sonar.services import company_intel

        brief = company_intel.brief_for_job(s, job)
        email = ai.write_application(student, _job(job), company_brief=brief)
        app.to_email = job.direct_email
        app.subject = email.subject[:300]
        app.body = email.body
        app.status = "draft"
    else:
        # No email in the post: the student applies by DM or link; we track it.
        app.status = "manual"
    s.add(app)
    s.flush()
    m = s.scalars(select(Match).where(Match.user_id == user_id, Match.job_id == job_id)).first()
    if m:
        m.status = "applied"
    return app


def approve_application(s, app_id: int, user_id: int) -> Application:
    app = s.scalars(select(Application).where(
        Application.id == app_id, Application.user_id == user_id).with_for_update()).first()
    if not app:
        raise PermanentError("application not found")
    if app.status in ("draft", "failed"):
        app.status = "queued"
        app.error = ""
        enqueue(s, "send_application", {"application_id": app.id}, dedupe_key=f"send_app:{app.id}", max_attempts=4)
    return app


def sent_today(s, user_id: int) -> int:
    since = now().replace(hour=0, minute=0, second=0, microsecond=0)
    return s.scalar(select(func.count()).select_from(Application).where(
        Application.user_id == user_id, Application.sent_at >= since, Application.gmail_message_id != "")) or 0


def auto_sent_today(s, user_id: int) -> int:
    since = now().replace(hour=0, minute=0, second=0, microsecond=0)
    return s.scalar(select(func.count()).select_from(Application).where(
        Application.user_id == user_id, Application.auto.is_(True), Application.sent_at >= since,
        Application.gmail_message_id != "")) or 0


def send_application(app_id: int) -> None:
    """At-most-once Gmail send.
    Phase 1 commits status='sending'. Phase 2 calls Gmail. Phase 3 records the result.
    A retry that finds 'sending' means a worker died between 1 and 3: we cannot know
    whether Gmail sent it, so we stop and ask the student instead of risking a double send."""
    with session_scope() as s:
        app = s.scalars(select(Application).where(Application.id == app_id).with_for_update()).first()
        if not app:
            return
        if app.status == "sending":
            app.status = "failed"
            app.error = "Interrupted while sending. Check your Gmail Sent folder before retrying."
            notify(s, app.user_id, f"app_interrupted:{app.id}",
                   f"Your application for {app.job.title} may not have gone out. Check your Sent folder.",
                   links=[{"label": "Open dashboard", "url": _dash("/applications")}])
            return
        if app.status != "queued":
            return
        if app.auto and app.job.posted_at and app.job.posted_at < now() - AUTO_APPLY_MAX_AGE:
            # Waited past the daily limit for too long: a late application helps no one.
            app.status = "draft"
            app.error = ("Not sent automatically: the post was over 2 days old by the time your daily "
                         "limit reset. Send it yourself if you still want it.")
            return
        if not gmail.gmail_connected(s, app.user_id):
            app.status = "draft"
            notify(s, app.user_id, f"connect_gmail:{app.id}",
                   "Connect your Gmail once so I can send applications from your own address.",
                   links=[{"label": "Connect Gmail", "url": f"{get_settings().base_url}/auth/gmail"}])
            return
        owner = s.get(User, app.user_id)
        if sent_today(s, app.user_id) >= plans.daily_limit(owner):
            tomorrow = next_morning()
            app.status = "queued"
            enqueue(s, "send_application", {"application_id": app.id}, run_at=tomorrow,
                    dedupe_key=f"send_app_later:{app.id}")
            if plans.effective_plan(owner) == "free":
                buttons = None if not plans.trial_open(owner) else [{"label": "Try unlimited free", "data": "tr:"}]
                notify(s, app.user_id, f"allowance:{app.user_id}:{now():%Y%m%d}",
                       f"That's today's {plans.daily_limit(owner)} free applications. The rest go out tomorrow morning."
                       + ("" if not plans.trial_open(owner) else
                          f" Want unlimited for {'24 hours' if get_settings().trial_days == 1 else f'{get_settings().trial_days} days'}? No card, it just ends.")
                       + f" Or invite a friend: +{get_settings().invite_bonus_applies} a day for each one who joins.",
                       buttons, links=[{"label": "Invite a friend", "url": f"{get_settings().base_url}/app/settings#invite"}])
            return
        app.status = "sending"
        user_id, to, subject, body = app.user_id, app.to_email, app.subject, app.body
        p = s.get(Profile, user_id)
        user = s.get(User, user_id)
        resume, resume_name = (p.resume_path if p else ""), f"{(user.name or 'Resume').replace(' ', '_')}_Resume.pdf"

    try:
        with session_scope() as s:
            sent = gmail.send(s, user_id, to, subject, body, resume, resume_name)
    except PermanentError as e:
        with session_scope() as s:
            app = s.get(Application, app_id)
            app.status = "failed"
            app.error = str(e)
            notify(s, user_id, f"app_failed:{app_id}", f"Couldn't send your application: {e}.",
                   links=[{"label": "Fix it", "url": _dash("/applications")}])
        return
    except Exception as e:
        with session_scope() as s:
            app = s.get(Application, app_id)
            # Gmail answered with an error, so nothing was sent: safe to retry.
            app.status = "queued"
            app.error = str(e)[:1000]
        raise

    with session_scope() as s:
        app = s.get(Application, app_id)
        app.status = "sent"
        app.sent_at = now()
        app.gmail_message_id = sent.message_id
        app.gmail_thread_id = sent.thread_id
        app.rfc_message_id = sent.rfc_message_id
        app.error = ""
        app.next_followup_at = now() + timedelta(days=get_settings().followup_after_days)
        gmail_link = gmail.sent_link(sent.message_id, gmail.account_email(s, user_id))
        if app.auto:
            m = s.scalars(select(Match).where(Match.user_id == user_id, Match.job_id == app.job_id)).first()
            fit = f" ({m.score}% fit)" if m else ""
            text = (f"Auto-applied: {app.job.title} at {app.job.company or 'the company'}{fit}. "
                    f"Sent from your Gmail to {to} with your resume.")
        else:
            text = f"Done. Applied to {app.job.title} at {app.job.company} from your Gmail ({to})."
        notify(s, user_id, f"app_sent:{app_id}", text,
               links=[{"label": "See the email", "url": gmail_link},
                      {"label": "Open tracker", "url": _dash(f"/applications/{app_id}")}])


def apply_now(s, user_id: int, job_id: str, approved: bool) -> tuple[Application, str]:
    """Shared by chat + web. Returns the application and a message for the student."""
    from sonar.services import contact

    app = prepare_application(s, user_id, job_id)
    job = app.job or s.get(Job, job_id)
    shown = contact.view(job, s.get(User, user_id))
    if app.status == "manual":
        how = shown.apply_contact or shown.post_url or f"{get_settings().base_url}/jobs/{job.id}"
        return app, (f"This post has no email to apply to. Apply here: {how}\n"
                     "I've added it to your tracker. Want a referral too?")
    if app.status in ("sent", "sending", "queued"):
        return app, f"Already {app.status} for {job.title}."
    to = "the poster" if shown.contact_locked else app.to_email
    if approved:
        approve_application(s, app.id, user_id)
        return app, f"Sending your application for {job.title} to {to}…"
    return app, f"Here's what I'll send to {to}:\n\nSubject: {app.subject}\n\n{app.body}"


# ---------------------------------------------------------------- auto-apply

AUTO_APPLY_DELAY = timedelta(minutes=5)  # gather a burst of new matches, then send the best first


def next_morning() -> datetime:
    """09:00 IST tomorrow, when the daily allowance has reset."""
    return (now() + timedelta(days=1)).replace(hour=3, minute=30, second=0, microsecond=0)


def auto_apply_paused(s, p: Optional[Profile]) -> bool:
    """Auto-apply is on, but nothing can go out until Gmail is connected."""
    return bool(p and p.apply_mode == "auto" and not gmail.gmail_connected(s, p.user_id))


def schedule_auto_apply(s, user_id: int, delay: timedelta = AUTO_APPLY_DELAY, morning: bool = False) -> None:
    # The morning run has its own key: the run that schedules it still holds the usual one.
    enqueue(s, "auto_apply_user", {"user_id": user_id}, run_at=now() + delay,
            dedupe_key=f"auto_apply_{'morning' if morning else 'user'}:{user_id}", max_attempts=5)


def auto_apply_candidates(s, p: Profile, limit: int) -> list[Match]:
    """Strong, fresh, open matches with an email to send to and no application yet. Best fit first."""
    have = select(Application.job_id).where(Application.user_id == p.user_id)
    return s.scalars(
        select(Match).join(Job, Job.id == Match.job_id)
        .where(Match.user_id == p.user_id, Match.status.in_(("new", "notified")),
               Match.score >= p.auto_apply_min_score, Job.direct_email != "",
               Job.posted_at >= now() - AUTO_APPLY_MAX_AGE, Match.job_id.not_in(have))
        .order_by(Match.score.desc(), Job.posted_at.desc())
        .limit(limit)
    ).all()


def in_flight_today(s, user_id: int) -> int:
    """Sends already waiting to go out today: they count against the allowance too."""
    return s.scalar(select(func.count()).select_from(Application).where(
        Application.user_id == user_id, Application.status.in_(("queued", "sending")))) or 0


def run_auto_apply(user_id: int) -> int:
    """Send to the best-fit strong matches, up to what's left of today's allowance.
    Each one is written and queued in its own transaction, so an AI failure on the third
    keeps the first two. Whatever doesn't fit waits for tomorrow morning; by then anything
    older than AUTO_APPLY_MAX_AGE has dropped out of the candidates instead of going out late."""
    sent = 0
    while True:
        with session_scope() as s:
            p = s.get(Profile, user_id)
            user = s.get(User, user_id)
            if not p or not user or p.apply_mode != "auto" or not gmail.gmail_connected(s, user_id):
                return sent
            room = plans.daily_limit(user) - sent_today(s, user_id) - in_flight_today(s, user_id)
            if room <= 0:
                if auto_apply_candidates(s, p, 1):
                    schedule_auto_apply(s, user_id, next_morning() - now(), morning=True)
                return sent
            batch = auto_apply_candidates(s, p, 1)
            if not batch:
                return sent
            job_id = batch[0].job_id
        with session_scope() as s:
            app = prepare_application(s, user_id, job_id)
            if app.status == "draft":
                app.auto = True
                approve_application(s, app.id, user_id)
                sent += 1


# ---------------------------------------------------------------- follow-ups

MAX_FOLLOWUPS = 2


def followup_due(app: Application) -> bool:
    return (app.status == "sent" and bool(app.gmail_message_id) and app.followups_sent < MAX_FOLLOWUPS
            and app.next_followup_at is not None and app.next_followup_at <= now())


def process_followups(limit: int = 200) -> int:
    """Gmail is send-only, so we can't tell whether they replied. Ask the person instead."""
    with session_scope() as s:
        apps = s.scalars(select(Application).where(
            Application.status == "sent", Application.next_followup_at <= now(),
            Application.followup_asked_at.is_(None), Application.followups_sent < MAX_FOLLOWUPS,
        ).with_for_update(skip_locked=True).limit(limit)).all()
        for app in apps:
            if not app.gmail_message_id:
                continue
            app.followup_asked_at = now()
            n = app.followups_sent + 1
            notify(s, app.user_id, f"followup_ask:{app.id}:{n}",
                   f"No reply from {app.job.company or 'them'} about {app.job.title} yet? "
                   f"I can send a short {'second ' if n == 2 else ''}follow-up in the same thread.\n\n"
                   "If they already wrote back, tap They replied and I'll stop asking.",
                   buttons=[{"label": "Send follow-up", "data": f"fu:{app.id}"},
                            {"label": "They replied", "data": f"rp:{app.id}"}],
                   links=[{"label": "Open tracker", "url": _dash("/applications")}])
        return len(apps)


def request_followup(s, app_id: int, user_id: int) -> str:
    """The person said yes. Shared by chat and web."""
    app = s.get(Application, app_id)
    if not app or app.user_id != user_id:
        return "I couldn't find that application."
    if app.status != "sent":
        return f"That one is marked {app.status}, so no follow-up."
    if not followup_due(app):
        return "No follow-up is due for that one yet."
    enqueue(s, "followup", {"application_id": app.id}, dedupe_key=f"followup:{app.id}:{app.followups_sent + 1}")
    from sonar.services import contact

    to = app.to_email if contact.unlocked(s.get(User, user_id), app.job) else "the poster"
    return f"Sending a follow-up to {to} from your Gmail."


def mark_replied(s, app_id: int, user_id: int) -> str:
    app = s.get(Application, app_id)
    if not app or app.user_id != user_id:
        return "I couldn't find that application."
    if app.status == "sent":
        app.status = "replied"
    app.next_followup_at = None
    return f"Nice! Marked {app.job.title} at {app.job.company or 'the company'} as replied. No more follow-ups."


def followup(app_id: int) -> None:
    with session_scope() as s:
        app = s.scalars(select(Application).where(Application.id == app_id).with_for_update()).first()
        if not app or not followup_due(app):
            return
        body = ai.write_followup(_student(s, app.user_id), _job(app.job), app.body, app.followups_sent + 1)
        # Mark before sending: a crash here skips one follow-up rather than sending two.
        app.followups_sent += 1
        app.followup_asked_at = None
        app.next_followup_at = (now() + timedelta(days=get_settings().followup_after_days)
                                if app.followups_sent < MAX_FOLLOWUPS else None)
        user_id, to, subject, thread, first_id = (app.user_id, app.to_email, app.subject,
                                                  app.gmail_thread_id, app.rfc_message_id)
    with session_scope() as s:
        gmail.send(s, user_id, to, f"Re: {subject}", body, thread_id=thread, in_reply_to=first_id)


# ---------------------------------------------------------------- referrals

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


# A referrer must work at the company and offer to refer. Posts that only list openings,
# people asking for referrals, and "I cannot refer" all mention "refer" too.
_REF_WORD = re.compile(r"\brefer(?:ral|rals|ring|red)?\b", re.I)
_CANNOT_REFER = re.compile(
    r"\b(?:can ?not|can['’]?t|unable to|not able to|won['’]?t|don['’]?t|do not)\s+(?:give\s+|provide\s+|offer\s+)?refer", re.I)
_SEEKS_REFERRAL = re.compile(
    r"\b(?:looking for|need|seeking|requesting|asking for)\s+(?:a\s+)?referrals?\b|\bcan\s+(?:any(?:one|body)|someone)\s+refer\b"
    r"|#?open\s?to\s?work\b|\bnot the recruiter\b", re.I)
_OFFERS_REFERRAL = re.compile(
    r"\b(?:happy|glad|can|could|will|willing|able|looking|open)\s+to\s+(?:give\s+|help\s+with\s+)?refer(?:rals?)?\b"
    r"|\bi\s+(?:can|will|['’]ll)\s+refer(?:\s+you)?\b|\bi['’]ll\s+refer(?:\s+you)?\b|\breferring\s+(?:for|at)\b"
    r"|\b(?:dm|message|ping|reach\s+out(?:\s+to\s+me)?)\s+(?:me\s+)?for\s+(?:a\s+)?referrals?\b"
    r"|\breferrals?\s+(?:are\s+)?(?:open|available)\b|\bopen\s+for\s+referrals?\b"
    r"|\bcomment\s+['\"“”]?interested['\"“”]?\s+for\s+(?:a\s+)?referrals?\b"
    r"|\b(?:drop|share|send|dm)\s+(?:me\s+)?(?:your|ur)\s+(?:resume|cv)s?\b", re.I)


def _works_there(company: str, text: str, headline: str = "") -> bool:
    c = re.escape(company.strip())
    if headline and re.search(rf"(?:^|\bat\s+|\|\s*){c}\b", headline, re.I):
        return True
    return bool(re.search(
        rf"\b(?:i\s+(?:work|am working)\s+(?:at|in|with)|i['’]?m\s+at|we\s+at|my\s+team\s+at|our\s+[\w\s&–-]{{0,30}}team\s+at|join\s+(?:us|me|my team)\s+at)\s+{c}\b"
        rf"|\b(?:my|our)\s+(?:team|company|org)\b.{{0,80}}\b{c}\b|\b{c}\b.{{0,80}}\b(?:my|our)\s+team\b"
        rf"|\|\s*{c}\b|\bat\s+{c}\s*\|"
        r"|\bwe['’]?re\s+hiring\b|\bwe\s+are\s+hiring\b|\bmy\s+team\s+is\s+hiring\b", text, re.I | re.S))


def referrer_check(company: str, post: dict, *, use_ai: bool = True) -> Optional[dict]:
    """{"headline", "evidence"} when the poster is someone at `company` offering referrals, else None."""
    text = post.get("raw_text", "")
    key = ai.normalise_company(company)
    if not key or key not in re.sub(r"[^a-z0-9]+", "", f"{post.get('poster_headline', '')} {text}".lower()):
        return None
    if not _REF_WORD.search(text):
        return None
    if _CANNOT_REFER.search(text) or _SEEKS_REFERRAL.search(text):
        return None
    verdict = ai.check_referrer(company, post.get("poster_name", ""), text) if use_ai else None
    if verdict is not None:
        if not (verdict.works_at_company and verdict.offers_referrals):
            return None
        return {"headline": verdict.role[:300], "evidence": verdict.quote[:400]}
    m = _OFFERS_REFERRAL.search(text)
    if not m or not _works_there(company, text, post.get("poster_headline", "")):
        return None
    start = max(0, text.rfind(".", 0, m.start()) + 1)
    end = text.find(".", m.end())
    return {"headline": post.get("poster_headline", "")[:300],
            "evidence": " ".join(text[start:end if end != -1 else None].split())[:400]}


def save_referrers_from_posts(s, company: str, posts: list[dict], *, use_ai: bool = True) -> int:
    key = ai.normalise_company(company)
    n = 0
    for p in posts:
        ok = referrer_check(company, p, use_ai=use_ai)
        if not ok:
            continue
        emails = [e for e in EMAIL_RE.findall(p.get("raw_text", "")) if not e.endswith((".png", ".jpg"))]
        res = s.execute(insert(Referrer).values(
            company_key=key, company=company, name=p.get("poster_name", "")[:200],
            headline=ok["headline"], evidence=ok["evidence"], profile_url=p.get("poster_url", "")[:500],
            post_url=p["post_url"], email=(emails[0] if emails else ""),
        ).on_conflict_do_nothing().returning(Referrer.id))
        n += res.scalar() is not None
    return n


def harvest_referrers_from_jobs(s, company: str, *, use_ai: bool = False) -> int:
    """Check our own recently scraped LinkedIn/X posts for employees at `company` offering referrals."""
    key = ai.normalise_company(company)
    if not key:
        return 0
    rows = s.scalars(
        select(Job)
        .where(Job.source.in_(("linkedin", "x")), Job.raw_text.ilike("%refer%"), Job.company.ilike(f"%{company.strip()}%"))
        .order_by(Job.posted_at.desc())
        .limit(15)
    ).all()
    if not rows:
        return 0
    posts = [
        {"raw_text": j.raw_text, "poster_name": j.poster_name, "poster_headline": j.poster_title,
         "poster_url": j.poster_url, "post_url": j.post_url}
        for j in rows if ai.normalise_company(j.company) == key and _REF_WORD.search(j.raw_text or "")
    ]
    return save_referrers_from_posts(s, company, posts, use_ai=use_ai) if posts else 0


def cold_referral_kit(student: dict, job: Job) -> dict:
    """Fallback when no public 'happy to refer' post was found: a LinkedIn People Search link
    targeting employees at the company + a crisp, personalized referral DM ready to copy."""
    from urllib.parse import quote_plus
    from sonar import career

    role_kw = {
        "software": "Software Engineer", "data": "Data", "product": "Product Manager",
        "design": "Designer", "marketing": "Marketing", "sales": "Sales",
        "finance": "Finance", "hr": "Recruiter", "operations": "Operations",
    }.get(job.role_category or "", "Hiring")
    q = f"{job.company} {role_kw}".strip()
    skills = [ai.clean_human_text(s) for s in (student.get("skills") or []) if s][:3]
    me = ai.clean_human_text((student.get("name") or "").split(" ")[0] or "Me")
    company = ai.clean_human_text(job.company or "your team")
    title = ai.clean_human_text(job.title or "the open role")
    cp = student.get("career_profile") or {}
    proofs = career.select_proof_points(
        cp.get("proof_points") or [], student.get("resume_text") or "", _job(job), limit=1
    )
    if proofs:
        proof_line = ai.clean_human_text(proofs[0].get("summary") or "").rstrip(".")[:125] + "."
    elif skills:
        proof_line = f"I work hands on with {' '.join(skills)}."
    else:
        proof_line = "My background lines up with this role."
    role_link = f" and the role link ({job.post_url})" if job.post_url else ""
    dm = ai.clean_human_text(
        f"Hey\n\n"
        f"Saw {company} is hiring for {title} and noticed you are on the team. {proof_line}\n\n"
        f"Would you be open to referring me or pointing me to the right person? "
        f"Happy to share my resume{role_link}.\n\n"
        f"{me}"
    )
    return {
        "linkedin_url": f"https://www.linkedin.com/search/results/people/?keywords={quote_plus(q)}",
        "message": dm,
    }


SEARCHING_MSG = ("Looking for people at {company} who've posted that they give referrals. "
                 "Usually under 30 seconds.")


def request_referral(s, user_id: int, job_id: str) -> str:
    job = s.get(Job, job_id)
    if not job or not job.company:
        return "I can't tell which company this is, so I can't find a referrer."
    existing = s.scalars(select(ReferralRequest).where(
        ReferralRequest.user_id == user_id, ReferralRequest.job_id == job_id)).first()
    if existing:
        return f"Referral ask for {job.company} is already {existing.status}."
    co_key = ai.normalise_company(job.company)
    refs = s.scalars(select(Referrer).where(Referrer.company_key == co_key)
                     .order_by((Referrer.email != "").desc(), Referrer.found_at.desc()).limit(3)).all()
    if not refs:
        dedupe = f"find_referrers:{co_key}:{user_id}:{job_id}"
        in_flight = s.scalar(select(Task.id).where(
            Task.kind == "find_referrers",
            Task.status.in_(("queued", "running")),
            Task.dedupe_key.in_([dedupe, f"find_referrers:{co_key}:{user_id}"]),
        ).limit(1))
        if in_flight:
            return SEARCHING_MSG.format(company=job.company)
        # Fast local regex harvest from our own posts (zero AI / network calls so clicking Referral is instant).
        if harvest_referrers_from_jobs(s, job.company, use_ai=False):
            refs = s.scalars(select(Referrer).where(Referrer.company_key == co_key)
                             .order_by((Referrer.email != "").desc(), Referrer.found_at.desc()).limit(3)).all()
    if not refs:
        enqueue(s, "find_referrers", {"company": job.company, "user_id": user_id, "job_id": job_id},
                dedupe_key=f"find_referrers:{co_key}:{user_id}:{job_id}")
        return SEARCHING_MSG.format(company=job.company)
    ref = refs[0]
    from sonar.services import company_intel

    brief = company_intel.brief_for_job(s, job)
    email = ai.write_referral_ask(_student(s, user_id), _job(job),
                                  {"name": ref.name, "headline": ref.headline, "evidence": ref.evidence,
                                   "post_url": ref.post_url}, by_email=bool(ref.email), company_brief=brief)
    req = ReferralRequest(user_id=user_id, job_id=job_id, referrer_id=ref.id, subject=email.subject[:300],
                          message=email.body, status="draft" if ref.email else "manual")
    s.add(req)
    s.flush()
    m = s.scalars(select(Match).where(Match.user_id == user_id, Match.job_id == job_id)).first()
    if m and m.status != "applied":
        m.status = "referral"
    who = f"{ref.name} ({ref.headline[:80]})" if ref.headline else ref.name
    if ref.email:
        notify(s, user_id, f"ref_draft:{req.id}",
               f"Found {who}, who posted they refer at {job.company}.\n\nI'll send this from your Gmail:\n\n{email.body}",
               buttons=[{"label": "Send it", "data": f"sr:{req.id}"}, {"label": "Not now", "data": f"xr:{req.id}"}],
               links=[{"label": "Their post", "url": ref.post_url}])
        return f"Found {who}. Your message is ready below."
    notify(s, user_id, f"ref_manual:{req.id}",
           f"Found {who}, who posted they refer at {job.company}. They didn't share an email, so send "
           f"this as a LinkedIn message:\n\n{email.body}",
           links=[{"label": "Open their post", "url": ref.post_url}])
    return f"Found {who}. Copy the message below and send it on LinkedIn."


def approve_referral(s, req_id: int, user_id: int) -> str:
    req = s.scalars(select(ReferralRequest).where(
        ReferralRequest.id == req_id, ReferralRequest.user_id == user_id).with_for_update()).first()
    if not req or req.status != "draft":
        return "That referral ask was already handled."
    req.status = "approved"
    enqueue(s, "send_referral", {"request_id": req.id}, dedupe_key=f"send_ref:{req.id}", max_attempts=4)
    return f"Sending your referral ask to {req.referrer.name}…"


def send_referral(req_id: int) -> None:
    with session_scope() as s:
        req = s.scalars(select(ReferralRequest).where(ReferralRequest.id == req_id).with_for_update()).first()
        if not req or req.status != "approved":
            if req and req.status == "sending":
                req.status = "draft"  # interrupted: let the student re-approve after checking Sent
            return
        if not gmail.gmail_connected(s, req.user_id):
            req.status = "draft"
            notify(s, req.user_id, f"connect_gmail_ref:{req.id}", "Connect Gmail first, then tap Send again.",
                   links=[{"label": "Connect Gmail", "url": f"{get_settings().base_url}/auth/gmail"}])
            return
        req.status = "sending"
        user_id, to, subject, body = req.user_id, req.referrer.email, req.subject, req.message
        p = s.get(Profile, user_id)
        resume = p.resume_path if p else ""
    try:
        with session_scope() as s:
            sent = gmail.send(s, user_id, to, subject, body, resume, "Resume.pdf")
    except Exception:
        with session_scope() as s:
            s.get(ReferralRequest, req_id).status = "approved"
        raise
    with session_scope() as s:
        req = s.get(ReferralRequest, req_id)
        req.status = "sent"
        req.sent_at = now()
        req.gmail_thread_id = sent.thread_id
        notify(s, user_id, f"ref_sent:{req_id}",
               f"Sent. {req.referrer.name} at {req.job.company} has your referral ask.")


# ---------------------------------------------------------------- exclusive interviews

def invite(s, opening: Opening, user_id: int, slots: list[datetime], note: str = "", link: str = "") -> InterviewInvite:
    inv = s.scalars(select(InterviewInvite).where(
        InterviewInvite.opening_id == opening.id, InterviewInvite.user_id == user_id)).first()
    if inv:
        return inv
    inv = InterviewInvite(opening_id=opening.id, user_id=user_id, slots=[d.isoformat() for d in slots],
                          note=note, meeting_link=link)
    s.add(inv)
    s.flush()
    labels = [d.astimezone(timezone(timedelta(hours=5, minutes=30))).strftime("%a %d %b, %I:%M %p") for d in slots]
    notify(
        s, user_id, f"invite:{inv.id}",
        f"{opening.company.name} picked you for an interview: {opening.title}.\nYou never applied.\n"
        + (f"\n{note}\n" if note else "") + "\nPick a slot (IST):",
        buttons=[{"label": l, "data": f"b:{inv.id}:{i}"} for i, l in enumerate(labels)][:3],
        links=[{"label": "See all slots", "url": _dash(f"/interviews/{inv.id}")}],
        template_params=[f"{opening.company.name} wants to interview you for {opening.title}"],
    )
    return inv


def book_slot(s, invite_id: int, user_id: int, idx: int) -> str:
    inv = s.scalars(select(InterviewInvite).where(
        InterviewInvite.id == invite_id, InterviewInvite.user_id == user_id).with_for_update()).first()
    if not inv:
        return "Invite not found."
    if inv.status == "booked":
        return "You already booked this interview."
    if inv.status != "sent" or not (0 <= idx < len(inv.slots)):
        return "That slot isn't available."
    inv.status = "booked"
    inv.booked_slot = datetime.fromisoformat(inv.slots[idx])
    when = inv.booked_slot.astimezone(timezone(timedelta(hours=5, minutes=30))).strftime("%A %d %B, %I:%M %p IST")
    msg = f"Booked: {inv.opening.title} at {inv.opening.company.name}, {when}."
    if inv.meeting_link:
        msg += f"\nJoin: {inv.meeting_link}"
    return msg


def candidates_for_opening(s, opening: Opening, limit: int = 50) -> list[tuple[Profile, int, list[str]]]:
    """Students who fit an opening, best first. Reuses the job scorer."""
    from sonar import career
    from sonar.matching import score

    desc = opening.description or opening.brief or ""
    pseudo = Job(
        id="opening", title=opening.title, role_category=opening.role_category, job_type=opening.job_type,
        cities=opening.cities or [], remote=opening.remote, skills=opening.skills or [], level="fresher",
        summary=desc[:600], raw_text=desc,
        work_profile=career.analyze_job_text(
            title=opening.title, summary=desc[:600], raw_text=desc,
            skills=opening.skills or [], role_category=opening.role_category,
        ),
        stipend_min=opening.stipend_min, stipend_max=opening.stipend_max, posted_at=now(),
    )
    q = (select(Profile).options(joinedload(Profile.user))
         .where(Profile.visible_to_companies.is_(True), Profile.resume_text != ""))
    conds = [Profile.roles == []]
    if opening.role_category:
        conds.append(Profile.roles.contains([opening.role_category]))
        conds.append(Profile.career_profile["roles"].contains([opening.role_category]))
    if opening.skills:
        conds.append(Profile.skills.overlap(opening.skills))
    out = []
    for p in s.scalars(q.where(or_(*conds))):
        fit = score(pseudo, p)
        if not fit.blocked and fit.score >= 40:
            out.append((p, fit.score, fit.reasons))
    out.sort(key=lambda t: -t[1])
    return out[:limit]


def record_outcome(s, invite: InterviewInvite, outcome: str, feedback: str = "") -> None:
    """Company marks a candidate after the interview. Not-selected students always get the reason."""
    if outcome not in ("selected", "not_selected") or invite.outcome:
        return
    invite.outcome = outcome
    invite.feedback = feedback.strip()[:2000]
    opening = invite.opening
    company = opening.company.name if opening.company else "The company"
    if outcome == "selected":
        text = f"Good news: {company} selected you for {opening.title}. They'll be in touch at your email."
    else:
        text = (f"{company} went with someone else for {opening.title}.\n\nWhat they told us: "
                + (invite.feedback or "No reason given.")
                + "\n\nThis doesn't count against you for other roles.")
    notify(s, invite.user_id, f"outcome:{invite.id}", text)
