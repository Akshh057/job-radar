"""Public job-board feeds: Y Combinator, HN YC Jobs, Remotive, RemoteOK, Himalayas,
Arbeitnow, Jobicy, and We Work Remotely.

Every feed returns structured raw job dicts with `listed=True, structured=True`, so
sonar.ingest builds clean Job rows directly (preserving salary, skills, remote flag,
min_years, and summary) without spending Gemini/Groq quota.
"""

from __future__ import annotations

import email.utils
import html
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Optional
from xml.etree import ElementTree as ET

import httpx

from sonar import eligibility
from sonar.markets import REMOTE_RE, is_supported_location
from sonar.sources.boards import _text, _ts, clean_company

log = logging.getLogger("sonar.sources.feeds")

HEADERS = {"User-Agent": "HiringSonar/1.0 (+https://hiringsonar.com)"}
MAX_FEED_AGE = timedelta(days=21)

YC_PATHS = [
    "/jobs",
    "/jobs/role/software-engineer",
    "/jobs/role/product-manager",
    "/jobs/role/designer",
    "/jobs/role/marketing",
    "/jobs/role/sales-manager",
    "/jobs/role/operations",
    "/jobs/role/science",
    "/jobs/location/remote",
    "/jobs/location/india",
    "/jobs/location/san-francisco",
    "/jobs/location/new-york",
    "/jobs/location/london",
]

_YC_DATA_PAGE = re.compile(r'data-page="([^"]+)"')
_YC_EXP_YEARS = re.compile(r"(\d+)\s*\+?\s*(?:year|yr)", re.I)
_HN_HIRING = re.compile(
    r"^(?P<company>.+?)\s+(?:is|are)\s+(?:now\s+)?hiring\s*(?:for\s+)?(?:an?\s+)?(?P<title>.*)$",
    re.I,
)


def _utc_ts(v) -> Optional[datetime]:
    dt = _ts(v)
    if dt is None:
        return None
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _fresh(dt: Optional[datetime]) -> bool:
    if not dt:
        return True
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt >= datetime.now(timezone.utc) - MAX_FEED_AGE


def _rfc_ts(v: str) -> Optional[datetime]:
    if not v:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(v)
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return _utc_ts(v)


def _clean_skills(items, limit: int = 8) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for x in items or []:
        s = str(x or "").strip().lower()[:40]
        if s and s not in seen and len(s) >= 2:
            seen.add(s)
            out.append(s)
            if len(out) >= limit:
                break
    return out


def _job_type(raw_type: str, title: str) -> str:
    low = f"{raw_type} {title}".lower()
    if "intern" in low:
        return "internship"
    if "contract" in low or "freelance" in low or "part" in low:
        return "contract"
    return "full_time"


def _make(
    *,
    source: str,
    url: str,
    title: str,
    company: str,
    location: str,
    raw_text: str,
    posted_at: Optional[datetime] = None,
    remote: bool = False,
    salary_range: str = "",
    skills: list[str] | None = None,
    job_type: str = "",
    min_years: Optional[int] = None,
    level: str = "",
    summary: str = "",
    poster_name: str = "",
    poster_headline: str = "",
    company_logo: str = "",
) -> dict:
    title = (title or "").strip()[:300]
    company = clean_company(company or "")[:200]
    location = (location or ("Remote" if remote else "")).strip()[:200]
    posted = posted_at or datetime.now(timezone.utc)
    if posted.tzinfo is None:
        posted = posted.replace(tzinfo=timezone.utc)
    return {
        "listed": True,
        "structured": True,
        "source": source,
        "post_url": url.strip()[:1000],
        "title": title,
        "company": company,
        "location": location,
        "remote": bool(remote or REMOTE_RE.search(location)),
        "salary_range": (salary_range or "").strip()[:100],
        "skills": _clean_skills(skills),
        "job_type": job_type or _job_type("", title),
        "min_years": min_years,
        "level": level,
        "summary": (summary or f"{title} at {company}, {location}.").strip()[:500],
        "raw_text": (raw_text or f"{title} at {company}\nLocation: {location}").strip()[:12000],
        "poster_name": (poster_name or company)[:200],
        "poster_headline": (poster_headline or "")[:300],
        "poster_url": "",
        "company_logo": (company_logo or "")[:1000],
        "posted_at": posted,
    }


# ---------------------------------------------------------------- Y Combinator

def _parse_yc_exp(text: str) -> tuple[str, Optional[int]]:
    low = (text or "").lower()
    if not low:
        return "", None
    if "new grad" in low or "any" in low or "0+" in low:
        return "fresher", 0
    m = _YC_EXP_YEARS.search(low)
    if m:
        yrs = int(m.group(1))
        return ("experienced" if yrs >= 2 else "fresher"), yrs
    return "", None


def yc_jobs(client: httpx.Client, paths: list[str] | None = None) -> list[dict]:
    """Public Y Combinator startup job listings across role and location pages."""
    out: list[dict] = []
    seen_ids: set = set()
    for path in paths or YC_PATHS:
        try:
            r = client.get(f"https://www.ycombinator.com{path}")
            r.raise_for_status()
        except httpx.HTTPError as e:
            log.warning("yc %s failed: %s", path, e)
            continue
        m = _YC_DATA_PAGE.search(r.text)
        if not m:
            continue
        try:
            props = json.loads(html.unescape(m.group(1))).get("props") or {}
        except ValueError:
            continue
        for j in props.get("jobPostings") or []:
            jid = j.get("id")
            if not jid or jid in seen_ids:
                continue
            seen_ids.add(jid)
            title = (j.get("title") or "").strip()
            rel_url = (j.get("url") or "").strip()
            if not title or not rel_url:
                continue
            loc = (j.get("location") or "").strip()
            is_remote = bool(REMOTE_RE.search(loc)) or path.endswith("/remote")
            if not is_remote and not is_supported_location(loc):
                continue
            company = (j.get("companyName") or "").strip()
            batch = (j.get("companyBatchName") or "").strip()
            one_liner = (j.get("companyOneLiner") or "").strip()
            sal = (j.get("salaryRange") or "").strip()
            eq = (j.get("equityRange") or "").strip()
            pay = " · ".join(x for x in (sal, eq) if x)
            min_exp = (j.get("minExperience") or "").strip()
            lvl, min_yrs = _parse_yc_exp(min_exp)
            jt = _job_type(j.get("type") or "", title)
            if jt == "internship":
                lvl, min_yrs = "intern", None
            hm = j.get("hiringManager") or {}
            hm_name = (hm.get("fullName") or hm.get("name") or "") if isinstance(hm, dict) else ""
            raw_parts = [
                f"{title} at {company}" + (f" (YC {batch})" if batch else ""),
                f"Location: {loc or ('Remote' if is_remote else '')}",
                f"Compensation: {pay}" if pay else "",
                f"Experience: {min_exp}" if min_exp else "",
                f"About {company}: {one_liner}" if one_liner else "",
            ]
            summary = f"{title} at {company}" + (f" (YC {batch})" if batch else "")
            if one_liner:
                summary += f" — {one_liner}"
            item = _make(
                source="yc",
                url=rel_url if rel_url.startswith("http") else f"https://www.ycombinator.com{rel_url}",
                title=title,
                company=company,
                location=loc or ("Remote" if is_remote else ""),
                remote=is_remote,
                salary_range=pay,
                skills=j.get("skills") or ([j["roleSpecificType"]] if j.get("roleSpecificType") else []),
                job_type=jt,
                min_years=min_yrs,
                level=lvl,
                summary=summary,
                raw_text="\n".join(p for p in raw_parts if p),
                poster_name=hm_name or company,
                poster_headline=f"YC {batch}" if batch else "",
                posted_at=_utc_ts(j.get("createdAt") or j.get("lastActive")),
            )
            if batch:
                item["yc_batch"] = batch
            if one_liner:
                item["company_one_liner"] = one_liner
            out.append(item)
    return out


def hn_job_stories(client: httpx.Client, limit: int = 40) -> list[dict]:
    """Official YC startup job stories from Hacker News /v0/jobstories.json."""
    r = client.get("https://hacker-news.firebaseio.com/v0/jobstories.json")
    r.raise_for_status()
    out: list[dict] = []
    for sid in (r.json() or [])[:limit]:
        try:
            item = client.get(f"https://hacker-news.firebaseio.com/v0/item/{sid}.json").json()
        except (httpx.HTTPError, ValueError):
            continue
        if not item or not item.get("title"):
            continue
        raw_title = html.unescape(item["title"]).strip()
        posted = _utc_ts(item.get("time"))
        if not _fresh(posted):
            continue
        m = _HN_HIRING.match(raw_title)
        if m:
            company = m.group("company").strip()
            title = m.group("title").strip(" .!-–—") or "Software Engineer"
        else:
            company, title = raw_title.split(" ", 1)[0], raw_title
        url = (item.get("url") or f"https://news.ycombinator.com/item?id={sid}").strip()
        desc = _text(item.get("text") or "")
        loc = "Remote" if REMOTE_RE.search(f"{raw_title} {desc}") else "San Francisco, US"
        out.append(_make(
            source="yc",
            url=url,
            title=title,
            company=company,
            location=loc,
            remote=bool(REMOTE_RE.search(f"{raw_title} {desc}")),
            summary=raw_title,
            raw_text=f"{raw_title}\n\n{desc}".strip(),
            poster_name=item.get("by") or company,
            poster_headline="Y Combinator / Hacker News",
            posted_at=posted,
        ))
    return out


# ---------------------------------------------------------------- Remotive

def remotive_jobs(client: httpx.Client, limit: int = 150) -> list[dict]:
    r = client.get("https://remotive.com/api/remote-jobs", params={"limit": limit})
    r.raise_for_status()
    out: list[dict] = []
    for j in (r.json().get("jobs") or [])[:limit]:
        posted = _utc_ts(j.get("publication_date"))
        if not _fresh(posted):
            continue
        title = (j.get("title") or "").strip()
        url = (j.get("url") or "").strip()
        if not title or not url:
            continue
        loc = (j.get("candidate_required_location") or "Remote").strip()
        if loc.lower() in ("worldwide", "anywhere", ""):
            loc = "Remote"
        elif "remote" not in loc.lower():
            loc = f"{loc} (Remote)"
        desc = _text(j.get("description") or "")
        out.append(_make(
            source="remotive",
            url=url,
            title=title,
            company=j.get("company_name") or "",
            location=loc,
            remote=True,
            salary_range=j.get("salary") or "",
            skills=j.get("tags") or [],
            job_type=_job_type(j.get("job_type") or "", title),
            summary=f"{title} at {j.get('company_name', '')} ({loc}).",
            raw_text=f"{title} at {j.get('company_name', '')}\nLocation: {loc}\n\n{desc}",
            posted_at=posted,
        ))
    return out


# ---------------------------------------------------------------- RemoteOK

def remoteok_jobs(client: httpx.Client, limit: int = 100) -> list[dict]:
    r = client.get("https://remoteok.com/api")
    r.raise_for_status()
    items = r.json() or []
    out: list[dict] = []
    for j in items:
        if not isinstance(j, dict) or not j.get("position"):
            continue
        posted = _utc_ts(j.get("epoch") or j.get("date"))
        if not _fresh(posted):
            continue
        title = (j.get("position") or "").strip()
        url = (j.get("url") or j.get("apply_url") or "").strip()
        if not title or not url:
            continue
        loc = (j.get("location") or "Remote").strip()
        if "remote" not in loc.lower():
            loc = f"{loc} (Remote)" if loc else "Remote"
        smin, smax = j.get("salary_min") or 0, j.get("salary_max") or 0
        pay = f"${smin:,}–${smax:,}/yr" if smin and smax else (f"${smin:,}+/yr" if smin else "")
        desc = _text(j.get("description") or "")
        out.append(_make(
            source="remoteok",
            url=url,
            title=title,
            company=j.get("company") or "",
            location=loc,
            remote=True,
            salary_range=pay,
            skills=j.get("tags") or [],
            job_type=_job_type("", title),
            summary=f"{title} at {j.get('company', '')} ({loc}).",
            raw_text=f"{title} at {j.get('company', '')}\nLocation: {loc}\n\n{desc}",
            posted_at=posted,
        ))
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------- Himalayas

_PERIOD = {"hourly": "/hr", "daily": "/day", "weekly": "/wk", "monthly": "/mo", "annual": "/yr"}


def _himalayas_item(j: dict) -> Optional[dict]:
    title = (j.get("title") or "").strip()
    url = (j.get("guid") or j.get("applicationLink") or "").strip()
    if not title or not url:
        return None
    locs = [str(x).strip() for x in (j.get("locationRestrictions") or []) if x]
    more = f" +{len(locs) - 3} more" if len(locs) > 3 else ""
    loc = (", ".join(locs[:3]) + more + " (Remote)") if locs else "Remote"
    if locs and not is_supported_location(loc):
        return None
    smin, smax = j.get("minSalary"), j.get("maxSalary")
    cur = (j.get("currency") or "USD").upper()
    sym = {"USD": "$", "EUR": "€", "GBP": "£", "INR": "₹"}.get(cur, f"{cur} ")
    pay = f"{sym}{int(smin):,}–{sym}{int(smax):,}" if smin and smax else (f"{sym}{int(smin):,}+" if smin else "")
    if pay and (per := _PERIOD.get((j.get("salaryPeriod") or "").lower())):
        pay = (f"{sym}{int(smin):,}" if smin == smax else pay) + per
    desc = _text(j.get("description") or j.get("excerpt") or "")
    item = _make(
        source="himalayas",
        url=url,
        title=title,
        company=j.get("companyName") or "",
        company_logo=j.get("companyLogo") or "",
        location=loc,
        remote=True,
        salary_range=pay,
        skills=(j.get("categories") or [])[:6],
        job_type=_job_type(j.get("employmentType") or "", title),
        summary=(j.get("excerpt") or f"{title} at {j.get('companyName', '')} ({loc}).")[:400],
        raw_text=f"{title} at {j.get('companyName', '')}\nLocation: {loc}\n\n{desc}",
        posted_at=_utc_ts(j.get("pubDate")),
    )
    item["open_to"] = eligibility.from_names(locs)  # every country, not just the few shown
    item["open_until"] = _utc_ts(j.get("expiryDate"))
    return item


def himalayas_pages(client: httpx.Client, pages: int, cursor: str = ""):
    """The whole feed, newest first, a page at a time: (cursor for the next page, its jobs)."""
    for _ in range(pages):
        r = client.get("https://himalayas.app/jobs/api", params={"limit": 20, **({"cursor": cursor} if cursor else {})})
        r.raise_for_status()
        d = r.json()
        cursor = d.get("nextCursor") or ""
        yield cursor, d.get("jobs") or []
        if not cursor:
            return


def himalayas_jobs(client: httpx.Client, pages: int = 20, worldwide: int = 3) -> list[dict]:
    """Remote jobs from Himalayas: the newest of all, then the newest open to the whole world."""
    raw: list[dict] = []
    try:
        for _, jobs in himalayas_pages(client, pages):
            raw += jobs
        for page in range(worldwide):
            r = client.get("https://himalayas.app/jobs/api/search", params={"worldwide": "true", "sort": "recent", "page": page + 1})
            r.raise_for_status()
            raw += r.json().get("jobs") or []
    except httpx.HTTPError as e:
        log.warning("himalayas stopped after %s jobs: %s", len(raw), e)
    out = {}
    for j in raw:
        if _fresh(_utc_ts(j.get("pubDate"))) and (item := _himalayas_item(j)):
            out[item["post_url"]] = item
    return list(out.values())


# ---------------------------------------------------------------- Arbeitnow (Europe + Remote)

def arbeitnow_jobs(client: httpx.Client, limit: int = 200) -> list[dict]:
    r = client.get("https://www.arbeitnow.com/api/job-board-api")
    r.raise_for_status()
    out: list[dict] = []
    for j in (r.json().get("data") or []):
        posted = _utc_ts(j.get("created_at"))
        if not _fresh(posted):
            continue
        title = (j.get("title") or "").strip()
        url = (j.get("url") or "").strip()
        if not title or not url:
            continue
        is_remote = bool(j.get("remote"))
        loc = (j.get("location") or "").strip()
        if not loc:
            loc = "Europe (Remote)" if is_remote else "Germany"
        elif is_remote and "remote" not in loc.lower():
            loc = f"{loc} (Remote)"
        # Arbeitnow is Germany/Europe focused; append Europe when a smaller German city isn't in our top-10 list.
        if not is_remote and not is_supported_location(loc):
            loc = f"{loc}, Europe"
        desc = _text(j.get("description") or "")
        jt_raw = " ".join(j.get("job_types") or [])
        out.append(_make(
            source="arbeitnow",
            url=url,
            title=title,
            company=j.get("company_name") or "",
            location=loc,
            remote=is_remote,
            skills=j.get("tags") or [],
            job_type=_job_type(jt_raw, title),
            summary=f"{title} at {j.get('company_name', '')}, {loc}.",
            raw_text=f"{title} at {j.get('company_name', '')}\nLocation: {loc}\n\n{desc}",
            posted_at=posted,
        ))
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------- Jobicy

def jobicy_jobs(client: httpx.Client, count: int = 50) -> list[dict]:
    r = client.get("https://jobicy.com/api/v2/remote-jobs", params={"count": count})
    r.raise_for_status()
    out: list[dict] = []
    for j in (r.json().get("jobs") or [])[:count]:
        posted = _utc_ts(j.get("pubDate"))
        if not _fresh(posted):
            continue
        title = html.unescape(j.get("jobTitle") or "").strip()
        url = (j.get("url") or "").strip()
        if not title or not url:
            continue
        geo = (j.get("jobGeo") or "Remote").strip()
        loc = "Remote" if geo.lower() in ("anywhere", "") else (geo if "remote" in geo.lower() else f"{geo} (Remote)")
        if geo.lower() not in ("anywhere", "") and not is_supported_location(loc):
            continue
        smin, smax = j.get("salaryMin"), j.get("salaryMax")
        cur = (j.get("salaryCurrency") or "USD").upper()
        sym = {"USD": "$", "EUR": "€", "GBP": "£", "INR": "₹"}.get(cur, f"{cur} ")
        pay = f"{sym}{int(smin):,}–{sym}{int(smax):,}" if smin and smax else ""
        desc = _text(j.get("jobDescription") or j.get("jobExcerpt") or "")
        jt_raw = " ".join(j.get("jobType") or []) if isinstance(j.get("jobType"), list) else str(j.get("jobType") or "")
        out.append(_make(
            source="jobicy",
            url=url,
            title=title,
            company=html.unescape(j.get("companyName") or ""),
            company_logo=j.get("companyLogo") or "",
            location=loc,
            remote=True,
            salary_range=pay,
            skills=j.get("jobIndustry") or [],
            job_type=_job_type(jt_raw, title),
            summary=html.unescape(j.get("jobExcerpt") or f"{title} at {j.get('companyName', '')}.")[:400],
            raw_text=f"{title} at {j.get('companyName', '')}\nLocation: {loc}\n\n{desc}",
            posted_at=posted,
        ))
    return out


# ---------------------------------------------------------------- We Work Remotely

def weworkremotely_jobs(client: httpx.Client, limit: int = 100) -> list[dict]:
    r = client.get("https://weworkremotely.com/remote-jobs.rss")
    r.raise_for_status()
    root = ET.fromstring(r.text)
    out: list[dict] = []
    for item in root.findall("./channel/item")[:limit]:
        raw_title = (item.findtext("title") or "").strip()
        url = (item.findtext("link") or item.findtext("guid") or "").strip()
        if not raw_title or not url:
            continue
        posted = _rfc_ts(item.findtext("pubDate") or "")
        if not _fresh(posted):
            continue
        if ":" in raw_title:
            company, _, title = raw_title.partition(":")
            company, title = company.strip(), title.strip()
        else:
            company, title = "", raw_title
        region = (item.findtext("region") or "").strip()
        loc = "Remote" if not region or "anywhere" in region.lower() else f"{region} (Remote)"
        if region and "anywhere" not in region.lower() and not is_supported_location(loc):
            continue
        skills_raw = (item.findtext("skills") or "").strip()
        skills = [s.strip() for s in skills_raw.split(",") if s.strip()] if skills_raw else []
        desc = _text(item.findtext("description") or "")
        out.append(_make(
            source="wwr",
            url=url,
            title=title,
            company=company,
            location=loc,
            remote=True,
            skills=skills,
            job_type=_job_type(item.findtext("type") or "", title),
            summary=f"{title} at {company} ({loc})." if company else f"{title} ({loc}).",
            raw_text=f"{title} at {company}\nLocation: {loc}\n\n{desc}",
            posted_at=posted,
        ))
    return out


FEED_FETCHERS = (
    ("yc", yc_jobs),
    ("hn_jobs", hn_job_stories),
    ("remotive", remotive_jobs),
    ("remoteok", remoteok_jobs),
    ("himalayas", himalayas_jobs),
    ("arbeitnow", arbeitnow_jobs),
    ("jobicy", jobicy_jobs),
    ("wwr", weworkremotely_jobs),
)


def all_feed_posts() -> list[dict]:
    """Pull from every public job-board feed, isolating failures per feed."""
    posts: list[dict] = []
    with httpx.Client(timeout=20, follow_redirects=True, headers=HEADERS) as client:
        for name, fn in FEED_FETCHERS:
            try:
                got = fn(client)
                log.info("feed %s: %d posts", name, len(got))
                posts.extend(got)
            except Exception as e:
                log.warning("feed %s failed: %s", name, e)
    return posts
