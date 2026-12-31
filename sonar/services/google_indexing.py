"""Instant search-engine indexing for fresh job pages: Google Indexing API + IndexNow.

Google explicitly supports its Indexing API for JobPosting pages, letting fresh jobs appear
in Google for Jobs within minutes instead of waiting days for Googlebot.
IndexNow pushes new job URLs immediately to Bing, Yandex, DuckDuckGo, and ChatGPT Search.

Zero extra dependencies: signs the Google service-account RS256 JWT with `cryptography`
(already installed for token encryption) and posts with `httpx`.
"""

from __future__ import annotations

import base64
import json
import logging
import time
from pathlib import Path
from typing import Iterable, Optional
from urllib.parse import urlparse

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from sonar.settings import get_settings

log = logging.getLogger("sonar.indexing")

_TOKEN_URL = "https://oauth2.googleapis.com/token"
_INDEXING_URL = "https://indexing.googleapis.com/v3/urlNotifications:publish"
_INDEXNOW_URL = "https://api.indexnow.org/indexnow"
_SCOPE = "https://www.googleapis.com/auth/indexing"

_cached_token: tuple[str, float] = ("", 0.0)


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _load_sa() -> Optional[dict]:
    path = (get_settings().google_indexing_sa_file or "").strip()
    if not path:
        return None
    p = Path(path)
    if not p.is_file():
        log.warning("GOOGLE_INDEXING_SA_FILE not found: %s", path)
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        log.warning("Could not parse GOOGLE_INDEXING_SA_FILE", exc_info=True)
        return None


def _signed_jwt(sa: dict, now: Optional[int] = None) -> str:
    iat = int(now if now is not None else time.time())
    header = _b64u(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    claims = _b64u(json.dumps({
        "iss": sa["client_email"],
        "scope": _SCOPE,
        "aud": sa.get("token_uri") or _TOKEN_URL,
        "iat": iat,
        "exp": iat + 3600,
    }, separators=(",", ":")).encode())
    signing_input = f"{header}.{claims}".encode("ascii")
    key = serialization.load_pem_private_key(sa["private_key"].encode("utf-8"), password=None)
    sig = key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f"{header}.{claims}.{_b64u(sig)}"


def _access_token(sa: dict) -> str:
    global _cached_token
    tok, exp = _cached_token
    if tok and time.time() < exp - 60:
        return tok
    assertion = _signed_jwt(sa)
    r = httpx.post(
        sa.get("token_uri") or _TOKEN_URL,
        data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion},
        timeout=10,
    )
    r.raise_for_status()
    body = r.json()
    tok = body["access_token"]
    _cached_token = (tok, time.time() + int(body.get("expires_in", 3600)))
    return tok


def google_notify(url: str, action: str = "URL_UPDATED") -> bool:
    """Ping Google Indexing API for one job URL. Returns True on HTTP 200."""
    sa = _load_sa()
    if not sa:
        return False
    try:
        tok = _access_token(sa)
        r = httpx.post(
            _INDEXING_URL,
            json={"url": url, "type": action},
            headers={"Authorization": f"Bearer {tok}"},
            timeout=10,
        )
        if r.status_code == 200:
            return True
        log.warning("google indexing %s -> %s: %s", url, r.status_code, r.text[:200])
    except Exception:
        log.warning("google indexing failed for %s", url, exc_info=True)
    return False


def indexnow_notify(urls: Iterable[str]) -> bool:
    """Ping IndexNow (Bing, Yandex, DuckDuckGo, ChatGPT Search) with one or more URLs."""
    st = get_settings()
    key = (st.indexnow_key or "").strip()
    url_list = [u for u in urls if u]
    if not (key and url_list):
        return False
    base = st.base_url.rstrip("/")
    host = urlparse(base).netloc
    if not host or "localhost" in host:
        return False
    try:
        r = httpx.post(
            _INDEXNOW_URL,
            json={
                "host": host,
                "key": key,
                "keyLocation": f"{base}/{key}.txt",
                "urlList": url_list[:10000],
            },
            timeout=30,
        )
        if r.status_code in (200, 202):
            return True
        log.warning("indexnow -> %s: %s", r.status_code, r.text[:200])
    except Exception:
        log.warning("indexnow failed", exc_info=True)
    return False


PER_DAY = 200  # what Google takes from one site a day, unless it agrees to more
ABROAD_PER_DAY = 50  # of those, for posts from outside India, where most of our visitors aren't


def for_google(job) -> bool:
    """Which new jobs are worth one of the day's calls: people's hiring posts, which no other job site has.
    About 1,400 jobs a day come in, most of them copies of listings Google already knows."""
    from sonar import eligibility
    from sonar.web.ratelimit import hit

    if not _load_sa() or job.source not in eligibility._POSTS or not job.company or not (job.rank or 0) > 0 or job.is_repeat:
        return False
    if job.market != "india" and hit("google-indexing-abroad", ABROAD_PER_DAY, 86400):
        return False
    return not hit("google-indexing", PER_DAY, 86400)


def notify_job_url(url: str, google: bool = True) -> dict[str, bool]:
    """Notify every configured search engine about a freshly posted job URL."""
    return {
        "google": google and google_notify(url, "URL_UPDATED"),
        "indexnow": indexnow_notify([url]),
    }


def index_recent_jobs(limit: int = 100) -> dict[str, int]:
    """Submit the freshest public job URLs (called via `python -m sonar index-jobs`)."""
    from datetime import datetime, timedelta, timezone
    from sqlalchemy import select

    from sonar.db import session_scope
    from sonar.models import Job
    from sonar.web.deps import slugify

    base = get_settings().base_url.rstrip("/")
    since = datetime.now(timezone.utc) - timedelta(days=3)
    with session_scope() as s:
        rows = s.execute(
            select(Job.id, Job.title, Job.company)
            .where(Job.posted_at >= since)
            .order_by(Job.posted_at.desc())
            .limit(max(1, min(limit, 200)))
        ).all()
    urls = [f"{base}/jobs/{jid}/{slugify((title or '') + ' ' + (company or ''))}" for jid, title, company in rows]
    g_ok = sum(1 for u in urls if google_notify(u)) if _load_sa() else 0
    in_ok = len(urls) if indexnow_notify(urls) else 0
    return {"total": len(urls), "google": g_ok, "indexnow": in_ok}


def index_open_jobs(since=None, pause: float = 5) -> dict[str, int]:
    """Tell IndexNow (Bing, which ChatGPT also searches) about every open job, or those saved after `since`.
    The bulk loaders save without pinging anyone, so without this most jobs are never announced."""
    from sqlalchemy import select

    from sonar.db import session_scope
    from sonar.models import Job
    from sonar.web.deps import slugify
    from sonar.web.routes_public import _shown, _still_open

    base = get_settings().base_url.rstrip("/")
    with session_scope() as s:
        rows = s.execute(select(Job.id, Job.title, Job.company)
                         .where(_still_open(), *_shown(), *([Job.created_at >= since] if since else []))
                         .order_by(Job.posted_at.desc())).all()
    urls = [f"{base}/jobs/{i}/{slugify(t + ' ' + c)}" for i, t, c in rows]
    sent = 0
    for i in range(0, len(urls), 10_000):  # the most one call may hold
        if i:
            time.sleep(pause)
        if not indexnow_notify(urls[i:i + 10_000]):
            break  # told to slow down, or it is down: the crawlers still have the sitemap
        sent += len(urls[i:i + 10_000])
    return {"total": len(urls), "indexnow": sent}


def index_seo_pages() -> dict[str, int]:
    """Submit high-value US & Global SEO/GEO landing pages and blog guides to IndexNow."""
    from sonar import content
    from sonar.db import session_scope
    from sonar.markets import US_CITIES
    from sonar.web import routes_discover, routes_sponsors
    from sonar.web.deps import slugify

    base = get_settings().base_url.rstrip("/")
    paths = [
        "/", "/jobs", "/us-jobs", "/us-hidden-jobs", "/new-grad-jobs", "/visa-sponsorship-jobs",
        "/europe-jobs", "/remote-jobs", "/hidden-jobs", "/funded-startups",
        "/hiring", "/reports/us-new-grad-hiring", "/reports/us-new-grad-hiring.json",
        "/reports/fresher-hiring", "/reports/fresher-hiring.json",
        "/pricing", "/blog", "/llms.txt", "/agents.md",
    ]
    paths += [f"/new-grad-jobs/{slugify(c)}" for c in sorted(US_CITIES)]
    paths += [f"/reports/us-new-grad-hiring/{slugify(c)}" for c in sorted(US_CITIES)]
    paths += [f"/us-jobs/{r}" for r in ("software", "data", "product", "design", "marketing", "sales", "finance", "operations")]
    paths += [f"/blog/{p.slug}" for p in content.posts()]
    with session_scope() as s:
        paths += routes_sponsors.live_pages(s)
        paths += routes_discover.live_pages(s)
    urls = [f"{base}{p}" for p in dict.fromkeys(paths)]
    ok = len(urls) if indexnow_notify(urls) else 0
    return {"total": len(urls), "indexnow": ok}
