from __future__ import annotations

import hashlib
import json
import os
import re
import statistics
import threading
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from sqlalchemy import String, and_, case, cast, func, literal, or_, select, update
from sqlalchemy.dialects.postgresql import ARRAY, insert
from sqlalchemy.orm import Session, defer

import extractor as heuristics
from sonar import fields as job_fields
from sonar import eligibility, quality
from sonar.db import get_db
from sonar.markets import (
    ALL_CITIES, CITIES_BY_MARKET, CITY_ALIASES, INDIAN_CITIES, MARKET_LABELS, MARKETS, US_CITIES,
)
from sonar.models import AlertSubscription, FeaturedSubmission, Job
from sonar.services import contact, logos
from sonar.settings import get_settings
from sonar.web import job_ld
from sonar.web.deps import current_user, render, slugify
from sonar.web.pagecache import BOT_UA as _BOT_UA, _TRACKING_PARAMS as TRACKING, is_bot
from sonar.web.ratelimit import api_write_limit, public_form_limit


def _is_human_get(request: Request) -> bool:
    if getattr(request.state, "is_head", False):
        return False
    ua = request.headers.get("user-agent", "")
    return not _BOT_UA.search(ua)

router = APIRouter()
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BOARD = os.path.join(ROOT, "web", "static")
PAGE = 30
PER_COMPANY = 2  # rows one company may take in a list
# Real openings, but nobody's first choice: no salary at all, or no job yet. They go after the day's others.
_LAST = r"commission[- ]?(?:only|based)|unpaid|volunteer|talent (?:pool|community|network)|general application|refer a friend|pooling purposes|profit[- ]shar"

CITY_SLUGS = (
    {slugify(c): c for c in ALL_CITIES}
    | {"bangalore": "Bengaluru", "gurgaon": "Gurugram", "nyc": "New York", "sf": "San Francisco"}
)

ROLE_LABELS = {
    "software": "Software", "data": "Data & analytics", "product": "Product", "design": "Design",
    "marketing": "Marketing", "growth": "Growth", "sales": "Sales", "business": "Business",
    "operations": "Operations", "finance": "Finance", "consulting": "Consulting", "hr": "HR",
    "content": "Content", "other": "Other",
}


def _recent(days: int = 30):
    return Job.posted_at >= datetime.now(timezone.utc) - timedelta(days=days)


def _still_open():
    """Jobs stay listed while their employer or feed says they are open, for up to three months."""
    now = datetime.now(timezone.utc)
    return and_(Job.posted_at >= now - timedelta(days=90),
                or_(Job.posted_at >= now - timedelta(days=30), Job.open_until > now))


def _not_closed():
    return or_(Job.open_until.is_(None), Job.open_until > datetime.now(timezone.utc))


def _list_ld(name: str, text: str, path: str, crumbs: tuple, qa: list) -> str:
    """What a list page is, where it sits and the questions it answers, for search engines. Same words as the page."""
    base = get_settings().base_url.rstrip("/")
    graph = [
        {"@type": "CollectionPage", "@id": f"{base}{path}#page", "url": base + path, "name": name, "description": text, "inLanguage": "en",
         "dateModified": datetime.now(timezone.utc).date().isoformat(), "breadcrumb": {"@id": f"{base}{path}#crumbs"}},
        {"@type": "BreadcrumbList", "@id": f"{base}{path}#crumbs", "itemListElement": [
            {"@type": "ListItem", "position": i, "name": n, "item": base + u} for i, (n, u) in enumerate(crumbs, 1)]}]
    if qa:
        graph.append({"@type": "FAQPage", "@id": f"{base}{path}#faq", "mainEntity": [
            {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in qa]})
    return json.dumps({"@context": "https://schema.org", "@graph": graph}).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def _norm_company_sql(col):
    stripped = func.regexp_replace(
        func.lower(col),
        r"\m(pvt|private|ltd|limited|inc|llp|technologies|technology|labs|india)\M\.?",
        "",
        "gi",
    )
    return func.regexp_replace(stripped, r"[^a-z0-9]+", "", "g")


# People type these several ways; a search finds all of them.
_SAME_WORDS = (
    (r"\bfull[ -]?stack\b", ("full stack", "fullstack")), (r"\bfront[ -]?end\b", ("frontend", "front end")),
    (r"\bback[ -]?end\b", ("backend", "back end")), (r"\b(?:sde|swe)\b", ("software engineer", "sde", "swe")),
    (r"\bml\b", ("ml", "machine learning")), (r"\bdev ?ops\b", ("devops", "site reliability")),
)


def _search_query(q: str):
    """The search as a tsquery, with other spellings of the same job ("fullstack", "full stack")."""
    ways = [q]
    if '"' not in q and len(q) <= 100:
        for rx, forms in _SAME_WORDS:
            if re.search(rx, q, re.I):
                ways = [re.sub(rx, f, q, flags=re.I) for f in forms]
                break
    return func.websearch_to_tsquery("english", " or ".join(ways))


def _exp_where(band: str):
    """Jobs for someone with this much experience (sonar.quality.BANDS). A plain "Software Engineer"
    whose post gives no years counts as 2-4: too open for a fresher, too junior for the rest."""
    _, low, high = quality.BANDS[band]
    inside = and_(Job.exp_years >= low, Job.exp_years <= high) if high is not None else Job.exp_years >= low
    entry = Job.level.in_(("fresher", "intern"))
    if band == "0-1":
        return and_(or_(inside, and_(Job.exp_years.is_(None), entry)), or_(Job.min_years.is_(None), Job.min_years < 2))
    if band == "2-4":
        return or_(inside, and_(Job.exp_years.is_(None), ~entry))
    return inside


def may_apply(where: str):
    """SQL: someone living there can apply to this remote job."""
    test = Job.open_to.op("&&")(cast(eligibility.codes_for(where), ARRAY(String)))
    # A European job often names only its city, so the Europe pages also take the job's market.
    return or_(test, Job.market == "europe") if where == "europe" else test


def _job_where(s: Session, q: str = "", market: str = "", city: str = "", job_type: str = "", role: str = "",
               level: str = "", remote: bool = False, funded: bool = False, days: int = 30,
               extra=None, field: str = "", city_exact: bool = False, open_to: str = "", exp: str = "", visa: str = ""):
    """The WHERE clause shared by every job list (and the counts on landing pages).

    city_exact: match the city only through the cities list (indexed, and what landing page counts use).
    open_to: remote landing pages: a market, a country slug or 'worldwide'. Only jobs someone there may
    apply to, from the countries each job names (sonar.eligibility).
    """
    # No "Open role" rows, and no jobs that won't say who is hiring: nobody can judge those.
    conds = [_still_open() if days == 30 else _recent(days), _not_closed(), Job.rank > quality.UNLISTED, Job.company != ""]
    if not city:  # one opening posted for nine cities shows once here, and in each city's own list
        conds.append(Job.is_repeat.is_(False))
    if visa == "yes":  # the posting says it sponsors
        conds.append(Job.visa == "yes")
    elif visa == "sponsors":  # it says so, or the company had H-1Bs approved last year and the posting doesn't refuse
        conds.append(and_(Job.visa != "no", or_(Job.visa == "yes", Job.h1b > 0)))
    elif visa == "ok":  # someone who needs it: everything except the postings that rule it out
        conds.append(Job.visa != "no")
    if exp in quality.BANDS:
        conds.append(_exp_where(exp))
    if field in job_fields.LABELS:
        conds.append(Job.field == field)
    if market == "global":
        conds.append(or_(Job.market == "global", Job.remote.is_(True)))
    elif market in MARKETS:
        conds.append(Job.market == market)
    if q:
        conds.append(Job.search.op("@@")(_search_query(q)))
    if open_to:
        conds.append(may_apply(open_to))
    if city and city_exact:
        conds.append(Job.cities.contains([city]))
    elif city:
        conds.append(or_(Job.cities.contains([city]), Job.location.ilike(f"%{city}%")))
    if job_type:
        conds.append(Job.job_type == job_type)
    if role:
        conds.append(Job.role_category == role)
    if level:
        conds.append(Job.level.in_(level.split(",")))
    if remote:
        conds.append(Job.remote.is_(True))
    if funded:
        from sonar.services import company_intel

        funded_keys = company_intel.funded_company_keys(s)
        if funded_keys:
            conds.append(or_(Job.source == "yc", _norm_company_sql(Job.company).in_(funded_keys)))
        else:
            conds.append(Job.source == "yc")
    if extra is not None:
        conds.append(extra)
    return and_(*conds)


# "Date posted" choices on every job list: query value -> (days, label). Counts sit beside each one.
POSTED = {"24h": (1, "Last 24 hours"), "7d": (7, "Last 7 days")}


_EU_ISO = {"GB", "IE", "DE", "FR", "NL", "ES", "SE", "PL", "CH", "IT", "PT", "AT", "BE", "DK", "NO", "FI", "CZ"}


def _visitor_market(request: Request) -> str:
    """Map Cloudflare's CF-IPCountry header to a HiringSonar market, or '' for crawlers/unknown."""
    cc = (request.headers.get("cf-ipcountry") or "").strip().upper()
    if cc == "IN":
        return "india"
    if cc == "US":
        return "us"
    if cc in _EU_ISO:
        return "europe"
    return ""


def _query_jobs(s: Session, q: str = "", market: str = "", city: str = "", job_type: str = "", role: str = "",
                level: str = "", remote: bool = False, funded: bool = False, page: int = 1, days: int = 30,
                extra=None, field: str = "", posted: str = "", counts: Optional[dict] = None,
                city_exact: bool = False, open_to: str = "", prefer_market: str = "", exp: str = "", visa: str = ""):
    where = _job_where(s, q=q, market=market, city=city, job_type=job_type, role=role, level=level, remote=remote,
                       funded=funded, days=days, extra=extra, field=field, city_exact=city_exact, open_to=open_to, exp=exp, visa=visa)
    if counts is not None:
        # One pass gives the count for every "Date posted" choice, so each chip can show its number.
        now = datetime.now(timezone.utc)
        cols = [func.count()] + [func.count().filter(Job.posted_at >= now - timedelta(days=d)) for d, _ in POSTED.values()]
        row = s.execute(select(*cols).select_from(Job).where(where)).one()
        counts.update({"": row[0], **{k: row[i + 1] for i, k in enumerate(POSTED)}})
    if posted in POSTED:
        where = and_(where, _recent(POSTED[posted][0]))
        total = counts[posted] if counts is not None else (s.scalar(select(func.count()).select_from(Job).where(where)) or 0)
    elif counts is not None:
        total = counts[""]
    else:
        total = s.scalar(select(func.count()).select_from(Job).where(where)) or 0
    # Sort keys, smallest first.
    day = func.date_trunc("day", Job.posted_at)
    keys = [case((Job.is_featured, 0), else_=1)]
    if q:  # the searched words in the title beat the same words somewhere in the description
        keys.append(case((func.to_tsvector("english", Job.title).op("@@")(_search_query(q)), 0), else_=1))
    if visa == "ok":
        keys.append(case((or_(Job.visa == "yes", Job.h1b > 0), 0), else_=1))
    keys.append(-func.extract("epoch", day))
    if remote:
        keys.append(case((Job.title.op("~*")(_LAST), 1), else_=0))
    if open_to:  # career pages before posts: fuller, and easier to trust
        keys.append(case((Job.is_hidden.is_(True), 1), else_=0))
    if open_to in eligibility.COUNTRIES:  # jobs that name this country, before the ones open to everyone
        keys.append(case((Job.open_to.contains([eligibility.COUNTRIES[open_to][0]]), 0), else_=1))
    elif not market and prefer_market in MARKETS:
        # The visitor's own market first within each day; crawlers (no CF-IPCountry) see all markets.
        keys.append(case((Job.market == prefer_market, 0), else_=1))
    senior = literal(0)
    tech = field == job_fields.TECH and not role or role in ("software", "data")
    if tech:
        # Software, data and AI work first; staff and director roles after the rest, unless the
        # person picked an experience level.
        core = Job.rank == quality.CORE
        keys.append(case((core, 0), else_=1) if exp else case((and_(core, func.coalesce(Job.exp_years, 0) < 8), 0), (core, 1), else_=2))
        if not exp:
            senior = case((Job.exp_years >= 5, 1), else_=0)
    if q and not exp and not re.search(r"\b(staff|principal|director|head|vp|manager|lead|architect|chief)\b", q, re.I):
        # "software engineer" means the usual levels: staff, principal and director roles after the day's others.
        keys.append(case((Job.exp_years >= 8, 1), else_=0))
    if exp == "2-4":  # plain engineer titles before the "Senior" ones that ask for only 3 or 4 years
        keys.append(case((Job.title.op("~*")(r"\m(senior|sr|lead|manager|architect|expert)\M"), 1), else_=0))
    # Two jobs per company, then everyone else's, then its next two: one employer posting 50 roles
    # in a day must not fill the page.
    who = case((Job.company == "", Job.id), else_=func.lower(Job.company))
    nth = func.row_number().over(partition_by=[who, *keys], order_by=[Job.posted_at.desc(), Job.id])
    # Across all pages, a company gets PER_COMPANY rows and then "7 more at G2i". A search shows everything.
    in_co = func.row_number().over(partition_by=who, order_by=[*keys, Job.posted_at.desc(), Job.id])
    of_co = func.count().over(partition_by=who)
    # Ids first, so sorting never drags every job's full text along.
    a = select(Job.id, *[k.label(f"k{i}") for i, k in enumerate(keys)], ((nth - 1) / 2).label("turn"),
               senior.label("senior"), Job.posted_at.label("at"), in_co.label("in_co"), of_co.label("of_co")).where(where).subquery()
    shown = literal(True) if q else a.c.in_co <= PER_COMPANY
    if q:
        listed = total
    else:  # how many rows are left after folding: a plain count per company, not the ranking all over again
        per = select(func.count().label("n")).select_from(Job).where(where).group_by(who).subquery()
        listed = int(s.scalar(select(func.sum(func.least(per.c.n, PER_COMPANY)))) or 0)
    by = [a.c[f"k{i}"] for i in range(len(keys))] + [a.c.turn]
    # Tech, no level picked: senior and other roles take turns, so neither crowds the other out.
    pos = func.row_number().over(partition_by=[*by, a.c.senior], order_by=[a.c.at.desc(), a.c.id])
    order = [*by, pos, a.c.senior] if tech and not exp else by
    rows = s.execute(select(a.c.id, a.c.in_co, a.c.of_co).where(shown)
                     .order_by(*order, a.c.at.desc(), a.c.id).offset((page - 1) * PAGE).limit(PAGE)).all()
    ids = [r.id for r in rows]
    found = {j.id: j for j in s.scalars(select(Job).where(Job.id.in_(ids)))} if ids else {}
    jobs = [found[i] for i in ids if i in found]
    if counts is not None:
        counts["listed"] = listed
    if not q:
        for r in rows:
            if r.id in found and r.in_co == PER_COMPANY and r.of_co > PER_COMPANY:
                found[r.id].more_here = r.of_co - PER_COMPANY  # read by the row template
    return jobs, total


def month_year(now: Optional[datetime] = None) -> str:
    """'December 2026': AI search picks pages whose title says how many and how recent."""
    return (now or datetime.now(timezone.utc)).strftime("%B %Y")


def _list(request: Request, s: Session, user, *, h1: str, title: str, description: str, canonical: str,
          intro: str = "", answer="", related: Optional[list] = None, min_index: int = 0, h1_count: bool = False,
          notes: tuple = (), lead: Optional[Callable] = None, own_words: bool = True,
          where: Optional[list] = None, quick: Optional[list] = None,
          questions: Optional[Callable] = None, crumbs: tuple = (), phrase: str = "", **filters):
    """phrase: what the list holds ("internships in Pune"), for the line under the heading that says how many."""
    from sonar import ai
    from sonar.services import company_intel, job_alerts, mailer

    page = max(1, int(request.query_params.get("page", 1) or 1))
    q = request.query_params.get("q", "")
    posted = request.query_params.get("posted", "")
    posted = posted if posted in POSTED else ""
    counts: dict = {}
    fixed_exp = bool(filters.get("exp"))  # fresher pages: the page itself is the experience level
    asked = request.query_params.get("exp", "")
    if asked in quality.BANDS and not fixed_exp:
        filters["exp"] = asked
    exp = filters.get("exp", "")
    # Any list can be narrowed to tech or everything else, unless the page itself is about one role.
    asked_field = request.query_params.get("field", "")
    if asked_field in job_fields.LABELS and not filters.get("field") and not filters.get("role"):
        filters["field"] = asked_field
    can_visa = filters.get("market") == "us" and not filters.get("visa")  # the choice is only offered on US lists
    visa_on = can_visa and request.query_params.get("visa", "") == "1"
    if visa_on:
        filters["visa"] = "ok"
    jobs, total = _query_jobs(s, q=q, page=page, posted=posted, counts=counts,
                              prefer_market=_visitor_market(request), **filters)
    for w in where or []:  # the list being read shows its own count, not the one counted ten minutes ago
        if w["on"]:
            w["label"] = re.sub(r" \([\d,]+\)$", "", w["label"]) + (f" ({counts.get('', total):,})" if total else "")
    if callable(answer):  # landing pages: the answer sentence reuses the counts just made
        answer = answer(counts) if not q else ""
    if phrase and not lead:
        from sonar.web import routes_discover

        lead = lambda c: routes_discover._answer(s, phrase, filters, c)  # noqa: E731
    first = lead(counts) if lead and not (q or posted or exp and not fixed_exp or asked_field) and page == 1 else ""
    qa = questions(counts) if questions and first else []
    briefs = company_intel.briefs_for_jobs(s, jobs)
    brief_badges: dict[str, str] = {}
    for j in jobs:
        b = briefs.get(ai.normalise_company(j.company))
        lbl = company_intel.badge_label(b)
        if not lbl and j.source == "yc":
            lbl = "YC"
        if lbl:
            brief_badges[j.id] = lbl
    # "348 Software jobs in India (December 2026)": a count and the month in the title.
    seo_title = (f"{total:,} {title} ({month_year()})"
                 if total > 0 and page == 1 and not q and not posted and (fixed_exp or not exp) else title)
    # Thin pages (fewer than min_index jobs) stay reachable but ask search engines not to index them.
    # A narrower date range is the same page cut down, so only the full 30 days is indexed.
    noindex = bool(q) or bool(posted) or bool(exp and not fixed_exp) or visa_on or bool(asked_field) and canonical != "/jobs" or total < min_index or (page > 1 and not jobs)
    kept = [(k, v) for k, v in request.query_params.multi_items() if k != "page" and v and k not in TRACKING]
    # "Date posted" chips keep every other filter.
    other = [(k, v) for k, v in kept if k != "posted"]
    # Experience chips, the same way.
    no_exp = [(k, v) for k, v in kept if k != "exp"]
    exp_links = [{"key": k, "label": lbl,
                  "href": request.url.path + ("?" + urlencode(no_exp + ([("exp", k)] if k else [])) if no_exp or k else "")}
                 for k, lbl in [("", "Any experience")] + [(k, v[0]) for k, v in quality.BANDS.items()]]
    posted_links = [{"key": k, "label": lbl, "count": counts.get(k, 0),
                     "href": request.url.path + ("?" + urlencode(other + ([("posted", k)] if k else [])) if other or k else "")}
                    for k, lbl in [("", "Any time")] + [(k, v[1]) for k, v in POSTED.items()]]
    no_visa = [(k, v) for k, v in kept if k != "visa"]
    visa_href = request.url.path + ("?" + urlencode(no_visa + ([] if visa_on else [("visa", "1")])) if no_visa or not visa_on else "")
    pager_prefix = (urlencode(kept) + "&") if kept else ""
    # Tech / everything-else tabs keep every other filter.
    rest = [(k, v) for k, v in kept if k != "field"]
    field_urls = {f: request.url.path + (("?" + urlencode(rest + ([("field", f)] if f else []))) if rest or f else "")
                  for f in ("", *job_fields.LABELS)}
    # Market tabs keep them too, except a city, which belongs to one market.
    rest = [(k, v) for k, v in kept if k not in ("market", "city")]
    market_urls = {m: request.url.path + (("?" + urlencode(([("market", m)] if m else []) + rest)) if rest or m else "")
                   for m in ("", *MARKETS)}
    narrowed = [k for k, _ in kept if k not in ("q", "market")]
    return render(request, "jobs_list.html", {
        "market_urls": market_urls, "bands": quality.BANDS, "fixed_exp": fixed_exp, "can_visa": can_visa,
        "date_choices": [(k, v[1], counts.get(k, 0)) for k, v in POSTED.items()],
        "clear_url": request.url.path + (("?" + urlencode([(k, v) for k, v in kept if k in ("q", "market")]))
                                         if any(k in ("q", "market") for k, _ in kept) else "") if narrowed else "",
        "tech_roles": [r for r in ("software", "data", "product", "design")],
        "user": user, "jobs": jobs, "total": total, "page": page, "pages": max(1, -(-counts.get("listed", total) // PAGE)),
        "h1": h1, "title": seo_title, "description": description, "canonical": canonical, "intro": intro,
        "q": q, "filters": filters, "roles": ROLE_LABELS, "city_slugs": sorted(set(CITY_SLUGS.values())),
        "cities_by_market": CITIES_BY_MARKET, "markets": MARKETS, "market_labels": MARKET_LABELS,
        "pager_prefix": pager_prefix, "field_labels": job_fields.LABELS, "field_urls": field_urls,
        "brief_badges": brief_badges, "answer": answer, "notes": notes, "lead": first, "qa": qa,
        "ld": _list_ld(seo_title, first, canonical, crumbs, qa) if crumbs and first else "", "own_words": own_words,
        "where": where or [], "quick": quick or [],
        "home": next(({"code": w["cc"].lower(), "name": w["name"].removeprefix("the ")} for w in where or [] if w["on"]), None), "related": related or [], "noindex": noindex,
        "h1_count": h1_count, "posted": posted, "posted_links": posted_links,
        "visa_href": visa_href if can_visa else "", "visa_on": visa_on,
        "exp": exp, "exp_links": [] if fixed_exp else exp_links,
        # Lists that can be followed by email (not India's, and not a search, which an alert can't hold).
        "alert": job_alerts.watch(canonical) if mailer.enabled() and not q else None,
    })


# ---------------------------------------------------------------- pages

# Homepage feed sources: company career pages and Y Combinator, plus social posts (is_hidden).
# Never the job-board feeds (Remotive, RemoteOK, Himalayas...), since those are already listed elsewhere.
_CAREER_SOURCES = ("greenhouse", "lever", "ashby", "smartrecruiters", "yc")
_HOME_MARKETS = ("us", "global", "europe")


@router.get("/")
def home(request: Request, s: Session = Depends(get_db), user=Depends(current_user)):
    from sonar.sources.boards import load_boards

    # Signed-in people go straight to their own home, not the marketing page.
    if user:
        return RedirectResponse("/company" if user.role == "company" else "/app", 303)

    found = or_(Job.is_hidden.is_(True), Job.source.in_(_CAREER_SOURCES))
    base = and_(_recent(7), found, Job.rank > quality.UNLISTED, Job.is_repeat.is_(False), Job.company != "")
    week = s.scalar(select(func.count()).select_from(Job).where(base)) or 0
    core = and_(base, Job.rank == quality.CORE, or_(Job.exp_years.is_(None), Job.exp_years < 8))
    us, eu = _home_jobs(s, core, Job.market == "us"), _home_jobs(s, core, Job.market == "europe")
    radar = _home_radar(us, eu) or _home_jobs(s, base, Job.market.in_(_HOME_MARKETS), n=3)
    posts = [j for j in _home_jobs(s, core, Job.is_hidden.is_(True), Job.market.in_(_HOME_MARKETS))
             if not re.search(r"[|@]|jobs?\b", j.company, re.I)]
    entry = _home_jobs(s, and_(base, Job.rank == quality.CORE), Job.market == "us", Job.exp_years <= 1)
    tabs = [{"key": k, "label": label, "href": href, "jobs": jobs[:6]} for k, label, href, jobs in (
        ("us", "US tech", "/jobs?market=us&field=tech", us),
        ("europe", "Europe tech", "/jobs?market=europe&field=tech", eu),
        ("posts", "From hiring posts", "/us-hidden-jobs", posts),
        ("entry", "New grad", "/new-grad-jobs?field=tech", entry),
    ) if len(jobs) >= 2]
    if not tabs and radar:
        tabs = [{"key": "all", "label": "Newest", "href": "/jobs", "jobs": _home_jobs(s, base, n=6)}]
    with_email = next((j for j in posts if j.has_email), None)
    from sonar.web import routes_discover

    return render(request, "landing.html", {
        "directory": routes_discover.directory(s),
        "user": user, "week": week, "radar": radar, "tabs": tabs, "boards": len(load_boards()),
        "companies": _home_companies(s), "post": with_email or (posts[0] if posts else None),
        "visa_job": next(iter(_home_jobs(s, base, Job.visa == "yes", Job.market == "us", n=1)), None),
    })


def _home_jobs(s: Session, *where, n: int = 12) -> list:
    """Homepage jobs: one per company, remote ones, ones with pay and a logo first, then the newest."""
    rows = s.scalars(select(Job).options(defer(Job.raw_text)).where(*where).order_by(Job.posted_at.desc()).limit(300)).all()
    now = datetime.now(timezone.utc)

    def order(j: Job) -> tuple:
        return (-(3 * bool(j.remote) + 3 * bool(logos.logo_url(j.company)) + 2 * bool(j.salary_range))
                + min((now - j.posted_at).total_seconds() / 86400, 7), j.id)

    out, seen = [], set()
    for j in sorted(rows, key=order):
        who = (j.company or j.id).lower()
        if who not in seen:
            seen.add(who)
            out.append(contact.view(j, None))  # signed-out page: no poster contact
    return out[:n]


def _home_radar(us: list, eu: list) -> list:
    """The three sonar cards: remote tech jobs, two in the US and one in Europe."""
    def pick(jobs, n):
        fresh = datetime.now(timezone.utc) - timedelta(hours=36)
        return sorted(jobs, key=lambda j: (j.posted_at < fresh, not logos.logo_url(j.company), not j.remote, not j.salary_range))[:n]

    two, one = pick(us, 2), pick(eu, 1)
    cards = [*two[:1], *one, *two[1:]]
    return cards if len(cards) == 3 else (pick(us, 3) if len(us) >= 3 else cards)


# Well-known names first; the rest of the row is whoever is hiring most.
_KNOWN = ("OpenAI", "Anthropic", "Stripe", "Airbnb", "NVIDIA", "Databricks", "DoorDash", "Figma", "Reddit", "Notion",
          "Waymo", "Coinbase", "Plaid", "Ramp", "Cloudflare", "Discord", "Spotify", "Duolingo", "Datadog", "GitLab",
          "Snowflake", "MongoDB", "Lyft", "Roblox", "Dropbox", "Pinterest", "Robinhood", "Instacart")


def _home_companies(s: Session, n: int = 12) -> list[dict]:
    rows = s.execute(select(Job.company, func.count()).where(
        _recent(30), Job.company != "", Job.rank > quality.UNLISTED, Job.market.in_(_HOME_MARKETS))
        .group_by(Job.company).order_by(func.count().desc()).limit(400)).all()
    best = {k.lower(): i for i, k in enumerate(_KNOWN)}
    have = [(best.get(c.lower(), 999), -k, c, k) for c, k in rows if logos.logo_url(c)]
    have = [x for x in sorted(have) if x[0] < 999] or sorted(have)
    seen: set[str] = set()
    have = [x for x in have if not (x[2].lower() in seen or seen.add(x[2].lower()))]
    return [{"name": c, "count": k, "logo": logos.logo_url(c), "href": f"/hiring/{slugify(c)}"}
            for _, _, c, k in have[:n]]


def _mask_email(addr: str) -> str:
    if not addr or "@" not in addr:
        return ""
    return "…@" + addr.split("@", 1)[1]


def _age_short(dt: Optional[datetime]) -> str:
    if not dt:
        return "recent"
    mins = max(1, int((datetime.now(timezone.utc) - dt).total_seconds() // 60))
    if mins < 60:
        return f"{mins}m ago"
    if mins < 1440:
        return f"{mins // 60}h ago"
    return f"{mins // 1440}d ago"


def _infer_name(text: str) -> str:
    for line in (text or "").splitlines()[:4]:
        s = re.sub(r"[^A-Za-z ]+", " ", line).strip()
        parts = [w for w in s.split() if len(w) > 1]
        if 1 <= len(parts) <= 3 and not any(
            k in s.lower() for k in ("resume", "curriculum", "vitae", "summary", "profile", "developer", "engineer", "skills")
        ):
            return " ".join(parts[:2]).title()
    return ""


TRY_MAX_BYTES = 2 * 1024 * 1024  # 2 MB cap for unauthenticated preview uploads
_TRY_CACHE_TTL = 900.0  # 15 minutes
_TRY_CACHE_MAX = 64
_TRY_CACHE: OrderedDict[tuple[str, str, str], tuple[float, dict]] = OrderedDict()
_TRY_CACHE_LOCK = threading.Lock()


def clear_try_cache() -> None:
    with _TRY_CACHE_LOCK:
        _TRY_CACHE.clear()


def _try_cache_get(key: tuple[str, str, str]) -> Optional[dict]:
    now_m = time.monotonic()
    with _TRY_CACHE_LOCK:
        entry = _TRY_CACHE.get(key)
        if not entry:
            return None
        ts, payload = entry
        if now_m - ts > _TRY_CACHE_TTL:
            _TRY_CACHE.pop(key, None)
            return None
        _TRY_CACHE.move_to_end(key)
        return payload


def _try_cache_put(key: tuple[str, str, str], payload: dict) -> None:
    now_m = time.monotonic()
    with _TRY_CACHE_LOCK:
        _TRY_CACHE[key] = (now_m, payload)
        _TRY_CACHE.move_to_end(key)
        while len(_TRY_CACHE) > _TRY_CACHE_MAX:
            _TRY_CACHE.popitem(last=False)


def _format_try_email(j, draft, to_masked: str = "") -> dict:
    return {
        "job_id": j.id,
        "title": j.title,
        "company": j.company or "Startup team",
        "poster": j.poster_name or j.company or "Hiring team",
        "to_masked": to_masked or _mask_email(j.direct_email),
        "has_email": j.has_email,
        "subject": draft.subject,
        "body": draft.body,
        "login_url": f"/auth/google?next=/jobs/{j.id}&ref=home-try",
    }


TRY_POOL = 600  # newest jobs scored from each of the two lists: under half a second


@router.get("/match")
def match_page(request: Request, user=Depends(current_user)):
    return render(request, "match.html", {"user": user})


@router.post("/try")
def try_demo(
    request: Request,
    resume: Optional[UploadFile] = File(None),
    name: str = Form(""),
    market: str = Form("india"),
    job_id: str = Form(""),
    website: str = Form(""),  # hidden honeypot field — humans leave empty
    s: Session = Depends(get_db),
    user=Depends(current_user),
):
    """Zero-signup homepage preview: match a resume PDF against fresh live jobs
    and return precomputed previews for all 3 matched roles in one fast request,
    cached server-side and strictly rate-limited against misuse."""
    from sonar import ai, career, matching
    from sonar.models import Profile
    from sonar.resumes import estimate_years, pdf_text
    from sonar.services import company_intel
    from sonar.web.ratelimit import check_try_limit

    if (website or "").strip():
        return JSONResponse({"error": "Invalid request."}, status_code=400)

    if resume is None or not resume.filename:
        return JSONResponse({"error": "Upload your resume PDF to see live matches."}, status_code=400)

    data = resume.file.read(TRY_MAX_BYTES + 1)
    if len(data) > TRY_MAX_BYTES:
        return JSONResponse({"error": "Resume PDF must be under 2 MB."}, status_code=400)
    if not data.startswith(b"%PDF"):
        return JSONResponse({"error": "Please upload a valid PDF resume."}, status_code=400)

    chosen_market = market if market in MARKETS else "any"
    clean_name = (name or "").strip()[:80]
    cache_key = (hashlib.sha256(data).hexdigest(), chosen_market, clean_name.lower())

    from sonar import payments

    offer = payments.once_offer(request, user)  # by the visitor's country, so never cached
    cached = _try_cache_get(cache_key)
    if cached is not None:
        emails = cached["emails"]
        chosen_email = emails.get(job_id) or cached["email"]
        return {**cached, "email": chosen_email, "cached": True, "offer": offer}

    # Only count fresh (uncached) runs against the strict per-IP quota.
    wait = check_try_limit(request)
    if wait:
        return JSONResponse(
            {"error": "You have used your free previews for now. Sign in free with Google to get unlimited matches and apply from your Gmail."},
            status_code=429,
            headers={"Retry-After": str(wait)},
        )

    try:
        text = pdf_text(data, max_pages=3)
    except Exception:
        return JSONResponse({"error": "Could not read that PDF. Export it cleanly from Word or Google Docs and try again."}, status_code=400)

    combined = (text or "").strip()
    if len(combined) < 40:
        return JSONResponse({"error": "That PDF looks scanned or empty. Upload a text-based resume PDF."}, status_code=400)

    cp = career.analyze_resume(combined)
    chosen_markets = [chosen_market] if chosen_market in MARKETS else list(MARKETS)
    skills = list(dict.fromkeys((cp.get("core_skills") or []) + (cp.get("secondary_skills") or [])))[:20]
    inferred_roles = (cp.get("roles") or [])[:4]
    inferred_tracks = (cp.get("tracks") or [])[:4]
    inferred_field = ""
    if inferred_roles:
        if set(inferred_roles) <= job_fields.TECH_CATEGORIES:
            inferred_field = job_fields.TECH
        elif not (set(inferred_roles) & job_fields.TECH_CATEGORIES):
            inferred_field = job_fields.OTHER
    elif inferred_tracks:
        inferred_field = job_fields.TECH

    p = Profile(
        user_id=0,
        roles=inferred_roles,
        tracks=inferred_tracks,
        hidden_words=[],
        markets=chosen_markets,
        cities=[],
        job_types=["internship", "full_time"],
        remote_ok=True,
        job_field=inferred_field,
        min_stipend=0,
        skills=skills,
        experience_years=estimate_years(combined),
        resume_text=combined,
        resume_summary="",
        career_profile=cp,
    )

    # Fast indexed queries (uses ix_jobs_posted, defers heavy raw_text column, filters market & field in SQL).
    market_conds = [Job.rank > quality.UNLISTED]
    if chosen_market == "global":
        market_conds.append(or_(Job.market == "global", Job.remote.is_(True)))
    elif chosen_market in MARKETS:
        market_conds.append(Job.market == chosen_market)
    if inferred_field:
        market_conds.append(or_(Job.field == inferred_field, Job.field == ""))

    email_jobs = s.scalars(
        select(Job)
        .options(defer(Job.raw_text))
        .where(_recent(14), *market_conds, Job.direct_email != "")
        .order_by(Job.posted_at.desc())
        .limit(TRY_POOL)
    ).all()
    seen_ids = {j.id for j in email_jobs}
    recent = list(email_jobs)

    strong: list[tuple[int, Job, list[str]]] = []
    weak: list[tuple[int, Job, list[str]]] = []

    def _score_batch(jobs_batch: list[Job]) -> None:
        for j in jobs_batch:
            fit = matching.score(j, p)
            if fit.blocked:
                continue
            rank = fit.score + (15 if j.direct_email else 0) + (8 if j.is_hidden else 0)
            entry = (rank, j, fit.reasons[:3])
            if fit.score >= matching.MATCH_THRESHOLD:
                strong.append(entry)
            else:
                weak.append(entry)

    _score_batch(email_jobs)
    at_least = len(email_jobs) == TRY_POOL
    if inferred_roles:
        by_role = s.scalars(
            select(Job)
            .options(defer(Job.raw_text))
            .where(_recent(14), *market_conds, Job.role_category.in_(inferred_roles), Job.is_repeat.is_(False), Job.direct_email == "")
            .order_by(Job.posted_at.desc())
            .limit(TRY_POOL)
        ).all()
        at_least = at_least or len(by_role) == TRY_POOL
        seen_ids |= {j.id for j in by_role}
        recent.extend(by_role)
        _score_batch(by_role)

    if len(strong) < 3:
        extra = s.scalars(
            select(Job)
            .options(defer(Job.raw_text))
            .where(_recent(14), *market_conds)
            .order_by(Job.posted_at.desc())
            .limit(120)
        ).all()
        extra_new = [j for j in extra if j.id not in seen_ids]
        recent.extend(extra_new)
        _score_batch(extra_new)

    sort_key = lambda x: (x[0], x[1].posted_at or datetime.min.replace(tzinfo=timezone.utc))
    strong.sort(key=sort_key, reverse=True)
    weak.sort(key=sort_key, reverse=True)

    picks = strong[:3] or weak[:3]
    if not picks:
        same_field = [j for j in recent if not inferred_field or job_fields.of_job(j) == inferred_field]
        fallback_jobs = [j for j in same_field if j.market in chosen_markets][:3] or same_field[:3]
        picks = [(60, j, ["Fresh hiring post"]) for j in fallback_jobs]

    if not picks:
        return JSONResponse({"error": "No recent jobs loaded yet. Try again in a few minutes."}, status_code=404)

    pick_jobs = [j for _, j, _ in picks]
    briefs_map = company_intel.briefs_for_jobs(s, pick_jobs)
    # Fetch raw_text in a single tiny query for just the 3 picked jobs (not 350 rows).
    raw_texts = dict(s.execute(select(Job.id, Job.raw_text).where(Job.id.in_([j.id for j in pick_jobs]))).all())

    sender_name = clean_name or _infer_name(combined) or "Alex"
    student = {
        "name": sender_name, "email": "", "resume_text": combined, "resume_path": "",
        "skills": skills, "career_profile": cp,
    }

    target_primary = next((j for j in pick_jobs if j.id == job_id), pick_jobs[0])
    from concurrent.futures import ThreadPoolExecutor

    draft_inputs: list[tuple[Job, object, dict, Optional[dict]]] = []
    for j in pick_jobs:
        brief_dict = company_intel.brief_to_dict(briefs_map.get(ai.normalise_company(j.company)))
        shown = contact.view(j, None)  # signed-out preview: no poster contact in the draft
        raw = (raw_texts.get(j.id) or "")[:2800]
        jdict = {
            "id": j.id, "title": j.title, "company": j.company,
            "raw_text": raw if not shown.contact_locked else contact.redact(raw, j.poster_name),
            "summary": shown.summary, "skills": j.skills or [], "work_profile": j.work_profile or {},
            "poster_name": shown.poster_name, "post_url": shown.post_url, "direct_email": shown.direct_email,
            "apply_contact": shown.apply_contact,
        }
        draft_inputs.append((j, shown, jdict, brief_dict))

    def _draft_one(item: tuple[Job, object, dict, Optional[dict]]) -> tuple[str, dict]:
        j, shown, jdict, brief_dict = item
        with ai.time_limit(5.5):
            draft = ai.write_application(student, jdict, company_brief=brief_dict, fast=True)
        return j.id, _format_try_email(shown, draft, _mask_email(j.direct_email))

    emails_by_id: dict[str, dict] = {}
    if len(draft_inputs) <= 1:
        for item in draft_inputs:
            jid, formatted = _draft_one(item)
            emails_by_id[jid] = formatted
    else:
        with ThreadPoolExecutor(max_workers=len(draft_inputs)) as pool:
            for jid, formatted in pool.map(_draft_one, draft_inputs):
                emails_by_id[jid] = formatted

    matches_out = [{
        "id": j.id,
        "title": j.title,
        "company": j.company or "Startup team",
        "location": (j.location or ("Remote" if j.remote else "")).split(",")[0] or "Remote",
        "age": _age_short(j.posted_at),
        "source": j.source or "board",
        "is_hidden": bool(j.is_hidden),
        "has_email": bool(j.direct_email),
        "to_masked": _mask_email(j.direct_email),  # only the domain, never the address
        "poster": contact.view(j, None).poster_name or j.company or "Hiring team",
        "reasons": reasons,
        "badge": company_intel.badge_label(briefs_map.get(ai.normalise_company(j.company))),
        "url": f"/jobs/{j.id}/{slugify((j.title or '') + ' ' + (j.company or ''))}",
    } for _, j, reasons in picks]

    def more(j: Job) -> dict:
        return {"title": j.title, "company": j.company or "Company not named", "age": _age_short(j.posted_at),
                "location": (j.location or "Remote").split(",")[0],
                "url": f"/jobs/{j.id}/{slugify((j.title or '') + ' ' + (j.company or ''))}"}

    payload = {
        "total": len(strong),
        "at_least": at_least and bool(strong),
        "with_email": sum(bool(j.direct_email) for _, j, _ in strong),
        "more": [more(j) for _, j, _ in strong[3:9]],
        "matches": matches_out,
        "email": emails_by_id[target_primary.id],
        "emails": emails_by_id,
    }
    _try_cache_put(cache_key, payload)
    return {**payload, "offer": offer}


@router.get("/jobs")
def jobs(request: Request, market: str = "", city: str = "", type: str = "", role: str = "", remote: bool = False,
         funded: bool = False, field: str = "", s: Session = Depends(get_db), user=Depends(current_user)):
    if role in job_fields.LABELS:  # "All tech roles" sits in the same menu as the roles
        field, role = role, ""
    field = field if field in job_fields.LABELS and not role else ""
    market = market if market in MARKETS else ""
    city = CITY_SLUGS.get(slugify(city), "") if city else ""
    where = f"in {city}" if city else (f"in {MARKET_LABELS[market]}" if market and market != "global" else ("(Remote)" if market == "global" else ""))
    bits = ["Funded startup" if funded else "", ROLE_LABELS.get(role, "") or ("Tech" if field == "tech" else ""),
            "internships" if type == "internship" else "jobs", where]
    h1 = " ".join(b for b in bits if b).strip() or "All jobs"
    h1 = "All jobs" if h1 == "jobs" else h1[0].upper() + h1[1:]
    title = "jobs from hiring posts and career pages" if h1 == "All jobs" else h1
    from sonar.web import routes_discover

    return _list(request, s, user, h1=h1, title=title, related=routes_discover.browse_links(s, market),
                 description="Fresh hiring posts from LinkedIn, X, Hacker News and company career pages across India, US, Europe and Remote.",
                 canonical="/jobs", market=market, city=city, job_type=type if type in ("internship", "full_time") else "",
                 role=role if role in ROLE_LABELS else "", remote=remote, funded=funded, field=field)


@router.get("/logo/{key}")
def company_logo(key: str, s: Session = Depends(get_db)):
    """A company's logo, from our own copy (sonar.services.logos)."""
    from sonar.models import CompanyLogo

    row = s.get(CompanyLogo, key) if re.fullmatch(r"[a-z0-9]{1,120}", key) else None
    if row is None or not row.image:
        _404()
    return Response(row.image, media_type=row.mime, headers={
        "Cache-Control": "public, max-age=604800", "X-Content-Type-Options": "nosniff"})


@router.get("/funded-startups")
def funded_startups(request: Request, market: str = "", field: str = "", s: Session = Depends(get_db),
                    user=Depends(current_user)):
    field = field if field in job_fields.LABELS else ""
    market = market if market in MARKETS else ""
    return _list(
        request, s, user,
        h1="Funded startups hiring now",
        title="Recently funded & YC startup jobs, updated today",
        description="Open roles at Y Combinator and recently funded startups across India, US, Europe and Remote, backed by verified funding sources.",
        canonical="/funded-startups",
        intro="Startups that recently raised funding or are backed by Y Combinator — fresh headcount, smaller applicant pools, and verified funding context.",
        market=market,
        funded=True,
        field=field,
    )


# /us-jobs and /europe-jobs are landing pages now (routes_discover), with the answer and related links.


@router.get("/remote-jobs")
def remote_jobs(request: Request, s: Session = Depends(get_db), user=Depends(current_user)):
    from sonar.web import routes_discover

    return _list(request, s, user, h1="Remote jobs worldwide", title="Global remote jobs, minutes after posting",
                 description="Remote openings from founder posts, Hacker News and top tech career pages.",
                 canonical="/remote-jobs", related=routes_discover.remote_links(s), remote=True)


def _where_you_live(s: Session, city: str, kinds: tuple, seed: str) -> list[dict]:
    from sonar.web import routes_discover

    home = "india" if not city or city in INDIAN_CITIES else ""
    return [g for g in (routes_discover.near(s, home=home, kinds=kinds, seed=seed),
                        routes_discover.exact(s, kinds=kinds, home=home, seed=routes_discover.hourly(seed))) if g]


@router.get("/internships/{city_slug}")
def internships_city(request: Request, city_slug: str, s: Session = Depends(get_db), user=Depends(current_user)):
    city = CITY_SLUGS.get(city_slug) or _404()
    return _list(request, s, user, h1=f"Internships in {city}", title=f"Internships in {city}",
                 description=f"Hidden internships in {city} found in LinkedIn and X hiring posts, most before they reach job portals.",
                 canonical=f"/internships/{city_slug}", phrase=f"internships in {city}", city=city, job_type="internship",
                 related=_where_you_live(s, city, ("internship", "entry-level"), f"internships{city_slug}"))


@router.get("/remote-internships")
def remote_internships(request: Request, s: Session = Depends(get_db), user=Depends(current_user)):
    return _list(request, s, user, h1="Remote internships", title="Remote internships from hiring posts",
                 description="Work-from-home internships from founder and team hiring posts.",
                 canonical="/remote-internships", phrase="remote internships", job_type="internship", remote=True)


@router.get("/fresher-jobs")
@router.get("/fresher-jobs/{city_slug}")
def fresher_jobs(request: Request, city_slug: Optional[str] = None, field: str = "", s: Session = Depends(get_db), user=Depends(current_user)):
    city = (CITY_SLUGS.get(city_slug) or _404()) if city_slug else ""
    where = f" in {city}" if city else " in India"
    return _list(request, s, user, h1=f"Fresher jobs{where}", title=f"Fresher jobs{where}: 0-1 years",
                 description=f"Entry-level and 2025/2026 batch openings{where}, straight from hiring posts.",
                 canonical=f"/fresher-jobs/{city_slug}" if city_slug else "/fresher-jobs", phrase=f"fresher jobs{where}",
                 market="india" if (not city or city in INDIAN_CITIES) else "",
                 city=city, job_type="full_time", exp="0-1",
                 related=_where_you_live(s, city, ("entry-level", "software-developer"), f"fresher{city_slug}"),
                 field=field if field in job_fields.LABELS else "")


@router.get("/hidden-jobs")
def hidden_jobs(request: Request, role: str = "", market: str = "", s: Session = Depends(get_db), user=Depends(current_user)):
    return _list(request, s, user, h1="Hidden jobs", title="Hidden jobs: roles never posted on job portals",
                 description="Openings shared only as LinkedIn, X, Bluesky, or Hacker News posts by founders and hiring managers.",
                 canonical="/hidden-jobs", phrase="hidden jobs",
                 intro="Most good roles are announced as a post by someone on the team, never listed on a job portal. "
                       "These are the ones we found in the last 30 days.",
                 role=role if role in ROLE_LABELS else "", market=market if market in MARKETS else "",
                 extra=Job.is_hidden.is_(True))


@router.get("/us-hidden-jobs")
def us_hidden_jobs(request: Request, s: Session = Depends(get_db), user=Depends(current_user)):
    return _list(request, s, user, h1="US hidden startup & tech jobs",
                 title="US hidden jobs: founder & hiring-manager posts with direct contact",
                 description="Unadvertised US startup and tech openings shared directly by founders and engineering managers on LinkedIn, X, Bluesky, and Hacker News.",
                 canonical="/us-hidden-jobs", phrase="hidden US jobs",
                 intro="Hiring posts shared directly by US founders, CTOs, and hiring managers — often with a direct email and under 30 early applicants.",
                 market="us", extra=Job.is_hidden.is_(True))


@router.get("/new-grad-jobs")
@router.get("/new-grad-jobs/{city_slug}")
def new_grad_jobs(request: Request, city_slug: Optional[str] = None, field: str = "", s: Session = Depends(get_db), user=Depends(current_user)):
    city = (CITY_SLUGS.get(city_slug) or _404()) if city_slug else ""
    if city and city not in US_CITIES:
        _404()
    where = f" in {city}" if city else " in the United States"
    return _list(request, s, user, h1=f"New grad & entry-level jobs{where}",
                 title=f"US new grad jobs{where}: entry-level & 2026/2027 roles",
                 description=f"Fresh new grad, entry-level, and early-career openings{where} from founder posts, Hacker News, and startup career pages.",
                 canonical=f"/new-grad-jobs/{city_slug}" if city_slug else "/new-grad-jobs", phrase=f"new grad and entry-level jobs{where}",
                 market="us", city=city, job_type="full_time", exp="0-1",
                 field=field if field in job_fields.LABELS else "")


# Google Jobs needs a place for every posting: a jobLocation, or for remote roles the
# countries applicants may live in (applicantLocationRequirements).
_EU_COUNTRIES = {"London": "GB", "Dublin": "IE", "Berlin": "DE", "Munich": "DE", "Paris": "FR",
                 "Amsterdam": "NL", "Barcelona": "ES", "Stockholm": "SE", "Warsaw": "PL", "Zurich": "CH"}
_CITY_REGIONS = {
    "Bengaluru": "Karnataka", "Mumbai": "Maharashtra", "Delhi": "Delhi", "Gurugram": "Haryana",
    "Noida": "Uttar Pradesh", "Hyderabad": "Telangana", "Pune": "Maharashtra", "Chennai": "Tamil Nadu",
    "Kolkata": "West Bengal", "Ahmedabad": "Gujarat", "Jaipur": "Rajasthan", "Chandigarh": "Chandigarh",
    "Kochi": "Kerala", "Indore": "Madhya Pradesh", "Coimbatore": "Tamil Nadu",
    "San Francisco": "CA", "New York": "NY", "Seattle": "WA", "Austin": "TX", "Boston": "MA",
    "Los Angeles": "CA", "Chicago": "IL", "Denver": "CO", "Miami": "FL", "Atlanta": "GA",
    "London": "England", "Dublin": "Leinster", "Berlin": "Berlin", "Munich": "Bavaria",
    "Paris": "Ile-de-France", "Amsterdam": "North Holland", "Barcelona": "Catalonia",
    "Stockholm": "Stockholm", "Warsaw": "Masovian", "Zurich": "Zurich",
}
_COUNTRY_NAMES = {"IN": "India", "US": "United States", "GB": "United Kingdom", "IE": "Ireland",
                  "DE": "Germany", "FR": "France", "NL": "Netherlands", "ES": "Spain", "SE": "Sweden",
                  "PL": "Poland", "CH": "Switzerland"}
_MARKET_COUNTRIES = {"india": ["IN"], "us": ["US"], "europe": ["GB", "IE", "DE", "FR", "NL", "ES", "SE", "PL", "CH"],
                     # Open to anyone: list the countries our job seekers live in.
                     "global": ["IN", "US", "GB", "IE", "DE", "FR", "NL", "ES", "SE", "PL", "CH"]}


def _city_country(c: str) -> str:
    return "IN" if c in INDIAN_CITIES else "US" if c in US_CITIES else _EU_COUNTRIES.get(c, "")


def _job_location_ld(job, ld: dict) -> Optional[dict]:
    """Add location fields to a JobPosting, or return None when Google can't place it."""
    places = []
    for c in job.cities or []:
        addr = {"@type": "PostalAddress", "addressLocality": c}
        if c in _CITY_REGIONS:
            addr["addressRegion"] = _CITY_REGIONS[c]
        if _city_country(c):
            addr["addressCountry"] = _city_country(c)
        elif job.market == "india":
            addr["addressCountry"] = "IN"
        elif job.market == "us":
            addr["addressCountry"] = "US"
        places.append({"@type": "Place", "address": addr})
    if not all("addressCountry" in p["address"] for p in places) or not places:
        places = job_ld.places(getattr(job, "location", ""), job.market or "") or places
    countries = _MARKET_COUNTRIES.get(job.market or "", [])
    who = job_ld.applicant_countries(getattr(job, "open_to", None)) or [{"@type": "Country", "name": _COUNTRY_NAMES[c]} for c in countries]
    if job.remote and who:
        ld["jobLocationType"] = "TELECOMMUTE"
        ld["applicantLocationRequirements"] = who
        places = []  # done from home: the office is only where the company is
    elif not places and len(countries) == 1:
        places = [{"@type": "Place", "address": {"@type": "PostalAddress", "addressCountry": countries[0]}}]
    if places:
        ld["jobLocation"] = places
    # Never emit TELECOMMUTE without applicantLocationRequirements (Google Jobs error).
    if ld.get("jobLocationType") == "TELECOMMUTE" and not ld.get("applicantLocationRequirements"):
        return None
    return ld if (places or "applicantLocationRequirements" in ld) else None


def _job_description_html(job: Job, asks: dict) -> str:
    """Rich HTML description for Google for Jobs JobPosting JSON-LD."""
    import html as _html

    parts: list[str] = []
    if job.summary:
        parts.append(f"<p>{_html.escape(job.summary)}</p>")
    bullets = asks.get("bullets") or []
    if bullets:
        items = "".join(f"<li>{_html.escape(b)}</li>" for b in bullets[:8])
        parts.append(f"<p><strong>Requirements</strong></p><ul>{items}</ul>")
    skills = asks.get("skills") or job.skills or []
    if skills:
        parts.append(f"<p><strong>Skills:</strong> {_html.escape(', '.join(skills[:12]))}</p>")
    raw = (job.raw_text or "").strip()
    if len(raw) >= 300:
        return job_ld.full_text(raw)
    if raw and (not parts or len(" ".join(parts)) < 220):
        parts.append(f"<p>{_html.escape(raw[:1800])}</p>")
    return "".join(parts) or _html.escape(job.title or "Open role")


@router.get("/jobs/{job_id}/go")
def job_apply_link(request: Request, job_id: str, s: Session = Depends(get_db), user=Depends(current_user)):
    """Open the company's own page for a job. The free plan opens a few a week (sonar.services.applies)."""
    from sonar.services import applies
    from sonar.web.ratelimit import client_ip, hit

    job = s.get(Job, job_id) or _404()
    page = f"/jobs/{job.id}"
    headers = {"Cache-Control": "private, no-store", "X-Robots-Tag": "noindex, nofollow", "Referrer-Policy": "origin"}
    if "prefetch" in (request.headers.get("sec-purpose", "") + request.headers.get("purpose", "")):
        return Response(status_code=204, headers=headers)  # the browser guessing ahead, not a click
    url = contact.apply_url(job)
    if not url or not contact.unlocked(user, job):
        return RedirectResponse(page, 303, headers=headers)
    if contact.metered(user, job):
        visitor = request.session.get(applies.VISITOR, "")
        if user is None and not visitor:
            # Nobody who has opened a job page arrives without its id: this is a script reading links
            # (11,000 a day from 10,000 addresses, 24 Dec 2026) or a shared link. Show the job first.
            return RedirectResponse(page + "#apply", 303, headers=headers)
        got = applies.allowance(s, user, visitor, job)
        # Someone without cookies looks new every time, so an address has a daily ceiling too.
        if got.locked or (user is None and hit(f"apply-link:{client_ip(request)}", 150, 86400)):
            return RedirectResponse(page + "#apply", 303, headers=headers)
        if not got.opened and _is_human_get(request):
            applies.record(s, user, visitor or applies.visitor_id(request.session), job)
    return RedirectResponse(url, 303, headers=headers)


@router.get("/jobs/{job_id}/contact")
def job_contact(request: Request, job_id: str, draft: int = 0, s: Session = Depends(get_db), user=Depends(current_user)):
    """Show a hidden job's contact with one of the account's free ones (sonar.services.contact), signing in
    first if needed. ?draft=<application id> goes back to that draft."""
    job = s.get(Job, job_id) or _404()
    page = f"/jobs/{job.id}"
    headers = {"Cache-Control": "private, no-store", "X-Robots-Tag": "noindex, nofollow"}
    if "prefetch" in (request.headers.get("sec-purpose", "") + request.headers.get("purpose", "")):
        return Response(status_code=204, headers=headers)
    if not user:
        to = f"/login?next={page}/contact&ref=job-contact" if contact.free_left(None) else page + "#apply"
        return RedirectResponse(to, 303, headers=headers)
    if job.is_hidden and user.role == "student" and not contact.unlocked(user, job) and contact.open_free(s, user, job):
        request.session["ph_event"] = {"name": "free_contact_opened", "props": {"market": job.market or "", "left": contact.free_left(user)}}
    return RedirectResponse(f"/app/applications/{draft}" if draft > 0 else page + "#apply", 303, headers=headers)


@router.get("/jobs/{job_id}/{slug}")
@router.get("/jobs/{job_id}")
def job_page(request: Request, job_id: str, slug: str = "", peek: str = "", s: Session = Depends(get_db), user=Depends(current_user)):
    from sonar import jd
    from sonar.channels.broadcast import channel_for
    from sonar.models import SavedJob
    from sonar.tips import tips_for

    job = s.get(Job, job_id) or _404()
    shown = contact.view(job, user)  # post-only jobs: the poster's contact is Pro
    asks = jd.asks(shown)
    posted_dt = job.posted_at or datetime.now(timezone.utc)
    ld = {
        "@context": "https://schema.org", "@type": "JobPosting",
        "identifier": {"@type": "PropertyValue", "name": get_settings().app_name, "value": job.id},
        "title": job.title,
        "description": _job_description_html(shown, asks),
        "datePosted": posted_dt.date().isoformat(),
        "employmentType": {"internship": "INTERN", "full_time": "FULL_TIME", "contract": "CONTRACTOR"}.get(job.job_type, "OTHER"),
        "hiringOrganization": {"@type": "Organization", "name": job.company or "Undisclosed"},
        "directApply": bool(job.direct_email),
    }
    if logo := logos.logo_url(job.company):
        ld["hiringOrganization"]["logo"] = get_settings().base_url.rstrip("/") + logo
    if job.min_years:  # Google rejects 0 months
        ld["experienceRequirements"] = {
            "@type": "OccupationalExperienceRequirements",
            "monthsOfExperience": int(job.min_years) * 12,
        }
    if until := job_ld.valid_through(job):
        ld["validThrough"] = until.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    ld = _job_location_ld(job, ld)
    if ld and job.stipend_min:
        ld["baseSalary"] = {"@type": "MonetaryAmount", "currency": "INR", "value": {
            "@type": "QuantitativeValue", "minValue": job.stipend_min, "maxValue": job.stipend_max or job.stipend_min,
            "unitText": "MONTH"}}
    similar = _similar(s, job)
    more_links, near = _places(s, job)
    # Scraped text goes into a <script> block: escape HTML-significant characters so a
    # post can't close the tag or start a comment/escape sequence.
    ld_json = ld and json.dumps(ld).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")

    from sonar.channels.bot import connect_code
    from sonar.models import AlertSubscription, ChannelLink, Profile
    from sonar.services import company_intel
    from sonar.web import routes_discover

    brief = company_intel.brief_for_job(s, job)
    brief_badge = company_intel.badge_label(brief) or ("YC" if job.source == "yc" else "")
    saved = bool(user and s.get(SavedJob, (user.id, job.id)))
    has_resume = False
    has_chat = False
    has_alert = False
    tg_connect_url = ""
    bot_user = get_settings().telegram_bot_username
    if user:
        prof = s.get(Profile, user.id)
        has_resume = bool(prof and prof.resume_text)
        has_chat = bool(s.scalar(select(func.count()).select_from(ChannelLink).where(ChannelLink.user_id == user.id)))
        has_alert = bool(user.email and s.scalar(select(func.count()).select_from(AlertSubscription).where(
            AlertSubscription.email == user.email.strip().lower(), AlertSubscription.stopped_at.is_(None))))
        if bot_user and not has_chat:
            tg_connect_url = f"https://t.me/{bot_user}?start={connect_code(user.id)}"
    from sonar.services import applies

    if user is None and _is_human_get(request):
        applies.visitor_id(request.session)  # links on this page work only for someone who has seen a job page (web.app)
    free = applies.allowance(s, user, request.session.get(applies.VISITOR, ""), job)
    used_free_contact = bool(user and job.id in contact._opened(user))
    more_hidden, more_hidden_total = _more_hidden(s, job, user) if used_free_contact else ([], 0)
    resp = render(request, "job_detail.html", {"user": user, "job": shown, "free": free,
                                                "free_contacts": contact.free_left(user) if shown.contact_locked else 0,
                                                "used_free_contact": used_free_contact and not contact.is_pro(user),
                                                "more_hidden": more_hidden, "more_hidden_total": more_hidden_total, "ld": ld_json, "similar": similar,
                                                "tips": tips_for(job.role_category), "saved": saved,
                                                "has_resume": has_resume, "has_chat": has_chat, "has_alert": has_alert,
                                                "tg_connect_url": tg_connect_url,
                                                "asks": asks, "open_to": _open_to(request, job),
                                                "sections": jd.sections(shown.raw_text or "", job.title, job.company),
                                                "more_links": more_links, "onward": _onward(s, job),
                                                "onward_title": _onward_title(job), "near": near,
                                                "brief": brief,
                                                "brief_badge": brief_badge,
                                                "tg_channel": channel_for(job),
                                                "bot": bot_user,
                                                "role_label": routes_discover.lc(ROLE_LABELS[job.role_category])
                                                if job.role_category in routes_discover.ROLES else "",
                                                "canonical": f"/jobs/{job.id}/{slugify(job.title + ' ' + job.company)}"})
    if _is_human_get(request) and not peek:  # peek: the list opened it beside itself, nobody chose it yet
        # One atomic UPDATE at the very end: the row is locked only until the request commits,
        # not while the page's other queries run, so a busy job page can't make visitors queue.
        s.execute(update(Job).where(Job.id == job.id).values(views_count=Job.views_count + 1)
                  .execution_options(synchronize_session=False))
    return resp


def _open_to(request: Request, job) -> Optional[dict]:
    """Who may apply to a remote job, said to this visitor: {who, ok, note}. None when the job doesn't say."""
    if not job.remote or not job.open_to:
        return None
    # Crawlers get no country of their own: their copy of the page is stored for all of them.
    home = "" if is_bot(request) else (request.headers.get("cf-ipcountry") or "").strip().lower()
    here = eligibility.country(home)
    who = eligibility.who(job.open_to, home)
    if eligibility.WORLD in job.open_to:
        return {"who": who, "ok": True, "note": f"Open to people in {here}" if here else ""}
    if not here:
        return {"who": who, "ok": None, "note": ""}
    ok = home in job.open_to
    return {"who": who, "ok": ok, "note": f"Open to people in {here}" if ok else f"Not open to people in {here}. Only for: {who}."}


_SIMILAR_COLS = (Job.id, Job.title, Job.company, Job.posted_at)


def _similar(s: Session, job: Job, n: int = 5) -> list:
    """Same kind of role, closest first: same country and level, then the rest of the role.
    (Newest alone put senior US roles under a Bengaluru internship.)

    Two short queries ordered by date, so Postgres walks the posted_at index and stops after n,
    and only the four columns the page shows are read.
    """
    base = [Job.id != job.id, Job.rank > quality.UNLISTED, Job.is_repeat.is_(False),
            Job.role_category == job.role_category, _recent(14)]
    tiers = [[Job.market == job.market, Job.level == job.level]] if job.level else []
    tiers += [[Job.market == job.market], []]
    rows: list = []
    for extra in tiers:
        seen = [r.id for r in rows] or [""]
        rows += s.execute(select(*_SIMILAR_COLS).where(*base, *extra, Job.id.notin_(seen))
                          .order_by(Job.posted_at.desc()).limit(n - len(rows))).all()
        if len(rows) >= n:
            break
    return rows


def _places(s: Session, job: Job) -> tuple[list, list[dict]]:
    """Lists this job belongs to, and the country and job title pages close to it, without repeating a link."""
    from sonar.web import routes_discover

    links = routes_discover.links_for_job(s, job)
    near = routes_discover.near(s, titles=[job.title], codes=job.open_to or (), home=routes_discover.HOME.get(job.market, ""),
                                role=job.role_category, seed=job.id, n=14)
    if near:
        had = {x["href"] for x in links}
        near["links"] = [x for x in near["links"] if x["href"] not in had]
    had = {x["href"] for x in [*links, *(near["links"] if near else [])]}
    exact = routes_discover.exact(s, titles=[job.title], role=job.role_category, home=routes_discover.HOME.get(job.market, ""),
                                  seed=routes_discover.hourly(job.id), n=16, skip=had)
    return links, [g for g in (near, exact) if g and g["links"]]


def _onward_title(job: Job) -> str:
    from sonar.web.routes_discover import lc

    role = lc(ROLE_LABELS.get(job.role_category, "")) if job.role_category != "other" else ""
    place = {"india": " in India", "us": " in the US", "europe": " in the UK & Europe"}.get(job.market, "")
    return f"More {role + ' ' if role else ''}jobs{place}"


def _onward(s: Session, job: Job, hops: int = 6) -> list:
    """Links that make every open job reachable: ChatGPT's crawler finds pages by following links, and "Similar
    jobs" above always shows the newest few, so nothing led to the other 4 lakh.

    Jobs of one kind (market + role) form a ring in id order. Each page links to the next two, so no job is ever
    left out, and to a few places further round the ring, so any job is a handful of clicks from any other.
    The places come from the job's own id: the page links to the same jobs each time it is read.
    """
    ring = [Job.market == job.market, Job.role_category == job.role_category, Job.rank > quality.UNLISTED,
            Job.is_repeat.is_(False), Job.company != "", _still_open(), _not_closed()]

    def after(at: str, n: int) -> list:
        cols = (Job.id, Job.title, Job.company, Job.posted_at)
        got = s.execute(select(*cols).where(*ring, Job.id > at).order_by(Job.id).limit(n)).all()
        if len(got) < n:  # past the end: go on from the start
            got += s.execute(select(*cols).where(*ring).order_by(Job.id).limit(n - len(got))).all()
        return got

    rows = after(job.id, 2)
    for i in range(hops):
        rows += after(hashlib.sha256(f"{job.id}{i}".encode()).hexdigest()[:16], 1)
    return list({r.id: r for r in rows if r.id != job.id}.values())


def _more_hidden(s: Session, job: Job, user: Any, n: int = 3) -> tuple[list, int]:
    """Hidden jobs to offer someone who has just opened a free contact: same role and country, their
    level first, then those with an email in the post, newest first, one per company. As this person
    may see them (contact locked unless Pro), with how many there are in all."""
    opened = contact._opened(user) | {job.id}
    base = [Job.id.notin_(opened), Job.is_hidden.is_(True), Job.rank > quality.UNLISTED, Job.is_repeat.is_(False),
            Job.role_category == job.role_category, Job.market == job.market, _recent(14)]
    known = job.level and job.level != "unknown"
    order = ([(Job.level == job.level).desc()] if known else []) + [(Job.direct_email != "").desc(), Job.posted_at.desc()]
    rows, companies = [], {(job.company or "").strip().lower()} - {""}
    for j in s.scalars(select(Job).where(*base).order_by(*order).limit(n * 5)):
        name = (j.company or "").strip().lower()
        if name and name in companies:
            continue
        companies.add(name)
        rows.append(contact.view(j, user))
        if len(rows) == n:
            break
    total = s.scalar(select(func.count()).select_from(Job).where(*base)) or 0 if rows else 0
    return rows, total


@router.get("/tools/stipend-calculator")
def stipend_calc(request: Request, s: Session = Depends(get_db), user=Depends(current_user)):
    rows = s.execute(select(Job.role_category, Job.stipend_min).where(
        Job.job_type == "internship", Job.stipend_min.isnot(None), _recent(90))).all()
    by_role: dict[str, list[int]] = {}
    for role, v in rows:
        by_role.setdefault(role or "other", []).append(v)
    bench = sorted(((ROLE_LABELS.get(r, r), int(statistics.median(v)), len(v)) for r, v in by_role.items() if len(v) >= 5),
                   key=lambda t: -t[1])
    return render(request, "stipend.html", {"user": user, "bench": bench, "n": len(rows)})


@router.get("/reports/fresher-hiring")
def report(request: Request, s: Session = Depends(get_db), user=Depends(current_user)):
    return _report(request, s, user, city="", market="india")


@router.get("/reports/fresher-hiring/{city_slug}")
def report_city(request: Request, city_slug: str, s: Session = Depends(get_db), user=Depends(current_user)):
    city = CITY_SLUGS.get(city_slug)
    if city not in INDIAN_CITIES:
        _404()
    return _report(request, s, user, city=city, market="india")


@router.get("/reports/us-new-grad-hiring")
def report_us(request: Request, s: Session = Depends(get_db), user=Depends(current_user)):
    return _report(request, s, user, city="", market="us")


@router.get("/reports/us-new-grad-hiring/{city_slug}")
def report_us_city(request: Request, city_slug: str, s: Session = Depends(get_db), user=Depends(current_user)):
    city = CITY_SLUGS.get(city_slug) or _404()
    if city not in US_CITIES:
        _404()
    return _report(request, s, user, city=city, market="us")


def _report(request: Request, s: Session, user, city: str, market: str = "india"):
    is_us = market == "us"
    has_page = US_CITIES if is_us else INDIAN_CITIES  # a job can name other places ("India", "Berlin"): those have no page
    base = and_(_recent(30), Job.market == market)
    if city:
        base = and_(base, Job.cities.contains([city]))
    total = s.scalar(select(func.count()).select_from(Job).where(base)) or 0
    by_role = s.execute(select(Job.role_category, func.count()).where(base).group_by(Job.role_category)
                        .order_by(func.count().desc())).all()
    city_rows = [] if city else s.execute(select(func.unnest(Job.cities).label("c"), func.count()).where(base)
                                          .group_by("c").order_by(func.count().desc()).limit(60)).all()
    city_rows = [r for r in city_rows if r[0] in has_page][:10]
    by_type = dict(s.execute(select(Job.job_type, func.count()).where(base).group_by(Job.job_type)).all())
    companies = s.execute(select(Job.company, func.count()).where(base, Job.company != "")
                          .group_by(Job.company).having(func.count() >= 2).order_by(func.count().desc()).limit(15)).all()
    with_pay = s.scalar(select(func.count()).select_from(Job).where(
        base, or_(Job.stipend_min.isnot(None), Job.salary_range != ""))) or 0
    with_email = s.scalar(select(func.count()).select_from(Job).where(base, Job.direct_email != "")) or 0
    median_stipend = None
    if not is_us:
        stipends = [v for (v,) in s.execute(select(Job.stipend_min).where(base, Job.job_type == "internship",
                                                                           Job.stipend_min.isnot(None)))]
        median_stipend = int(statistics.median(stipends)) if len(stipends) >= 3 else None
    latest = s.scalars(select(Job).where(base).order_by(Job.posted_at.desc()).limit(6)).all() if city else []
    city_links = [c for c, n in s.execute(select(func.unnest(Job.cities).label("c"), func.count())
                                          .where(_recent(30), Job.market == market).group_by("c")
                                          .order_by(func.count().desc()).limit(80)).all() if c in has_page and c != city][:24]
    report_base = "/reports/us-new-grad-hiring" if is_us else "/reports/fresher-hiring"
    jobs_base = "/new-grad-jobs" if is_us else "/fresher-jobs"
    return render(request, "report.html", {
        "user": user, "total": total, "by_role": by_role, "by_city": city_rows, "by_type": by_type,
        "companies": companies, "with_pay": with_pay, "with_email": with_email, "roles": ROLE_LABELS,
        "median_stipend": median_stipend, "city": city, "latest": latest, "city_links": city_links,
        "market": market, "market_name": "the United States" if is_us else "India",
        "report_heading": "US new grad & startup hiring" if is_us else "Fresher hiring",
        "report_base": report_base, "jobs_base": jobs_base,
        "json_url": f"{report_base}.json",
        "canonical": f"{report_base}/{slugify(city)}" if city else report_base,
        "generated": datetime.now(timezone.utc)})


# ---------------------------------------------------------------- company hiring pages

def _company_slug():
    return func.trim(func.regexp_replace(func.lower(Job.company), "[^a-z0-9]+", "-", "g"), "-")


@router.get("/hiring")
def companies_hiring(request: Request, s: Session = Depends(get_db), user=Depends(current_user)):
    rows = s.execute(select(Job.company, func.count(), func.max(Job.posted_at))
                     .where(_recent(60), Job.company != "")
                     .group_by(Job.company).order_by(func.count().desc(), func.max(Job.posted_at).desc()).limit(300)).all()
    return render(request, "companies.html", {"user": user, "rows": rows})


@router.get("/for-companies")
def for_companies(request: Request, s: Session = Depends(get_db), user=Depends(current_user)):
    from sonar.models import Profile

    visible = and_(Profile.visible_to_companies.is_(True), Profile.resume_text != "")
    city_rows = select(func.unnest(Profile.cities).label("c")).where(visible).subquery()
    net = {
        "students": s.scalar(select(func.count()).select_from(Profile).where(visible)) or 0,
        "colleges": s.scalar(select(func.count(func.distinct(func.lower(Profile.college))))
                             .where(visible, Profile.college != "")) or 0,
        "cities": s.scalar(select(func.count(func.distinct(city_rows.c.c)))) or 0,
    }
    return render(request, "for_companies.html", {"user": user, "net": net})


@router.post("/for-companies/talk", dependencies=[Depends(public_form_limit)])
def for_companies_talk(request: Request, name: str = Form(...), email: str = Form(...), company: str = Form(""),
                       hires: str = Form(""), need: str = Form(""), message: str = Form(""),
                       s: Session = Depends(get_db)):
    from sonar.models import CompanyLead
    from sonar.web.deps import flash

    if "@" not in email:
        flash(request, "Add a valid work email.")
        return RedirectResponse("/for-companies#talk", 303)
    s.add(CompanyLead(name=name.strip()[:200], email=email.strip().lower()[:320], company=company.strip()[:200],
                      hires=hires[:40], need=need[:40], message=message.strip()[:4000]))
    flash(request, "Thanks. We'll email you within a working day.")
    return RedirectResponse("/for-companies", 303)


AI_BOTS = ["GPTBot", "OAI-SearchBot", "ChatGPT-User", "PerplexityBot", "Perplexity-User",
           "ClaudeBot", "Claude-SearchBot", "Claude-User", "Google-Extended", "CCBot",
           "Applebot-Extended", "Meta-ExternalAgent", "meta-webindexer"]


# ---------------------------------------------------------------- installable app (PWA)

@router.get("/manifest.webmanifest")
def manifest():
    st = get_settings()
    return JSONResponse({
        "name": st.app_name, "short_name": st.app_name,
        "description": "Hidden jobs for every job seeker, minutes after they’re posted.",
        "start_url": "/app?source=pwa", "scope": "/", "display": "standalone",
        "background_color": "#ffffff", "theme_color": "#ffffff", "lang": "en", "categories": ["business", "education"],
        "icons": [
            {"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png"},
            {"src": "/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png"},
            {"src": "/static/icons/icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
        "shortcuts": [
            {"name": "Your matches", "url": "/app"},
            {"name": "Applications", "url": "/app/applications"},
            {"name": "Browse jobs", "url": "/jobs"},
        ],
    }, media_type="application/manifest+json")


@router.get("/sw.js")
def service_worker():
    path = os.path.join(os.path.dirname(__file__), "static", "sw.js")
    with open(path, encoding="utf-8") as f:
        return Response(f.read(), media_type="text/javascript",
                        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


@router.get("/offline")
def offline(request: Request):
    return render(request, "offline.html", {"user": None})


@router.get("/robots.txt", response_class=PlainTextResponse)
def robots():
    private = "Disallow: /app\nDisallow: /company\nDisallow: /auth\nDisallow: /login\nDisallow: /screen\nDisallow: /admin\nDisallow: /boost\nDisallow: /try\nDisallow: /jobs/*/go\nDisallow: /jobs/*/contact\n"
    ai = "".join(f"User-agent: {b}\nAllow: /\n{private}\n" for b in AI_BOTS)
    return f"User-agent: *\n{private}\n{ai}Sitemap: {get_settings().base_url}/sitemap-posts.xml\nSitemap: {get_settings().base_url}/sitemap-lists.xml\nSitemap: {get_settings().base_url}/sitemap.xml\nSitemap: {get_settings().base_url}/sitemap-jobs.xml\nSitemap: {get_settings().base_url}/sitemap-h1b.xml\n"


@router.get("/sitemap.xml")
def sitemap(s: Session = Depends(get_db)):
    urls: list[tuple[str, str]] = [
        (u, "") for u in (
            "/", "/jobs", "/funded-startups", "/us-jobs", "/us-hidden-jobs", "/new-grad-jobs", "/visa-sponsorship-jobs",
            "/europe-jobs", "/remote-jobs", "/hidden-jobs", "/fresher-jobs",
            "/remote-internships", "/off-campus-drives", "/telegram",
            "/tools/stipend-calculator", "/reports/fresher-hiring", "/reports/us-new-grad-hiring",
            "/for-companies", "/browse", "/blog",
            "/match", "/cold-emails", "/about", "/is-hiringsonar-legit", "/help", "/pricing", "/contact", "/privacy", "/terms", "/docs",
        )
    ]
    from sonar import content
    from sonar.web.routes_content import TOP_CITIES, TOP_ROLES
    urls += [(f"/blog/{d.slug}", d.date.isoformat() if d.date else "") for d in content.posts()]
    urls += [(f"/roles/{r}-jobs-in-{slugify(c)}", "") for r in TOP_ROLES for c in TOP_CITIES]
    urls += [(f"/internships/{slugify(c)}", "") for c in sorted(INDIAN_CITIES)]
    urls += [(f"/fresher-jobs/{slugify(c)}", "") for c in sorted(INDIAN_CITIES)]
    urls += [(f"/new-grad-jobs/{slugify(c)}", "") for c in sorted(US_CITIES)]
    from sonar.web import routes_discover

    from sonar.web import routes_sponsors

    today = datetime.now(timezone.utc).date().isoformat()  # these lists change every day
    urls += [(p, today) for p in sorted(routes_discover.live_pages(s))]
    urls += [(p, "") for p in routes_sponsors.live_pages(s)]
    urls += [("/hiring", ""), ("/changelog", "")]
    urls += [(f"/reports/fresher-hiring/{slugify(c)}", "") for c in sorted(INDIAN_CITIES)]
    urls += [(f"/reports/us-new-grad-hiring/{slugify(c)}", "") for c in sorted(US_CITIES)]
    urls += [(f"/hiring/{slugify(c)}", "") for (c,) in s.execute(
        select(Job.company).where(_recent(60), Job.company != "").group_by(Job.company)
        .having(func.count() >= 3).order_by(func.count().desc()).limit(500))]
    for jid, title, company, posted_at in s.execute(
        select(Job.id, Job.title, Job.company, Job.posted_at).where(_recent(30), *_shown())
        .order_by(Job.posted_at.desc()).limit(5000)
    ):
        lastmod = posted_at.date().isoformat() if posted_at else ""
        urls.append((f"/jobs/{jid}/{slugify(title + ' ' + company)}", lastmod))
    # A page listed twice (e.g. /us-jobs is fixed here and live in routes_discover) is listed once.
    seen: set[str] = set()
    urls = [(u, lm) for u, lm in urls if not (u in seen or seen.add(u))]
    return _sitemap_xml(urls)


def _shown() -> tuple:
    """The jobs our lists show: open, named company, each opening once."""
    return _not_closed(), Job.rank > quality.UNLISTED, Job.company != "", Job.is_repeat.is_(False)


# Job ids are random hex, so their first character cuts the jobs into 16 even files, far below the 50,000 a file may hold.
_PARTS = "0123456789abcdef"


@router.get("/sitemap-lists.xml")
def sitemap_lists(s: Session = Depends(get_db)):
    """The pages that answer a question ("remote jobs open to people in Nigeria") on their own, fullest first."""
    from sonar.web import routes_discover

    n, today = routes_discover.counts(s), datetime.now(timezone.utc).date().isoformat()
    return _sitemap_xml([(p, today) for p in sorted(routes_discover.live_pages(s), key=lambda p: (-n[p], p))])


@router.get("/sitemap-posts.xml")
def sitemap_posts(s: Session = Depends(get_db)):
    """Jobs from people's hiring posts, newest first, on their own. They are on no other job site, and they are what
    Google and ChatGPT send people to us for, so they shouldn't wait behind 4 lakh career page jobs."""
    rows = s.execute(select(Job.id, Job.title, Job.company, Job.posted_at)
                     .where(Job.source.in_(eligibility._POSTS), _still_open(), *_shown()).order_by(Job.posted_at.desc()).limit(20_000))
    return _sitemap_xml([(f"/jobs/{i}/{slugify(t + ' ' + c)}", at.date().isoformat()) for i, t, c, at in rows])


@router.get("/sitemap-jobs.xml")
def sitemap_jobs():
    """Every open job. sitemap.xml has only the newest 5,000, a few hours' worth since the career pages came in."""
    base = get_settings().base_url
    body = "".join(f"<sitemap><loc>{base}/sitemap-jobs-{p}.xml</loc></sitemap>" for p in _PARTS)
    return Response(f'<?xml version="1.0" encoding="UTF-8"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{body}</sitemapindex>',
                    media_type="application/xml")


@router.get("/sitemap-jobs-{part}.xml")
def sitemap_jobs_part(part: str, s: Session = Depends(get_db)):
    if len(part) != 1 or part not in _PARTS:
        _404()
    rows = s.execute(select(Job.id, Job.title, Job.company, Job.posted_at)
                     .where(func.left(Job.id, 1) == part, _still_open(), *_shown()).order_by(Job.posted_at.desc()).limit(50_000))
    return _sitemap_xml([(f"/jobs/{i}/{slugify(t + ' ' + c)}", at.date().isoformat()) for i, t, c, at in rows])


@router.get("/sitemap-h1b.xml")
def sitemap_h1b(s: Session = Depends(get_db)):
    """The sponsor pages on their own, so they aren't one part in five of a list of job posts, and Search Console
    counts how many of them Google has indexed."""
    from sonar.web import routes_sponsors

    today = datetime.now(timezone.utc).date().isoformat()  # their job lists change every day
    return _sitemap_xml([(p, today) for p in routes_sponsors.live_pages(s)]
                        + [("/blog/companies-that-sponsor-h1b-hiring-now-2026", "")])


def _sitemap_xml(urls: list[tuple[str, str]]) -> Response:
    base = get_settings().base_url
    body = "".join(
        f"<url><loc>{base}{u}</loc>{f'<lastmod>{lm}</lastmod>' if lm else ''}</url>"
        for u, lm in urls
    )
    return Response(f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{body}</urlset>',
                    media_type="application/xml")


@router.get("/{key}.txt", response_class=PlainTextResponse)
def indexnow_key_file(key: str):
    """Serves /<INDEXNOW_KEY>.txt for IndexNow (Bing, DuckDuckGo, Yandex, ChatGPT Search) ownership check."""
    want = (get_settings().indexnow_key or "").strip()
    if not want or key != want:
        _404()
    return want


@router.get("/api/hidden-jobs.json")
def api_hidden_jobs(limit: int = 100, days: int = 7, field: str = "", market: str = "", s: Session = Depends(get_db)):
    """Public read-only feed of fresh hidden hiring posts (for auto-updating GitHub repos and tools).
    Never exposes raw email addresses; every entry links back to HiringSonar."""
    from sonar.markets import is_foreign_regional_remote

    lim = max(1, min(limit, 200))
    win = max(1, min(days, 14))
    base = get_settings().base_url.rstrip("/")
    conds = [_recent(win), Job.is_hidden.is_(True), Job.rank > quality.UNLISTED]
    if market in MARKETS:
        conds.append(Job.market == market)
    if field in job_fields.LABELS:
        conds.append(Job.field == field)
    if field == job_fields.TECH:
        conds.append(Job.role_category.in_(("software", "data", "product", "design")))
    rows = s.scalars(
        select(Job)
        .where(*conds)
        .order_by((Job.direct_email != "").desc(), Job.posted_at.desc())
        .limit(lim * 2)
    ).all()
    rows = [j for j in rows if not is_foreign_regional_remote(j.location or "")][:lim]
    if not rows:
        fallback_conds = [_recent(win), Job.rank > quality.UNLISTED]
        if market in MARKETS:
            fallback_conds.append(Job.market == market)
        if field in job_fields.LABELS:
            fallback_conds.append(Job.field == field)
        rows = s.scalars(select(Job).where(*fallback_conds).order_by(Job.posted_at.desc()).limit(lim)).all()
    items = [{
        "id": j.id,
        "title": j.title,
        "company": j.company or "Startup team",
        "market": j.market or "india",
        "location": (j.location or ("Remote" if j.remote else "")).split(",")[0] or "Remote",
        "remote": bool(j.remote),
        "role": j.role_category or "software",
        "job_type": j.job_type or "full_time",
        "level": j.level or "",
        "source": j.source or "linkedin",
        "has_direct_email": bool(j.direct_email),
        "posted_at": j.posted_at.isoformat() if j.posted_at else "",
        "age": _age_short(j.posted_at),
        "url": f"{base}/jobs/{j.id}/{slugify((j.title or '') + ' ' + (j.company or ''))}?ref=github-repo",
    } for j in rows]
    return JSONResponse(
        {"updated_at": datetime.now(timezone.utc).isoformat(), "source": base, "count": len(items), "jobs": items},
        headers={"Cache-Control": "public, max-age=300"},
    )


# ---------------------------------------------------------------- v1 board + JSON API

@router.get("/board")
def board():
    return FileResponse(os.path.join(BOARD, "index.html"))


@router.get("/styles.css")
def board_css():
    return FileResponse(os.path.join(BOARD, "styles.css"), media_type="text/css")


@router.get("/app.js")
def board_js():
    return FileResponse(os.path.join(BOARD, "app.js"), media_type="application/javascript")


def _v1(job: Job) -> dict:
    job = contact.view(job, None)  # an open API: post-only jobs leave out the poster's contact
    return {
        "id": job.id, "title": job.title, "company": job.company, "location": job.location, "market": job.market,
        "poster_name": job.poster_name, "poster_title": job.poster_title, "poster_url": job.poster_url,
        "post_url": job.post_url, "summary": job.summary, "apply_type": job.apply_type,
        "apply_contact": job.apply_contact, "tags": job.tags or job.skills or [], "is_featured": int(job.is_featured),
        "posted_at": job.posted_at.isoformat(), "created_at": job.created_at.isoformat(),
        "views_count": job.views_count, "direct_email": job.direct_email, "poster_type": job.poster_type,
        "experience_level": {"intern": "Intern", "fresher": "Fresher"}.get(job.level, ""),
        "salary_range": job.salary_range, "source": "hacker_news" if job.source == "hn" else job.source,
        "cold_dm_pitch": heuristics.generate_cold_dm_pitch(job.title, job.company, job.poster_name, job.tags or []),
    }


@router.get("/api/jobs")
def api_jobs(q: str = "", market: str = "", city: str = "", remote: str = "0", tag: str = "",
             limit: int = 50, offset: int = 0, s: Session = Depends(get_db)):
    conds = [_recent(7)]
    if market and market != "all":
        conds.append(Job.market == market)
    if city and city != "all":
        c = CITY_ALIASES.get(city.lower(), city)
        conds.append(or_(Job.cities.contains([c]), Job.location.ilike(f"%{city}%")))
    if q:
        conds.append(or_(Job.search.op("@@")(func.websearch_to_tsquery("english", q)), Job.title.ilike(f"%{q}%")))
    if remote in ("1", "true"):
        conds.append(Job.remote.is_(True))
    if tag:
        conds.append(or_(Job.tags.contains([tag.lower()]), Job.skills.contains([tag.lower()])))
    rows = s.scalars(select(Job).where(and_(*conds)).order_by(Job.is_featured.desc(), Job.posted_at.desc())
                     .offset(max(0, offset)).limit(min(max(1, limit), 200))).all()
    return {"jobs": [_v1(j) for j in rows], "count": len(rows)}


@router.get("/api/jobs/{job_id}")
def api_job(request: Request, job_id: str, s: Session = Depends(get_db)):
    job = s.get(Job, job_id)
    if not job:
        return JSONResponse({"error": "Job not found"}, status_code=404)
    if _is_human_get(request):
        job.views_count += 1
    return {"job": _v1(job)}


@router.get("/api/stats")
def api_stats(s: Session = Depends(get_db)):
    def count(*w):
        return s.scalar(select(func.count()).select_from(Job).where(*w)) or 0
    return {"total_jobs": count(), "india_jobs": count(Job.market == "india"), "global_jobs": count(Job.market == "global"),
            "telegram_alerts": count(Job.posted_to_channel.is_(True)), "featured_jobs": count(Job.is_featured.is_(True)),
            "total_views": s.scalar(select(func.coalesce(func.sum(Job.views_count), 0)))}


@router.post("/api/alerts/subscribe", dependencies=[Depends(api_write_limit)])
async def api_subscribe(request: Request, s: Session = Depends(get_db)):
    data = await request.json()
    email = (data.get("email") or "").strip().lower()
    if "@" not in email:
        return JSONResponse({"error": "Valid email address is required"}, status_code=400)
    s.execute(insert(AlertSubscription).values(
        email=email, telegram_handle=(data.get("telegram_handle") or "")[:100],
        keywords=(data.get("role_keywords") or "")[:300], city=(data.get("city_filter") or "")[:100],
        market=data.get("market") or "india").on_conflict_do_nothing())
    return JSONResponse({"success": True, "message": "Alert subscription saved!"}, status_code=201)


@router.post("/api/featured/submit", dependencies=[Depends(api_write_limit)])
async def api_featured(request: Request, s: Session = Depends(get_db)):
    data = await request.json()
    for f in ("company", "title", "apply_url", "contact_email", "description"):
        if not data.get(f):
            return JSONResponse({"error": f"Missing required field: {f}"}, status_code=400)
    sub = FeaturedSubmission(company=data["company"][:200], title=data["title"][:300],
                             location=(data.get("location") or "Remote")[:200], apply_url=data["apply_url"][:500],
                             description=data["description"], contact_email=data["contact_email"][:320],
                             tags=[str(t)[:40] for t in (data.get("tags") or [])][:10])
    s.add(sub)
    s.flush()
    return JSONResponse({"success": True, "submission_id": sub.id,
                         "message": "Submission received! We'll review and invoice via email within 2 hours."},
                        status_code=201)


def _404():
    raise HTTPException(404, "Not found")
