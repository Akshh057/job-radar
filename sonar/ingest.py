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

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert

from sonar import ai, career, quality
from sonar.markets import (
    ALL_CITIES, CITY_ALIASES, EUROPE_RE, FOREIGN_COUNTRY_RE, INDIA_RE, INDIAN_CITIES, US_RE, canonical_city,
    detect_market, extract_cities,
)
from sonar.scam import scam_reasons
from sonar.db import session_scope
from sonar.models import Job, Match, SeenPost
from sonar.queue import enqueue
from sonar.settings import get_settings

import extractor as heuristics  # v1 regex extractor, kept as the no-AI fallback

log = logging.getLogger("sonar.ingest")


def job_id_for(post_url: str) -> str:
    clean = post_url.strip().lower()
    clean = re.sub(r"([?&])(?:utm_[a-z]+|ref|trk|trackingId|originalSubdomain)=[^&]*", "", clean)
    clean = re.sub(r"[?&]$", "", clean)
    return hashlib.sha256(clean.encode()).hexdigest()[:16]


def job_exists(post_url: str) -> bool:
    with session_scope() as s:
        return s.scalar(select(Job.id).where(Job.id == job_id_for(post_url))) is not None


def post_seen(post_url: str) -> bool:
    """A social post we have already found, whether or not it was a job."""
    with session_scope() as s:
        return job_exists(post_url) or s.scalar(select(SeenPost.id).where(SeenPost.id == job_id_for(post_url))) is not None


def existing_job_urls(urls: list[str]) -> set[str]:
    """Batch version of job_exists: one query instead of N transactions."""
    if not urls:
        return set()
    by_id = {job_id_for(u): u for u in urls}
    with session_scope() as s:
        found = set(s.scalars(select(Job.id).where(Job.id.in_(by_id))))
    return {u for jid, u in by_id.items() if jid in found}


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
        # A top-level comment in "Ask HN: Who is hiring?" is an opening by the thread's own rules, and
        # reads "Acme | Backend Engineer | Remote | $150k" with no "we're hiring" in it; the keyword
        # filter dropped every one of them.
        if raw.get("source") != "hn" and "_fields" not in raw and (heuristics.is_rant_or_discussion(text) or not heuristics.is_hiring_post(text)):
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
    if listed and (raw.get("structured") or raw.get("entry", True) is False):
        return _listed_fallback(base, raw)  # structured feeds and experienced board roles skip AI; quota stays for posts
    try:
        fields = raw["_fields"] if "_fields" in raw else ai.extract_job(text, base["poster_name"], base["poster_title"], url)
    except Exception as e:  # AI outage must not stop ingestion
        log.warning("AI extraction failed for %s: %s", url, e)

    if fields is not None:
        if not fields.is_job_opening:
            return None
        if fields.scam_signals:
            log.info("dropped as scam (%s): %s", "; ".join(fields.scam_signals), url)
            return None
        return {**base, **ai_fields(fields, text, base["poster_name"], url, raw, listed)}

    if listed:
        return _listed_fallback(base, raw)

    # Heuristic fallback (v1 extractor) for social posts while the AI is out of quota; the
    # reextract task reads them again with the AI later. HN comments come pre-parsed.
    parsed = heuristics.parse_job_post(
        raw_text=text, post_url=url, poster_name=base["poster_name"],
        poster_headline=base["poster_title"], max_age_days=max_age_days,
    ) if base["source"] in ("linkedin", "x", "bluesky") else raw.get("parsed")
    if not parsed:
        return None
    location = parsed.get("location", "")
    cities = extract_cities(location)
    remote = "remote" in location.lower()
    level = parsed.get("experience_level", "").lower()
    market = detect_market(location, cities, remote) if (location or cities) else \
        _unplaced_market(base["source"], text, remote, parsed.get("market", "india"))
    title_clean = clean_title(parsed["title"], parsed.get("company", "") or "", guess_role(parsed["title"]) or "")
    role_cat = guess_role(parsed["title"]) or guess_role(text[:600]) or "other"
    skill_list = [t.lower() for t in parsed.get("tags", [])]
    return {
        **base,
        "title": title_clean,
        "company": parsed["company"][:200],
        # The v1 extractor knows nothing about roles. Guess from the title, then the post's opening;
        # "other" (never a role a student picks) is better than a wrong label. Gemini retries later.
        "role_category": role_cat,
        "job_type": "internship" if "intern" in (parsed["title"] + text[:400]).lower() else "full_time",
        "level": "intern" if "intern" in level else ("fresher" if "fresher" in level or "0-" in level else ""),
        "cities": cities,
        "remote": remote,
        "location": location,
        "market": market,
        "skills": skill_list,
        "work_profile": career.analyze_job_text(
            title=title_clean, summary=parsed.get("summary", ""), raw_text=text,
            company=parsed["company"][:200], skills=skill_list, role_category=role_cat,
        ),
        "tags": skill_list,
        "salary_range": parsed.get("salary_range", ""),
        "summary": parsed.get("summary", ""),
        "direct_email": parsed.get("direct_email", ""),
        "apply_type": parsed.get("apply_type", "dm") if parsed.get("apply_type") in ("email", "dm") else "link",
        "apply_contact": parsed.get("apply_contact", ""),
        "poster_name": base["poster_name"] or parsed.get("poster_name", ""),
        "ai_extracted": False,
    }


_ROLE_WORDS = [
    ("hr", r"\b(hr|human resources?|talent acquisition|recruit(er|ers|ment|ing)?|people ops)\b|hrintern|hrexecutive"),
    ("sales", r"\b(sales|business ?development|bde|bdm|account executive|inside sales|pre-?sales)\b|businessdevelopment"),
    ("finance", r"\b(finance|financial|accounting|accountant|audit|auditor|tax|treasury|investment banking)\b"),
    ("marketing", r"\b(marketing|brand|seo|social media|performance marketing)\b|digitalmarketing"),
    ("operations", r"\b(operations|supply ?chain|logistics|procurement)\b|supplychain"),
    ("content", r"\b(content|writer|editor|copywriter|copy ?writing)\b"),
    ("consulting", r"\b(consultant|consulting|strategy)\b"),
    ("design", r"\b(ui|ux|ui/ux|product designer|graphic designer|designer|visual design)\b"),
    ("product", r"\b(product manager|product management|apm|product analyst)\b"),
    ("data", r"\b(data|analyst|analytics|machine learning|business intelligence|bi)\b"),
    ("software", r"\b(software|developer|sde|backend|back-end|frontend|front-end|full ?stack|devops|qa|"
                 r"programmer|web developer|android|ios|engineer|engineering|java|python)\b"),
    ("growth", r"\bgrowth\b"),
]


def guess_role(text: str) -> str:
    """Role category from a title (or any short text) by keywords; '' if nothing fits."""
    low = (text or "").lower()
    return next((r for r, rx in _ROLE_WORDS if re.search(rx, low)), "")


_SENIOR_TITLE = re.compile(r"\b(senior|sr\.?|staff|principal|lead|head|director|manager|vp|vice president|architect|"
                           r"(engineer|developer|sde)[- ]?(ii|iii|iv|2|3|4))\b", re.I)
_ENTRY_TITLE = re.compile(r"\b(trainee|graduate|fresher|new grad|entry[- ]level|junior|jr\.?|apprentice|campus|"
                          r"early career|(sde|engineer)[- ]?(i|1))\b", re.I)
_VERY_SENIOR = re.compile(r"\b(staff|principal|director|head|vp|vice president|architect)\b", re.I)
_SENIOR_ONLY = re.compile(r"\b(senior|sr\.?|lead|manager)\b", re.I)
_YEARS = re.compile(r"(\d{1,2})\s*(?:\+|plus)?\s*(?:-|to|–)?\s*(?:\d{1,2}\s*)?\+?\s*(?:years?|yrs?)\b", re.I)


def years_asked(text: str) -> Optional[int]:
    """Smallest 'N years' a description asks for (e.g. '3-5 years of experience' -> 3), ignoring
    numbers that clearly aren't experience (company age, 'years old')."""
    found = []
    for m in _YEARS.finditer(text or ""):
        tail = (text[m.end():m.end() + 30]).lower()
        if "old" in tail or "in business" in tail or "history" in tail:
            continue
        n = int(m.group(1))
        if 0 < n <= 25:
            found.append(n)
    return min(found) if found else None


def _level_from(title: str, text: str) -> tuple[str, Optional[int]]:
    low = title.lower()
    years = years_asked(text)
    if "intern" in low:
        return "intern", None
    if _SENIOR_TITLE.search(title) or (years is not None and years >= 2):
        if years is None:  # no number in the text: a typical bar for the title, so a 2-year person isn't sent a VP role
            years = 8 if _VERY_SENIOR.search(title) else 4 if _SENIOR_ONLY.search(title) else 2
        return "experienced", years
    if _ENTRY_TITLE.search(title) or years == 0:
        return "fresher", years
    return "", years  # unclear: matching treats it as open, years decide if given


def _when(v) -> Optional[datetime]:
    if not v or isinstance(v, datetime):
        return v or None
    try:
        return datetime.fromisoformat(str(v))
    except ValueError:
        return None


def _listed_fallback(base: dict, raw: dict) -> dict:
    """No AI: a career-board or structured feed posting already has clean fields."""
    title = raw.get("title", "")
    low = title.lower()
    inferred_level, inferred_years = _level_from(title, raw.get("raw_text", ""))
    level = raw.get("level") or inferred_level
    min_years = raw["min_years"] if raw.get("min_years") is not None else inferred_years
    role = guess_role(low) or guess_role(raw.get("summary", "")) or "other"
    location = raw.get("location", "")
    cities = extract_cities(location)
    remote = bool(raw.get("remote") or "remote" in location.lower())
    market = detect_market(location, cities, remote)
    if raw.get("whole_board") and market == "global" and not remote:
        market = "other"  # an office somewhere we have no page for, not a job open to the world
    skills = [str(s).strip().lower()[:40] for s in (raw.get("skills") or []) if str(s).strip()][:8]
    job_type = raw.get("job_type") or ("internship" if "intern" in low else "full_time")
    summary = (raw.get("summary") or f"{title} at {raw.get('company', '')}, {location}.").strip()[:500]
    return {
        **base,
        "title": title[:300],
        "company": raw.get("company", "")[:200],
        "role_category": role,
        "job_type": job_type,
        "level": level,
        "min_years": min_years,
        "cities": cities,
        "remote": remote,
        "open_to": raw.get("open_to") or [],
        "open_until": _when(raw.get("open_until")),
        "location": location[:200],
        "market": market,
        "skills": skills,
        "work_profile": career.analyze_job_text(
            title=title[:300], summary=summary, raw_text=raw.get("raw_text", ""),
            company=raw.get("company", "")[:200], skills=skills, role_category=role,
        ),
        "tags": skills[:6],
        "salary_range": (raw.get("salary_range") or "")[:100],
        "summary": summary,
        "company_logo": raw.get("company_logo") or "",
        "direct_email": "",
        "apply_type": "link",
        "apply_contact": base["post_url"],
        "ai_extracted": False,
    }


# Systems that host employers' own career pages (sonar.sources.boards), not posts anyone can write.
CAREER_PAGES = {"greenhouse", "lever", "ashby", "smartrecruiters", "workable", "recruitee", "oracle", "breezy"}


def build_job(raw: dict, max_age_days: float) -> Optional[dict]:
    """Turn a raw post into a job row, or None if it isn't a real, safe opening."""
    job = _build_job(raw, max_age_days)
    if job is None:
        return None
    reasons = scam_reasons(job["raw_text"], job.get("company", ""), job.get("direct_email", ""),
                           career_page=job.get("source") in CAREER_PAGES)
    if reasons:
        log.info("dropped as scam (%s): %s", "; ".join(reasons), job["post_url"])
        return None
    return job


DUPLICATE_WINDOW = timedelta(hours=48)
NEWS = timedelta(days=7)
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
    from sonar.services import logos

    logo_url = job.pop("company_logo", "") if "company_logo" in job else ""
    job = quality.for_dict(job)
    job = {**job, "dedupe_key": job.get("dedupe_key") or dedupe_key(job.get("company", ""), job.get("title", ""))}
    with session_scope() as s:
        dup = find_duplicate(s, job)
        if dup is not None:
            if job.get("direct_email") and not dup.direct_email:
                dup.direct_email = job["direct_email"]
                dup.apply_type, dup.apply_contact = "email", job["direct_email"]
            log.info("duplicate of %s, not saved: %s", dup.id, job.get("post_url"))
            return False
        res = s.execute(insert(Job).values(**job).on_conflict_do_nothing().returning(Job.id))
        if res.scalar() is None:  # already saved (rowcount would be -1 here, which is truthy)
            return False
        quality.mark_repeats(s, [job["group_key"]])
        if job.get("is_hidden") is False:
            logos.want(s, job.get("company", ""), logo_url)
        if job.get("source") in ("linkedin", "x") and job.get("company"):
            from sonar.services import actions

            actions.save_referrers_from_posts(
                s,
                job["company"],
                [{
                    "raw_text": job.get("raw_text", ""),
                    "poster_name": job.get("poster_name", ""),
                    "poster_headline": job.get("poster_title", ""),
                    "poster_url": job.get("poster_url", ""),
                    "post_url": job["post_url"],
                }],
                use_ai=False,
            )
        if job.get("open_until") and job.get("posted_at") and job["posted_at"] < datetime.now(timezone.utc) - NEWS:
            return True  # an older opening from a career page: on the lists, but not news to alert people about
        enqueue(s, "match_job", {"job_id": job["id"]}, dedupe_key=f"match_job:{job['id']}")
        st = get_settings()
        if st.google_indexing_sa_file or st.indexnow_key:
            enqueue(s, "index_job", {"job_id": job["id"]}, dedupe_key=f"index_job:{job['id']}")
        return True


READ_SOURCES = ("linkedin", "x", "bluesky")  # social posts, read by read_waiting
READ_TOGETHER = 5  # posts in one AI call
READ_CALLS = 8  # AI calls in one run, every four minutes
WAIT_DAYS = 3
# Wide on purpose: the AI decides, this only spares it posts with no word about a job.
_ABOUT_A_JOB = re.compile(
    r"hiring|vacanc|\bopenings?\b|\bopen (?:roles?|positions?)|looking (?:for|to hire)|recruit|walk-?in|\bintern(?:s|ship)?\b|"
    r"\burgent|\brequire(?:d|ment)|\bapply\b|\b(?:cv|resume|résumé)\b|join (?:us|our|the)|off-?campus|\bjob\b|\bjobs\b|\bctc\b|\blpa\b", re.I)


def park(raw: dict) -> bool:
    """Put a newly found post in line to be read. False if we had it, or it says nothing about a job."""
    url = raw["post_url"]
    ok = heuristics.is_post_fresh(url, get_settings().max_post_age_days) and bool(_ABOUT_A_JOB.search(raw.get("raw_text") or ""))
    at = raw.get("posted_at")
    raw = {k: v for k, v in raw.items() if not k.startswith("_")} | ({"posted_at": at.isoformat()} if isinstance(at, datetime) else {})
    with session_scope() as s:
        if s.scalar(select(Job.id).where(Job.id == job_id_for(url))):
            return False
        return s.execute(insert(SeenPost).values(id=job_id_for(url), source=raw.get("source", ""), waiting=ok, raw=raw if ok else None)
                         .on_conflict_do_nothing().returning(SeenPost.id)).scalar() is not None and ok


def _settle(row_id: str, raw: dict, again: bool = False) -> bool:
    """Save the post as a job if it is one. again: only the rules have read it, so the AI still should if they saw no job."""
    raw = dict(raw)
    if isinstance(raw.get("posted_at"), str):
        raw["posted_at"] = datetime.fromisoformat(raw["posted_at"])
    job = None if job_exists(raw["post_url"]) else build_job(raw, WAIT_DAYS)
    saved = bool(job) and save_job(job)
    if saved:
        log.info("new job: %s at %s (%s)", job["title"], job["company"], job["source"])
    with session_scope() as s:
        row = s.get(SeenPost, row_id)
        if row and (job or not again):
            row.waiting, row.raw = False, None
        elif row:
            row.tries = 1
    return saved


def read_waiting(calls: int = READ_CALLS) -> int:
    """Read the posts in line, LinkedIn's first: most of what ChatGPT opens and sends people to is a LinkedIn hiring
    post (31 Dec 2026: 162 of 184 pages). When the AI has no reads left the rules save what they can,
    and the rest wait up to three days for it. Returns jobs saved."""
    since = datetime.now(timezone.utc) - timedelta(days=WAIT_DAYS)
    with session_scope() as s:
        s.execute(update(SeenPost).where(SeenPost.waiting, SeenPost.seen_at < since).values(waiting=False, raw=None))
        rows = [(r.id, r.raw, r.tries) for r in s.scalars(
            select(SeenPost).where(SeenPost.waiting).order_by(SeenPost.source != "linkedin", SeenPost.seen_at.desc())
            .limit(calls * READ_TOGETHER if get_settings().ai_enabled else 200))]
    saved = 0
    while rows and get_settings().ai_enabled:
        batch = rows[:READ_TOGETHER]
        try:
            got = ai.extract_jobs([raw for _, raw, _ in batch])
        except Exception as e:
            log.warning("AI reading stopped, %d posts keep waiting: %s", len(rows), e)
            break
        rows = rows[READ_TOGETHER:]
        for i, (row_id, raw, tries) in enumerate(batch):
            if i in got:
                saved += _settle(row_id, {**raw, "_fields": got[i]})
            elif tries >= 3:
                saved += _settle(row_id, {**raw, "_fields": None})
            else:
                with session_scope() as s:
                    s.execute(update(SeenPost).where(SeenPost.id == row_id).values(tries=tries + 2))
    for row_id, raw, tries in rows:  # no AI: the rules, once
        if tries == 0:
            saved += _settle(row_id, {**raw, "_fields": None}, again=get_settings().ai_enabled)
    return saved


def ingest_raw(raw: dict, max_age_days: float) -> bool:
    if job_exists(raw["post_url"]):
        return False
    job = build_job(raw, max_age_days)
    if not job:
        return False
    saved = save_job(job)
    if saved:
        if raw.get("source") == "yc" and job.get("company") and (raw.get("yc_batch") or raw.get("company_one_liner")):
            from sonar.services import company_intel

            with session_scope() as s:
                company_intel.record_yc_brief(
                    s,
                    job["company"],
                    raw.get("yc_batch", ""),
                    raw.get("company_one_liner", ""),
                    job["post_url"],
                    skills=job.get("skills") or [],
                )
        log.info("new job: %s at %s (%s)", job["title"], job["company"], job["source"])
    return saved


# Only strips filler that ends in punctuation, the end, or "at/for <company>", so
# "Hiring Manager Associate" keeps its title.
_HIRING_FILLER = re.compile(
    r"^\s*(?:urgent(?:ly)?\s+|now\s+|we['’]?re\s+|we\s+are\s+)?"
    r"(?:hiring\b(?:\s+(?:alert|now|update|openings?)\b)?|(?:jobs?|careers?)\s+(?:alert|update|openings?|opportunit(?:y|ies))\b)"
    r"(?=\s*(?:[!:|–—\-]|$|(?:at|for|in)\b))(?:\s+(?:at|for|in)\b)?\s*[!:|–—\-]*\s*", re.I)
_VAGUE_TITLE = re.compile(r"^\s*(?:multiple|various|many|several)\s+(?:job\s+)?(?:openings?|roles?|positions?|vacanc(?:y|ies))\b"
                          r"(?!\s*\()", re.I)
_TITLE_ROLE_WORDS = {
    "software": "Software", "data": "Data", "product": "Product", "design": "Design", "marketing": "Marketing",
    "growth": "Growth", "sales": "Sales", "business": "Business", "operations": "Operations", "finance": "Finance",
    "consulting": "Consulting", "hr": "HR", "content": "Content",
}


def clean_title(title: str, company: str = "", role_category: str = "") -> str:
    """'Hiring Alert!' or 'HIRING: Thermax' are not job titles. Drop the filler and the company's
    own name; if nothing is left, name the role from its category ('Software role')."""
    t = (title or "").strip()
    # "TCS is hiring Software Engineer" -> "Software Engineer"
    m = re.match(r"^.{1,60}?\s+(?:is|are)\s+(?:now\s+)?hiring\s+(?:for\s+)?(?:an?\s+)?(.+)$", t, re.I)
    if m:
        t = re.sub(r"\s+(?:company|team)$", "", m.group(1), flags=re.I)
    if _VAGUE_TITLE.match(t):
        t = ""
    for _ in range(3):
        stripped = _HIRING_FILLER.sub("", t, count=1).strip()
        if stripped == t:
            break
        t = stripped
    key = ai.normalise_company(company)
    parts = [p.strip(" !.:-") for p in re.split(r"\s*[|–—]\s*", t)]
    parts = [p for p in parts if p and (not key or ai.normalise_company(p) != key)]
    t = " – ".join(parts).strip(" !.:-")
    if len(t) >= 3:
        return t[:300]
    word = _TITLE_ROLE_WORDS.get(role_category, "")
    return f"{word} role" if word else "Open role"


# Sources whose posts come from everywhere. LinkedIn and X posts without a place stay "india"
# (nearly all of them are); a Bluesky or Hacker News post without one is not Indian by default.
_WORLD_SOURCES = ("bluesky", "hn")


def _unplaced_market(source: str, text: str, remote: bool, default: str) -> str:
    """The market of a post whose location field is empty: read the post's own words.
    India, US or Europe when the post names a place there; "global" for a remote role;
    "other" when nothing says where it is, so it is never shown as Indian or worldwide."""
    if source not in _WORLD_SOURCES:
        return default
    head = (text or "")[:2000]
    if INDIA_RE.search(head):
        return "india"
    if US_RE.search(head):
        return "us"
    if EUROPE_RE.search(head):
        return "europe"
    if FOREIGN_COUNTRY_RE.search(head):
        return "other"
    return "global" if remote else "other"


def ai_fields(fields, text: str, poster_name: str, url: str, raw: dict, listed: bool) -> dict:
    """Job columns from a Gemini extraction (everything except the post's identity fields)."""
    cities = [canonical_city(c) for c in fields.cities][:6]
    # Career-board postings are applied to through the board; any email in the
    # description is usually an accommodations or privacy address, never an inbox
    # for applications.
    email = "" if listed else (fields.apply_email or heuristics.extract_direct_email(text))
    company = (raw.get("company") if listed else fields.company or poster_name)[:200]
    location = ", ".join(cities) or (raw.get("location", "") if listed else "") or ("Remote" if fields.remote else "")
    market = detect_market(location or raw.get("location", ""), cities, fields.remote) if (cities or location) else \
        _unplaced_market(raw.get("source", ""), text, fields.remote, "india")
    final_title = raw["title"][:300] if listed else clean_title(fields.title, company, fields.role_category)
    skill_list = [s.lower() for s in fields.skills][:8]
    return {
        "title": final_title,
        "company": company,
        "role_category": fields.role_category,
        "job_type": "" if fields.job_type == "unknown" else fields.job_type,
        "level": "" if fields.level == "unknown" else fields.level,
        "min_years": fields.min_years,
        "cities": cities,
        "remote": fields.remote,
        "location": location[:200],
        "market": market,
        "skills": skill_list,
        "work_profile": career.merge_ai_job(
            fields, title=final_title, summary=fields.summary, raw_text=text,
            company=company, skills=skill_list, role_category=fields.role_category,
        ),
        "tags": skill_list[:6],
        "stipend_min": fields.stipend_min_inr_month,
        "stipend_max": fields.stipend_max_inr_month,
        "salary_range": fields.pay_text[:100],
        "summary": fields.summary,
        "direct_email": email,
        "apply_type": "email" if email else ("link" if fields.apply_link or listed else "dm"),
        "apply_contact": email or fields.apply_link or (url if listed else ""),
        "ai_extracted": True,
    }


REEXTRACT_BATCH = 15  # Gemini calls per run; the free tier allows a few hundred a day


def reextract_recent(limit: int = REEXTRACT_BATCH, days: float = 3) -> int:
    """Posts saved without Gemini (it was down or out of quota) get read again, so their title,
    company and role come from the post rather than the fallback rules. Returns jobs fixed."""
    if not get_settings().ai_enabled:
        return 0
    since = datetime.now(timezone.utc) - timedelta(days=days)
    with session_scope() as s:
        ids = s.scalars(select(Job.id).where(Job.ai_extracted.is_(False), Job.is_hidden.is_(True),
                                             Job.posted_at >= since)
                        .order_by(Job.posted_at.desc()).limit(limit)).all()
    fixed, read = 0, {}
    for n in range(0, len(ids), READ_TOGETHER):
        part = ids[n:n + READ_TOGETHER]
        with session_scope() as s:
            posts = [{"raw_text": j.raw_text, "poster_name": j.poster_name, "poster_headline": j.poster_title, "post_url": j.post_url}
                     for j in (s.get(Job, i) for i in part)]
        try:
            read |= {part[i]: f for i, f in ai.extract_jobs(posts).items()}
        except Exception as e:
            log.warning("re-extract stopped this run: %s", e)
            break  # usually quota; try again next run
    for jid, fields in read.items():
        with session_scope() as s:
            job = s.get(Job, jid)
            if not fields.is_job_opening or fields.scam_signals:
                s.delete(job)  # matches go with it (ON DELETE CASCADE)
                continue
            new = ai_fields(fields, job.raw_text, job.poster_name, job.post_url, {}, False)
            if scam_reasons(job.raw_text, new["company"], new["direct_email"]):
                s.delete(job)
                continue
            for k, v in new.items():
                setattr(job, k, v)
            quality.apply(job)
            s.flush()
            quality.mark_repeats(s, [job.group_key])
            # Match again with the corrected fields; open matches made from the old guess go.
            s.execute(delete(Match).where(Match.job_id == jid, Match.status.in_(["new", "notified"])))
            enqueue(s, "match_job", {"job_id": jid}, dedupe_key=f"match_job:{jid}")
            fixed += 1
    return fixed
