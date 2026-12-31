"""Landing pages that each answer one exact question, and the links that let crawlers find them.

AI search (ChatGPT, Perplexity, Claude) cites small pages that answer one question with a number,
like "348 remote software jobs open to people in India". Their crawlers follow links and mostly
ignore sitemaps, so every page here is linked from /browse, from its sibling pages and from job pages.

Families (every open job, every level):

- /india-jobs, /india-jobs/{role}, /us-jobs/{role}, /europe-jobs/{role}
- /remote-jobs/{role} and /remote-jobs/{role}/{market}  (remote roles open to people in that market)
- /remote-jobs-in/{country} and /remote-jobs-in/{country}/{title}, plus /remote-jobs-in/worldwide: remote jobs
  someone living there may really apply to (sonar.eligibility), by the job titles people search for
- /jobs-in/{city} and /jobs-in/{city}/{role}
- /india-jobs/{title}, /us-jobs/{title}, /europe-jobs/{title} and /jobs-in/{city}/{title}: the same places by exact
  job title (eligibility.TITLES), like "data analyst jobs in Bengaluru"

Pages with fewer than MIN_JOBS jobs still load but carry noindex and are left out of the hub and sitemap.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import zlib
from collections import Counter
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import String, any_, cast, func, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Session

from sonar import eligibility, payments
from sonar.db import get_db
from sonar.markets import ALL_CITIES, CITIES_BY_MARKET
from sonar.models import Job
from sonar.settings import get_settings
from sonar.web.deps import current_user, slugify
from sonar.web.pagecache import is_bot
from sonar.web.routes_public import CITY_SLUGS, ROLE_LABELS, _404, _job_where, _list, _not_closed, _recent, _still_open

router = APIRouter()
log = logging.getLogger("sonar.discover")

MIN_JOBS = 3
MIN_REMOTE = 5  # country pages share their worldwide jobs, so a page needs a little more to stand on
MIN_SHARED = 15  # and this many when none of its jobs names the country
MIN_TITLED = 10  # an exact job title in one city or country
WORLDWIDE = "worldwide"
ROLES = [r for r in ROLE_LABELS if r != "other"]
# market -> (path prefix, name used in "jobs in ...")
PLACES = {"india": ("india-jobs", "India"), "us": ("us-jobs", "the US"), "europe": ("europe-jobs", "the UK & Europe")}
# market slug in /remote-jobs/{role}/{slug} -> (market, who can apply)
REMOTE_FOR = {"india": ("india", "people in India"), "us": ("us", "people in the US"),
              "europe": ("europe", "people in the UK & Europe")}
CITY_ORDER = [c for m in ("india", "us", "europe") for c in CITIES_BY_MARKET[m]]


# Job titles a role page already covers under another name, and the page that does.
_AS_ROLE = {"recruiter": "hr", "ui-ux-design": "design"}
TITLED = [k for k in eligibility.TITLES if k not in ROLES and k not in _AS_ROLE and k != "virtual-assistant"]
_MARKET_OF = {c: m for m, cities in CITIES_BY_MARKET.items() for c in cities}


def titled_for(market: str, city: str = "") -> list[str]:
    """Job titles with a page of their own there. India's cities have /internships and /fresher-jobs for two of them."""
    skip = {"india": {"internship", "entry-level"} if city else {"entry-level"}, "us": {"entry-level"}}.get(market, set())
    return [k for k in TITLED if k not in skip]


def title_jobs(kind: str) -> str:
    return "internships" if kind == "internship" else f"{eligibility.TITLES[kind][0]} jobs"


def lc(label: str) -> str:
    """'Software' -> 'software', but 'HR' stays 'HR'."""
    return label if label[:2].isupper() else label[:1].lower() + label[1:]


def role_jobs(role: str) -> str:
    return f"{ROLE_LABELS[role]} jobs"


# ---------------------------------------------------------------- counts (cached)

_CACHE: dict = {"at": 0.0, "data": None, "busy": False}
_LOCK = threading.Lock()  # only one request builds the counts the first time
TTL = 600


def clear_cache() -> None:
    _CACHE.update(at=0.0, data=None, busy=False, file=None)


def counts(s: Session) -> dict[str, int]:
    """Path -> number of open jobs, for every landing page.

    Built once, then kept: after TTL seconds the old counts are still served while one background
    thread rebuilds them, so visitors never run these two big queries and they never pile up.
    """
    if _from_file():
        return _CACHE["data"]
    if _CACHE["data"] is None:
        with _LOCK:  # the first visits after a restart wait for one build instead of all running it
            if _CACHE["data"] is None:
                _CACHE.update(at=time.monotonic(), data=_build(s))
    elif time.monotonic() - _CACHE["at"] > TTL and not _CACHE["busy"]:
        with _LOCK:
            if not _CACHE["busy"]:
                _CACHE["busy"] = True
                threading.Thread(target=_rebuild, daemon=True).start()
    return _CACHE["data"]


FILE_OK = 3 * 3600  # older than this, the worker has stopped: count here instead


def _from_file() -> bool:
    """Take the worker's counts when they are there: counting reads every remote job's title, which is
    seconds of work the web process shouldn't do while people wait, least of all right after a restart."""
    path = get_settings().landing_counts_file
    if not path:
        return False
    try:
        at = os.stat(path).st_mtime
        if time.time() - at > FILE_OK:
            return False
        if _CACHE.get("file") != at or _CACHE["data"] is None:
            with open(path) as f:
                _CACHE.update(data=json.load(f), file=at, at=time.monotonic())
        return True
    except (OSError, ValueError):
        return False


def write_counts() -> int:
    """The worker's half: count, then swap the file in whole."""
    from sonar.db import session_scope

    path = get_settings().landing_counts_file
    if not path:
        return 0
    with session_scope() as s:
        if _saved_titles(TITLES_EVERY) is None:
            _save(path + ".titles", {"v": _titles_version(), "pages": _count_titles(s)})
        data = _build(s)
    _save(path, data)
    return len(data)


def _save(path: str, data: dict) -> None:
    with open(path + ".new", "w") as f:
        json.dump(data, f)
    os.replace(path + ".new", path)


TITLES_EVERY = 3 * 3600  # reading every open job's title takes the worker most of a minute


def _titles_version() -> int:
    return zlib.crc32(repr((sorted(eligibility.TITLES.items()), MIN_TITLED, ALL_CITIES and sorted(ALL_CITIES))).encode())


def _saved_titles(max_age: float) -> Optional[dict]:
    """The worker's last count of the job title pages, if it isn't older than max_age."""
    path = get_settings().landing_counts_file + ".titles"
    try:
        if time.time() - os.stat(path).st_mtime > max_age:
            return None
        with open(path) as f:
            got = json.load(f)
        return got["pages"] if got.get("v") == _titles_version() or max_age == float("inf") else None
    except (OSError, ValueError, KeyError):
        return None


def _count_titles(s: Session) -> dict[str, int]:
    """Jobs by exact title in each city and country, counted the way those pages filter."""
    n: Counter = Counter()
    slugs = {c: slugify(c) for c in ALL_CITIES}
    wide = {m: set(titled_for(m)) for m in PLACES}
    local = {m: set(titled_for(m, "city")) for m in PLACES}
    for title, market, cities, repeat in s.execute(
            select(Job.title, Job.market, Job.cities, Job.is_repeat)
            .where(_still_open(), _not_closed(), Job.company != "", Job.rank > 0).execution_options(yield_per=5000)):
        kinds = eligibility.title_kinds(title)
        if not kinds:
            continue
        if market in PLACES and not repeat:  # one opening in nine cities counts once for the country
            n.update(f"/{PLACES[market][0]}/{k}" for k in kinds if k in wide[market])
        for c in cities or ():
            if c in slugs:
                n.update(f"/jobs-in/{slugs[c]}/{k}" for k in kinds if k in local[_MARKET_OF[c]])
    return {p: k for p, k in n.items() if k >= MIN_TITLED}


def _rebuild() -> None:
    from sonar.db import session_scope

    try:
        with session_scope() as s:
            _CACHE.update(at=time.monotonic(), data=_build(s))
    except Exception:
        log.warning("landing page counts rebuild failed", exc_info=True)
    finally:
        _CACHE["busy"] = False


def _build(s: Session) -> dict[str, int]:
    data: dict[str, int] = {}

    def add(path: str, n: int) -> None:
        data[path] = data.get(path, 0) + n

    rows = s.execute(select(Job.market, Job.role_category, func.count())
                     .where(_still_open(), _not_closed(), Job.company != "", Job.rank > 0, Job.is_repeat.is_(False)).group_by(Job.market, Job.role_category)).all()
    for market, role, n in rows:
        if market in PLACES:
            prefix = PLACES[market][0]
            add(f"/{prefix}", n)
            if role in ROLES:
                add(f"/{prefix}/{role}", n)
    _count_open(s, add)
    # Counted the same way the city pages filter (the cities list), so the numbers match.
    city = func.unnest(Job.cities).label("city")
    sub = select(city, Job.role_category.label("role")).where(_still_open(), _not_closed(), Job.company != "", Job.rank > 0).subquery()
    for c, role, n in s.execute(select(sub.c.city, sub.c.role, func.count()).group_by(sub.c.city, sub.c.role)).all():
        if c in ALL_CITIES:
            add(f"/jobs-in/{slugify(c)}", n)
            if role in ROLES:
                add(f"/jobs-in/{slugify(c)}/{role}", n)
    data.update(_saved_titles(float("inf")) or {} if get_settings().landing_counts_file else _count_titles(s))
    return data


def _count_open(s: Session, add) -> None:
    """Remote jobs by who may apply: the market pages and the country pages. Counted the way the pages filter."""
    markets = {m: set(eligibility.codes_for(m)) for m in REMOTE_FOR}
    places = {WORLDWIDE: {eligibility.WORLD}, **{c: set(eligibility.codes_for(c)) for c in eligibility.COUNTRIES}}
    titled: dict[str, int] = {}
    own: set[str] = set()  # country + title pages with at least one job that names the country
    for title, role, market, open_to in s.execute(
            select(Job.title, Job.role_category, Job.market, Job.open_to)
            .where(_still_open(), _not_closed(), Job.company != "", Job.rank > 0, Job.is_repeat.is_(False), Job.remote.is_(True))
            .execution_options(yield_per=2000)):
        codes = set(open_to or ())
        if role in ROLES:
            add(f"/remote-jobs/{role}", 1)
            for m, want in markets.items():
                if codes & want or (m == "europe" and market == "europe"):
                    add(f"/remote-jobs/{role}/{m}", 1)
        here = [p for p, want in places.items() if codes & want]
        if here:
            kinds = eligibility.title_kinds(title)
            for p in here:
                add(f"/remote-jobs-in/{p}", 1)
                for k in kinds:
                    path = f"/remote-jobs-in/{p}/{k}"
                    titled[path] = titled.get(path, 0) + 1
                    if p == WORLDWIDE or eligibility.WORLD not in codes:
                        own.add(path)
    # A short page that only repeats the worldwide list isn't linked or indexed: that one is enough.
    for path, n in titled.items():
        if path in own or n >= MIN_SHARED:
            add(path, n)


def _enough(path: str) -> int:
    if path.startswith("/remote-jobs-in/"):
        return MIN_REMOTE
    return MIN_TITLED if path.rsplit("/", 1)[-1] in _TITLED else MIN_JOBS


_TITLED = frozenset(TITLED)


def _best_titles(c: dict, base: str, market: str, n: int, city: str = "", skip: str = "") -> list[dict]:
    """The job titles with the most open jobs in one place, fullest first."""
    got = [_link(c, f"{base}/{k}", _cap(title_jobs(k))) for k in titled_for(market, city) if k != skip]
    return sorted((x for x in got if x), key=lambda x: -x["count"])[:n]


def live_pages(s: Session) -> list[str]:
    """Every landing page with enough jobs to be worth indexing."""
    return [p for p, n in counts(s).items() if n >= _enough(p)]


def _link(c: dict, href: str, label: str) -> Optional[dict]:
    n = c.get(href, 0)
    return {"href": href, "label": label, "count": n} if n >= _enough(href) else None


def _group(title: str, links: list) -> Optional[dict]:
    links = [x for x in links if x]
    return {"title": title, "links": links} if links else None


# ---------------------------------------------------------------- hub data (for /browse)

def hub(s: Session) -> list[dict]:
    c = counts(s)
    from sonar.web import routes_sponsors

    groups = [
        *({**g, "title": f"US jobs at H-1B sponsors: {g['title'].lower()}"} for g in routes_sponsors._links(s)),
        _group("Jobs by country", [_link(c, f"/{p}", f"Jobs in {name}") for p, name in PLACES.values()]),
        _group("Remote jobs by role", [_link(c, f"/remote-jobs/{r}", f"Remote {lc(role_jobs(r))}") for r in ROLES]),
    ]
    for m, (_, who) in REMOTE_FOR.items():
        groups.append(_group(f"Remote jobs open to {who}",
                             [_link(c, f"/remote-jobs/{r}/{m}", f"Remote {lc(role_jobs(r))}") for r in ROLES]))
    groups += remote_links(s)
    for m, (p, name) in PLACES.items():
        groups.append(_group(f"Jobs in {name} by role", [_link(c, f"/{p}/{r}", role_jobs(r)) for r in ROLES]))
        groups.append(_group(f"Jobs in {name} by job title", _best_titles(c, f"/{p}", m, 99)))
    groups.append(_group("Jobs by city", [_link(c, f"/jobs-in/{slugify(x)}", x) for x in CITY_ORDER]))
    for x in CITY_ORDER:
        groups.append(_group(f"Jobs in {x} by role",
                             [_link(c, f"/jobs-in/{slugify(x)}/{r}", role_jobs(r)) for r in ROLES]))
        groups.append(_group(f"Jobs in {x} by job title", _best_titles(c, f"/jobs-in/{slugify(x)}", _MARKET_OF[x], 99, x)))
    return [g for g in groups if g]


def links_for_job(s: Session, job: Job) -> list[dict]:
    """Landing pages a job belongs to, for the job page (so crawlers reach them from every job)."""
    c = counts(s)
    role = job.role_category if job.role_category in ROLES else ""
    out = []
    if job.market == "us" and job.h1b and job.visa != "no":
        from sonar.web import routes_sponsors

        n = routes_sponsors.data(s)["pages"]
        for path, label in ([(f"{routes_sponsors.BASE}/{role}", f"{role_jobs(role)} at H-1B sponsors")] if role else []) + \
                [(routes_sponsors.BASE, "All US jobs at H-1B sponsors")]:
            if path in n:
                out.append({"href": path, "label": label, "count": n[path]})
    kinds = eligibility.title_kinds(job.title)
    for city in (job.cities or [])[:2]:
        if city in ALL_CITIES:
            exact = [k for k in kinds if k in titled_for(_MARKET_OF[city], city)][-2:]  # the narrower titles come last
            out += [_link(c, f"/jobs-in/{slugify(city)}/{k}", f"{_cap(title_jobs(k))} in {city}") for k in exact]
            if role:
                out.append(_link(c, f"/jobs-in/{slugify(city)}/{role}", f"{role_jobs(role)} in {city}"))
            out.append(_link(c, f"/jobs-in/{slugify(city)}", f"All jobs in {city}"))
    if job.market in PLACES:
        p, name = PLACES[job.market]
        out += [_link(c, f"/{p}/{k}", f"{_cap(title_jobs(k))} in {name}") for k in kinds if k in titled_for(job.market)][-2:]
        if role:
            out.append(_link(c, f"/{p}/{role}", f"{role_jobs(role)} in {name}"))
    if job.remote and job.open_to:
        codes = set(job.open_to)
        places = [WORLDWIDE] if eligibility.WORLD in codes else \
            [p for p, (code, _) in eligibility.COUNTRIES.items() if code in codes]
        if len(places) > 2:  # a job open to many countries leads to different ones than the next job does
            i = zlib.crc32(job.id.encode()) % len(places)
            places = (places[i:] + places[:i])[:2]
        for p in places:
            for k in eligibility.title_kinds(job.title)[:3]:
                out.append(_link(c, f"/remote-jobs-in/{p}/{k}", _remote_h1(p, k)))
            out.append(_link(c, f"/remote-jobs-in/{p}", _remote_h1(p)))
    elif not job.remote and job.market in HOME:
        p = HOME[job.market]
        out += [_link(c, f"/remote-jobs-in/{p}/{k}", _remote_h1(p, k)) for k in eligibility.title_kinds(job.title)[:2]]
        out.append(_link(c, f"/remote-jobs-in/{p}", _remote_h1(p)))
    if role and job.remote:
        if job.market in REMOTE_FOR:
            out.append(_link(c, f"/remote-jobs/{role}/{job.market}",
                             f"Remote {lc(role_jobs(role))} open to {REMOTE_FOR[job.market][1]}"))
        out.append(_link(c, f"/remote-jobs/{role}", f"Remote {lc(role_jobs(role))}"))
    return [x for x in out if x]


# ---------------------------------------------------------------- the page

def _answer(s: Session, phrase: str, filters: dict, c: dict) -> str:
    """One quotable sentence: how many, how fresh, and who is hiring most.

    The counts come from the job list's own query (c), so only the top companies need a query here.
    """
    total, day = c.get("", 0), c.get("24h", 0)
    if not total:
        return ""
    where = _job_where(s, **filters)
    top = [co for co, _ in s.execute(
        select(Job.company, func.count()).where(where, Job.company != "")
        .group_by(Job.company).order_by(func.count().desc(), Job.company).limit(3)).all()]
    today = datetime.now(timezone.utc).strftime("%-d %B %Y")
    text = (f"HiringSonar lists {total:,} {phrase if ' open to ' in phrase else 'open ' + phrase} as of {today}"
            + (f", {'all' if day == total and total > 1 else f'{day:,}'} of them posted in the last 24 hours." if day else "."))
    if top:
        names = top[0] if len(top) == 1 else ", ".join(top[:-1]) + " and " + top[-1]
        text += f" Hiring now: {names}."
    return text


def _facts(s: Session, filters: dict, n: int) -> dict:
    """How many of these jobs name the country, and who is hiring most. Read once for the line and the questions."""
    place = eligibility.COUNTRIES.get(filters.get("open_to", ""))
    where = _job_where(s, **filters)
    named = (s.scalar(select(func.count()).select_from(Job).where(where, Job.open_to.contains([place[0]]))) or 0) if place and n else 0
    top = [co for co, _ in s.execute(select(Job.company, func.count()).where(where).group_by(Job.company)
                                     .order_by(func.count().desc(), Job.company).limit(3))] if n else []
    return {"n": n, "place": place, "named": named, "top": top, "today": datetime.now(timezone.utc).strftime("%-d %B %Y")}


def _and(names: list) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _split(f: dict) -> str:
    far = f["n"] - f["named"]
    if not f["named"]:
        return "It is open worldwide." if far == 1 else "All of them are open worldwide."
    if not far:
        return f"{'It names' if f['n'] == 1 else 'All of them name'} {f['place'][1]} or its region."
    return (f"{f['named']:,} {'names' if f['named'] == 1 else 'name'} {f['place'][1]} or its region, "
            f"and {far:,} {'is' if far == 1 else 'are'} open worldwide.")


def _lead(what: str, f: dict) -> str:
    """The first line under the heading: how many, who can apply, as of when, who is hiring."""
    if not f["n"]:
        return ""
    return (f"HiringSonar lists {f['n']:,} open {what} as of {f['today']}." + (f" {_split(f)}" if f["place"] else "")
            + (f" Hiring now: {_and(f['top'])}." if f["top"] else ""))


def _questions(place: str, kind: str, f: dict) -> list[tuple[str, str]]:
    """The questions people type, answered from this page's own numbers."""
    if not f["n"]:
        return []
    st = get_settings()
    jobs = f"remote {eligibility.TITLES[kind][0]} jobs" if kind else "remote jobs"
    name = f["place"][1] if f["place"] else ""
    here = f"open to people in {name}" if name else "open worldwide"
    who, cost = _remote_notes(place)
    return [
        (f"How many {jobs} are {here}?", f"{f['n']:,} as of {f['today']}." + (f" {_split(f)}" if name else "")),
        (f"Can I apply to these jobs from {name}?" if name else "Can I apply to these jobs from any country?", who),
        *([(f"Which companies are hiring for {jobs} {here}?", f"{_and(f['top'])} {'has' if len(f['top']) == 1 else 'have'} the most open now.")] if f["top"] else []),
        ("Are these jobs real?", f"{st.app_name} reads them from company career pages, job feeds and public hiring posts, runs a scam check "
                                  "on each one and links to the original. A real employer never asks you to pay to be hired."),
        ("What does it cost to apply?", cost),
    ]


def _page(request: Request, s: Session, user, *, path: str, h1: str, phrase: str, description: str,
          related: list, title: str = "", min_index: int = MIN_JOBS, notes: tuple = (), lead: str = "", own_words: bool = True,
          where: Optional[list] = None, quick: Optional[list] = None, questions=None, crumbs: tuple = (), **filters):
    known: dict = {}

    def facts(c: dict) -> dict:
        if not known:
            known.update(_facts(s, filters, c.get("", 0)))
        return known

    return _list(request, s, user, h1=h1, title=title or h1, description=description, canonical=path, notes=notes,
                 own_words=own_words, where=where, quick=quick, lead=(lambda c: _lead(lead, facts(c))) if lead else (lambda c: _answer(s, phrase, filters, c)),
                 questions=(lambda c: questions(facts(c))) if questions else None, crumbs=crumbs,
                 related=[g for g in related if g],
                 min_index=min_index, h1_count=True, **filters)


def _role_or_404(role: str) -> str:
    return role if role in ROLES else _404()


def _city_or_404(city_slug: str) -> str:
    city = CITY_SLUGS.get(city_slug)
    return city if city in ALL_CITIES else _404()


def _title_questions(what: str, place: str, market: str, f: dict) -> list[tuple[str, str]]:
    """The questions people type about one job title in one place, answered from this page's own numbers."""
    if not f["n"]:
        return []
    st = get_settings()
    week, month = ("pro_week", "pro_month") if market == "india" else ("pro_week_usd", "pro_month_usd")
    return [
        (f"How many {what} are open in {place}?", f"{f['n']:,} as of {f['today']}, from employers that name themselves."),
        *([(f"Which companies are hiring for {what} in {place}?", f"{_and(f['top'])} {'has' if len(f['top']) == 1 else 'have'} the most open now.")] if f["top"] else []),
        ("Where do these jobs come from?", f"{st.app_name} reads company career pages, job feeds and public hiring posts, runs a scam check on each one and "
                                            "links to the original. Each was posted in the last 30 days, or is still open on the employer's page."),
        ("What does it cost to apply?", (f"Reading every job is free, with {st.free_apply_links_per_week} company apply links a week. " if st.free_apply_links_per_week
                                          else "Reading every job is free. ")
         + f"Pro opens all of them: {payments.price(week)} for 7 days or {payments.price(month)} for 30 days, with no automatic renewal."),
    ]


def _search_once(s: Session, kind: str, **filters):
    """The jobs with this title, as a condition. Matching titles is the slow part of these pages, and a page asks
    about its jobs five times (counts, rows, companies): find them once (US QA jobs: 32 seconds before, 3 after)."""
    ids = list(s.scalars(select(Job.id).where(_job_where(s, extra=Job.title.op("~*")(eligibility.title_sql(kind)), **filters))))
    return Job.id == any_(cast(ids, ARRAY(String)))


def _title_page(request: Request, s: Session, user, market: str, kind: str, city: str = ""):
    """One exact job title in one city or country: "Data analyst jobs in Bengaluru"."""
    prefix, name = PLACES[market]
    base = f"/jobs-in/{slugify(city)}" if city else f"/{prefix}"
    to = eligibility.ALIASES.get(kind) or _AS_ROLE.get(kind)
    if to:
        return RedirectResponse(f"{base}/{_AS_ROLE.get(to, to)}", 301)
    if market == "india" and kind == "entry-level":
        return RedirectResponse("/fresher-jobs" + (f"/{slugify(city)}" if city else ""), 301)
    if market == "india" and city and kind == "internship":
        return RedirectResponse(f"/internships/{slugify(city)}", 301)
    if market == "us" and kind == "entry-level":
        return RedirectResponse("/new-grad-jobs" + (f"/{slugify(city)}" if city else ""), 301)
    if kind not in titled_for(market, city):
        _404()
    c = counts(s)
    place, what, path = city or name, title_jobs(kind), f"{base}/{kind}"
    best = _best_titles(c, base, market, 30, city, skip=kind)
    abroad = {"india": ("india",), "us": ("united-states",), "europe": ("united-kingdom", "germany")}[market]
    related = [
        _group(f"Other jobs in {place} by title", best),
        _group(f"{_cap(what)} by city", [_link(c, f"/jobs-in/{slugify(x)}/{kind}", x) for x in CITIES_BY_MARKET[market] if x != city]),
        _group("Wider searches", [*([_link(c, f"/{prefix}/{kind}", f"{_cap(what)} in {name}")] if city else []),
                                  _link(c, base, f"All jobs in {place}"),
                                  *(_link(c, f"/remote-jobs-in/{p}/{kind}", _remote_h1(p, kind)) for p in abroad)]),
        near(s, home=abroad[0], kinds=(kind,), seed=path),
    ]
    quick = [{"href": base, "label": "All jobs", "count": c[base]}] if c.get(base) else []
    quick += [{"href": path, "label": _cap(eligibility.TITLES[kind][0]), "count": c[path], "on": True}] if c.get(path) else []
    quick += [{**x, "label": _cap(eligibility.TITLES[x["href"].rsplit("/", 1)[-1]][0])} for x in best[:12]]
    filters = {"city": city, "city_exact": True} if city else {"market": market}
    return _page(request, s, user, path=path, h1=f"{_cap(what)} in {place}", phrase=f"{what} in {place}", related=related, quick=quick,
                 description=f"Open {what} in {place}, from company career pages and hiring posts. Updated through the day.",
                 min_index=MIN_TITLED, questions=lambda f: _title_questions(what, place, market, f),
                 crumbs=(("Jobs", "/jobs"), (f"Jobs in {place}", base), (_cap(eligibility.TITLES[kind][0]), path)),
                 extra=_search_once(s, kind, **filters), **filters)


def _place_page(request, s, user, market: str, role: str = ""):
    if role and role not in ROLES:
        return _title_page(request, s, user, market, role)
    prefix, name = PLACES[market]
    c = counts(s)
    if role:
        _role_or_404(role)
        h1 = f"{role_jobs(role)} in {name}"
        path = f"/{prefix}/{role}"
        related = [
            _group(f"Other jobs in {name}", [_link(c, f"/{prefix}/{r}", role_jobs(r)) for r in ROLES if r != role]),
            _group(f"Jobs in {name} by title", _best_titles(c, f"/{prefix}", market, 24)),
            _group(f"{role_jobs(role)} by city",
                   [_link(c, f"/jobs-in/{slugify(x)}/{role}", x) for x in CITIES_BY_MARKET[market]]),
            _group(f"Remote {lc(role_jobs(role))}",
                   [_link(c, f"/remote-jobs/{role}/{market}", f"Open to {REMOTE_FOR[market][1]}"),
                    _link(c, f"/remote-jobs/{role}", "Anywhere")]),
        ]
    else:
        h1 = f"Jobs in {name}"
        path = f"/{prefix}"
        related = [_group(f"Jobs in {name} by role", [_link(c, f"/{prefix}/{r}", role_jobs(r)) for r in ROLES]),
                   _group(f"Jobs in {name} by title", _best_titles(c, f"/{prefix}", market, 50)),
                   _group(f"Jobs in {name} by city",
                          [_link(c, f"/jobs-in/{slugify(x)}", x) for x in CITIES_BY_MARKET[market]])]
    phrase = lc(h1)
    return _page(request, s, user, path=path, h1=h1, phrase=phrase,
                 description=f"Live count of {phrase}, from LinkedIn and X hiring posts, Hacker News and company "
                             f"career pages. Updated every few minutes.",
                 related=related, market=market, role=role)


@router.get("/india-jobs")
def india_jobs(request: Request, s: Session = Depends(get_db), user=Depends(current_user)):
    return _place_page(request, s, user, "india")


@router.get("/india-jobs/{role}")
def india_role(request: Request, role: str, s: Session = Depends(get_db), user=Depends(current_user)):
    return _place_page(request, s, user, "india", role)


@router.get("/us-jobs")
def us_jobs(request: Request, s: Session = Depends(get_db), user=Depends(current_user)):
    return _place_page(request, s, user, "us")


@router.get("/europe-jobs")
def europe_jobs(request: Request, s: Session = Depends(get_db), user=Depends(current_user)):
    return _place_page(request, s, user, "europe")


@router.get("/us-jobs/{role}")
def us_role(request: Request, role: str, s: Session = Depends(get_db), user=Depends(current_user)):
    return _place_page(request, s, user, "us", role)


@router.get("/europe-jobs/{role}")
def europe_role(request: Request, role: str, s: Session = Depends(get_db), user=Depends(current_user)):
    return _place_page(request, s, user, "europe", role)


@router.get("/remote-jobs/{role}")
@router.get("/remote-jobs/{role}/{market}")
def remote_role(request: Request, role: str, market: str = "", s: Session = Depends(get_db),
                user=Depends(current_user)):
    _role_or_404(role)
    if market and market not in REMOTE_FOR:
        _404()
    c = counts(s)
    base = f"Remote {lc(role_jobs(role))}"
    h1 = f"{base} open to {REMOTE_FOR[market][1]}" if market else base
    path = f"/remote-jobs/{role}" + (f"/{market}" if market else "")
    related = [
        _group(f"{base} by where you live",
               [_link(c, f"/remote-jobs/{role}/{m}", f"Open to {who}") for m, (_, who) in REMOTE_FOR.items()
                if m != market] + ([_link(c, f"/remote-jobs/{role}", "Anywhere")] if market else [])),
        _group("Other remote jobs", [_link(c, f"/remote-jobs/{r}" + (f"/{market}" if market else ""),
                                           f"Remote {lc(role_jobs(r))}") for r in ROLES if r != role]),
    ]
    phrase = lc(h1)
    return _page(request, s, user, path=path, h1=h1, phrase=phrase,
                 description=f"Live count of {phrase}, found in hiring posts and company career pages minutes after "
                             f"they go up.",
                 related=related, remote=True, role=role, open_to=REMOTE_FOR[market][0] if market else "")


# ---------------------------------------------------------------- remote jobs by country and job title

_SAY_ONLINE = {"nigeria", "kenya", "ghana", "uganda", "philippines", "pakistan", "bangladesh", "nepal", "sri-lanka"}


def _remote_h1(place: str, kind: str = "") -> str:
    what = f"Remote {eligibility.TITLES[kind][0]} jobs" if kind else "Remote jobs"
    return f"{what} open worldwide" if place == WORLDWIDE else f"{what} open to people in {eligibility.COUNTRIES[place][1]}"


def remote_links(s: Session) -> list[dict]:
    """The country pages and the worldwide ones by job title (for /browse and /remote-jobs)."""
    c = counts(s)
    return [g for g in (
        _group("Remote jobs by where you live",
               [_link(c, f"/remote-jobs-in/{WORLDWIDE}", "Open worldwide")]
               + [_link(c, f"/remote-jobs-in/{p}", f"Open to people in {name}")
                  for p, (_, name) in eligibility.COUNTRIES.items()]),
        _group("Remote jobs open worldwide, by job title",
               [_link(c, f"/remote-jobs-in/{WORLDWIDE}/{k}", _cap(label)) for k, (label, _) in eligibility.TITLES.items()]),
    ) if g]


# Where most people who look for remote work from home live, outside the US and Europe.
_FIRST_CITIES = ("Bengaluru", "Hyderabad", "Pune", "Mumbai", "Delhi", "New York", "San Francisco", "London", "Berlin")
_FIRST = ("nigeria", "philippines", "india", "pakistan", "kenya", "south-africa", "bangladesh", "ghana", "egypt", "nepal")


def directory(s: Session) -> list[dict]:
    """The homepage's list of lists. Search crawlers rank a site's pages by the links they get from its main ones and
    fetch only the top of that order (arxiv.org/abs/2612.05157), and the homepage led to none of these."""
    c = counts(s)

    def name(p: str) -> str:
        return _cap(eligibility.COUNTRIES[p][1].removeprefix("the "))

    def best(place: str, n: int) -> list:
        got = [_link(c, f"/remote-jobs-in/{place}/{k}", _cap(lbl)) for k, (lbl, _) in eligibility.TITLES.items()]
        return sorted((x for x in got if x), key=lambda x: -x["count"])[:n]

    countries = [_link(c, f"/remote-jobs-in/{p}", name(p))
                 for p in (*_FIRST, *sorted((p for p in eligibility.COUNTRIES if p not in _FIRST), key=name))]
    groups = [
        _group("Remote jobs by country", [_link(c, f"/remote-jobs-in/{WORLDWIDE}", "Worldwide"), *countries[:len(_FIRST)]]),
        _group("More countries", countries[len(_FIRST):]),
        _group("Remote jobs open worldwide", best(WORLDWIDE, 60)),
        *(_group(f"Remote jobs in {name(p)}", best(p, 12)) for p in _FIRST),
        *(_group(f"Jobs in {place}", [_link(c, f"/{prefix}/{r}", ROLE_LABELS[r]) for r in ROLES]
                 + [_link(c, f"/jobs-in/{slugify(x)}", x) for x in CITIES_BY_MARKET[m]]) for m, (prefix, place) in PLACES.items()),
        *(_group(f"Jobs in {place} by title", _best_titles(c, f"/{prefix}", m, 14)) for m, (prefix, place) in PLACES.items()),
        *(_group(f"Jobs in {x} by title", _best_titles(c, f"/jobs-in/{slugify(x)}", _MARKET_OF[x], 10, x)) for x in _FIRST_CITIES),
    ]
    return [g for g in groups if g]


HOME = {"india": "india", "us": "united-states"}  # market -> its country page
_ROLE_KINDS = {"software": ("software-developer", "web-developer"), "data": ("data-analyst", "data-scientist"),
               "product": ("product-manager", "business-analyst"), "design": ("ui-ux-design", "graphic-design"),
               "marketing": ("marketing", "social-media"), "sales": ("sales", "sales-development"),
               "finance": ("accountant", "financial-analyst"), "operations": ("operations", "virtual-assistant"),
               "growth": ("marketing", "digital-marketing"), "business": ("business-analyst", "sales"),
               "consulting": ("business-analyst", "project-manager"), "hr": ("recruiter",), "content": ("writer", "content-writer")}


def near(s: Session, titles=(), codes=(), home: str = "", seed: str = "", kinds=(), role: str = "", n: int = 10) -> Optional[dict]:
    """Country pages close to what this page is about: its job titles, its country, and the countries its jobs take.

    ChatGPT's crawler follows links in the body of a page and skips the footer (its log, 28 Dec 2026: none of the
    footer's country links were read in 13 hours), so the pages it does read need these in the body. `seed` moves
    the last places along from page to page, so together they reach every country.
    """
    c = counts(s)
    kinds = list(kinds) or list(_ROLE_KINDS.get(role, ())) or \
        [k for k, _ in Counter(k for t in titles for k in eligibility.title_kinds(t)).most_common(2)]
    codes = set(codes)

    def turn(xs: list) -> list:
        i = zlib.crc32(seed.encode()) % len(xs) if xs else 0
        return xs[i:] + xs[:i]

    named = turn([p for p, (code, _) in eligibility.COUNTRIES.items() if code in codes])[:3]
    rest = turn([p for p in eligibility.COUNTRIES if c.get(f"/remote-jobs-in/{p}", 0) >= MIN_SHARED])
    places = list(dict.fromkeys([*([home] if home else []), *named, WORLDWIDE, *rest]))
    name = {p: "Worldwide" if p == WORLDWIDE else _cap(eligibility.COUNTRIES[p][1].removeprefix("the ")) for p in places}
    out = [_link(c, f"/remote-jobs-in/{p}/{k}", f"{_cap(eligibility.TITLES[k][0])} jobs, {name[p]}") for p in places[:3] for k in kinds[:2]]
    out += [_link(c, f"/remote-jobs-in/{p}", name[p]) for p in places[:n]]
    return _group("Remote jobs by where you live", [x for x in out if x][:n])


_EXACT: dict = {"of": None, "links": []}


def _exact_links(s: Session) -> list[tuple[str, str, dict]]:
    """Every page for one exact title in one place, with its title and country: (title, country page, link)."""
    c = counts(s)
    if _EXACT["of"] is not c:
        city = {slugify(x): x for x in ALL_CITIES}
        out = []
        for path in c:
            place, _, kind = path.lstrip("/").rpartition("/")
            if kind not in eligibility.TITLES:
                continue
            what = title_jobs(kind)
            if place.startswith("jobs-in/") and (name := city.get(place[8:])):
                home, label = HOME.get(_MARKET_OF.get(name, ""), ""), f"{_cap(what)} in {name}"
            elif name := next((n for p, n in PLACES.values() if p == place), ""):
                home, label = next(HOME.get(m, "") for m, (p, _) in PLACES.items() if p == place), f"{_cap(what)} in {name}"
            elif place.startswith("remote-jobs-in/") and place[15:] in eligibility.COUNTRIES:
                home = place[15:]
                label = f"Remote {what}, {_cap(eligibility.COUNTRIES[home][1].removeprefix('the '))}"
            else:
                continue
            if link := _link(c, path, label):
                out.append((kind, home, link))
        _EXACT.update(of=c, links=out)
    return _EXACT["links"]


def exact(s: Session, titles=(), kinds=(), role: str = "", home: str = "", seed: str = "", n: int = 24, skip=()) -> Optional[dict]:
    """Links to pages for one exact title in one place. Half fit this page, half are the next few of all of them.

    ChatGPT names pages like "63 data analyst jobs in Bengaluru", but its crawler has to find them, and nine in ten of
    its visits are to job and company pages (31 Dec 2026), which linked to almost none. `seed` should change with the
    page and the hour: the crawler opens the same company pages every few hours, and finds new links each time.
    """
    kinds = set(kinds) or set(_ROLE_KINDS.get(role, ())) | \
        {k for k, _ in Counter(k for t in titles for k in eligibility.title_kinds(t)).most_common(3)}
    skip = set(skip)
    links = [x for x in _exact_links(s) if x[2]["href"] not in skip]
    if not links:
        return None
    at = zlib.crc32(seed.encode())

    def take(xs: list, k: int) -> list:
        i = at % len(xs) if xs else 0
        return (xs[i:] + xs[:i])[:k]

    here = [x[2] for x in links if x[0] in kinds and (not home or x[1] == home)]
    same = [x[2] for x in links if x[0] in kinds]
    got = {x["href"]: x for x in [*take(here, n // 4), *take(same, n // 4)]}
    got |= {x["href"]: x for x in take([x[2] for x in links if x[2]["href"] not in got], n - len(got))}
    return _group("Jobs by title and place", list(got.values()))


def hourly(seed: str) -> str:
    return f"{seed}{datetime.now(timezone.utc):%j%H}"


def _cap(label: str) -> str:
    return label[:1].upper() + label[1:]


def _remote_notes(place: str) -> tuple:
    """How the list is chosen, and what applying costs, in plain words."""
    st = get_settings()
    name = "" if place == WORLDWIDE else eligibility.COUNTRIES[place][1]
    who = ("Every job here says it is open worldwide, or comes from a feed that names no country limit."
           if not name else
           f"Every job here names {name} or its region, or is open worldwide.")
    checked = (" We leave out jobs whose post asks you to live somewhere else or to already have the right to work there. "
               "Read the post before you apply: employers can change their rules.")
    week, month = ("pro_week", "pro_month") if place == "india" else ("pro_week_usd", "pro_month_usd")
    free = (f"Reading every job is free. A free account opens {st.free_apply_links_per_week} company apply links a week. "
            if st.free_apply_links_per_week else "Reading every job is free. ")
    return (who + checked + " Each was posted in the last 30 days, or is still open on the employer's page or the feed it came from.",
            f"{free}Pro opens all of them: {payments.price(week)} for 7 days or {payments.price(month)} for 30 days, "
            f"paid once, with no automatic renewal.")


@router.get("/remote-jobs-in/{place}")
@router.get("/remote-jobs-in/{place}/{kind}")
def remote_in(request: Request, place: str, kind: str = "", s: Session = Depends(get_db), user=Depends(current_user)):
    if place != WORLDWIDE and place not in eligibility.COUNTRIES:
        _404()
    if kind in eligibility.ALIASES:
        return RedirectResponse(f"/remote-jobs-in/{place}/{eligibility.ALIASES[kind]}", 301)
    if kind and kind not in eligibility.TITLES:
        _404()
    c = counts(s)
    h1 = _remote_h1(place, kind)
    path = f"/remote-jobs-in/{place}" + (f"/{kind}" if kind else "")
    label = eligibility.TITLES[kind][0] if kind else ""
    related = [
        _group(("Other remote jobs" if kind else "Remote jobs") +
               (" open worldwide" if place == WORLDWIDE else f" open to people in {eligibility.COUNTRIES[place][1]}"),
               ([_link(c, f"/remote-jobs-in/{place}", "All of them")] if kind else [])
               + [_link(c, f"/remote-jobs-in/{place}/{k}", _cap(lbl))
                  for k, (lbl, _) in eligibility.TITLES.items() if k != kind]),
        _group(f"Remote {label} jobs by where you live" if kind else "Remote jobs by where you live",
               [_link(c, f"/remote-jobs-in/{p}" + (f"/{kind}" if kind else ""),
                      "Open worldwide" if p == WORLDWIDE else _cap(eligibility.COUNTRIES[p][1].removeprefix("the ")))
                for p in (WORLDWIDE, *eligibility.COUNTRIES) if p != place]),
    ]
    what = f"Remote and work from home {label + ' ' if label else ''}jobs"
    where = "you can do from anywhere" if place == WORLDWIDE else f"you can apply to from {eligibility.COUNTRIES[place][1]}"
    here = place != WORLDWIDE and eligibility.COUNTRIES[place]
    only = Job.title.op("~*")(eligibility.title_sql(kind)) if kind else None
    # Google asks for pages that add something of their own, so it is kept off the ones where no job names the country.
    own_words = not here or not kind or s.scalar(select(Job.id).where(
        _still_open(), _not_closed(), Job.company != "", Job.rank > 0, Job.is_repeat.is_(False), Job.open_to.contains([here[0]]), only).limit(1)) is not None
    tail = f"/{kind}" if kind else ""
    homes = [{"href": f"/remote-jobs-in/{p}{tail}", "cc": code.upper(), "count": c.get(f"/remote-jobs-in/{p}{tail}", 0),
              "name": name, "on": p == place}
             for p, (code, name) in ((WORLDWIDE, ("", "Anywhere")), *sorted(eligibility.COUNTRIES.items(), key=lambda x: x[1][1].removeprefix("the ")))]
    for w in homes:
        w["label"] = _cap(w["name"].removeprefix("the ")) + (f" ({w['count']:,})" if w["count"] else "")
    # The fullest job titles first; the one being read stays in front.
    quick = [_link(c, f"/remote-jobs-in/{place}/{k}", _cap(lbl)) for k, (lbl, _) in eligibility.TITLES.items()]
    quick = sorted((x for x in quick if x), key=lambda x: -x["count"])[:14]
    if kind:
        quick = [{"href": path, "label": _cap(label), "count": c.get(path, 0), "on": True}] * (c.get(path, 0) > 0) + [x for x in quick if x["href"] != path]
        quick.insert(0, {"href": f"/remote-jobs-in/{place}", "label": "All jobs", "count": c.get(f"/remote-jobs-in/{place}", 0)})
    # The words people type differ by country: "online jobs in Nigeria", "work from home jobs in India".
    title = h1.replace("Remote", "Online and remote" if place in _SAY_ONLINE else "Remote and work from home", 1)
    return _page(request, s, user, path=path, h1=h1, title=title, phrase=lc(h1), related=related, own_words=own_words, where=homes, quick=quick,
                 lead=f"remote {label + ' ' if label else ''}jobs " + (f"for people in {here[1]}" if here else "for people anywhere in the world"),
                 min_index=MIN_REMOTE if path in c else 10**9,
                 questions=lambda f: _questions(place, kind, f),
                 crumbs=(("Jobs", "/jobs"), ("Remote jobs", "/remote-jobs"),
                         ("Worldwide" if place == WORLDWIDE else _cap(here[1].removeprefix("the ")), f"/remote-jobs-in/{place}"),
                         *(((_cap(label), path),) if kind else ())),
                 description=f"{what} {where}. Each one names who can apply, or is open worldwide. Updated through the day.",
                 notes=_remote_notes(place), remote=True, open_to=place,
                 extra=_search_once(s, kind, remote=True, open_to=place) if kind else None)


_BY_CODE = {code.upper(): slug for slug, (code, _) in eligibility.COUNTRIES.items()}


# Apps that fetch a link to draw its preview card. They visit from their own country (X from the US), and everyone
# sees the same card, so it says "your country" rather than theirs.
_PREVIEW = re.compile(r"twitterbot|facebookexternalhit|linkedinbot|slackbot|telegrambot|whatsapp|discordbot", re.I)


def _card() -> HTMLResponse:
    base = get_settings().base_url.rstrip("/")
    title, text = "Remote jobs open to people in your country", "Only the remote jobs you can apply to from where you live."
    tags = "".join(f'<meta property="{k}" content="{v}">' for k, v in (
        ("og:site_name", get_settings().app_name), ("og:type", "website"), ("og:title", title), ("og:description", text),
        ("og:image", f"{base}/static/card-your-country.jpg"), ("og:image:width", "1200"), ("og:image:height", "630")))
    return HTMLResponse(
        f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{title}</title>{tags}'
        f'<meta name="twitter:card" content="summary_large_image"><meta name="twitter:title" content="{title}">'
        f'<meta name="twitter:description" content="{text}"><meta name="twitter:image" content="{base}/static/card-your-country.jpg">'
        f'</head><body><a href="{base}/remote-jobs-in/{WORLDWIDE}">{title}</a></body></html>', headers={"Cache-Control": "private, no-store"})


def _short(place: str):
    def go(request: Request):
        if not place and _PREVIEW.search(request.headers.get("user-agent", "")):
            return _card()
        # /remote is the visitor's own list: the jobs they can apply to from where they are (Cloudflare's country).
        # A crawler's own country says nothing about who will read the answer: it gets the worldwide list.
        to = place or (WORLDWIDE if is_bot(request) else _BY_CODE.get((request.headers.get("cf-ipcountry") or "").upper(), WORLDWIDE))
        q = request.url.query
        return RedirectResponse(f"/remote-jobs-in/{to}" + (f"?{q}" if q else ""), 301 if place else 302,
                                headers=None if place else {"Cache-Control": "private, no-store"})
    return go


# Short addresses to say or post: hiringsonar.com/remote, hiringsonar.com/nigeria.
for _word, _place in (("remote", ""), *((c, c) for c in eligibility.COUNTRIES)):
    router.add_api_route(f"/{_word}", _short(_place), methods=["GET"], name=f"short_{_word}", include_in_schema=False)


# Included after every other route: hiringsonar.com/India, /uk, /southafrica, and /yourcountry typed (or tapped) as it stands.
typed_router = APIRouter()


@typed_router.get("/{word}", include_in_schema=False)
def typed_country(request: Request, word: str):
    if word.lower().replace("-", "") in ("yourcountry", "mycountry", "country"):
        return _short("")(request)
    return _short(eligibility.typed(word) or _404())(request)


@router.get("/jobs-in/{city_slug}")
@router.get("/jobs-in/{city_slug}/{role}")
def city_jobs(request: Request, city_slug: str, role: str = "", s: Session = Depends(get_db),
              user=Depends(current_user)):
    city = _city_or_404(city_slug)
    if role and role not in ROLES:
        return _title_page(request, s, user, _MARKET_OF[city], role, city)
    c = counts(s)
    cs = slugify(city)
    market = next(m for m, cities in CITIES_BY_MARKET.items() if city in cities)
    h1 = f"{role_jobs(role)} in {city}" if role else f"Jobs in {city}"
    path = f"/jobs-in/{cs}" + (f"/{role}" if role else "")
    related = [
        _group(f"Other jobs in {city}" if role else f"Jobs in {city} by role",
               [_link(c, f"/jobs-in/{cs}/{r}", role_jobs(r)) for r in ROLES if r != role]),
        _group(f"Jobs in {city} by title", _best_titles(c, f"/jobs-in/{cs}", market, 30, city)),
        _group(f"{role_jobs(role)} in other cities" if role else "Other cities",
               [_link(c, f"/jobs-in/{slugify(x)}" + (f"/{role}" if role else ""), x)
                for x in CITIES_BY_MARKET[market] if x != city]),
    ]
    if role:
        p, name = PLACES[market]
        related.append(_group("Wider searches", [_link(c, f"/{p}/{role}", f"{role_jobs(role)} in {name}"),
                                                 _link(c, f"/remote-jobs/{role}/{market}",
                                                       f"Remote, open to {REMOTE_FOR[market][1]}")]))
    related.append(near(s, home=HOME.get(market, ""), role=role, kinds=() if role else ("entry-level",), seed=path))
    related.append(exact(s, role=role, home=HOME.get(market, ""), seed=hourly(path), skip=[x["href"] for g in related if g for x in g["links"]]))
    phrase = lc(h1)
    return _page(request, s, user, path=path, h1=h1, phrase=phrase,
                 description=f"Live count of {phrase}, from LinkedIn and X hiring posts and company career pages. "
                             f"Updated every few minutes.",
                 related=related, city=city, city_exact=True, role=role)


def browse_links(s: Session, market: str = "") -> list[dict]:
    """'Browse by' chips under /jobs: roles and cities for the market being shown, plus remote."""
    c = counts(s)
    markets = [market] if market in PLACES else list(PLACES)
    groups = []
    for m in markets:
        p, name = PLACES[m]
        groups.append(_group(f"Jobs in {name} by role", [_link(c, f"/{p}/{r}", role_jobs(r)) for r in ROLES]))
        groups.append(_group(f"Jobs in {name} by city",
                             [_link(c, f"/jobs-in/{slugify(x)}", x) for x in CITIES_BY_MARKET[m]]))
    groups.append(_group("Remote jobs by role", [_link(c, f"/remote-jobs/{r}", f"Remote {lc(role_jobs(r))}")
                                                 for r in ROLES]))
    return [g for g in groups if g]
