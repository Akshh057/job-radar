"""Turn a raw post from any source into a Job row, then queue matching.

Flow: cheap heuristic gates (fresh? a rant? hiring words at all?) run first so Claude
only reads posts that might be real openings. Claude then extracts structured fields;
without an API key the v1 regex extractor is used instead.
"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from sonar import ai
from sonar.scam import scam_reasons
from sonar.db import session_scope
from sonar.models import Job
from sonar.queue import enqueue

import extractor as heuristics  # v1 regex extractor, kept as the no-AI fallback

log = logging.getLogger("sonar.ingest")

CITY_ALIASES = {
    "bangalore": "Bengaluru", "bengaluru": "Bengaluru", "gurgaon": "Gurugram", "gurugram": "Gurugram",
    "bombay": "Mumbai", "mumbai": "Mumbai", "delhi": "Delhi", "new delhi": "Delhi", "noida": "Noida",
    "hyderabad": "Hyderabad", "pune": "Pune", "chennai": "Chennai", "kolkata": "Kolkata",
    "ahmedabad": "Ahmedabad", "jaipur": "Jaipur", "kochi": "Kochi", "chandigarh": "Chandigarh",
    "indore": "Indore", "coimbatore": "Coimbatore",
}
INDIAN_CITIES = set(CITY_ALIASES.values())


def canonical_city(c: str) -> str:
    return CITY_ALIASES.get(c.strip().lower(), c.strip().title())


def job_id_for(post_url: str) -> str:
    clean = post_url.strip().lower()
    clean = re.sub(r"([?&])(?:utm_[a-z]+|ref|trk|trackingId|originalSubdomain)=[^&]*", "", clean)
    clean = re.sub(r"[?&]$", "", clean)
    return hashlib.sha256(clean.encode()).hexdigest()[:16]


def job_exists(post_url: str) -> bool:
    with session_scope() as s:
        return s.scalar(select(Job.id).where(Job.id == job_id_for(post_url))) is not None


def _posted_at(post_url: str, fallback: Optional[datetime]) -> datetime:
    dt = heuristics.extract_linkedin_timestamp(post_url)
    return dt or fallback or datetime.now(timezone.utc)


def _build_job(raw: dict, max_age_days: float) -> Optional[dict]:
    """raw: {raw_text, post_url, poster_name, poster_headline, poster_url, source, posted_at?}"""
    text = raw.get("raw_text", "")
    url = raw["post_url"]
    listed = bool(raw.get("listed"))  # from a company career board, not a social post
    if not listed:
        if raw.get("source", "linkedin") == "linkedin" and not heuristics.is_post_fresh(url, max_age_days):
            return None
        if heuristics.is_rant_or_discussion(text) or not heuristics.is_hiring_post(text):
            return None

    base = {
        "id": job_id_for(url),
        "post_url": url,
        "raw_text": text.strip(),
        "poster_name": raw.get("poster_name", ""),
        "poster_title": raw.get("poster_headline", ""),
        "poster_url": raw.get("poster_url", ""),
        "source": raw.get("source", "linkedin"),
        "posted_at": _posted_at(url, raw.get("posted_at")),
        "poster_type": "company" if listed else heuristics.classify_poster_type(raw.get("poster_headline", ""), "", text),
        "is_hidden": not listed,
    }

    fields = None
    try:
        fields = ai.extract_job(text, base["poster_name"], base["poster_title"], url)
    except Exception as e:  # AI outage must not stop ingestion
        log.warning("AI extraction failed for %s: %s", url, e)

    if fields is not None:
        if not fields.is_job_opening:
            return None
        if fields.scam_signals:
            log.info("dropped as scam (%s): %s", "; ".join(fields.scam_signals), url)
            return None
        cities = [canonical_city(c) for c in fields.cities][:6]
        # Career-board postings are applied to through the board; any email in the
        # description is usually an accommodations or privacy address, never an inbox
        # for applications.
        email = "" if listed else (fields.apply_email or heuristics.extract_direct_email(text))
        return {
            **base,
            "title": fields.title[:300],
            "company": (raw.get("company") if listed else fields.company or base["poster_name"])[:200],
            **({"title": raw["title"][:300]} if listed else {}),
            "role_category": fields.role_category,
            "job_type": "" if fields.job_type == "unknown" else fields.job_type,
            "level": "" if fields.level == "unknown" else fields.level,
            "min_years": fields.min_years,
            "cities": cities,
            "remote": fields.remote,
            "location": ", ".join(cities) or ("Remote" if fields.remote else ""),
            "market": "india" if (not cities or any(c in INDIAN_CITIES for c in cities)) else "global",
            "skills": [s.lower() for s in fields.skills][:8],
            "tags": [s.lower() for s in fields.skills][:6],
            "stipend_min": fields.stipend_min_inr_month,
            "stipend_max": fields.stipend_max_inr_month,
            "salary_range": fields.pay_text[:100],
            "summary": fields.summary,
            "direct_email": email,
            "apply_type": "email" if email else ("link" if fields.apply_link or listed else "dm"),
            "apply_contact": email or fields.apply_link or (url if listed else ""),
            "ai_extracted": True,
        }

    if listed:
        return _listed_fallback(base, raw)

    # Heuristic fallback (v1 extractor; tech roles only).
    parsed = heuristics.parse_job_post(
        raw_text=text, post_url=url, poster_name=base["poster_name"],
        poster_headline=base["poster_title"], max_age_days=max_age_days,
    ) if base["source"] == "linkedin" else raw.get("parsed")
    if not parsed:
        return None
    location = parsed.get("location", "")
    cities = [canonical_city(c) for c in re.split(r"[,/]| or ", location) if canonical_city(c) in INDIAN_CITIES]
    level = parsed.get("experience_level", "").lower()
    return {
        **base,
        "title": parsed["title"][:300],
        "company": parsed["company"][:200],
        "role_category": "software",
        "job_type": "internship" if "intern" in (parsed["title"] + text[:400]).lower() else "full_time",
        "level": "intern" if "intern" in level else ("fresher" if "fresher" in level or "0-" in level else ""),
        "cities": cities,
        "remote": "remote" in location.lower(),
        "location": location,
        "market": parsed.get("market", "india"),
        "skills": [t.lower() for t in parsed.get("tags", [])],
        "tags": [t.lower() for t in parsed.get("tags", [])],
        "salary_range": parsed.get("salary_range", ""),
        "summary": parsed.get("summary", ""),
        "direct_email": parsed.get("direct_email", ""),
        "apply_type": parsed.get("apply_type", "dm") if parsed.get("apply_type") in ("email", "dm") else "link",
        "apply_contact": parsed.get("apply_contact", ""),
        "poster_name": base["poster_name"] or parsed.get("poster_name", ""),
        "ai_extracted": False,
    }


_ROLE_WORDS = [
    ("data", r"\b(data|analyst|analytics|machine learning|ml|ai)\b"),
    ("software", r"\b(software|engineer|developer|sde|backend|frontend|full ?stack|devops|qa|test)\b"),
    ("product", r"\bproduct\b"),
    ("design", r"\b(design|designer|ux|ui)\b"),
    ("marketing", r"\b(marketing|brand|seo|social media)\b"),
    ("growth", r"\bgrowth\b"),
    ("sales", r"\b(sales|business development|bd|account executive)\b"),
    ("finance", r"\b(finance|accounting|accountant|audit|tax)\b"),
    ("operations", r"\b(operations|ops|supply chain|logistics)\b"),
    ("hr", r"\b(hr|talent|recruit|people)\b"),
    ("content", r"\b(content|writer|editor|copy)\b"),
    ("consulting", r"\b(consult|strategy)\b"),
]


def _listed_fallback(base: dict, raw: dict) -> dict:
    """No AI: a career-board posting already has a clean title, company and location."""
    title = raw.get("title", "")
    low = title.lower()
    role = next((r for r, rx in _ROLE_WORDS if re.search(rx, low)), "other")
    location = raw.get("location", "")
    cities = [canonical_city(c) for c in re.split(r"[,/;|-]", location) if canonical_city(c) in INDIAN_CITIES][:6]
    return {
        **base,
        "title": title[:300],
        "company": raw.get("company", "")[:200],
        "role_category": role,
        "job_type": "internship" if "intern" in low else "full_time",
        "level": "intern" if "intern" in low else "fresher",
        "cities": cities,
        "remote": "remote" in location.lower(),
        "location": location[:200],
        "market": "india",
        "skills": [],
        "tags": [],
        "summary": f"{title} at {raw.get('company', '')}, {location}.",
        "direct_email": "",
        "apply_type": "link",
        "apply_contact": base["post_url"],
        "ai_extracted": False,
    }


def build_job(raw: dict, max_age_days: float) -> Optional[dict]:
    """Turn a raw post into a job row, or None if it isn't a real, safe opening."""
    job = _build_job(raw, max_age_days)
    if job is None:
        return None
    reasons = scam_reasons(job["raw_text"], job.get("company", ""), job.get("direct_email", ""))
    if reasons:
        log.info("dropped as scam (%s): %s", "; ".join(reasons), job["post_url"])
        return None
    return job


DUPLICATE_WINDOW = timedelta(hours=48)
_TITLE_NOISE = re.compile(r"\b(19|20)\d{2}\b|\b(batch|hiring|urgent|urgently|immediate|immediately|freshers?|"
                          r"opening|openings|role|position|vacancy|vacancies|wanted|we're|we are|is)\b", re.I)


def dedupe_key(company: str, title: str) -> str:
    """'<company>|<title>' with legal suffixes, years and hiring filler removed; '' if either is blank."""
    co = ai.normalise_company(company)
    t = re.sub(r"[^a-z0-9]+", "", _TITLE_NOISE.sub(" ", (title or "").lower()))
    return f"{co}|{t}" if co and t else ""


def find_duplicate(s, job: dict) -> Optional[Job]:
    """An existing job for the same opening (same company and title) posted within 48 hours.

    Two career-board listings never count as duplicates of each other: each has its own
    posting on the company's board (often one per city). Only social posts get merged,
    with each other or with the board listing they repeat.
    """
    key = job.get("dedupe_key") or ""
    if not key:
        return None
    at = job.get("posted_at") or datetime.now(timezone.utc)
    q = select(Job).where(
        Job.dedupe_key == key, Job.id != job["id"],
        Job.posted_at.between(at - DUPLICATE_WINDOW, at + DUPLICATE_WINDOW),
    )
    if job.get("is_hidden") is False:  # a board listing: only match social posts
        q = q.where(Job.is_hidden.is_(True))
    return s.scalars(q.order_by(Job.posted_at).limit(1)).first()


def save_job(job: dict) -> bool:
    """Insert once; returns True if the row is new. New jobs get a matching task.

    A repost of an opening we already have (same company and title within 48 hours) is
    not saved again. If the repost has an apply email and the original doesn't, the
    original gains it, so students can still apply by email.
    """
    job = {**job, "dedupe_key": job.get("dedupe_key") or dedupe_key(job.get("company", ""), job.get("title", ""))}
    with session_scope() as s:
        dup = find_duplicate(s, job)
        if dup is not None:
            if job.get("direct_email") and not dup.direct_email:
                dup.direct_email = job["direct_email"]
                dup.apply_type, dup.apply_contact = "email", job["direct_email"]
            log.info("duplicate of %s, not saved: %s", dup.id, job.get("post_url"))
            return False
        res = s.execute(insert(Job).values(**job).on_conflict_do_nothing())
        if not res.rowcount:
            return False
        enqueue(s, "match_job", {"job_id": job["id"]}, dedupe_key=f"match_job:{job['id']}")
        return True


def ingest_raw(raw: dict, max_age_days: float) -> bool:
    if job_exists(raw["post_url"]):
        return False
    job = build_job(raw, max_age_days)
    if not job:
        return False
    saved = save_job(job)
    if saved:
        log.info("new job: %s at %s (%s)", job["title"], job["company"], job["source"])
    return saved
