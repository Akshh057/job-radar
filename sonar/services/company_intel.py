"""Source-grounded company intelligence cached once per company in Postgres `company_briefs`.

Design rules:
- Cost scales with companies, NEVER jobs x students (30-day TTL cache per normalised company key).
- Every funding or YC claim MUST have a `source_url`; unverified guesses are never saved or sent.
- Free-first data sources: YC job metadata we already ingest, homepage <meta name="description">,
  and Google News RSS funding queries (no paid Firecrawl/Crunchbase API required).
"""

from __future__ import annotations

import email.utils
import html
import logging
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional
from urllib.parse import quote_plus

import httpx
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from sonar import ai
from sonar.models import CompanyBrief, Job
from sonar.services import manager_finder

log = logging.getLogger("sonar.company_intel")

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; HiringSonar/1.0; +https://hiringsonar.com)"}

_STAGE_RE = re.compile(
    r"\b(pre[- ]?seed|seed(?:\s+round)?|series\s+[a-f]\d?|pre[- ]?series\s+[a-c]|angel\s+round|"
    r"bridge\s+round|growth\s+round)\b",
    re.I,
)
_AMOUNT_RE = re.compile(
    r"((?:\$|US\$|USD\s*|€|£|₹|Rs\.?\s*|INR\s*)\d+(?:\.\d+)?\s*(?:million|billion|mn|bn|m|b|k|crore|cr|lakh)?|"
    r"\d+(?:\.\d+)?\s*(?:million|billion|crore|cr)\s*(?:dollars|usd|inr|rupees)?)",
    re.I,
)
_INVESTOR_RE = re.compile(
    r"\b(?:led by|backed by|from)\s+([A-Z][A-Za-z0-9&.\- ]{2,45}?)(?:\s+(?:and|,|to|for|with|at|in)\b|[.;,]|$)"
)
_FUNDING_VERB_RE = re.compile(
    r"\b(raises?|raised|secures?|secured|bags?|bagged|closes?|closed|lands?|landed|funding|series\s+[a-f]|seed\s+round)\b",
    re.I,
)
_META_DESC_RE = re.compile(
    r'<meta[^>]+(?:name|property)=["\'](?:description|og:description)["\'][^>]+content=["\']([^"\']{15,400})["\']',
    re.I,
)
_META_DESC_ALT_RE = re.compile(
    r'<meta[^>]+content=["\']([^"\']{15,400})["\'][^>]+(?:name|property)=["\'](?:description|og:description)["\']',
    re.I,
)
_BAD_PRODUCT_PHRASES = ("403 forbidden", "access denied", "enable javascript", "cloudflare", "just a moment", "cookie")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _clean_list(items: Iterable[str] | None, limit: int = 8, lower: bool = False) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in items or []:
        s = " ".join(str(raw or "").split()).strip()
        if lower:
            s = s.lower()
        k = s.lower()
        if s and k not in seen:
            seen.add(k)
            out.append(s[:120])
            if len(out) >= limit:
                break
    return out


def _norm_stage(stage: str) -> str:
    s = " ".join((stage or "").split()).strip()
    if not s:
        return ""
    low = s.lower().replace("-", " ")
    if "pre seed" in low:
        return "Pre-Seed"
    if "pre series" in low:
        return s.title().replace("Pre ", "Pre-")
    if "seed" in low:
        return "Seed"
    m = re.search(r"series\s+([a-f]\d?)", low)
    if m:
        return f"Series {m.group(1).upper()}"
    return s[:60]


def _norm_amount(amount: str) -> str:
    s = " ".join((amount or "").split()).strip()
    if not s:
        return ""
    s = re.sub(r"\bmillion\b", "M", s, flags=re.I)
    s = re.sub(r"\bmn\b", "M", s, flags=re.I)
    s = re.sub(r"\bbillion\b", "B", s, flags=re.I)
    s = re.sub(r"\bbn\b", "B", s, flags=re.I)
    s = re.sub(r"\bcrore\b", "Cr", s, flags=re.I)
    s = re.sub(r"\s+([MBK])\b", r"\1", s)
    s = re.sub(r"US\$", "$", s, flags=re.I)
    return s[:60]


def brief_to_dict(b: Optional[CompanyBrief]) -> Optional[dict]:
    if not b:
        return None
    return {
        "company_key": b.company_key,
        "company": b.company,
        "website": b.website,
        "product": b.product,
        "yc_batch": b.yc_batch,
        "funding_stage": b.funding_stage,
        "funding_amount": b.funding_amount,
        "funding_date": b.funding_date,
        "investors": list(b.investors or []),
        "tech_stack": list(b.tech_stack or []),
        "source_url": b.source_url,
        "source_urls": list(b.source_urls or []),
        "ats_board": b.ats_board,
        "is_recently_funded": bool(b.is_recently_funded),
    }


def badge_label(b: Optional[CompanyBrief | dict]) -> str:
    """Short UI badge label for a verified funded / YC company, or '' if nothing verified."""
    if not b:
        return ""
    get = b.get if isinstance(b, dict) else (lambda k, d="": getattr(b, k, d))
    yc = (get("yc_batch") or "").strip()
    stage = (get("funding_stage") or "").strip()
    amount = (get("funding_amount") or "").strip()
    src = (get("source_url") or "").strip()
    if yc:
        return f"YC {yc}"
    if src and (stage or amount):
        if stage and amount:
            return f"{stage} · {amount}"
        return stage or f"Raised {amount}"
    if src and get("is_recently_funded"):
        return "Recently funded"
    return ""


def upsert_brief(
    s: Session,
    company: str,
    *,
    website: str = "",
    product: str = "",
    yc_batch: str = "",
    funding_stage: str = "",
    funding_amount: str = "",
    funding_date: str = "",
    investors: Iterable[str] | None = None,
    tech_stack: Iterable[str] | None = None,
    source_url: str = "",
    source_urls: Iterable[str] | None = None,
    ats_board: str = "",
    is_recently_funded: Optional[bool] = None,
) -> Optional[CompanyBrief]:
    """Insert or merge verified company facts. Never stores funding claims without a source_url."""
    clean_co = (company or "").strip()[:200]
    ckey = ai.normalise_company(clean_co)
    if not ckey:
        return None

    clean_src = (source_url or "").strip()[:1000]
    if not clean_src.startswith(("http://", "https://")):
        clean_src = ""

    # Enforce grounding: ignore funding details if no source URL backs them up.
    stage = _norm_stage(funding_stage) if clean_src else ""
    amount = _norm_amount(funding_amount) if clean_src else ""
    fdate = (funding_date or "").strip()[:40] if clean_src else ""
    inv_list = _clean_list(investors, limit=6) if clean_src else []
    yc = (yc_batch or "").strip()[:30]
    prod = " ".join(html.unescape(product or "").split()).strip()[:500]
    web = (website or "").strip()[:500]
    if web and not web.startswith(("http://", "https://")):
        web = f"https://{web}"
    stack = _clean_list(tech_stack, limit=12, lower=True)
    all_srcs = _clean_list(
        ([clean_src] if clean_src else []) + [u for u in (source_urls or []) if str(u).startswith(("http://", "https://"))],
        limit=8,
    )
    board = (ats_board or "").strip()[:200]

    row = s.get(CompanyBrief, ckey)
    if row:
        if clean_co and not row.company:
            row.company = clean_co
        if web and not row.website:
            row.website = web
        if prod and (not row.product or len(prod) > len(row.product)):
            row.product = prod
        if yc:
            row.yc_batch = yc
        if stage:
            row.funding_stage = stage
        if amount:
            row.funding_amount = amount
        if fdate:
            row.funding_date = fdate
        if inv_list:
            row.investors = _clean_list(list(row.investors or []) + inv_list, limit=6)
        if stack:
            row.tech_stack = _clean_list(list(row.tech_stack or []) + stack, limit=12, lower=True)
        if clean_src and not row.source_url:
            row.source_url = clean_src
        if all_srcs:
            row.source_urls = _clean_list(list(row.source_urls or []) + all_srcs, limit=8)
        if board and not row.ats_board:
            row.ats_board = board
        if is_recently_funded is True or bool(yc) or bool(clean_src and (stage or amount)):
            row.is_recently_funded = True
        row.checked_at = _now()
    else:
        funded_flag = bool(is_recently_funded) or bool(yc) or bool(clean_src and (stage or amount))
        row = CompanyBrief(
            company_key=ckey,
            company=clean_co,
            website=web,
            product=prod,
            yc_batch=yc,
            funding_stage=stage,
            funding_amount=amount,
            funding_date=fdate,
            investors=inv_list,
            tech_stack=stack,
            source_url=clean_src,
            source_urls=all_srcs,
            ats_board=board,
            is_recently_funded=funded_flag,
            checked_at=_now(),
        )
        s.add(row)
    s.flush()
    return row


def record_yc_brief(
    s: Session,
    company: str,
    batch: str,
    one_liner: str,
    yc_url: str,
    skills: Iterable[str] | None = None,
) -> Optional[CompanyBrief]:
    """Save verified YC startup metadata captured during YC feed scraping."""
    if not (company and (batch or one_liner)):
        return None
    return upsert_brief(
        s,
        company,
        product=one_liner,
        yc_batch=batch,
        funding_stage="Y Combinator" if batch else "",
        investors=["Y Combinator"] if batch else [],
        tech_stack=skills,
        source_url=yc_url,
        is_recently_funded=bool(batch),
    )


def brief_for_job(s: Session, job: Optional[Job]) -> Optional[dict]:
    """Fast local DB lookup of a cached CompanyBrief for this job (no network calls)."""
    if not job or not getattr(job, "company", ""):
        return None
    ckey = ai.normalise_company(job.company)
    if not ckey:
        return None
    return brief_to_dict(s.get(CompanyBrief, ckey))


def briefs_for_jobs(s: Session, jobs: Iterable[Job]) -> dict[str, CompanyBrief]:
    """Batched lookup {company_key: CompanyBrief} for a list of jobs (1 SQL query, zero N+1)."""
    keys = {ai.normalise_company(j.company) for j in jobs if getattr(j, "company", "")}
    keys.discard("")
    if not keys:
        return {}
    rows = s.scalars(select(CompanyBrief).where(CompanyBrief.company_key.in_(keys))).all()
    return {r.company_key: r for r in rows}


def funded_company_keys(s: Session) -> list[str]:
    """Normalised company keys for verified recently-funded or YC-backed startups."""
    return list(
        s.scalars(
            select(CompanyBrief.company_key).where(
                or_(CompanyBrief.is_recently_funded.is_(True), CompanyBrief.yc_batch != "")
            )
        ).all()
    )


def fetch_homepage_description(domain: str, client: Optional[httpx.Client] = None) -> str:
    """Fetch a company's public <meta name='description'> as a verified product one-liner."""
    if not domain:
        return ""
    url = domain if domain.startswith(("http://", "https://")) else f"https://{domain}"
    try:
        if client is not None:
            r = client.get(url, follow_redirects=True)
        else:
            r = httpx.get(url, headers=HEADERS, timeout=4.0, follow_redirects=True)
        if r.status_code != 200 or "text/html" not in (r.headers.get("content-type") or "").lower():
            return ""
        head = r.text[:20000]
        m = _META_DESC_RE.search(head) or _META_DESC_ALT_RE.search(head)
        if not m:
            return ""
        desc = " ".join(html.unescape(m.group(1)).split()).strip()
        if any(bad in desc.lower() for bad in _BAD_PRODUCT_PHRASES):
            return ""
        return desc[:300]
    except Exception:
        log.debug("homepage meta lookup failed for %s", domain, exc_info=True)
        return ""


def _parse_rss_date(raw: str) -> str:
    if not raw:
        return ""
    try:
        dt = email.utils.parsedate_to_datetime(raw)
        return dt.strftime("%b %Y")
    except Exception:
        return ""


def search_funding_news(company: str, *, window: str = "18m", client: Optional[httpx.Client] = None) -> list[dict]:
    """Query Google News RSS for recent funding articles mentioning `company`."""
    clean = (company or "").strip()
    if len(clean) < 2:
        return []
    q = f'"{clean}" (raised OR funding OR "Series A" OR "Series B" OR "Seed" OR "Pre-Seed") when:{window}'
    url = f"https://news.google.com/rss/search?q={quote_plus(q)}&hl=en-US&gl=US&ceid=US:en"
    try:
        if client is not None:
            r = client.get(url)
        else:
            r = httpx.get(url, headers=HEADERS, timeout=6.0)
        if r.status_code != 200:
            return []
        root = ET.fromstring(r.text)
    except Exception:
        log.debug("funding news search failed for %s", clean, exc_info=True)
        return []

    ckey = ai.normalise_company(clean)
    items: list[dict] = []
    for item in root.findall(".//item")[:8]:
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub = _parse_rss_date((item.findtext("pubDate") or "").strip())
        desc = re.sub(r"<[^>]+>", " ", html.unescape(item.findtext("description") or "")).strip()
        if not title or not link:
            continue
        blob = f"{title} {desc}"
        if ckey not in re.sub(r"[^a-z0-9]+", "", blob.lower()):
            continue
        if not _FUNDING_VERB_RE.search(blob):
            continue
        items.append({"title": title, "url": link, "date": pub, "snippet": desc[:350]})
    return items


def parse_funding_heuristic(company: str, articles: list[dict]) -> Optional[dict]:
    """Deterministic fallback when AI is unavailable: extracts stage, amount, investor & source_url."""
    ckey = ai.normalise_company(company)
    for art in articles:
        title = art.get("title", "")
        url = (art.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            continue
        if ckey and ckey not in re.sub(r"[^a-z0-9]+", "", title.lower()):
            continue
        stage_m = _STAGE_RE.search(title) or _STAGE_RE.search(art.get("snippet", ""))
        amt_m = _AMOUNT_RE.search(title) or _AMOUNT_RE.search(art.get("snippet", ""))
        if not (stage_m or amt_m):
            continue
        inv_m = _INVESTOR_RE.search(title) or _INVESTOR_RE.search(art.get("snippet", ""))
        return {
            "funding_stage": _norm_stage(stage_m.group(1)) if stage_m else "",
            "funding_amount": _norm_amount(amt_m.group(1)) if amt_m else "",
            "funding_date": art.get("date", ""),
            "investors": [inv_m.group(1).strip()] if inv_m else [],
            "product": "",
            "source_url": url,
        }
    return None


def fetch_company_brief(
    s: Session,
    company: str,
    *,
    post_url: str = "",
    apply_contact: str = "",
    refresh_days: int = 30,
) -> Optional[CompanyBrief]:
    """Return cached or freshly researched, source-grounded CompanyBrief for `company`."""
    clean = (company or "").strip()
    ckey = ai.normalise_company(clean)
    if not ckey:
        return None
    cached = s.get(CompanyBrief, ckey)
    if cached and cached.checked_at and cached.checked_at >= _now() - timedelta(days=refresh_days):
        return cached

    domain = manager_finder.resolve_company_domain(clean, post_url, apply_contact)
    website = f"https://{domain}" if domain else ""
    product = (cached.product if cached else "") or (fetch_homepage_description(domain) if domain else "")

    articles = search_funding_news(clean)
    funding = None
    if articles:
        ai_res = ai.extract_funding_news(clean, articles)
        if ai_res:
            funding = ai_res.model_dump()
        else:
            funding = parse_funding_heuristic(clean, articles)

    if funding and funding.get("product") and not product:
        product = funding["product"]

    return upsert_brief(
        s,
        clean,
        website=website,
        product=product,
        funding_stage=(funding or {}).get("funding_stage", ""),
        funding_amount=(funding or {}).get("funding_amount", ""),
        funding_date=(funding or {}).get("funding_date", ""),
        investors=(funding or {}).get("investors") or [],
        source_url=(funding or {}).get("source_url", ""),
        is_recently_funded=bool(funding and funding.get("source_url")),
    )


def enrich_recent_companies(limit: int = 25) -> int:
    """Batch-enrich companies from recent jobs that don't have a cached CompanyBrief yet."""
    from sonar.db import session_scope

    enriched = 0
    with session_scope() as s:
        recent = s.scalars(
            select(Job)
            .where(Job.company != "", Job.posted_at >= _now() - timedelta(days=7))
            .order_by(Job.posted_at.desc())
            .limit(limit * 5)
        ).all()
        seen: set[str] = set()
        for job in recent:
            ckey = ai.normalise_company(job.company)
            if not ckey or ckey in seen:
                continue
            seen.add(ckey)
            if s.get(CompanyBrief, ckey):
                continue
            brief = fetch_company_brief(
                s, job.company, post_url=job.post_url or "", apply_contact=job.apply_contact or ""
            )
            if brief and (brief.product or brief.source_url):
                enriched += 1
            if len(seen) >= limit:
                break
    return enriched
