"""One conversation engine for Telegram and WhatsApp.

Webhooks call `handle()` which only records the inbound event and queues work, so
the webhook returns fast and Telegram/Meta never retry because we were slow.
Replies go through the outbox like every other message.

Button payloads (short, to fit Telegram's 64-byte limit):
  af:<job> apply for me (send now)  a:<job>  apply with me (show draft)  sa:<app> send it
  tr:      start the free trial     sv:<job>  save for later
  r:<job>  find referral            sr:<req>  send referral ask   xr:<req> drop it
  s:<job>  skip                     b:<invite>:<i>  book interview slot
  t:<job>  tailor my resume for this
"""

from __future__ import annotations

import logging
import secrets
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from sonar import ai
from sonar.channels.base import Inbound
from sonar.db import session_scope
from sonar.models import Application, ChannelLink, Job, Match, Profile, ReferralRequest, SavedJob, User
from sonar.queue import enqueue
from sonar.security import sign, unsign
from sonar.services import actions, plans
from sonar.services.outbox import notify
from sonar.settings import get_settings

log = logging.getLogger("sonar.bot")

HELP = (
    "I watch LinkedIn, X and HN for hiring posts and message you the ones that fit, minutes after they go up.\n\n"
    "Apply for me sends your resume from your own Gmail right away. Apply with me shows you the email first. "
    "Get a referral finds someone at the company who offers referrals.\n\n"
    "Commands: jobs · status · plan · trial · pause · resume · help"
)


def link_token(channel: str, external_id: str) -> str:
    return sign("chat-link", {"c": channel, "x": external_id})


def read_link_token(token: str):
    return unsign("chat-link", token, max_age=7 * 24 * 3600)


def connect_code(user_id: int, ttl: int = 3600) -> str:
    """Deep link payload for 'Connect Telegram' (t.me/<bot>?start=<code>).
    Telegram allows only [A-Za-z0-9_-], max 64 chars: "<uid>-<expiry>-<hmac16>"."""
    import hashlib
    import hmac
    import time

    exp = int(time.time()) + ttl
    mac = hmac.new(get_settings().secret_key.encode(), f"tg:{user_id}:{exp}".encode(), hashlib.sha256).hexdigest()[:16]
    return f"{user_id}-{exp}-{mac}"


def read_connect_code(code: str):
    import hashlib
    import hmac
    import time

    try:
        uid, exp, mac = code.split("-")
        if int(exp) < time.time():
            return None
        good = hmac.new(get_settings().secret_key.encode(), f"tg:{uid}:{exp}".encode(), hashlib.sha256).hexdigest()[:16]
        return int(uid) if hmac.compare_digest(good, mac) else None
    except ValueError:
        return None


def handle(ev: Inbound) -> None:
    """Record the event and queue processing. Called from the webhook request."""
    with session_scope() as s:
        s.execute(insert(ChannelLink).values(
            channel=ev.channel, external_id=ev.external_id, display_name=ev.display_name[:200],
            last_inbound_at=datetime.now(timezone.utc),
        ).on_conflict_do_update(
            index_elements=["channel", "external_id"],
            set_={"last_inbound_at": datetime.now(timezone.utc)},
        ))
        enqueue(s, "chat_event", {
            "channel": ev.channel, "external_id": ev.external_id, "name": ev.display_name,
            "text": ev.text, "data": ev.data, "nonce": secrets.token_hex(4),
        })


def _reply(s, link: ChannelLink, key: str, text: str, buttons=None, links=None) -> None:
    if link.user_id:
        notify(s, link.user_id, key, text, buttons, links)
    else:
        # Not signed up yet: write to the outbox addressed to the chat directly.
        from sonar.models import OutboxMessage

        res = s.execute(insert(OutboxMessage).values(
            idempotency_key=key, channel=link.channel, user_id=None,
            payload={"to": link.external_id, "text": text, "buttons": buttons or [], "links": links or []},
        ).on_conflict_do_nothing().returning(OutboxMessage.id)).first()
        if res:
            enqueue(s, "deliver", {"outbox_id": res.id}, dedupe_key=f"deliver:{res.id}")


def process(payload: dict) -> None:
    channel, ext = payload["channel"], payload["external_id"]
    text = (payload.get("text") or "").strip()
    data = payload.get("data") or ""
    key = f"reply:{channel}:{ext}:{payload['nonce']}"
    base = get_settings().base_url

    with session_scope() as s:
        link = s.scalars(select(ChannelLink).where(
            ChannelLink.channel == channel, ChannelLink.external_id == ext)).first()

        # Telegram deep link from the dashboard: /start <code>
        if text.startswith("/start ") and channel == "telegram":
            uid = read_connect_code(text.split(" ", 1)[1].strip())
            if uid:
                link.user_id = int(uid)
                _reply(s, link, key, "Connected. I'll message you here when a job fits you.\n\n" + HELP)
                return

        if not link.user_id:
            url = f"{base}/start?t={link_token(channel, ext)}"
            _reply(s, link, key,
                   f"Hi {payload.get('name') or 'there'}! I find hidden jobs and internships minutes after "
                   "they're posted, write tailored applications for you, and find referrals.\n\n"
                   "Takes a minute to set up: sign in with Google and upload your resume.",
                   links=[{"label": "Set up", "url": url}])
            return

        uid = link.user_id
        if data:
            _handle_button(s, link, uid, data, key)
            return
        _handle_text(s, link, uid, text.lower(), key)


def _handle_button(s, link, uid: int, data: str, key: str) -> None:
    kind, _, arg = data.partition(":")
    if kind == "af":
        app, msg = actions.apply_now(s, uid, arg, approved=True)
        _reply(s, link, key, msg)
    elif kind == "tr":
        u = s.get(User, uid)
        _reply(s, link, key, plans.start_trial(u))
        if u and plans.effective_plan(u) == "trial":
            enqueue(s, "notify_matches", {"user_id": u.id}, dedupe_key=f"notify_matches:{u.id}")
    elif kind == "sv":
        s.execute(insert(SavedJob).values(user_id=uid, job_id=arg).on_conflict_do_nothing())
        _reply(s, link, key, "Saved. Find it under Saved on your dashboard.")
    elif kind == "a":
        app, msg = actions.apply_now(s, uid, arg, approved=False)
        buttons = [{"label": "Send it", "data": f"sa:{app.id}"}] if app.status == "draft" else None
        if app.status == "draft":
            buttons.append({"label": "Tailor resume", "data": f"t:{arg}"})
        _reply(s, link, key, msg, buttons)
    elif kind == "sa":
        app = s.get(Application, int(arg))
        if not app or app.user_id != uid:
            return
        actions.approve_application(s, app.id, uid)
        from sonar.services import contact

        to = app.to_email if contact.unlocked(s.get(User, uid), app.job) else "the poster"
        _reply(s, link, key, f"Sending to {to}…")
    elif kind == "fu" and arg.isdigit():
        _reply(s, link, key, actions.request_followup(s, int(arg), uid))
    elif kind == "rp" and arg.isdigit():
        _reply(s, link, key, actions.mark_replied(s, int(arg), uid))
    elif kind == "r":
        _reply(s, link, key, actions.request_referral(s, uid, arg))
    elif kind == "sr":
        _reply(s, link, key, actions.approve_referral(s, int(arg), uid))
    elif kind == "xr":
        req = s.get(ReferralRequest, int(arg))
        if req and req.user_id == uid and req.status == "draft":
            req.status = "declined"
        _reply(s, link, key, "Okay, dropped.")
    elif kind == "s":
        m = s.scalars(select(Match).where(Match.user_id == uid, Match.job_id == arg)).first()
        if m:
            m.status = "skipped"
        _reply(s, link, key, "Skipped.")
    elif kind == "b":
        inv_id, _, idx = arg.partition(":")
        _reply(s, link, key, actions.book_slot(s, int(inv_id), uid, int(idx or 0)))
    elif kind == "t":
        job = s.get(Job, arg)
        if not job:
            return
        student = actions._student(s, uid)
        if not ai.has_resume(student):
            _reply(s, link, key, "Add your resume first and I'll rewrite it for this job.",
                   links=[{"label": "Add my resume", "url": actions._dash(f"/jobs/{job.id}/tailor")}])
            return
        tr = ai.tailor_resume(student, actions._job(job))
        if not tr:
            _reply(s, link, key, "Couldn't rewrite your resume just now. Try again in a minute.")
            return
        msg = f"For {job.title}:\n" + (f"{tr.headline}\n\n" if tr.headline else "\n") + "\n".join(f"• {b}" for b in tr.bullets)
        if tr.missing_skills:
            msg += "\n\nThey also ask for: " + ", ".join(tr.missing_skills)
        _reply(s, link, key, msg)


def _handle_text(s, link, uid: int, text: str, key: str) -> None:
    user = s.get(User, uid)
    if text in ("pause", "stop"):
        user.alerts_paused = True
        _reply(s, link, key, "Paused. Say resume when you want jobs again.")
    elif text in ("resume", "start", "/start"):
        user.alerts_paused = False
        _reply(s, link, key, "You're on. I'll message you when something fits.")
    elif text in ("jobs", "/jobs"):
        for m in s.scalars(select(Match).where(Match.user_id == uid, Match.status.in_(["new", "notified"]))
                           .order_by(Match.created_at.desc()).limit(3)):
            m.status = "new"
        enqueue(s, "notify_matches", {"user_id": uid, "key_suffix": key}, dedupe_key=f"notify_matches:{uid}:{key}")
        _reply(s, link, key, "Pulling your latest matches…")
    elif text in ("status", "/status", "tracker"):
        counts = dict(s.execute(select(Application.status, func.count()).where(Application.user_id == uid)
                                .group_by(Application.status)).all())
        if not counts:
            _reply(s, link, key, "No applications yet.")
            return
        lines = [f"{k}: {v}" for k, v in sorted(counts.items())]
        _reply(s, link, key, "Your applications\n" + "\n".join(lines),
               links=[{"label": "Open tracker", "url": f"{get_settings().base_url}/app/applications"}])
    elif text in ("plan", "/plan"):
        _reply(s, link, key, plans.describe(user))
    elif text in ("trial", "/trial", "unlimited"):
        _reply(s, link, key, plans.start_trial(user))
        if plans.effective_plan(user) == "trial":
            enqueue(s, "notify_matches", {"user_id": user.id}, dedupe_key=f"notify_matches:{user.id}")
    else:
        _reply(s, link, key, HELP)
