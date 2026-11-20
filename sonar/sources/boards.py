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
    smartrecruiters:<company id> e.g. smartrecruiters:Swiggy (case as in jobs.smartrecruiters.com URLs)
"""

from __future__ import annotations

import html
import logging
import re
from datetime import datetime, timezone
from pathlib import Path

import httpx

log = logging.getLogger("sonar.sources.boards")

BOARDS_FILE = Path("data/boards.txt")

ENTRY_LEVEL = re.compile(
    r"\b(intern|internship|trainee|graduate|fresher|new grad|entry[- ]level|junior|jr\.?|associate|"
    r"analyst|apprentice|campus|early career|sde[- ]?(i|1)\b|engineer[- ]?(i|1)\b|level 1)\b", re.I)
TOO_SENIOR = re.compile(
    r"\b(senior|sr\.?|staff|principal|lead|head|director|manager|vp|vice president|architect|"
    r"[3-9]\+?\s*years|\d{2}\+?\s*years)\b", re.I)
INDIA = re.compile(
    r"\b(india|bengaluru|bangalore|mumbai|delhi|new delhi|gurugram|gurgaon|noida|hyderabad|pune|chennai|"
    r"kolkata|ahmedabad|jaipur|chandigarh|kochi|indore|coimbatore)\b", re.I)


def load_boards(path: Path = BOARDS_FILE) -> list[tuple[str, str]]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if ":" in line:
            kind, _, name = line.partition(":")
            if kind in FETCHERS and name.strip():
                out.append((kind, name.strip()))
    return out


def _text(raw_html: str) -> str:
    # Greenhouse double-escapes its HTML (&amp;nbsp;), so unescape before and after stripping tags.
    t = re.sub(r"<(br|/p|/li|/h\d)[^>]*>", "\n", html.unescape(raw_html or ""), flags=re.I)
    t = html.unescape(re.sub(r"<[^>]+>", " ", t)).replace("\xa0", " ")
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n\n", t)).strip()


def is_candidate(title: str, location: str) -> bool:
    """Any role in India, or remote with India in the location."""
    return bool(title.strip()) and bool(INDIA.search(location))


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
    for _ in range(2):
        name = _SUFFIX.sub("", name).strip()
    return name


def _raw(source: str, company: str, title: str, location: str, url: str, desc: str, posted, entry=None) -> dict:
    return {
        "listed": True,
        "entry": is_entry(title) if entry is None else entry,
        "source": source,
        "post_url": url,
        "title": title.strip(),
        "company": clean_company(company),
        "location": location,
        "raw_text": f"{title.strip()} at {clean_company(company)}\nLocation: {location}\n\n{_text(desc)}"[:12000],
        "poster_name": company,
        "poster_headline": "",
        "poster_url": "",
        "posted_at": _ts(posted),
    }


def greenhouse(token: str, client: httpx.Client) -> list[dict]:
    r = client.get(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs", params={"content": "true"})
    r.raise_for_status()
    company = token
    out = []
    for j in r.json().get("jobs", []):
        loc = (j.get("location") or {}).get("name", "")
        company = j.get("company_name") or company
        if is_candidate(j.get("title", ""), loc):
            out.append(_raw("greenhouse", company, j["title"], loc, j["absolute_url"], j.get("content", ""),
                            j.get("first_published") or j.get("updated_at")))
    return out


def lever(name: str, client: httpx.Client) -> list[dict]:
    r = client.get(f"https://api.lever.co/v0/postings/{name}", params={"mode": "json"})
    r.raise_for_status()
    out = []
    for j in r.json():
        loc = (j.get("categories") or {}).get("location", "") or ""
        if is_candidate(j.get("text", ""), loc):
            desc = (j.get("description") or "") + "".join(
                f"<h3>{x.get('text', '')}</h3>{x.get('content', '')}" for x in j.get("lists", []))
            out.append(_raw("lever", name.title(), j["text"], loc, j["hostedUrl"], desc, j.get("createdAt")))
    return out


def ashby(name: str, client: httpx.Client) -> list[dict]:
    r = client.get(f"https://api.ashbyhq.com/posting-api/job-board/{name}")
    r.raise_for_status()
    out = []
    for j in r.json().get("jobs", []):
        loc = j.get("location", "") or ""
        if j.get("isRemote") and "india" not in loc.lower():
            loc = f"{loc} (remote)".strip()
        if is_candidate(j.get("title", ""), loc):
            out.append(_raw("ashby", name.title(), j["title"], loc, j["jobUrl"],
                            j.get("descriptionHtml", ""), j.get("publishedAt")))
    return out


SR_ENTRY_LEVELS = {"internship", "entry_level"}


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
            if not is_candidate(title, loc) or f"{name}/{j.get('id')}".lower() in (known or set()):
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


FETCHERS = {"greenhouse": greenhouse, "lever": lever, "ashby": ashby, "smartrecruiters": smartrecruiters}


def board_posts(boards: list[tuple[str, str]] | None = None, known_sr: set[str] | None = None) -> list[dict]:
    boards = boards if boards is not None else load_boards()
    posts: list[dict] = []
    with httpx.Client(timeout=20, headers={"User-Agent": "HiringSonar/1.0 (job board)"}) as client:
        for kind, name in boards:
            try:
                if kind == "smartrecruiters":
                    posts.extend(smartrecruiters(name, client, known_sr))
                else:
                    posts.extend(FETCHERS[kind](name, client))
            except Exception as e:  # one dead board must not stop the rest
                log.warning("board %s:%s failed: %s", kind, name, e)
    return posts
