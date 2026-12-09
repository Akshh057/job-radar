"""Find and verify a hiring manager / team lead email for link-only jobs.

Pipeline (cached ONCE per company + team in Postgres `hiring_managers` for 30 days):
  1. Resolve the company's own email domain (skipping ATS hosts like Greenhouse/Lever/Workday).
  2. Find a relevant team lead / hiring manager (Hunter Domain Search if configured, else
     public Google News RSS search for LinkedIn profiles).
  3. Generate standard corporate email patterns and verify deliverability via Hunter,
     an external SMTP verification API (`EMAIL_VERIFY_API_URL`), or direct MX + SMTP RCPT TO
     (with catch-all detection so we never return a blind guess as verified).
  4. Enforce a weekly anti-spam send cap (`MAX_SENDS_PER_MANAGER_WEEK`) per email address.
"""

from __future__ import annotations

import logging
import re
import secrets
import smtplib
import subprocess
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import quote_plus, urlparse

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonar import ai
from sonar.models import Application, HiringManager, Job
from sonar.settings import get_settings

log = logging.getLogger("sonar.manager_finder")

_ATS_HOSTS = {
    "greenhouse.io", "boards.greenhouse.io", "job-boards.greenhouse.io",
    "lever.co", "jobs.lever.co", "ashbyhq.com", "jobs.ashbyhq.com",
    "workday.com", "myworkdayjobs.com", "smartrecruiters.com", "jobs.smartrecruiters.com",
    "workable.com", "apply.workable.com", "bamboohr.com", "recruitee.com",
    "linkedin.com", "www.linkedin.com", "x.com", "twitter.com", "news.ycombinator.com",
    "ycombinator.com", "workatastartup.com", "remotive.com", "remoteok.com",
    "himalayas.app", "arbeitnow.com", "jobicy.com", "weworkremotely.com",
    "wellfound.com", "angel.co", "naukri.com", "internshala.com", "indeed.com",
    "glassdoor.com", "instahyre.com", "cutshort.io", "forms.gle", "docs.google.com",
    "notion.so", "notion.site", "airtable.com", "typeform.com", "tally.so",
    "bit.ly", "t.co", "lnkd.in", "tinyurl.com",
}

_TEAM_TITLES: dict[str, tuple[str, ...]] = {
    "software": ("Engineering Manager", "VP Engineering", "Head of Engineering", "CTO"),
    "data": ("Head of Data", "Data Engineering Manager", "Analytics Manager", "VP Data"),
    "product": ("Head of Product", "VP Product", "Director of Product", "Group Product Manager"),
    "design": ("Head of Design", "Design Manager", "VP Design"),
    "marketing": ("Head of Marketing", "VP Marketing", "Growth Lead"),
    "growth": ("Head of Growth", "Growth Lead", "VP Growth"),
    "sales": ("Head of Sales", "VP Sales", "Sales Director"),
    "finance": ("Head of Finance", "VP Finance", "Finance Manager"),
    "operations": ("Head of Operations", "VP Operations", "Operations Manager"),
    "hr": ("Head of Talent", "Head of People", "Talent Acquisition Lead"),
    "content": ("Head of Content", "Content Lead", "Editorial Lead"),
}

_HUNTER_DEPT: dict[str, str] = {
    "software": "it", "data": "it", "product": "management", "design": "design",
    "marketing": "marketing", "growth": "marketing", "sales": "sales",
    "finance": "finance", "operations": "operations", "hr": "hr",
}

_NAME_CLEAN = re.compile(r"[^a-zA-Z\s'-]")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _base_domain(host: str) -> str:
    host = (host or "").strip().lower().split(":", 1)[0]
    if host.startswith("www."):
        host = host[4:]
    if not host or "." not in host:
        return ""
    if host in _ATS_HOSTS or any(host.endswith("." + bad) for bad in _ATS_HOSTS):
        return ""
    # Strip common career subdomains (careers.stripe.com -> stripe.com).
    for prefix in ("careers.", "jobs.", "apply.", "hire.", "hiring.", "boards.", "talent."):
        if host.startswith(prefix) and host.count(".") >= 2:
            host = host[len(prefix):]
    return host


def resolve_company_domain(company: str, post_url: str = "", apply_contact: str = "") -> str:
    """Find the company's email domain from job links first, else Clearbit autocomplete."""
    for raw in (apply_contact, post_url):
        raw = (raw or "").strip()
        if "@" in raw and " " not in raw:
            dom = _base_domain(raw.split("@", 1)[1])
            if dom and dom not in ("gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "proton.me", "icloud.com"):
                return dom
        if raw.startswith(("http://", "https://")):
            dom = _base_domain(urlparse(raw).netloc)
            if dom:
                return dom
    clean = (company or "").strip()
    if len(clean) < 2:
        return ""
    try:
        r = httpx.get(
            "https://autocomplete.clearbit.com/v1/companies/suggest",
            params={"query": clean},
            timeout=4,
        )
        if r.status_code == 200:
            want = ai.normalise_company(clean)
            items = r.json() or []
            for item in items:
                dom = _base_domain(item.get("domain", ""))
                if dom and ai.normalise_company(item.get("name", "")) == want:
                    return dom
            for item in items:
                dom = _base_domain(item.get("domain", ""))
                if dom and (want in ai.normalise_company(item.get("name", "")) or want in dom.replace(".", "")):
                    return dom
    except Exception:
        log.debug("domain lookup failed for %s", clean, exc_info=True)
    return ""


def candidate_emails(full_name: str, domain: str) -> list[str]:
    """Standard corporate email patterns ordered most-common first."""
    dom = _base_domain(domain)
    if not dom:
        return []
    parts = [re.sub(r"[^a-z]", "", p.lower()) for p in _NAME_CLEAN.sub(" ", full_name or "").split()]
    parts = [p for p in parts if len(p) >= 2]
    if not parts:
        return []
    first = parts[0]
    if len(parts) == 1:
        return [f"{first}@{dom}"]
    last = parts[-1]
    out = [
        f"{first}@{dom}",
        f"{first}.{last}@{dom}",
        f"{first[0]}{last}@{dom}",
        f"{first}{last}@{dom}",
    ]
    return list(dict.fromkeys(out))


def _mx_hosts(domain: str) -> list[str]:
    """Resolve MX records using system `dig` (no extra Python dependencies)."""
    try:
        out = subprocess.check_output(
            ["dig", "+short", "MX", domain],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=4,
        )
    except Exception:
        return []
    records: list[tuple[int, str]] = []
    for line in out.splitlines():
        parts = line.strip().split()
        if len(parts) == 2 and parts[0].isdigit():
            host = parts[1].rstrip(".")
            if host:
                records.append((int(parts[0]), host))
    records.sort(key=lambda x: x[0])
    return [h for _, h in records][:3]


def _smtp_probe(email: str, mx_host: str, timeout: float = 5.0) -> str:
    """SMTP RCPT TO check with catch-all detection. Returns valid | catchall | invalid | unverified."""
    domain = email.split("@", 1)[1]
    bogus = f"hs-verify-{secrets.token_hex(6)}@{domain}"
    try:
        with smtplib.SMTP(mx_host, 25, timeout=timeout) as srv:
            srv.ehlo_or_helo_if_needed()
            srv.mail("verify@hiringsonar.com")
            code, _ = srv.rcpt(email)
            if code in (550, 551, 553, 554):
                return "invalid"
            if code not in (250, 251):
                return "unverified"
            # Catch-all test: if a random nonexistent address is also accepted, the server accepts anything.
            bcode, _ = srv.rcpt(bogus)
            if bcode in (250, 251):
                return "catchall"
            return "valid"
    except Exception:
        return "unverified"


def verify_email(email: str) -> tuple[str, str]:
    """Verify deliverability. Returns (status, source) where status is valid|catchall|invalid|unverified."""
    addr = (email or "").strip().lower()
    if not addr or "@" not in addr:
        return "invalid", "none"
    st = get_settings()

    if st.hunter_api_key:
        try:
            r = httpx.get(
                "https://api.hunter.io/v2/email-verifier",
                params={"email": addr, "api_key": st.hunter_api_key},
                timeout=8,
            )
            if r.status_code == 200:
                status = ((r.json().get("data") or {}).get("status") or "").lower()
                if status == "valid":
                    return "valid", "hunter"
                if status in ("accept_all", "webmail"):
                    return "catchall", "hunter"
                if status == "invalid":
                    return "invalid", "hunter"
                return "unverified", "hunter"
        except Exception:
            log.debug("hunter verify failed for %s", addr, exc_info=True)

    if st.email_verify_api_url:
        try:
            params = {"email": addr}
            if st.email_verify_api_key:
                params["api_key"] = st.email_verify_api_key
            r = httpx.get(st.email_verify_api_url, params=params, timeout=8)
            if r.status_code == 200:
                data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
                raw = str(data.get("status") or data.get("result") or "").lower()
                if raw in ("valid", "ok", "deliverable"):
                    return "valid", "verify_api"
                if raw in ("catch_all", "catchall", "accept_all", "risky"):
                    return "catchall", "verify_api"
                if raw in ("invalid", "undeliverable", "bounce"):
                    return "invalid", "verify_api"
                return "unverified", "verify_api"
        except Exception:
            log.debug("verify api failed for %s", addr, exc_info=True)

    if st.smtp_verify_enabled:
        domain = addr.split("@", 1)[1]
        for mx in _mx_hosts(domain):
            res = _smtp_probe(addr, mx)
            if res != "unverified":
                return res, "smtp"
        return "unverified", "smtp"

    return "unverified", "none"


def _hunter_find_person(domain: str, team_key: str) -> Optional[dict]:
    key = get_settings().hunter_api_key
    if not (key and domain):
        return None
    params: dict = {"domain": domain, "api_key": key, "limit": 10}
    if dept := _HUNTER_DEPT.get(team_key):
        params["department"] = dept
    try:
        r = httpx.get("https://api.hunter.io/v2/domain-search", params=params, timeout=8)
        if r.status_code != 200:
            return None
        emails = (r.json().get("data") or {}).get("emails") or []
        wanted_words = ("manager", "lead", "head", "vp", "director", "cto", "founder", "chief")
        emails.sort(
            key=lambda e: (
                any(w in (e.get("position") or "").lower() for w in wanted_words),
                (e.get("verification") or {}).get("status") == "valid",
                e.get("confidence") or 0,
            ),
            reverse=True,
        )
        for item in emails:
            addr = (item.get("value") or "").strip().lower()
            if not addr:
                continue
            name = " ".join(x for x in (item.get("first_name"), item.get("last_name")) if x).strip()
            vstat = ((item.get("verification") or {}).get("status") or "").lower()
            return {
                "name": name,
                "title": (item.get("position") or "")[:300],
                "linkedin_url": (item.get("linkedin") or "")[:500],
                "email": addr,
                "verify_status": "valid" if vstat == "valid" else "",
                "source": "hunter",
            }
    except Exception:
        log.debug("hunter domain-search failed for %s", domain, exc_info=True)
    return None


def _public_find_person(company: str, team_key: str) -> Optional[dict]:
    """Find a team lead's public name/title via Google News RSS (no login, no paid API)."""
    titles = _TEAM_TITLES.get(team_key, ("Engineering Manager", "Founder", "Hiring Manager"))
    q = f'site:linkedin.com/in "{company}" "{titles[0]}"'
    try:
        r = httpx.get(
            f"https://news.google.com/rss/search?q={quote_plus(q)}&hl=en-US&gl=US&ceid=US:en",
            timeout=6,
            headers={"User-Agent": "Mozilla/5.0"},
        )
        if r.status_code != 200:
            return None
        root = ET.fromstring(r.text)
        for item in root.findall(".//item")[:5]:
            raw_title = (item.findtext("title") or "").strip()
            # LinkedIn titles look like: "Rahul Sharma - Engineering Manager - Razorpay | LinkedIn"
            parts = [p.strip() for p in re.split(r"\s+[-–|]\s+", raw_title) if p.strip()]
            if len(parts) >= 2:
                name = parts[0]
                words = [w for w in re.sub(r"[^A-Za-z ]+", "", name).split() if len(w) > 1]
                if 2 <= len(words) <= 3:
                    return {
                        "name": " ".join(words),
                        "title": parts[1][:300],
                        "linkedin_url": (item.findtext("link") or "")[:500],
                        "email": "",
                        "verify_status": "",
                        "source": "public",
                    }
    except Exception:
        log.debug("public person search failed for %s", company, exc_info=True)
    return None


def manager_sends_this_week(s: Session, email: str) -> int:
    since = _now() - timedelta(days=7)
    return s.scalar(
        select(func.count()).select_from(Application).where(
            func.lower(Application.to_email) == (email or "").strip().lower(),
            Application.sent_at >= since,
            Application.gmail_message_id != "",
        )
    ) or 0


def manager_available(s: Session, email: str) -> bool:
    if not email:
        return False
    return manager_sends_this_week(s, email) < get_settings().max_sends_per_manager_week


_NON_PERSON_WORDS = {
    "team", "hiring", "careers", "career", "recruiting", "recruiter", "recruiters", "talent",
    "hr", "admin", "official", "staffing", "agency", "demo", "poster", "jobs", "job", "board",
    "support", "hello", "info", "contact", "company", "startup", "labs", "lab", "tech",
    "technologies", "technology", "software", "solutions", "systems", "ventures", "capital",
    "studio", "studios", "inc", "llc", "ltd", "pvt", "limited", "private", "india", "global",
    "hq", "group", "media", "digital", "network", "networks", "platform", "services", "ai",
}


def _person_from_job(job: Job) -> Optional[dict]:
    """Use the job's own poster/hiring-manager name (e.g. YC hiringManager or LinkedIn founder)
    before spending a Hunter or Google News search."""
    raw = (getattr(job, "poster_name", "") or "").strip()
    if not raw or "@" in raw or "http" in raw.lower():
        return None
    ckey = ai.normalise_company(getattr(job, "company", "") or "")
    if ckey and ai.normalise_company(raw) == ckey:
        return None
    cleaned = _NAME_CLEAN.sub(" ", raw)
    words = [w for w in cleaned.split() if len(w) >= 2 and w.isalpha()]
    if not (2 <= len(words) <= 3):
        return None
    if any(w.lower() in _NON_PERSON_WORDS for w in words):
        return None
    purl = (getattr(job, "poster_url", "") or "").strip()
    linkedin_url = purl[:500] if "linkedin.com/in/" in purl.lower() else ""
    return {
        "name": " ".join(words)[:200],
        "title": (getattr(job, "poster_title", "") or "").strip()[:300],
        "linkedin_url": linkedin_url,
        "email": "",
        "verify_status": "",
        "source": "job_poster",
    }


def _verify_person(person: Optional[dict], domain: str) -> tuple[str, str, str]:
    """Verify a candidate person's email on `domain`. Returns (email, verify_status, source)."""
    if not person:
        return "", "none", "none"
    if person.get("email"):
        addr = person["email"]
        if person.get("verify_status") == "valid":
            return addr, "valid", person.get("source") or "hunter"
        vstat, src = verify_email(addr)
        return (addr if vstat == "valid" else ""), vstat, src
    name = (person.get("name") or "").strip()
    if name and domain:
        for cand in candidate_emails(name, domain):
            st_res, src = verify_email(cand)
            if st_res == "valid":
                return cand, st_res, src
            if st_res == "catchall":
                # Catch-all domain accepts every probe: don't pretend a guess is verified.
                return "", "catchall", src
    return "", "none", "none"


def find_for_job(s: Session, job: Job, *, refresh_days: int = 30) -> Optional[HiringManager]:
    """Return a cached or freshly looked-up HiringManager for this job's (company, team)."""
    company = (job.company or "").strip()
    ckey = ai.normalise_company(company)
    if not ckey:
        return None
    tkey = (job.role_category or "software")[:40]
    poster_person = _person_from_job(job)
    cached = s.scalars(
        select(HiringManager).where(HiringManager.company_key == ckey, HiringManager.team_key == tkey)
    ).first()
    fresh = bool(cached and cached.checked_at and cached.checked_at >= _now() - timedelta(days=refresh_days))
    if fresh:
        # If cached already succeeded, or there is no new human poster name on this job to try, reuse cache.
        new_poster = bool(
            poster_person
            and cached.verify_status not in ("valid", "catchall")
            and poster_person["name"].lower() != (cached.name or "").strip().lower()
        )
        if not new_poster:
            return cached

    domain = (cached.domain if cached and cached.domain else "") or resolve_company_domain(
        company, job.post_url or "", job.apply_contact or ""
    )

    person: Optional[dict] = None
    email, vstat, source = "", "none", "none"

    # 1. Try the known hiring manager / founder from the job itself (e.g. YC hiringManager or founder post).
    if poster_person and domain:
        p_email, p_vstat, p_src = _verify_person(poster_person, domain)
        if p_vstat in ("valid", "catchall"):
            person, email, vstat, source = poster_person, p_email, p_vstat, f"job_poster:{p_src}" if p_src else "job_poster"

    # 2. Otherwise fall back to Hunter Domain Search -> public LinkedIn search.
    if vstat not in ("valid", "catchall"):
        fallback = (_hunter_find_person(domain, tkey) if domain else None) or _public_find_person(company, tkey)
        if fallback:
            f_email, f_vstat, f_src = _verify_person(fallback, domain)
            person, email, vstat, source = fallback, f_email, f_vstat, f_src
        elif poster_person:
            person = poster_person

    name = (person or {}).get("name", "")
    title = (person or {}).get("title", "")
    linkedin_url = (person or {}).get("linkedin_url", "")

    if cached:
        cached.company = company[:200]
        cached.domain = domain[:200]
        cached.name = name[:200]
        cached.title = title[:300]
        cached.linkedin_url = linkedin_url[:500]
        cached.email = email[:320] if vstat == "valid" else ""
        cached.verify_status = vstat
        cached.source = source[:40]
        cached.checked_at = _now()
        row = cached
    else:
        row = HiringManager(
            company_key=ckey, team_key=tkey, company=company[:200], domain=domain[:200],
            name=name[:200], title=title[:300], linkedin_url=linkedin_url[:500],
            email=email[:320] if vstat == "valid" else "",
            verify_status=vstat, source=source[:40], checked_at=_now(),
        )
        s.add(row)
    s.flush()
    return row


def enrich_recent_jobs(limit: int = 25) -> int:
    """Batch-enrich recent link-only jobs (called by CLI `python -m sonar enrich-managers`)."""
    from sonar.db import session_scope

    found = 0
    with session_scope() as s:
        jobs = s.scalars(
            select(Job)
            .where(Job.direct_email == "", Job.company != "", Job.posted_at >= _now() - timedelta(days=7))
            .order_by(Job.posted_at.desc())
            .limit(limit)
        ).all()
        for job in jobs:
            hm = find_for_job(s, job)
            if hm and hm.verify_status == "valid" and hm.email:
                found += 1
    return found
