from __future__ import annotations

import os
import re
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import Depends, HTTPException, Request
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from sonar.db import get_db
from sonar.fmt import indian_digits
from sonar.models import User
from sonar.services import logos
from sonar.settings import get_settings

templates = Jinja2Templates(directory=os.path.join(os.path.dirname(__file__), "templates"))


def minutes_old(dt: Optional[datetime]) -> int:
    if not dt:
        return 10**6
    return max(0, int((datetime.now(timezone.utc) - dt).total_seconds() // 60))


def age_label(dt: Optional[datetime]) -> str:
    m = minutes_old(dt)
    if m < 60:
        return f"{m}m"
    if m < 1440:
        return f"{m // 60}h"
    return f"{m // 1440}d"


def age_band(dt: Optional[datetime]) -> str:
    m = minutes_old(dt)
    return "fresh" if m < 60 else "early" if m < 180 else "today" if m < 1440 else "old"


def slugify(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")[:80] or "job"


def inr(n: Optional[int]) -> str:
    if n is None:
        return ""
    return "₹" + indian_digits(n)


_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D\u20E3]+")


def clean_text(s: Optional[str], n: int = 300) -> str:
    """Post text for display: no emoji, no hashtag runs, no line breaks, no runs of spaces, cut at a word."""
    s = _EMOJI.sub(" ", s or "")
    s = re.sub(r"(?:#\w+[\s|,.]*){2,}", " ", s)  # "#hiring #techjobs #fresher" adds nothing to a quote
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= n else s[:n].rsplit(" ", 1)[0] + "…"


IST = timezone(timedelta(hours=5, minutes=30))

# What each stored status means, in words a job seeker uses.
STATUS_WORDS = {
    "manual": "To apply", "draft": "Draft", "queued": "Sending", "sending": "Sending", "sent": "Applied",
    "replied": "Replied", "interview": "Interview", "offer": "Offer", "rejected": "Rejected", "failed": "Didn't send",
    "approved": "Sending", "accepted": "Referred", "declined": "Declined",
}


def status_word(st: str, kind: str = "application") -> str:
    if kind == "referral":
        return {"draft": "Ready to send", "manual": "Send on LinkedIn", "sent": "Sent"}.get(st) or STATUS_WORDS.get(st, st)
    return STATUS_WORDS.get(st, (st or "").replace("_", " ").capitalize())


def ist(dt: Optional[datetime], fmt: str = "%d %b, %I:%M %p") -> str:
    """A stored UTC time as Indian time, e.g. '20 Nov, 06:05 PM'."""
    if not dt:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(IST).strftime(fmt)


def clean_loc(loc: Optional[str], remote: bool = False) -> str:
    """Normalize messy scraped locations like 'Bengaluru, , India' -> 'Bengaluru, India'."""
    parts = [p.strip() for p in (loc or "").split(",") if p.strip()]
    seen: list[str] = []
    for p in parts:
        p = p.title() if p.islower() else p  # "bengaluru"
        if p.lower() not in {x.lower() for x in seen}:
            seen.append(p)
    cleaned = ", ".join(seen)
    if cleaned:
        return cleaned
    return "Remote" if remote else "Location not stated"


def concise_reasons(reasons: Optional[list[str]], job=None, limit: int = 3) -> list[str]:
    """Keep up to `limit` high-signal, non-redundant match reasons so rows stay uncluttered."""
    loc_low = (getattr(job, "location", "") or "").lower() if job else ""
    jt = (getattr(job, "job_type", "") or "").replace("_", " ").lower() if job else ""
    cities_low = {c.lower() for c in (getattr(job, "cities", None) or [])} if job else set()
    out: list[str] = []
    for r in reasons or []:
        t = (r or "").strip()
        if not t:
            continue
        low = t.lower()
        # Drop pills that merely repeat location, remote, or job type already shown in the subtitle.
        if low in ("remote", "full time", "full-time", "internship", "contract", jt):
            continue
        if low in cities_low or (len(low) >= 3 and low in loc_low):
            continue
        if low.startswith("similar work: "):
            t = t[len("similar work: "):].strip()
        if len(t) > 34:
            t = t[:33].rsplit(" ", 1)[0] + "…"
        if t.lower() not in {x.lower() for x in out}:
            out.append(t)
        if len(out) >= limit:
            break
    return out


_SOURCE_LABELS = {"linkedin": "LinkedIn post", "x": "X post", "hn": "Hacker News", "bluesky": "Bluesky post",
                  "yc": "Y Combinator"}
_TYPE_LABELS = {"internship": "Internship", "full_time": "Full-time", "contract": "Contract"}
_SAME_RANGE = re.compile(r"^\s*(.+?)\s*[-–—]\s*\1\s*$")


def pay_range(text: str) -> str:
    """'$4–$4' reads as a typo: show one figure when both ends of a range are the same."""
    t = (text or "").strip()
    m = _SAME_RANGE.match(t)
    return m.group(1) if m else t


def pay_short(text: str) -> str:
    """'$176,000 – $231,000 USD' -> '$176K–$231K'. Rupee figures keep their own grouping."""
    t = pay_range(text).split(" · ")[0].strip()  # equity is on the job page
    nums = [float(n.replace(",", "")) * (1000 if k else 1) for n, k in re.findall(r"(\d[\d,]*(?:\.\d+)?)\s*(k\b)?", t, re.I)]
    # "$100" or "$15": an hour, a task, a month? A figure is only useful with its period, or when it can only be a year's pay.
    if not nums or max(nums) < 10_000 and not re.search(r"/|per |hour|month|week|year|\b(?:hr|mo|pm|lpa|lakh)\b", t, re.I):
        return ""
    if "₹" not in t and "INR" not in t:
        t = re.sub(r"\b(\d{1,3}),(\d{3})(?:\.\d+)?\b", lambda m: f"{round(int(m[1] + m[2]) / 1000)}K", t)
    t = re.sub(r"\s*(?:-|–|—|\bto\b)\s*", "–", t)
    t = re.sub(r"\s*(?:USD|EUR|GBP|per year|a year|/ ?yr|/ ?year|annually)\b\.?", "", t, flags=re.I)
    return pay_range(re.sub(r"\s+", " ", t).strip())[:26].rstrip(" –,(·")


_US = {"usa", "us", "united states", "united states of america", "usa only", "us only", "u.s.", "u.s", "united states only", "north america"}


def loc_short(loc: Optional[str], remote: bool = False) -> str:
    """One short place for a row: 'New York, NY +3', 'Remote, US', 'Remote, Austria +2'."""
    t = (loc or "").strip()
    is_remote = remote or bool(re.search(r"\bremote\b", t, re.I))
    t = re.sub(r"\(?\b(?:fully |100% )?remote(?: eligible|-first)?\b\)?", " ", t, flags=re.I)
    t = re.sub(r"\((?:various|hybrid|on-?site)[^)]*\)|\(\s*\)", " ", t, flags=re.I)
    spots = [s.strip(" -–,/|·()") for s in re.split(r";|\s/\s|\s\|\s|\bor\b|•", t)]
    spots = [s for s in spots if s]
    if not spots:
        return "Remote" if is_remote else ""
    parts = [re.sub(r"\s+only$", "", p.strip(" -–"), flags=re.I) for p in spots[0].split(",") if p.strip(" -–")]
    parts = [p for i, p in enumerate(parts) if i == 0 or p.lower() not in ("europe", parts[0].lower())]
    more = len(spots) - 1
    if len(spots) == 1 and is_remote and len(parts) > 1 and all(len(p) > 3 for p in parts):
        more, parts = len(parts) - 1, parts[:1]  # a remote job open in several countries
    place = re.sub(r"^(?:US|USA|IN|UK)\s*[-–]\s*", "", parts[0]) if parts else ""
    if place.lower() in _US:
        place = "US"
    elif len(parts) > 1 and parts[1].lower() not in _US and parts[1].lower() != place.lower():
        place = f"{place}, {parts[1]}"
    place = place.title() if place.islower() else place
    if more:
        place += f" +{more}"
    return (f"{place[:32]} (remote)" if is_remote and place else "Remote" if is_remote else place[:40])


def row_facts(job) -> list[str]:
    """The few facts that decide whether to open a job: years, internship, visa."""
    out = []
    years = getattr(job, "exp_years", None)
    if getattr(job, "job_type", "") == "internship" or getattr(job, "level", "") == "intern":
        out.append("Internship")
    elif years:
        out.append(f"{years}+ yrs")
    elif years == 0:
        out.append("Entry level")
    if getattr(job, "job_type", "") == "contract":
        out.append("Contract")
    return out


def job_tags(job) -> list[str]:
    """Short facts for a job row, like RemJobs' chips: type, remote, level and where it was found."""
    tags = []
    jt = _TYPE_LABELS.get(getattr(job, "job_type", "") or "")
    if jt:
        tags.append(jt)
    if getattr(job, "remote", False):
        tags.append("Remote")
    years = getattr(job, "exp_years", None)
    if years:
        tags.append(f"{years}+ years")
    elif getattr(job, "level", "") == "fresher":
        tags.append("Fresher")
    if getattr(job, "visa", "") == "yes":
        tags.append("Sponsors visas")
    src = getattr(job, "source", "") or ""
    if getattr(job, "is_hidden", False):
        tags.append(_SOURCE_LABELS.get(src, "Hiring post"))
    elif src == "yc":
        tags.append("Y Combinator")
    else:
        tags.append("Career page")
    return tags


def subtitle(t: str) -> str:
    """'SHIFT HOURS' and 'shift hours' -> 'Shift hours'; a normal title is left alone."""
    t = (t or "").strip()
    t = t.lower() if t.isupper() and len(t) > 5 else t
    return t[:1].upper() + t[1:]


templates.env.filters.update(subtitle=subtitle, pay_short=pay_short, loc_short=loc_short, row_facts=row_facts, pay_range=pay_range, job_tags=job_tags)
templates.env.filters.update(indian=indian_digits, age=age_label, band=age_band, slug=slugify, inr=inr, clean=clean_text,
                             status_word=status_word, ist=ist, clean_loc=clean_loc, concise_reasons=concise_reasons)
templates.env.globals.update(logo_url=logos.logo_url, settings=get_settings, now=lambda: datetime.now(timezone.utc))


def current_user(request: Request, s: Session = Depends(get_db)) -> Optional[User]:
    uid = request.session.get("uid")
    return s.get(User, uid) if uid else None


class LoginRequired(Exception):
    def __init__(self, next_url: str):
        self.next_url = next_url


def require_user(request: Request, user: Optional[User] = Depends(current_user)) -> User:
    if not user:
        raise LoginRequired(str(request.url.path))
    return user


def require_company(user: User = Depends(require_user)) -> User:
    if user.role not in ("company", "admin"):
        raise HTTPException(403, "Company accounts only")
    return user


def require_admin(user: User = Depends(require_user)) -> User:
    """Founders only (ADMIN_EMAILS or role=admin). Everyone else gets a plain 404."""
    if user.role != "admin" and (user.email or "").lower() not in get_settings().admin_email_set:
        raise HTTPException(404)
    return user


def render(request: Request, name: str, ctx: dict | None = None, status_code: int = 200):
    ctx = dict(ctx or {})
    ctx.setdefault("user", None)
    from sonar.services import contact

    viewer = ctx["user"]
    ctx.setdefault("see", lambda job: contact.view(job, viewer))
    ctx.setdefault("has_starter", contact.has_starter(viewer))
    ctx.setdefault("contacts_left", lambda: contact.free_left(viewer) if viewer else 0)
    ctx.setdefault("is_pro", contact.is_pro(viewer))
    flash = request.session.pop("flash", None)
    ph_event = request.session.pop("ph_event", None)
    return templates.TemplateResponse(request, name, {"flash": flash, "ph_event": ph_event, **ctx}, status_code=status_code)


def flash(request: Request, msg: str) -> None:
    request.session["flash"] = msg
