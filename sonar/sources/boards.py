"""Listed jobs: companies' own career pages on public applicant-tracking boards.

Greenhouse, Lever, Ashby and SmartRecruiters publish every open role as public JSON meant for
embedding on job sites, so no login and no scraping tricks. We keep every role in India (or
remote), at every level, since the board serves all job seekers. Entry-level roles are marked
`entry`; only those are read by the AI, the rest are read by rules (the board already gives a
clean title, company and location), so the free Gemini quota isn't spent on them.

Boards to watch come from data/boards.txt, one per line:
    greenhouse:<board token>     e.g. greenhouse:razorpaysoftwareprivatelimited
    lever:<company>              e.g. lever:cred
    ashby:<board name>           e.g. ashby:zepto
    oracle:<host>/<site>         e.g. oracle:eeho.fa.us2.oraclecloud.com/jobsearch (data/boards_more.txt only)
    breezy:<company>             e.g. breezy:20four7va (data/boards_more.txt only)
    smartrecruiters:<company id> e.g. smartrecruiters:Swiggy (case as in jobs.smartrecruiters.com URLs)
"""

from __future__ import annotations

import html
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Iterable, Iterator

import httpx

from sonar import eligibility
from sonar.quality import company_name
from sonar.markets import INDIA_RE as INDIA, is_supported_location

log = logging.getLogger("sonar.sources.boards")

BOARDS_FILE = Path("data/boards.txt")
REMOTE_FILE = Path("data/boards_remote.txt")  # same format; companies we read for their remote jobs only
MORE_FILE = Path("data/boards_more.txt")  # same format; read once a day, every job in every place (sonar.services.board_sync)

SEEN_FOR = timedelta(days=4)  # boards are read every few hours; four days covers an outage

ENTRY_LEVEL = re.compile(
    r"\b(intern|internship|trainee|graduate|fresher|new grad|entry[- ]level|junior|jr\.?|associate|"
    r"analyst|apprentice|campus|early career|sde[- ]?(i|1)\b|engineer[- ]?(i|1)\b|level 1)\b", re.I)
TOO_SENIOR = re.compile(
    r"\b(senior|sr\.?|staff|principal|lead|head|director|manager|vp|vice president|architect|"
    r"[3-9]\+?\s*years|\d{2}\+?\s*years)\b", re.I)


NAMES: dict[tuple[str, str], str] = {}  # (kind, token) -> the company's real name, from the boards files


def load_boards(path: Path = BOARDS_FILE) -> list[tuple[str, str]]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if ":" in line:
            kind, _, name = line.partition(":")
            name, _, real = name.partition("|")  # "ashby:lilt-production | LILT": Lever and Ashby don't give the name
            if (kind in FETCHERS or kind in PAGED) and name.strip():
                out.append((kind, name.strip()))
                if real.strip():
                    NAMES[(kind, name.strip())] = real.strip()
    return out


def _text(raw_html: str) -> str:
    # Greenhouse double-escapes its HTML (&amp;nbsp;), so unescape before and after stripping tags.
    t = re.sub(r"<(br|/p|/li|/h\d)[^>]*>", "\n", html.unescape(raw_html or ""), flags=re.I)
    t = html.unescape(re.sub(r"<[^>]+>", " ", t)).replace("\xa0", " ")
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n\n", t)).strip()


def is_candidate(title: str, location: str) -> bool:
    """Any role in India, US, UK/Europe, or explicitly Remote."""
    return bool(title.strip()) and is_supported_location(location)


def is_entry(title: str) -> bool:
    return bool(ENTRY_LEVEL.search(title)) and not TOO_SENIOR.search(title)


def _ts(v) -> datetime | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v / 1000 if v > 1e11 else v, tz=timezone.utc)
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None


_SUFFIX = re.compile(r"\s+(job board|careers|software private limited|private limited|pvt\.? ltd\.?|"
                     r"technologies private limited|inc\.?|ltd\.?)$", re.I)


def clean_company(name: str) -> str:
    name = (name or "").strip()
    name = company_name(name)
    for _ in range(2):
        name = _SUFFIX.sub("", name).strip()
    return name


_COORDINATES = re.compile(r"(?:\s*\|\s*-?\d{1,3}\.\d{3,})+\s*$")  # "Pittsboro, NC 27312 | 35.756142911 | -79.17"


def _raw(source: str, company: str, title: str, location: str, url: str, desc: str, posted, entry=None, pay: str = "") -> dict:
    location = _COORDINATES.sub("", location or "")
    return {
        "listed": True,
        # Only Indian entry-level roles are read by the AI: its free daily quota is needed for hiring
        # posts, and a US career page already gives a clean title, place and description.
        "entry": (is_entry(title) if entry is None else entry) and bool(INDIA.search(location)),
        "source": source,
        "post_url": url,
        "title": title.strip(),
        "company": clean_company(company),
        "location": location,
        "raw_text": f"{title.strip()} at {clean_company(company)}\nLocation: {location}\n\n{_text(desc)}"[:12000],
        "salary_range": (pay or "")[:100],
        "poster_name": company,
        "poster_headline": "",
        "poster_url": "",
        "posted_at": _ts(posted),
        "open_until": datetime.now(timezone.utc) + SEEN_FOR,  # on the employer's page right now
    }


def greenhouse(token: str, client: httpx.Client, keep=is_candidate) -> list[dict]:
    r = client.get(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs", params={"content": "true"})
    r.raise_for_status()
    company = token
    out = []
    for j in r.json().get("jobs", []):
        loc = (j.get("location") or {}).get("name", "")
        company = j.get("company_name") or company
        if keep(j.get("title", ""), loc):
            out.append(_raw("greenhouse", company, j["title"], loc, j["absolute_url"], j.get("content", ""),
                            j.get("first_published") or j.get("updated_at")))
    return out


def lever(name: str, client: httpx.Client, keep=is_candidate) -> list[dict]:
    r = client.get(f"https://api.lever.co/v0/postings/{name}", params={"mode": "json"})
    r.raise_for_status()
    out = []
    for j in r.json():
        loc = (j.get("categories") or {}).get("location", "") or ""
        if j.get("workplaceType") == "remote" and "remote" not in loc.lower():
            loc = f"{loc} (remote)".strip()
        if keep(j.get("text", ""), loc):
            desc = (j.get("description") or "") + "".join(
                f"<h3>{x.get('text', '')}</h3>{x.get('content', '')}" for x in j.get("lists", []))
            out.append(_raw("lever", name.title(), j["text"], loc, j["hostedUrl"], desc, j.get("createdAt")))
    return out


def ashby(name: str, client: httpx.Client, keep=is_candidate) -> list[dict]:
    r = client.get(f"https://api.ashbyhq.com/posting-api/job-board/{name}", params={"includeCompensation": "true"})
    r.raise_for_status()
    out = []
    for j in r.json().get("jobs", []):
        loc = j.get("location", "") or ""
        more = [x.get("location") for x in j.get("secondaryLocations") or [] if x.get("location") and x["location"] != loc]
        if more and loc:  # "Americas; EMEA; APAC": where else the same job is open
            loc = "; ".join([loc, *more])[:180]
        if j.get("isRemote") and "remote" not in loc.lower():
            loc = f"{loc} (remote)".strip() if loc else "Remote"
        if keep(j.get("title", ""), loc):
            out.append(_raw("ashby", name.title(), j["title"], loc, j["jobUrl"],
                            j.get("descriptionHtml", ""), j.get("publishedAt"),
                            pay=(j.get("compensation") or {}).get("scrapeableCompensationSalarySummary") or ""))
    return out


SR_ENTRY_LEVELS = {"internship", "entry_level"}


MAX_AGE = timedelta(days=30)  # older roles never show on the lists


REMOTE_MAX_AGE = timedelta(days=90)  # remote lists keep a job while its employer still lists it


def _too_old(posted, limit: timedelta = MAX_AGE) -> bool:
    dt = _ts(posted)
    return bool(dt and dt < datetime.now(timezone.utc) - limit)


SR_DETAILS_PER_RUN = 120  # description calls per company per run; the rest wait for the next run


def smartrecruiters(name: str, client: httpx.Client, known: set[str] | None = None) -> list[dict]:
    """SmartRecruiters lists India roles server-side; descriptions need one call per role, so
    roles we already have (`known` holds "<company>/<id>") are skipped before that call."""
    base = f"https://api.smartrecruiters.com/v1/companies/{name}/postings"
    out, offset, details = [], 0, 0
    while offset < 2000:  # Bosch has ~650 India roles; stop well before anything runaway
        r = client.get(base, params={"country": "in", "limit": 100, "offset": offset})
        r.raise_for_status()
        page = r.json()
        for j in page.get("content", []):
            title, loc = j.get("name", ""), (j.get("location") or {}).get("fullLocation", "")
            level = ((j.get("experienceLevel") or {}).get("id") or "").lower()
            if not is_candidate(title, loc) or _too_old(j.get("releasedDate")) or f"{name}/{j.get('id')}".lower() in (known or set()):
                continue
            if details >= SR_DETAILS_PER_RUN:
                continue
            details += 1
            entry = is_entry(title) or (level in SR_ENTRY_LEVELS and not TOO_SENIOR.search(title))
            try:
                d = client.get(f"{base}/{j['id']}").json()
            except (httpx.HTTPError, ValueError) as e:
                log.warning("smartrecruiters %s/%s detail failed: %s", name, j.get("id"), e)
                continue
            sections = ((d.get("jobAd") or {}).get("sections") or {})
            desc = "".join(f"<h3>{(sections.get(k) or {}).get('title', '')}</h3>{(sections.get(k) or {}).get('text', '')}"
                           for k in ("jobDescription", "qualifications", "additionalInformation", "companyDescription"))
            company = (j.get("company") or {}).get("name") or name
            if company.isupper():
                company = company.title()
            url = d.get("postingUrl") or f"https://jobs.smartrecruiters.com/{name}/{j['id']}"
            out.append(_raw("smartrecruiters", company, title, loc, url, desc, j.get("releasedDate"), entry=entry))
        offset += page.get("limit") or 100
        if offset >= (page.get("totalFound") or 0):
            break
    return out


_COUNTRY = {"DE": "Germany", "NL": "Netherlands", "FR": "France", "BE": "Belgium", "ES": "Spain", "IT": "Italy", "PL": "Poland",
            "AT": "Austria", "CH": "Switzerland", "PT": "Portugal", "GB": "United Kingdom", "IN": "India", "US": "United States"}


def recruitee(name: str, client: httpx.Client, keep=is_candidate) -> list[dict]:
    r = client.get(f"https://{name}.recruitee.com/api/offers/")
    r.raise_for_status()
    out = []
    for j in r.json().get("offers", []):
        # "Bad Kreuznach, Rheinland-Pfalz, Deutschland": the country in English, so the job lands on the right lists
        country = _COUNTRY.get((j.get("country_code") or "").upper()) or j.get("country")
        loc = ", ".join(x for x in (j.get("city"), country) if x) or j.get("location") or ""
        if j.get("remote") and "remote" not in loc.lower():
            loc = f"{loc} (remote)".strip()
        if keep(j.get("title", ""), loc):
            out.append(_raw("recruitee", j.get("company_name") or name.title(), j["title"], loc, j["careers_url"],
                            (j.get("description") or "") + (j.get("requirements") or ""),
                            (j.get("published_at") or "").replace(" UTC", "+00:00").replace(" ", "T")))
    return out


def workable(name: str, client: httpx.Client, keep=is_candidate) -> list[dict]:
    r = client.get(f"https://apply.workable.com/api/v1/widget/accounts/{name}", params={"details": "true"})
    r.raise_for_status()
    d, out, seen = r.json(), [], set()
    for j in d.get("jobs", []):  # one row per city: the first one names the job
        if j.get("url") in seen or not j.get("url"):
            continue
        seen.add(j["url"])
        loc = ", ".join(x for x in (j.get("city"), j.get("state"), j.get("country")) if x)
        if j.get("telecommuting"):
            loc = f"{loc} (remote)".strip()
        if keep(j.get("title", ""), loc):
            out.append(_raw("workable", d.get("name") or name.title(), j["title"], loc, j["url"], j.get("description", ""),
                            f"{j['published_on']}T00:00:00+00:00" if j.get("published_on") else None))
    return out


WORKABLE_FEED = "https://www.workable.com/boards/workable.xml"  # every open job of every company, made for job boards
_FEED_TAG = re.compile(r"<(title|date|url|company|city|state|country|remote|description)>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</\1>", re.S)


def workable_feed(parts: Iterable[str], keep=is_candidate) -> Iterator[dict]:
    """The jobs in Workable's feed, 90 days or newer, read piece by piece: whole, it is over half a gigabyte of text."""
    left = ""
    for part in parts:
        *jobs, left = (left + part).split("</job>")
        for x in jobs:
            j = {k: v.strip() for k, v in _FEED_TAG.findall(x)}
            try:
                posted = parsedate_to_datetime(j.get("date", "").replace("UTC", "GMT"))
            except ValueError:
                continue
            if not j.get("url") or _too_old(posted, REMOTE_MAX_AGE):
                continue
            code = j.get("country", "")
            loc = ", ".join(html.unescape(v) for v in (j.get("city"), j.get("state"), eligibility.name_of(code) or code) if v)
            if j.get("remote") == "true":
                loc = f"{loc} (remote)".strip()
            title = html.unescape(j.get("title", ""))
            if keep(title, loc):
                yield _raw("workable", html.unescape(j.get("company", "")), title, loc, j["url"], j.get("description", ""), posted.isoformat())


def breezy_place(j: dict) -> str:
    """Where a Breezy job is, from what the employer picked. "Fully remote, no location restrictions" is Breezy's own
    wording, but many leave it on a job filed under one country, so only a job filed under Worldwide counts as open to
    everyone; the others are remote in the places they name."""
    out, remote = [], False
    for p in j.get("locations") or [j.get("location") or {}]:
        how, country = (p.get("remote_details") or {}).get("value") or "", p.get("country") or {}
        remote = remote or bool(p.get("is_remote")) and how != "hybrid"
        if country.get("id") == "worldwide":
            name = "Worldwide" if p.get("is_remote") and how == "remote" else ""
        else:
            name = ", ".join(dict.fromkeys(x for x in (p.get("city"), country.get("name")) if x))
        out.append(f"{name} (hybrid)" if name and how == "hybrid" else name)
    where = "; ".join(dict.fromkeys(x for x in out if x))[:170]
    return f"{where} (remote)".strip() if remote else where


# Read whole by sonar.services.board_sync only: they need a call per job. An oracle name is "<host>/<site>".
PAGED = ("smartrecruiters", "oracle", "breezy")

FETCHERS = {"workable": workable, "recruitee": recruitee, "greenhouse": greenhouse, "lever": lever, "ashby": ashby, "smartrecruiters": smartrecruiters}


def is_remote_post(p: dict) -> bool:
    return bool(re.search(r"\b(?:remote|anywhere|worldwide|distributed|home ?based)\b", p["location"], re.I))


def board_posts(boards: list[tuple[str, str]] | None = None, known_sr: set[str] | None = None) -> list[dict]:
    boards = boards if boards is not None else load_boards()
    with httpx.Client(timeout=20, headers={"User-Agent": "HiringSonar/1.0 (job board)"}) as client:
        def one(board: tuple[str, str]) -> list[dict]:
            kind, name = board
            try:
                got = smartrecruiters(name, client, known_sr) if kind == "smartrecruiters" else FETCHERS[kind](name, client)
            except Exception as e:  # one dead board must not stop the rest
                log.warning("board %s:%s failed: %s", kind, name, e)
                return []
            if real := NAMES.get(board):
                for p in got:
                    p["raw_text"] = p["raw_text"].replace(f" at {p['company']}\n", f" at {real}\n", 1)
                    p["company"] = p["poster_name"] = real
            return [p for p in got if not _too_old(p["posted_at"], REMOTE_MAX_AGE if is_remote_post(p) else MAX_AGE)]

        with ThreadPoolExecutor(6) as pool:  # 300+ boards one after another took many minutes
            return [p for got in pool.map(one, boards) for p in got]
