"""Job alerts by email, for anyone, with no account.

An alert is a job list someone wants to hear about, kept as that page's own address
("/visa-sponsorship-jobs/software?exp=0-1"), so the email holds the same jobs as the page.

- They type an email under a list, and get one message with a link. Nothing else is sent until they open it.
- Free: the new jobs once a week. Pro (or trial): through the day, at most one email an hour, none overnight.
- Every email stops with one click, for that alert or for all of them.

Resend's free tier is 100 emails a day, shared with sign-in codes and checkout reminders, so alerts
and confirmations each have a daily cap. Pro alerts go first.
"""

from __future__ import annotations

import html
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import parse_qsl, urlencode, urlsplit

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from sonar import eligibility, fields, payments, quality
from sonar.models import AlertSubscription, Job, User
from sonar.security import sign, unsign
from sonar.services import mailer
from sonar.settings import get_settings

log = logging.getLogger("sonar.alerts")
WEEK = timedelta(days=7)
PRO_GAP = timedelta(hours=1)
QUIET_UTC = range(5, 11)  # midnight to 6am in New York
QUIET_UTC_INDIA = (18, 19, 20, 21, 22, 23, 0)  # 11:30pm to 6:30am in India
MAX_JOBS = 10  # in one email
MAX_ALERTS = 10  # per email address
RESEND_CONFIRM_AFTER = timedelta(minutes=10)
TOKEN_AGE = 365 * 86400


class AlertError(Exception):
    """Something to tell the person who asked."""


@dataclass(frozen=True)
class Watch:
    """One job list someone can follow."""

    path: str      # canonical address, with the experience and tech choices
    label: str     # "US software jobs at H-1B sponsors"
    filters: dict  # for routes_public._job_where


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------- which lists can be followed

def watch(path: str, exp: str = "", field: str = "", s: Optional[Session] = None) -> Optional[Watch]:
    """The list at this address, or None."""
    from sonar.web import routes_discover as d
    from sonar.web import routes_sponsors
    from sonar.web.routes_public import CITY_SLUGS, ROLE_LABELS

    url = urlsplit(path or "")
    q = dict(parse_qsl(url.query))
    exp, field = exp or q.get("exp", ""), field or q.get("field", "")
    parts = [p for p in url.path.split("/") if p]
    if not parts or len(url.path) > 160:
        return None
    head, rest = parts[0], parts[1:]
    role = rest[0] if rest and rest[0] in d.ROLES else ""
    label, filters = "", {}
    if head == "visa-sponsorship-jobs" and len(rest) <= 2:
        page = routes_sponsors.sponsor_filters(*rest)
        if page:
            label, filters = page
    elif head == "hiring" and len(rest) == 1 and s is not None:
        name = routes_sponsors.company_name(s, rest[0])
        if name:
            label, filters = f"{name} jobs", {"extra": routes_sponsors.company_is(rest[0])}
    elif head in ("us-jobs", "europe-jobs", "india-jobs") and (not rest or role and len(rest) == 1):
        market, place = {"us-jobs": ("us", "US"), "europe-jobs": ("europe", "Europe"),
                         "india-jobs": ("india", "India")}[head]
        label, filters = f"{place} {d.lc(ROLE_LABELS[role]) + ' ' if role else ''}jobs", {"market": market, "role": role}
    elif head == "remote-jobs" and role and len(rest) == 2 and rest[1] in ("us", "europe"):
        label = f"Remote {d.lc(ROLE_LABELS[role])} jobs open to {d.REMOTE_FOR[rest[1]][1]}"
        filters = {"remote": True, "role": role, "open_to": rest[1]}
    elif head == "remote-jobs-in" and rest and rest[0] != "india" and len(rest) <= 2 \
            and (rest[0] == d.WORLDWIDE or rest[0] in eligibility.COUNTRIES) \
            and (len(rest) == 1 or rest[1] in eligibility.TITLES):
        label = d._remote_h1(*rest)
        filters = {"remote": True, "open_to": rest[0]}
        if len(rest) == 2:
            filters["extra"] = Job.title.op("~*")(eligibility.title_sql(rest[1]))
    elif head == "jobs-in" and rest and len(rest) <= 2:
        city = CITY_SLUGS.get(rest[0], "")
        role = rest[1] if len(rest) == 2 else ""
        if city and (not role or role in d.ROLES):
            label = f"{ROLE_LABELS[role] + ' jobs' if role else 'Jobs'} in {city}"
            filters = {"city": city, "city_exact": True, "role": role}
    elif head == "new-grad-jobs" and not rest:
        label, filters = "US new grad jobs", {"market": "us", "job_type": "full_time", "exp": "0-1"}
    elif head == "us-hidden-jobs" and not rest:
        label, filters = "US jobs from hiring posts", {"market": "us", "extra": Job.is_hidden.is_(True)}
    if not label:
        return None
    keep = {}
    if field in fields.LABELS and not filters.get("role"):
        filters["field"] = keep["field"] = field
        label += " (tech)" if field == fields.TECH else " (non-tech)"
    if exp in quality.BANDS and not filters.get("exp"):
        filters["exp"] = keep["exp"] = exp
        label += f", {quality.BANDS[exp][0].split(', ')[-1]}"
    return Watch("/" + "/".join(parts) + ("?" + urlencode(sorted(keep.items())) if keep else ""), label, filters)


def for_job(job) -> str:
    """The list to offer under one job: the sponsor list for a sponsor's job, else its place and role."""
    from sonar.markets import INDIAN_CITIES
    from sonar.web.deps import slugify
    from sonar.web.routes_discover import ROLES

    role = f"/{job.role_category}" if job.role_category in ROLES else ""
    if job.market == "us":
        sponsor = job.visa != "no" and (job.visa == "yes" or job.h1b)
        return ("/visa-sponsorship-jobs" if sponsor else "/us-jobs") + role
    if job.market == "india":
        city = next((c for c in job.cities or [] if c in INDIAN_CITIES), "")
        return (f"/jobs-in/{slugify(city)}" if city else "/india-jobs") + role
    return f"/europe-jobs{role}" if job.market == "europe" else ""


# ---------------------------------------------------------------- links in the emails

def confirm_token(sub_id: int) -> str:
    return sign("alert-confirm", sub_id)


def read_confirm_token(t: str) -> Optional[int]:
    d = unsign("alert-confirm", t or "", 14 * 86400)
    return d if isinstance(d, int) else None


def manage_token(sub_id: int) -> str:
    return sign("alert-manage", sub_id)


def read_manage_token(t: str) -> Optional[int]:
    d = unsign("alert-manage", t or "", TOKEN_AGE)
    return d if isinstance(d, int) else None


def _url(path: str, **q) -> str:
    base = get_settings().base_url.rstrip("/")
    return f"{base}{path}" + (("&" if "?" in path else "?") + urlencode(q) if q else "")


# ---------------------------------------------------------------- asking, confirming, stopping

def ask(s: Session, email: str, w: Watch, *, verified: bool = False, country: str = "", ref: str = "") -> AlertSubscription:
    """Save the alert. verified: a signed-in person using their own address, so no confirmation email."""
    now = _now()
    sub = s.scalar(select(AlertSubscription).where(AlertSubscription.email == email, AlertSubscription.keywords == w.path)
                   .with_for_update())
    if not sub:
        have = s.scalar(select(func.count()).select_from(AlertSubscription).where(
            AlertSubscription.email == email, AlertSubscription.stopped_at.is_(None))) or 0
        if have >= MAX_ALERTS:
            raise AlertError(f"That address already has {MAX_ALERTS} alerts. Stop one first, from any alert email.")
        sub = AlertSubscription(email=email, keywords=w.path, market="", country=country[:8], ref_source=ref[:100])
        s.add(sub)
        s.flush()
    if verified:
        if sub.stopped_at or not sub.confirmed_at:
            sub.confirmed_at, sub.stopped_at, sub.last_sent_at = now, None, None
        return sub
    if sub.confirm_sent_at and sub.confirm_sent_at > now - RESEND_CONFIRM_AFTER:
        return sub  # the link is already in their inbox
    from sonar.web.ratelimit import hit

    # Counted per address too, across every list, so nobody can fill a stranger's inbox.
    if hit(f"mail:confirm:{email}", 5, 86400):
        raise AlertError("We've already sent that address a few links today. Check the inbox and spam folder.")
    # India sends most of the visitors; half the day's emails stay free for everyone else.
    if country == "IN" and hit("mail:confirm:in", max(1, get_settings().alert_confirms_per_day // 2), 86400):
        raise AlertError("We can't send more confirmation emails today. Sign in with Google instead, then ask again.")
    if hit("mail:confirm", get_settings().alert_confirms_per_day, 86400):
        raise AlertError("We can't send more confirmation emails today. Sign in with Google instead, then ask again.")
    link = _url("/alerts/confirm", t=confirm_token(sub.id))
    text = (f"Open this link to start your job alert:\n{link}\n\n"
            f"{w.label}, once a week. Every email has a link that stops it.\n\n"
            "If you didn't ask for this, ignore this email and nothing more will come.\n\nHiringSonar\n")
    try:
        mailer.send(email, "Confirm your job alert", text)
    except mailer.MailError as e:
        log.warning("alert confirmation failed: %s", e)
        raise AlertError("We couldn't send the email just now. Please try again in a minute.") from e
    sub.confirm_sent_at = now
    return sub


def confirm(s: Session, sub_id: int) -> Optional[AlertSubscription]:
    sub = s.get(AlertSubscription, sub_id)
    if sub and (not sub.confirmed_at or sub.stopped_at):
        # Opening an old link again after stopping starts it again: they clicked it themselves.
        sub.confirmed_at, sub.stopped_at, sub.last_sent_at = _now(), None, None
    return sub


def stop(s: Session, email: str, sub_id: Optional[int] = None) -> int:
    """Stop one alert, or every alert for this address."""
    where = [AlertSubscription.email == email, AlertSubscription.stopped_at.is_(None)]
    if sub_id is not None:
        where.append(AlertSubscription.id == sub_id)
    return s.execute(update(AlertSubscription).where(*where).values(stopped_at=_now())).rowcount


def live(s: Session, email: str) -> list[tuple[AlertSubscription, Watch]]:
    rows = s.scalars(select(AlertSubscription).where(
        AlertSubscription.email == email, AlertSubscription.confirmed_at.is_not(None),
        AlertSubscription.stopped_at.is_(None)).order_by(AlertSubscription.id)).all()
    return [(r, w) for r in rows if (w := watch(r.keywords, s=s))]


def pro_until(s: Session, email: str) -> Optional[datetime]:
    """When this address's Pro ends, or None. Counts Pro paid for as a guest and not yet claimed by signing in."""
    now = _now()
    ends = [u.plan_until for u in s.scalars(select(User).where(func.lower(User.email) == email))
            if u.plan in ("trial", "unlimited") and u.plan_until]
    P = payments.Payment
    for p in s.scalars(select(P).where(P.status == "paid", P.user_id.is_(None), func.lower(P.email) == email,
                                       P.kind.in_(payments.PRO_USD + payments.PRO_INR))):
        ends.append((p.paid_at or now) + timedelta(days=payments.PRODUCTS[p.kind].days))
    end = max(ends, default=None)
    return end if end and end > now else None


# ---------------------------------------------------------------- the email

def _facts(job) -> str:
    from sonar.web.deps import loc_short, pay_short, row_facts

    bits = [loc_short(job.location, job.remote), pay_short(job.salary_range), *row_facts(job)]
    if job.market == "us":
        if job.visa == "yes":
            bits.append("posting offers sponsorship")
        elif job.h1b and job.visa != "no":
            bits.append(f"{job.h1b:,} H-1B approved in {_h1b_year()}")
    return " · ".join(b for b in bits if b)


def _h1b_year() -> int:
    from sonar import h1b

    return h1b.YEAR


def compose(sub: AlertSubscription, w: Watch, jobs: list, total: int, pro: bool, first: bool) -> dict:
    """subject, text, html and the stop link for one alert email."""
    from sonar.web.deps import slugify

    utm = {"utm_source": "email", "utm_medium": "alert", "utm_campaign": "pro" if pro else "weekly"}
    t = manage_token(sub.id)
    stop_url, manage_url = _url("/alerts/stop", t=t), _url("/alerts", t=t)
    lead = jobs[0]
    top = f"{lead.title} at {lead.company}" if lead.company else lead.title
    if pro:
        subject = top if total == 1 else f"{top}, and {total - 1} more"
    else:
        subject = f"{total:,} new: {w.label}" if total > 1 else top
    intro = (f"{total:,} new {'job' if total == 1 else 'jobs'} for “{w.label}”"
             + ("" if pro and not first else " in the last 7 days") + ".")
    rows_t, rows_h = [], []
    for j in jobs:
        url = _url(f"/jobs/{j.id}/{slugify(f'{j.title} {j.company}')}", **utm)
        name = f"{j.title} at {j.company}" if j.company else j.title
        rows_t.append(f"{name}\n{_facts(j)}\n{url}")
        rows_h.append(f'<tr><td style="padding:12px 0;border-top:1px solid #e8e8ee">'
                      f'<a href="{html.escape(url)}" style="color:#0a0a0a;font-weight:700;text-decoration:none">{html.escape(j.title)}</a>'
                      f'<br><span style="color:#55555f;font-size:14px">{html.escape(" · ".join(x for x in (j.company, _facts(j)) if x))}</span></td></tr>')
    more_url = _url(w.path, **utm)
    more = f"See all {total:,}" if total > len(jobs) else "See the full list"
    note, note_h = "", ""
    if not pro:
        cur = "INR" if sub.country == "IN" else "USD"
        plan = next((p for p in (payments.PRO_INR if cur == "INR" else payments.PRO_USD) if payments.enabled(p)), "")
        note = "Your next one comes in a week."
        note_h = f'<p style="margin:20px 0 0;color:#55555f;font-size:14px">{note}</p>'
        if plan:
            offer = (f"Pro sends new ones through the day instead: {payments.price(plan)} for "
                     f"{payments.PRODUCTS[plan].days} days, one payment, never renews.")
            note = f"{note} {offer}\n{manage_url}"
            note_h = (f'<p style="margin:20px 0 0;color:#55555f;font-size:14px">Your next one comes in a week. {html.escape(offer)} '
                      f'<a href="{html.escape(manage_url)}" style="color:#5b2be0">Get them sooner</a></p>')
    tail = "Past H-1B approvals (USCIS) don't promise sponsorship for one job, so ask the recruiter early." if any(
        j.market == "us" and j.h1b for j in jobs) else ""
    who = " · ".join(x for x in (get_settings().app_name, get_settings().email_postal_address) if x)
    text = "\n\n".join(x for x in (intro, *rows_t, f"{more}: {more_url}", note, tail,
                                   f"You asked for this alert on {get_settings().base_url}. Stop it: {stop_url}\n{who}") if x) + "\n"
    body = (f'<div style="max-width:560px;margin:0 auto;padding:24px 16px;font:16px/1.5 -apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;color:#0a0a0a">'
            f'<p style="margin:0 0 16px">{html.escape(intro)}</p>'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="font-size:16px">{"".join(rows_h)}</table>'
            f'<p style="margin:16px 0 0"><a href="{html.escape(more_url)}" style="display:inline-block;background:#0a0a0a;color:#fff;'
            f'padding:11px 18px;border-radius:10px;font-weight:700;text-decoration:none">{more}</a></p>{note_h}'
            + (f'<p style="margin:12px 0 0;color:#55555f;font-size:14px">{tail}</p>' if tail else "")
            + f'<p style="margin:28px 0 0;color:#77777f;font-size:13px">You asked for this alert on HiringSonar. '
              f'<a href="{html.escape(stop_url)}" style="color:#77777f">Stop it</a> or '
              f'<a href="{html.escape(manage_url)}" style="color:#77777f">see your alerts</a>.<br>{html.escape(who)}</p></div>')
    return {"subject": subject[:150], "text": text, "html": body, "unsubscribe_url": stop_url}


# ---------------------------------------------------------------- sending

def _due(sub: AlertSubscription, pro: bool, now: datetime) -> bool:
    if sub.last_sent_at is None:
        return True  # the first one goes out right after they confirm, whatever the hour
    if now.hour in (QUIET_UTC_INDIA if sub.country == "IN" else QUIET_UTC):
        return False
    return sub.last_sent_at <= now - (PRO_GAP if pro else WEEK)


def _new_jobs(s: Session, w: Watch, since: datetime) -> tuple[list, int]:
    """(the best few new jobs on this list, how many there are). Core tech roles first on tech lists, then
    companies with a real sponsoring record, one job per company before anyone's second, newest first."""
    from sonar.web.routes_public import _job_where

    where = _job_where(s, days=7, **w.filters) & (Job.created_at > since)
    rows = s.execute(select(Job.id, Job.company, Job.rank, Job.visa, Job.h1b).where(where)
                     .order_by(Job.posted_at.desc(), Job.id).limit(500)).all()
    total = len(rows) if len(rows) < 500 else s.scalar(select(func.count()).select_from(Job).where(where))
    tech = w.filters.get("role") in ("software", "data") or w.filters.get("field") == fields.TECH
    sponsors = w.filters.get("visa") == "sponsors"
    seen: dict[str, int] = {}
    keyed = []
    for i, r in enumerate(rows):
        weak = sponsors and r.visa != "yes" and r.h1b < 10
        off = tech and r.rank != quality.CORE
        nth = seen[r.company.lower()] = seen.get(r.company.lower(), 0) + 1
        keyed.append((off, nth > 1, weak, nth, i, r.id))
    ids = [k[-1] for k in sorted(keyed)[:MAX_JOBS]]
    found = {j.id: j for j in s.scalars(select(Job).where(Job.id.in_(ids)))} if ids else {}
    return [found[i] for i in ids if i in found], total


def send_due(now: Optional[datetime] = None) -> int:
    """Send every alert that is due. Each one is saved on its own, so a crash never sends one twice."""
    from sonar.db import session_scope
    from sonar.web.ratelimit import hit

    if not mailer.enabled():
        return 0
    now = now or _now()
    with session_scope() as s:
        subs = s.scalars(select(AlertSubscription).where(
            AlertSubscription.confirmed_at.is_not(None), AlertSubscription.stopped_at.is_(None))
            .order_by(AlertSubscription.last_sent_at.asc().nulls_first())).all()
        pros = {e: pro_until(s, e) is not None for e in {x.email for x in subs}}
        queue = [x.id for x in sorted((x for x in subs if _due(x, pros[x.email], now)), key=lambda x: not pros[x.email])]
    sent = failed = 0
    for sub_id in queue:
        with session_scope() as s:
            sub = s.get(AlertSubscription, sub_id, with_for_update=True)
            if not sub or sub.stopped_at:
                continue
            pro, first = pros[sub.email], sub.last_sent_at is None
            w = watch(sub.keywords, s=s)
            if not w:
                continue
            jobs, total = _new_jobs(s, w, sub.last_sent_at or now - WEEK)
            if not jobs:
                continue  # nothing to say; look again next time
            if hit("mail:alerts", get_settings().alert_emails_per_day, 86400):
                log.warning("alert emails: daily cap reached, %d left for later", len(queue) - sent)
                break
            mail = compose(sub, w, jobs, total, pro, first)
            try:
                mailer.send(sub.email, mail["subject"], mail["text"], unsubscribe_url=mail["unsubscribe_url"], html=mail["html"])
            except mailer.MailError as e:
                log.warning("alert %s failed: %s", sub.id, e)
                failed += 1
                if failed >= 3:
                    break
                continue
            sub.last_sent_at = now
            sent += 1
    if sent:
        log.info("sent %d job alert emails", sent)
    return sent
