"""Post fresh remote jobs to HiringSonar's own Bluesky and X accounts, for job seekers outside India.

The Telegram channels (sonar.channels.broadcast) only carry jobs people in India can take.
These accounts carry the rest: US tech jobs at companies that sponsor H-1B (office or remote) first,
because they show something other job accounts don't, then remote jobs open worldwide, in the US or
in Europe, hidden ones (found in LinkedIn / X posts, not on job boards) before the rest.

One job per account per run, a run every hour. Each account is off until its keys are set:
  Bluesky  SOCIAL_BSKY_HANDLE + SOCIAL_BSKY_APP_PASSWORD (a brand account, not the reader in
           sonar.sources.bluesky, which may be someone's personal account)
  X        SOCIAL_X_API_KEY, SOCIAL_X_API_SECRET, SOCIAL_X_ACCESS_TOKEN, SOCIAL_X_ACCESS_SECRET.
           X charges per post (about $0.20 with a link in 2026), so SOCIAL_X_PER_DAY caps it; 0 = off.
A job goes to each account at most once (Job.posted_channels gets "bsky" / "x").
Links carry utm tags, so PostHog shows the visits and sign-ups each account brings.
The post says only what the public job page says: never the poster or their contact.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import quote

import httpx
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from sonar import h1b, quality
from sonar.channels.broadcast import _slug, clean_title, experience
from sonar.ingest import guess_role
from sonar.models import Job
from sonar.settings import get_settings

log = logging.getLogger("sonar.social")
MAX_AGE = timedelta(hours=12)
PDS = "https://bsky.social/xrpc"
X_POSTS = "https://api.x.com/2/tweets"
FOREIGN_MARKETS = ("us", "europe", "global")
_TAGS = {"software": "SoftwareJobs", "data": "DataJobs", "product": "ProductJobs", "design": "DesignJobs",
         "marketing": "MarketingJobs", "sales": "SalesJobs", "operations": "OpsJobs", "finance": "FinanceJobs",
         "content": "WritingJobs", "growth": "GrowthJobs"}


# ---------------------------------------------------------------- which jobs

def sponsor(job: Job) -> bool:
    """A US tech job whose posting offers sponsorship, or whose company had H-1Bs approved last year
    (3 or more: one petition is thin proof) and whose posting doesn't refuse."""
    return bool(job.market == "us" and job.rank == quality.CORE and (job.visa == "yes" or (job.visa != "no" and (job.h1b or 0) >= 3)))


def wanted(job: Job) -> bool:
    """A US job at a sponsor, or a remote job open worldwide, in the US or in Europe (India jobs are "india")."""
    # Only clear professional roles: the account is the brand, so no "DJ / Host" or one-word titles.
    # A post the AI hasn't read yet (out of quota) has guessed fields: "Remote / Flexible" for an office
    # job, the poster as the company. It waits for the re-extract; board listings have real fields.
    title = clean_title(job.title)
    return bool((job.remote or sponsor(job)) and job.market in FOREIGN_MARKETS and job.role_category in _TAGS
                and (job.ai_extracted or not job.is_hidden)
                and len(title.split()) >= 2 and guess_role(title)  # the title itself names a role
                and "|" not in job.company  # "Nearskill | AI & Tech ..." is a poster's headline, not a company
                and not re.search(r"@|\.bsky\.|\.social$", job.company))  # a handle like onlyhiring.bsky.social


def candidates(s: Session, key: str, limit: int) -> list[Job]:
    since = datetime.now(timezone.utc) - MAX_AGE
    at_sponsor = and_(Job.market == "us", Job.rank == quality.CORE, Job.visa != "no", or_(Job.visa == "yes", Job.h1b >= 3))
    rows = s.scalars(select(Job).where(~Job.posted_channels.contains([key]), Job.posted_at >= since, Job.rank > 0,
                                       or_(Job.remote.is_(True), at_sponsor), Job.market.in_(FOREIGN_MARKETS), Job.is_repeat.is_(False),
                                       Job.company != "", Job.title != "")
                     .order_by(case((at_sponsor, 0), else_=1), Job.is_hidden.desc(), Job.posted_at.desc()).limit(300)).all()
    # Not the same employer twice in a row: one that posts 40 jobs in a morning would be the whole account.
    recent = set(s.scalars(select(Job.company).where(Job.posted_channels.contains([key]), Job.posted_at >= since - MAX_AGE)))
    rows = sorted(rows, key=lambda j: j.company in recent)
    out = []
    for job in rows:
        if wanted(job):
            out.append(job)
            if len(out) >= limit:
                break
    return out


# ---------------------------------------------------------------- the post

def job_url(job: Job, source: str) -> str:
    return (f"{get_settings().base_url}/jobs/{job.id}/{_slug(f'{job.title} {job.company}')}"
            f"?utm_source={source}&utm_medium=social&utm_campaign={'h1b' if sponsor(job) else 'remote'}")


def _where(job: Job) -> str:
    loc = re.sub(r"\s*,\s*,+\s*", ", ", (job.location or "").strip(" ,"))[:60]
    if not loc:
        return "Remote" if job.remote else "US"
    if not job.remote:
        return loc
    return loc if "remote" in loc.lower() else f"Remote · {loc}"


def tags(job: Job) -> list[str]:
    out = (["H1B"] if sponsor(job) else []) + (["RemoteJobs"] if job.remote else [])
    if job.role_category in _TAGS:
        out.append(_TAGS[job.role_category])
    if experience(job) in ("Internship", "Freshers"):
        out.append("EntryLevel")
    return out


def text(job: Job) -> str:
    """The post without its link (both networks add the link their own way). Under 280 characters."""
    title = clean_title(job.title)[:90]
    lines = [f"{title} at {job.company[:50]}", f"📍 {_where(job)}"]
    if job.salary_range:
        lines.append(f"💰 {job.salary_range[:40]}")
    if sponsor(job):
        lines.append("🛂 The posting offers visa sponsorship" if job.visa == "yes"
                     else f"🛂 {job.h1b:,} H-1B petitions approved in {h1b.YEAR} (USCIS)")
    if job.is_hidden:
        lines.append("Found in a hiring post, not on job boards.")
    lines.append(" ".join(f"#{t}" for t in tags(job)))
    while len("\n".join(lines)) > 280 and len(lines) > 3:  # Bluesky refuses more than 300; keep title, place and tags
        lines.pop(2)
    return "\n".join(lines)


# ---------------------------------------------------------------- Bluesky

def bsky_enabled() -> bool:
    st = get_settings()
    return bool(st.social_bsky_handle and st.social_bsky_app_password)


def _facets(body: str) -> list[dict]:
    """Bluesky needs byte offsets for links and hashtags, or they show as plain text."""
    out = []
    for m in re.finditer(r"https?://\S+", body):
        a, b = len(body[:m.start()].encode()), len(body[:m.end()].encode())
        out.append({"index": {"byteStart": a, "byteEnd": b},
                    "features": [{"$type": "app.bsky.richtext.facet#link", "uri": m.group(0)}]})
    for m in re.finditer(r"(?<!\w)#([A-Za-z][A-Za-z0-9]{1,60})", body):
        a, b = len(body[:m.start()].encode()), len(body[:m.end()].encode())
        out.append({"index": {"byteStart": a, "byteEnd": b},
                    "features": [{"$type": "app.bsky.richtext.facet#tag", "tag": m.group(1)}]})
    return out


def bsky_record(job: Job) -> dict:
    url = job_url(job, "bluesky")
    body = text(job)
    return {
        "$type": "app.bsky.feed.post",
        "text": body,
        "facets": _facets(body),
        "langs": ["en"],
        "createdAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "embed": {"$type": "app.bsky.embed.external",
                  "external": {"uri": url, "title": f"{clean_title(job.title)[:90]} at {job.company[:50]}",
                               "description": f"{_where(job)} · on HiringSonar"}},
    }


def post_bsky(client: httpx.Client, records: list[dict]) -> int:
    st = get_settings()
    r = client.post(f"{PDS}/com.atproto.server.createSession",
                    json={"identifier": st.social_bsky_handle, "password": st.social_bsky_app_password}, timeout=20)
    r.raise_for_status()
    sess = r.json()
    n = 0
    for rec in records:
        r = client.post(f"{PDS}/com.atproto.repo.createRecord", timeout=20,
                        headers={"Authorization": f"Bearer {sess['accessJwt']}"},
                        json={"repo": sess["did"], "collection": "app.bsky.feed.post", "record": rec})
        r.raise_for_status()
        n += 1
    return n


# ---------------------------------------------------------------- X (OAuth 1.0a user context)

def x_enabled() -> bool:
    st = get_settings()
    return bool(st.social_x_per_day > 0 and st.social_x_api_key and st.social_x_api_secret
                and st.social_x_access_token and st.social_x_access_secret)


def _pct(v: str) -> str:
    return quote(v, safe="~-._")


def x_auth_header(method: str, url: str, nonce: Optional[str] = None, ts: Optional[str] = None) -> str:
    """OAuth 1.0a HMAC-SHA1 header. A JSON body is not part of the signature."""
    st = get_settings()
    oauth = {"oauth_consumer_key": st.social_x_api_key, "oauth_nonce": nonce or secrets.token_hex(16),
             "oauth_signature_method": "HMAC-SHA1", "oauth_timestamp": ts or str(int(time.time())),
             "oauth_token": st.social_x_access_token, "oauth_version": "1.0"}
    params = "&".join(f"{_pct(k)}={_pct(v)}" for k, v in sorted(oauth.items()))
    base = "&".join([method.upper(), _pct(url), _pct(params)])
    key = f"{_pct(st.social_x_api_secret)}&{_pct(st.social_x_access_secret)}"
    oauth["oauth_signature"] = base64.b64encode(hmac.new(key.encode(), base.encode(), hashlib.sha1).digest()).decode()
    return "OAuth " + ", ".join(f'{_pct(k)}="{_pct(v)}"' for k, v in sorted(oauth.items()))


def x_text(job: Job) -> str:
    return f"{text(job)}\n{job_url(job, 'x')}"


def post_x(client: httpx.Client, bodies: list[str]) -> int:
    n = 0
    for body in bodies:
        r = client.post(X_POSTS, json={"text": body}, timeout=20,
                        headers={"Authorization": x_auth_header("POST", X_POSTS)})
        r.raise_for_status()
        n += 1
    return n


def _x_posted_today(s: Session) -> int:
    since = datetime.now(timezone.utc) - timedelta(hours=24)
    return s.scalar(select(func.count()).select_from(Job).where(
        Job.posted_channels.contains(["x"]), Job.posted_at >= since - MAX_AGE)) or 0


# ---------------------------------------------------------------- run

def post_fresh_jobs(s: Session) -> int:
    """One run (hourly): at most one job to each account that has its keys."""
    st = get_settings()
    sent = 0
    with httpx.Client() as client:
        if bsky_enabled():
            for job in candidates(s, "bsky", st.social_posts_per_run):
                try:
                    post_bsky(client, [bsky_record(job)])
                except Exception:
                    log.exception("bluesky post failed for %s", job.id)
                    break
                job.posted_channels = [*(job.posted_channels or []), "bsky"]
                sent += 1
        if x_enabled() and _x_posted_today(s) < st.social_x_per_day:
            for job in candidates(s, "x", 1):
                try:
                    post_x(client, [x_text(job)])
                except Exception:
                    log.exception("x post failed for %s", job.id)
                    break
                job.posted_channels = [*(job.posted_channels or []), "x"]
                sent += 1
    return sent
