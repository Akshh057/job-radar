"""H-1B sponsor pages and one page per company hiring.

- /h1b-sponsors                              every company with US jobs here and approvals last year
- /visa-sponsorship-jobs/{role|city|...}     the sponsor list cut by role, city, remote or entry level
- /visa-sponsorship-jobs/{role}/{city}       both, where there are enough jobs
- /hiring/{company}                          its jobs, its USCIS record, and what its postings say

The records show what a company did last year. No page says a company will sponsor one job.
"""

from __future__ import annotations

import threading
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Request
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session, defer

from sonar import h1b, quality
from sonar.db import get_db
from sonar.markets import US_CITIES
from sonar.models import Job
from sonar.web.deps import current_user, render, slugify
from sonar.web.routes_public import CITY_SLUGS, ROLE_LABELS, _404, _company_slug, _exp_where, _list, _not_closed, _recent, _still_open

router = APIRouter()

BASE = "/visa-sponsorship-jobs"
MIN_JOBS = 5         # fewer than this and the page asks not to be indexed
MIN_COMBO_JOBS = 10  # role + city pages, which overlap more with their neighbours
ROLES = [r for r in ROLE_LABELS if r != "other"]
# slug -> (words for the heading, filters)
KINDS = {
    "entry-level": ("entry-level jobs", {"exp": "0-1"}),
    "internships": ("internships", {"job_type": "internship"}),
    "remote": ("remote jobs", {"remote": True}),
}


def _role_words(role: str) -> str:
    label = ROLE_LABELS[role]
    return f"{label if label[:2].isupper() else label.lower()} jobs"


def sponsor_filters(first: str = "", second: str = "") -> Optional[tuple[str, dict]]:
    """(label, job filters) for one cut of the sponsor list, or None when there is no such page."""
    f: dict = {"market": "us", "visa": "sponsors"}
    if not first:
        return "US jobs at H-1B sponsors", f
    city = CITY_SLUGS.get(second or first, "")
    if city and (city not in US_CITIES or slugify(city) != (second or first)):
        return None
    if second:
        if first not in ROLES or not city:
            return None
        return f"{_role_words(first).capitalize() if first != 'hr' else 'HR jobs'} in {city} at H-1B sponsors", \
            {**f, "role": first, "city": city, "city_exact": True}
    if first in ROLES:
        return f"US {_role_words(first)} at H-1B sponsors", {**f, "role": first}
    if first in KINDS:
        words, extra = KINDS[first]
        return f"US {words} at H-1B sponsors", {**f, **extra}
    if city:
        return f"{city} jobs at H-1B sponsors", {**f, "city": city, "city_exact": True}
    return None


def _sponsored():
    return and_(Job.market == "us", Job.rank > quality.UNLISTED, Job.visa != "no", or_(Job.visa == "yes", Job.h1b > 0))


# ---------------------------------------------------------------- data shared by these pages (kept 10 minutes)

_CACHE: dict = {"at": 0.0, "data": None, "busy": False}
_LOCK = threading.Lock()
TTL = 600


def clear_cache() -> None:
    _CACHE.update(at=0.0, data=None, busy=False)


def _build(s: Session) -> dict:
    n: dict[str, int] = {}

    def add(path: str, k: int) -> None:
        n[path] = n.get(path, 0) + k

    base = and_(_recent(30), _sponsored())
    entry = case((_exp_where("0-1"), True), else_=False)
    for role, remote, new, jt, k in s.execute(
            select(Job.role_category, Job.remote, entry, Job.job_type, func.count()).where(base, Job.is_repeat.is_(False))
            .group_by(Job.role_category, Job.remote, entry, Job.job_type)):
        add(BASE, k)
        if role in ROLES:
            add(f"{BASE}/{role}", k)
        if remote:
            add(f"{BASE}/remote", k)
        if new:
            add(f"{BASE}/entry-level", k)
        if jt == "internship":
            add(f"{BASE}/internships", k)
    sub = select(func.unnest(Job.cities).label("city"), Job.role_category.label("role")).where(base).subquery()
    for city, role, k in s.execute(select(sub.c.city, sub.c.role, func.count()).group_by(sub.c.city, sub.c.role)):
        if city in US_CITIES:
            add(f"{BASE}/{slugify(city)}", k)
            if role in ROLES:
                add(f"{BASE}/{role}/{slugify(city)}", k)
    pages = {p: k for p, k in n.items() if k >= (MIN_COMBO_JOBS if p.count("/") == 3 else MIN_JOBS)}

    # One row per company page. The same company can be written two ways ("Gusto", "Gusto,").
    companies: dict[str, dict] = {}
    for name, jobs, approved in s.execute(
            select(Job.company, func.count(), func.max(Job.h1b)).where(
                _recent(30), _sponsored(), Job.h1b > 0, Job.company != "", Job.is_repeat.is_(False))
            .group_by(Job.company).order_by(func.count().desc(), Job.company)):
        row = companies.setdefault(slugify(name), {"slug": slugify(name), "name": name, "jobs": 0, "approved": approved,
                                                   "rec": h1b.record(name)})
        row["jobs"] += jobs
    return {"pages": pages, "companies": sorted(companies.values(), key=lambda r: (-r["approved"], r["name"].lower()))}


def data(s: Session) -> dict:
    """Page counts and the company list. Built once, then an old copy is served while a thread rebuilds it."""
    if _CACHE["data"] is None:
        with _LOCK:
            if _CACHE["data"] is None:
                _CACHE.update(at=time.monotonic(), data=_build(s))
    elif time.monotonic() - _CACHE["at"] > TTL and not _CACHE["busy"]:
        with _LOCK:
            if not _CACHE["busy"]:
                _CACHE["busy"] = True
                threading.Thread(target=_rebuild, daemon=True).start()
    return _CACHE["data"]


def _rebuild() -> None:
    import logging

    from sonar.db import session_scope

    try:
        with session_scope() as s:
            _CACHE.update(at=time.monotonic(), data=_build(s))
    except Exception:
        logging.getLogger("sonar.sponsors").warning("sponsor counts rebuild failed", exc_info=True)
    finally:
        _CACHE["busy"] = False


def live_pages(s: Session) -> list[str]:
    """Pages worth indexing, for the sitemap: every list with enough jobs, then every sponsor's own page."""
    d = data(s)
    return ["/h1b-sponsors", *sorted(d["pages"]), *(f"/hiring/{c['slug']}" for c in d["companies"])]


def _links(s: Session, first: str = "", second: str = "") -> list[dict]:
    """Groups of links to the other cuts of the sponsor list."""
    n = data(s)["pages"]

    def link(path: str, label: str):
        return {"href": path, "label": label, "count": n[path]} if path in n and path != "/".join(x for x in (BASE, first, second) if x) else None

    cities = sorted(US_CITIES)
    role = first if first in ROLES else ""
    city = second or (first if first not in ROLES and first not in KINDS else "")
    groups = [
        ("By role", [link(f"{BASE}/{r}/{city}" if city else f"{BASE}/{r}", ROLE_LABELS[r]) for r in ROLES]),
        ("By city", [link(f"{BASE}/{role}/{slugify(c)}" if role else f"{BASE}/{slugify(c)}", c) for c in cities]),
        ("More", [link(f"{BASE}/{k}", v[0].capitalize()) for k, v in KINDS.items()]
         + ([link(f"{BASE}/{role}", f"All US {_role_words(role)}")] if role and second else [])
         + ([link(BASE, "All US jobs at H-1B sponsors")] if first else [])),
    ]
    return [{"title": t, "links": [x for x in ls if x]} for t, ls in groups if any(ls)]


NOTE = ("Companies are here because they had H-1B petitions approved in fiscal 2026, by US government (USCIS) records, or because "
        "the posting offers sponsorship. Jobs whose posting refuses are left out. Past approvals don't promise sponsorship for "
        "one job, so ask the recruiter early.")


@router.get("/visa-sponsorship-jobs")
@router.get("/visa-sponsorship-jobs/{first}")
@router.get("/visa-sponsorship-jobs/{first}/{second}")
def sponsor_jobs(request: Request, first: str = "", second: str = "", s: Session = Depends(get_db), user=Depends(current_user)):
    label, filters = sponsor_filters(first, second) or _404()
    path = "/".join(x for x in (BASE, first, second) if x)
    role, city = filters.get("role", ""), filters.get("city", "")
    top = [c for c in data(s)["companies"] if c["jobs"] >= 2][:24]
    related = [
        *([{"title": "Hiring now, by H-1B approvals in 2026",
            "links": [{"label": c["name"], "href": f"/hiring/{c['slug']}", "count": c["approved"]} for c in top]
            + [{"label": "Every sponsor hiring now", "href": "/h1b-sponsors", "count": 0}]}] if top else []),
        *_links(s, first, second),
    ]
    if role and not city:
        related[-1:-1] = [{"title": "Without the sponsor filter", "links": [
            {"label": f"All {_role_words(role)} in the US", "href": f"/us-jobs/{role}", "count": 0}]}]
    what = label.replace(" at H-1B sponsors", "")
    return _list(request, s, user, h1="US jobs at companies that sponsor H-1B" if not first else label,
                 title=label if first else "US jobs at H-1B sponsors, with each company's approvals",
                 description=f"{what} at companies that had H-1B petitions approved in fiscal 2026, or whose posting offers "
                             "sponsorship. Postings that refuse are left out. Updated through the day.",
                 canonical=path, intro=NOTE, min_index=MIN_COMBO_JOBS if second else MIN_JOBS, h1_count=bool(first),
                 related=related, **filters)


@router.get("/h1b-sponsors")
def sponsors(request: Request, s: Session = Depends(get_db), user=Depends(current_user)):
    d = data(s)
    return render(request, "sponsors.html", {
        "user": user, "rows": d["companies"], "jobs": sum(r["jobs"] for r in d["companies"]), "year": h1b.YEAR,
        "groups": _links(s), "alert_path": BASE, "updated": datetime.now(timezone.utc)})


# ---------------------------------------------------------------- one company

def company_is(slug: str):
    return _company_slug() == slug


def company_name(s: Session, slug: str) -> str:
    return s.scalar(select(Job.company).where(Job.company != "", company_is(slug)).order_by(Job.posted_at.desc()).limit(1)) or ""


SHOWN = 60


def _where_you_live(s: Session, rows: list, slug: str):
    from sonar.web import routes_discover

    markets = Counter(r.market for r in rows if r.market in routes_discover.HOME).most_common(1)
    return routes_discover.near(s, titles=[r.title for r in rows[:200]], codes={x for r in rows for x in (r.open_to or [])},
                                home=routes_discover.HOME[markets[0][0]] if markets else "", seed=slug)


def _exact(s: Session, rows: list, slug: str, where: Optional[dict]):
    from sonar.web import routes_discover

    markets = Counter(r.market for r in rows if r.market in routes_discover.HOME).most_common(1)
    return routes_discover.exact(s, titles=[r.title for r in rows[:200]], home=routes_discover.HOME[markets[0][0]] if markets else "",
                                 seed=routes_discover.hourly(slug), skip=[x["href"] for x in where["links"]] if where else ())


@router.get("/hiring/{company_slug}")
def company_hiring(request: Request, company_slug: str, s: Session = Depends(get_db), user=Depends(current_user)):
    mine = and_(Job.company != "", company_is(company_slug))
    cols = (Job.id, Job.company, Job.market, Job.visa, Job.posted_at, Job.cities, Job.role_category, Job.job_type, Job.is_hidden, Job.remote,
            Job.title, Job.open_to)
    tidy = and_(Job.rank > quality.UNLISTED, Job.is_repeat.is_(False))
    # Every open job, like every other list. Older or untidy rows only when there is nothing better to show.
    rows, days = [], 30
    for days, which in ((90, and_(_still_open(), _not_closed(), tidy)), (60, and_(_recent(60), tidy)), (60, _recent(60))):
        rows = s.execute(select(*cols).where(mine, which)
                         .order_by(Job.posted_at.desc()).limit(2000)).all()
        if rows:
            break
    if rows and rows[-1].posted_at >= datetime.now(timezone.utc) - timedelta(days=30):
        days = 30
    company = rows[0].company if rows else company_name(s, company_slug)
    rec = h1b.record(company) if company else None
    if not rows and not rec:
        _404()
    us = [r for r in rows if r.market == "us"]
    # US jobs first at a US sponsor (that's what the page is about), newest first inside each.
    order = [r.id for r in (sorted(rows, key=lambda r: r.market != "us") if rec and us else rows)][:SHOWN]
    found = {j.id: j for j in s.scalars(select(Job).options(defer(Job.raw_text), defer(Job.search), defer(Job.work_profile))
                                        .where(Job.id.in_(order)))} if order else {}
    week = datetime.now(timezone.utc) - timedelta(days=7)
    peers = []
    if rec:
        others = [c for c in data(s)["companies"] if c["slug"] != company_slug and c["jobs"] >= 2]
        peers = sorted(sorted(others, key=lambda c: abs(c["approved"] - rec.approved))[:12], key=lambda c: -c["approved"])
    return render(request, "company_hiring.html", {
        "user": user, "company": company, "slug": company_slug, "jobs": [found[i] for i in order if i in found],
        "total": len(rows), "us": len(us), "week": sum(1 for r in rows if r.posted_at >= week),
        "rec": rec if (us or not rows) else None, "year": h1b.YEAR, "peers": peers,
        "offers": sum(1 for r in us if r.visa == "yes"), "refuses": sum(1 for r in us if r.visa == "no"),
        "cities": sorted({c for r in rows for c in (r.cities or [])})[:12],
        "roles": sorted({ROLE_LABELS.get(r.role_category, "") for r in rows if r.role_category and r.role_category != "other"} - {""}),
        "interns": sum(1 for r in rows if r.job_type == "internship"),
        "hidden": sum(1 for r in rows if r.is_hidden), "remote": sum(1 for r in rows if r.remote),
        "where": (where := _where_you_live(s, rows, company_slug)), "exact": _exact(s, rows, company_slug, where),
        "alert_path": f"/hiring/{company_slug}", "days": days, "updated": datetime.now(timezone.utc)})
