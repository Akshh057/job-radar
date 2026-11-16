"""Turn a raw post from any source into a Job row, then queue matching.

Flow: cheap heuristic gates (fresh? a rant? hiring words at all?) run first so Claude
only reads posts that might be real openings. Claude then extracts structured fields;
without an API key the v1 regex extractor is used instead.
"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from sonar import ai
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


def build_job(raw: dict, max_age_days: float) -> Optional[dict]:
    """raw: {raw_text, post_url, poster_name, poster_headline, poster_url, source, posted_at?}"""
    text = raw.get("raw_text", "")
    url = raw["post_url"]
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
        "poster_type": heuristics.classify_poster_type(raw.get("poster_headline", ""), "", text),
    }

    fields = None
    try:
        fields = ai.extract_job(text, base["poster_name"], base["poster_title"], url)
    except Exception as e:  # AI outage must not stop ingestion
        log.warning("AI extraction failed for %s: %s", url, e)

    if fields is not None:
        if not fields.is_job_opening:
            return None
        cities = [canonical_city(c) for c in fields.cities][:6]
        email = fields.apply_email or heuristics.extract_direct_email(text)
        return {
            **base,
            "title": fields.title[:300],
            "company": fields.company[:200] or base["poster_name"],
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
            "apply_type": "email" if email else ("link" if fields.apply_link else "dm"),
            "apply_contact": email or fields.apply_link,
            "ai_extracted": True,
        }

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


def save_job(job: dict) -> bool:
    """Insert once; returns True if the row is new. New jobs get a matching task."""
    with session_scope() as s:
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
