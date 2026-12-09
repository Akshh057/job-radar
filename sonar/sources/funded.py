"""Recently Funded Startups auto-discovery (free, zero Firecrawl/Crunchbase API needed).

Pipeline:
  1. Scan Google News RSS for recent Seed / Pre-Series A / Series A / Series B / YC startup
     funding announcements across India and US/Global.
  2. Extract the startup name, funding stage, amount, investors, and exact article `source_url`.
  3. Cache a verified `CompanyBrief` (`is_recently_funded=True`, with `source_url`).
  4. Resolve the startup's domain and probe public, zero-auth ATS board APIs (Greenhouse, Lever,
     Ashby) to discover active career boards automatically, store `ats_board`, and return fresh
     openings ready for ingestion.
"""

from __future__ import annotations

import email.utils
import html
import logging
import re
import xml.etree.ElementTree as ET
from typing import Optional
from urllib.parse import quote_plus

import httpx

from sonar import ai
from sonar.db import session_scope
from sonar.services import company_intel, manager_finder
from sonar.sources import boards

log = logging.getLogger("sonar.sources.funded")

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; HiringSonar/1.0; +https://hiringsonar.com)"}

FUNDED_NEWS_QUERIES = [
    'startup raises ("seed" OR "pre-seed") funding india when:14d',
    'startup raises ("Series A" OR "Series B") funding india when:14d',
    'AI startup raises ("seed" OR "Series A") funding when:14d',
    '"Y Combinator" startup raises funding when:14d',
    'fintech OR saas startup raises ("seed" OR "Series A") when:14d',
]

# Headline patterns like:
#   "Acme AI raises $8M Series A led by Peak XV"
#   "Bengaluru startup Kestrel Pay bags ₹25 Cr in seed round"
#   "Fintech platform Orbit secures $4.5 million seed funding from Accel"
_HEADLINE_COMPANY_RE = re.compile(
    r"^(?:(?:Indian|Bengaluru|Bangalore|Mumbai|Delhi|Gurugram|San Francisco|NYC|London|US|UK|AI|Fintech|SaaS|"
    r"Healthtech|Edtech|Deeptech|B2B|Consumer|Enterprise|Climate|Biotech|YC[- ]backed|Startup)\s+){0,4}"
    r"(?:startup\s+|platform\s+|firm\s+|company\s+)?"
    r"([A-Z][A-Za-z0-9&.\-]{1,28}(?:\s+[A-Z0-9][A-Za-z0-9&.\-]{0,20}){0,2})\s+"
    r"(?:raises?|raised|secures?|secured|bags?|bagged|closes?|closed|lands?|landed|nabs?|nabbed|gets?)\s+",
)

_SKIP_COMPANY_NAMES = {
    "startup", "startups", "indian", "india", "tech", "report", "funding", "venture", "capital",
    "investors", "founders", "exclusive", "breaking", "update", "this", "why", "how", "here",
    "top", "new", "global", "local", "the", "a", "an",
}


def parse_funding_headline(title: str, url: str, pub_date: str = "", snippet: str = "") -> Optional[dict]:
    """Extract a structured, source-grounded funded startup lead from a news headline."""
    clean_title = re.sub(r"\s+-\s+[^-]{2,60}$", "", (title or "").strip())  # strip " - TechCrunch" suffix
    if not clean_title or not (url or "").startswith(("http://", "https://")):
        return None
    m = _HEADLINE_COMPANY_RE.search(clean_title)
    if not m:
        return None
    company = m.group(1).strip(" .,:;-'\"“”")
    words = [w for w in company.split() if w]
    if not words or words[0].lower() in _SKIP_COMPANY_NAMES or len(company) < 2:
        return None
    stage_m = company_intel._STAGE_RE.search(clean_title) or company_intel._STAGE_RE.search(snippet or "")
    amt_m = company_intel._AMOUNT_RE.search(clean_title) or company_intel._AMOUNT_RE.search(snippet or "")
    if not (stage_m or amt_m):
        return None
    inv_m = company_intel._INVESTOR_RE.search(clean_title) or company_intel._INVESTOR_RE.search(snippet or "")
    dt_str = ""
    if pub_date:
        try:
            dt_str = email.utils.parsedate_to_datetime(pub_date).strftime("%b %Y")
        except Exception:
            dt_str = pub_date[:20]
    return {
        "company": company[:120],
        "funding_stage": company_intel._norm_stage(stage_m.group(1)) if stage_m else "",
        "funding_amount": company_intel._norm_amount(amt_m.group(1)) if amt_m else "",
        "funding_date": dt_str,
        "investors": [inv_m.group(1).strip()] if inv_m else [],
        "source_url": url.strip()[:1000],
        "headline": clean_title,
    }


def fetch_funded_leads(queries: list[str] | None = None, limit: int = 30) -> list[dict]:
    """Scan Google News RSS for recently funded startups; returns deduplicated leads."""
    leads: list[dict] = []
    seen: set[str] = set()
    with httpx.Client(timeout=8.0, headers=HEADERS) as client:
        for q in queries or FUNDED_NEWS_QUERIES:
            try:
                r = client.get(f"https://news.google.com/rss/search?q={quote_plus(q)}&hl=en-US&gl=US&ceid=US:en")
                if r.status_code != 200:
                    continue
                root = ET.fromstring(r.text)
            except Exception:
                log.debug("funded news query failed: %s", q, exc_info=True)
                continue
            for item in root.findall(".//item")[:15]:
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                pub = (item.findtext("pubDate") or "").strip()
                desc = re.sub(r"<[^>]+>", " ", html.unescape(item.findtext("description") or "")).strip()
                parsed = parse_funding_headline(title, link, pub, desc)
                if not parsed:
                    continue
                ckey = ai.normalise_company(parsed["company"])
                if not ckey or ckey in seen:
                    continue
                seen.add(ckey)
                leads.append(parsed)
                if len(leads) >= limit:
                    return leads
    return leads


def candidate_board_slugs(company: str, domain: str = "") -> list[str]:
    """Plausible public ATS board tokens (Greenhouse/Lever/Ashby) for a startup."""
    raw_slugs: list[str] = []
    if domain:
        root = domain.lower().split(".", 1)[0]
        if root and len(root) >= 2:
            raw_slugs.append(root)
    norm = re.sub(r"[^a-z0-9]+", "", (company or "").lower())
    hyphen = re.sub(r"[^a-z0-9]+", "-", (company or "").lower()).strip("-")
    for s in (norm, hyphen):
        if s and len(s) >= 2:
            raw_slugs.append(s)
    if norm and len(norm) >= 2:
        raw_slugs.append(f"{norm}hq")
    return list(dict.fromkeys(raw_slugs))[:4]


def probe_ats_board(company: str, domain: str = "", client: Optional[httpx.Client] = None) -> tuple[str, list[dict]]:
    """Probe public Greenhouse, Lever, and Ashby JSON board endpoints for `company`.

    Returns ("<kind>:<slug>", raw_posts) on first active board with open roles, else ("", []).
    """
    slugs = candidate_board_slugs(company, domain)
    if not slugs:
        return "", []
    own_client = client is None
    cli = client or httpx.Client(timeout=5.0, headers={"User-Agent": "HiringSonar/1.0 (job board)"})
    try:
        for slug in slugs:
            for kind in ("ashby", "greenhouse", "lever"):
                fetcher = boards.FETCHERS[kind]
                try:
                    posts = fetcher(slug, cli)
                except Exception:
                    continue
                if posts:
                    # Guard against slug collisions: verify the returned company name resembles ours.
                    want = ai.normalise_company(company)
                    got = ai.normalise_company(posts[0].get("company", ""))
                    if want and got and want not in got and got not in want and slug != want:
                        continue
                    return f"{kind}:{slug}", posts
        return "", []
    finally:
        if own_client:
            cli.close()


def discover_funded_startups(
    queries: list[str] | None = None,
    limit: int = 20,
    *,
    probe_boards: bool = True,
) -> dict:
    """End-to-end discovery: find recently funded startups, cache CompanyBriefs, and collect ATS roles."""
    leads = fetch_funded_leads(queries=queries, limit=limit)
    briefs_saved = 0
    boards_found: list[str] = []
    posts: list[dict] = []

    with httpx.Client(timeout=5.0, headers=HEADERS) as client:
        for lead in leads:
            company = lead["company"]
            domain = manager_finder.resolve_company_domain(company)
            website = f"https://{domain}" if domain else ""
            product = company_intel.fetch_homepage_description(domain, client=client) if domain else ""
            ats_board = ""
            if probe_boards:
                ats_board, found_posts = probe_ats_board(company, domain, client=client)
                if ats_board:
                    boards_found.append(ats_board)
                    posts.extend(found_posts)
            with session_scope() as s:
                row = company_intel.upsert_brief(
                    s,
                    company,
                    website=website,
                    product=product,
                    funding_stage=lead.get("funding_stage", ""),
                    funding_amount=lead.get("funding_amount", ""),
                    funding_date=lead.get("funding_date", ""),
                    investors=lead.get("investors") or [],
                    source_url=lead.get("source_url", ""),
                    ats_board=ats_board,
                    is_recently_funded=True,
                )
                if row:
                    briefs_saved += 1

    log.info(
        "funded discovery: %d leads, %d briefs saved, %d ATS boards, %d posts",
        len(leads), briefs_saved, len(boards_found), len(posts),
    )
    return {
        "leads": len(leads),
        "briefs": briefs_saved,
        "boards": boards_found,
        "posts": posts,
    }
