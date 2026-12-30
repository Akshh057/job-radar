"""Who may see the poster and how to reach them on a post-only job.

Post-only jobs (`job.is_hidden`: a hiring post on LinkedIn, X or Hacker News, not on any job
board) are the thing HiringSonar finds that others don't. The job itself (title, company,
place, pay, what they ask for, the post's own words) stays open to everyone. Who posted it and
how to reach them is Pro: the poster's name, title and profile, the email, the DM or apply
contact, and the link to the original post (which shows all of that).

Career-page and job-board jobs show everything, but on the free plan their link goes through
/jobs/{id}/go, which counts a few free opens a week (sonar.services.applies).

Each free account also opens FREE_CONTACTS hidden jobs' contacts, once ever (`open_free`), so
people can try it before they pay. There is no trial.
Starter, paid once, adds STARTER_CONTACTS to those and raises the weekly links.

`view(job, user)` returns the job as that person may see it. Everything that renders a job
for someone (pages, JSON, alerts, the homepage) goes through it, so the contact never reaches
a free or signed-out visitor, a crawler or the cached copy of a page.
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from sonar.models import ContactOpen, User
from sonar.settings import get_settings

# The fields that say who posted the job and how to reach them.
LOCKED = ("poster_name", "poster_title", "poster_url", "direct_email", "apply_contact", "post_url")

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_URL = re.compile(r"(?:https?://|www\.)\S+|\b(?:linkedin\.com|lnkd\.in|x\.com|twitter\.com|bsky\.app|t\.me|wa\.me|"
                  r"calendly\.com|forms\.gle|bit\.ly)/\S*", re.I)
_HANDLE = re.compile(r"(?<![\w.])@[A-Za-z0-9_]{2,30}(?:\.[A-Za-z0-9_-]{2,30})*\b")
_PHONE = re.compile(r"(?<![\w])\+?\d[\d\s().-]{8,}\d(?![\w])")

EMAIL_HIDDEN = "[email: Pro]"
LINK_HIDDEN = "[link: Pro]"
HANDLE_HIDDEN = "[handle: Pro]"
PHONE_HIDDEN = "[number: Pro]"
POSTER = "the poster"


def is_pro(user: Any) -> bool:
    """Pro, trial or admin: may see contacts, and may look up a hiring manager's email."""
    if not get_settings().contact_paywall:
        return True
    if user is None or not hasattr(user, "plan"):
        return False
    if getattr(user, "role", "") == "admin":
        return True
    from sonar.services import plans

    return plans.effective_plan(user) != "free"


def unlocked(user: Any, job: Any) -> bool:
    """True when this person may see who posted the job and how to reach them."""
    if not getattr(job, "is_hidden", False):
        return True  # career pages and job boards: the listing is public anyway
    return is_pro(user) or job.id in _opened(user)


def _opened(user: Any) -> set[str]:
    """Jobs whose contact this person opened free. Read once per request: lists ask for every row."""
    if not isinstance(user, User):
        return set()
    got = user.__dict__.get("_contacts_opened")
    if got is None:
        s = object_session(user)
        if s is None:
            return set()
        got = set(s.scalars(select(ContactOpen.job_id).where(ContactOpen.user_id == user.id)))
        user.__dict__["_contacts_opened"] = got
    return got


def has_starter(user: Any) -> bool:
    return bool(getattr(user, "starter_at", None))


def link_limit(user: Any) -> int:
    """Apply links in any 7 days, below Pro."""
    s = get_settings()
    return max(s.free_apply_links_per_week, s.starter_apply_links_per_week) if has_starter(user) else s.free_apply_links_per_week


def free_left(user: Any) -> int:
    """How many contacts this account can still open below Pro. Signed out: what a new account gets."""
    n = get_settings().free_contacts
    if user is None:
        return max(0, n)
    if getattr(user, "role", "") != "student" or is_pro(user):
        return 0
    if getattr(user, "free_contact_email_at", None):
        n = max(1, n)  # we told them in writing that their account opens one
    if has_starter(user):
        n += get_settings().starter_contacts
    return max(0, n - len(_opened(user)))


def open_free(s: Session, user: User, job: Any) -> bool:
    """Use one of the free contacts on this job. False when none are left."""
    s.execute(select(User.id).where(User.id == user.id).with_for_update())  # two taps at once count once
    user.__dict__.pop("_contacts_opened", None)
    if unlocked(user, job):
        return True
    if free_left(user) <= 0:
        return False
    s.add(ContactOpen(user_id=user.id, job_id=job.id))
    s.flush()
    _opened(user).add(job.id)
    return True


def metered(user: Any, job: Any) -> bool:
    """True when opening this job's own page counts towards the free weekly allowance."""
    s = get_settings()
    return bool(s.contact_paywall and s.free_apply_links_per_week > 0
                and not getattr(job, "is_hidden", False) and not is_pro(user))


def apply_url(job: Any) -> str:
    """Where to apply: the link the post gives, or the listing itself. "" when neither is a web address."""
    for url in (job.apply_contact, job.post_url):
        if (url or "").startswith(("http://", "https://")):
            return url
    return ""


def _phone(m: re.Match) -> str:
    return PHONE_HIDDEN if sum(c.isdigit() for c in m.group(0)) >= 10 else m.group(0)


def redact(text: str, poster_name: str = "") -> str:
    """The post's words with every way to reach the poster taken out."""
    if not text:
        return text or ""
    out = _EMAIL.sub(EMAIL_HIDDEN, text)
    out = _URL.sub(LINK_HIDDEN, out)
    out = _HANDLE.sub(HANDLE_HIDDEN, out)
    out = _PHONE.sub(_phone, out)
    name = (poster_name or "").strip()
    if name:
        out = re.sub(rf"\b{re.escape(name)}\b", POSTER, out, flags=re.I)
        for part in name.split():
            if len(part) >= 3 and part[0].isupper():
                out = re.sub(rf"\b{re.escape(part)}\b", POSTER, out)
    return out


def email_hint(email: str) -> str:
    """Proof a real address is there, without giving it away: k•••••@swiggy.in."""
    m = re.fullmatch(r"\s*([^@\s]+)@([\w-]+(?:\.[\w-]+)+)\s*", email or "")
    if not m:
        return ""
    return f"{m.group(1)[0].lower()}•••••@{m.group(2).lower()}"


class LockedJob:
    """A job with its contact taken out. Reads like the Job it wraps for everything else."""

    contact_locked = True

    def __init__(self, job: Any):
        object.__setattr__(self, "_job", job)

    def __getattr__(self, name: str) -> Any:
        job = object.__getattribute__(self, "_job")
        if name in LOCKED:
            return ""
        if name in ("raw_text", "summary"):
            return redact(getattr(job, name) or "", job.poster_name or "")
        if name == "has_email":
            return bool(job.direct_email)
        if name == "email_hint":
            return email_hint(job.direct_email or "")
        return getattr(job, name)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("LockedJob is read-only")

    def __eq__(self, other: Any) -> bool:
        other = object.__getattribute__(other, "_job") if isinstance(other, LockedJob) else other
        return object.__getattribute__(self, "_job") is other

    def __hash__(self) -> int:
        return id(object.__getattribute__(self, "_job"))


class MeteredJob:
    """A career-page job on the free plan: all of it, with its outside link counted at /jobs/{id}/go."""

    contact_locked = False

    def __init__(self, job: Any):
        object.__setattr__(self, "_job", job)

    def __getattr__(self, name: str) -> Any:
        job = object.__getattribute__(self, "_job")
        value = getattr(job, name)
        if name in ("post_url", "apply_contact") and (value or "").startswith(("http://", "https://")):
            return f"{get_settings().base_url}/jobs/{job.id}/go"
        return value

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("MeteredJob is read-only")

    def __eq__(self, other: Any) -> bool:
        other = object.__getattribute__(other, "_job") if isinstance(other, (LockedJob, MeteredJob)) else other
        return object.__getattribute__(self, "_job") is other

    def __hash__(self) -> int:
        return id(object.__getattribute__(self, "_job"))


def view(job: Any, user: Any) -> Any:
    """The job as this person may see it: the job itself, a LockedJob or a MeteredJob."""
    if job is None or isinstance(job, (LockedJob, MeteredJob)):
        return job
    if not unlocked(user, job):
        return LockedJob(job)
    return MeteredJob(job) if metered(user, job) else job
