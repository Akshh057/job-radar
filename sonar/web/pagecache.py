"""Keeps a copy of the busy public pages for signed-out visitors.

Job lists, company pages, role pages and the hiring reports run several database queries
each and took 2 to 20 seconds on the small server. Every signed-out visitor sees the same
page, so one gzipped copy is kept on disk (not in memory: the server has little, and the
copies must survive the API restarting):

- for FRESH seconds the copy is served as is;
- after that, until STALE, the old copy is still served at once while one background
  request builds a new one, so no visitor waits for the database;
- when many visitors ask for the same page at once, only one of them builds it.

Signed-in visitors, pages with a flash message, searches and anything that isn't a 200
HTML page always go to the database.
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import logging
import os
import re
import secrets
import time

import httpx
from fastapi import Request
from starlette.responses import Response

FRESH = 300
JOB_FRESH = 1800
STALE = 6 * 3600
MAX_CONCURRENT_REFRESHES = 2
MAX_PENDING_REFRESHES = 20
def _default_dir() -> str:
    """PAGE_CACHE_DIR from the environment or .env. On a server where /tmp is held in memory,
    point it at a disk folder such as /var/cache/hiringsonar-pages."""
    try:
        from sonar.settings import get_settings

        return get_settings().page_cache_dir
    except Exception:
        return os.environ.get("PAGE_CACHE_DIR") or "/tmp/hiringsonar-pages"


DIR = _default_dir()
# At most this many stored pages (about 8 KB each, so roughly 320 MB). Above it the oldest go first. It has to hold
# every landing page (about 5,000) and six hours of crawlers' job pages, or the landing pages are thrown out.
MAX_FILES = 40_000
CLEAN_EVERY = 200  # writes between clean-ups

_PATHS = re.compile(
    r"^/(?:|jobs|us-jobs|europe-jobs|remote-jobs|remote-internships|hidden-jobs|us-hidden-jobs|new-grad-jobs|visa-sponsorship-jobs(?:/[\w-]+){0,2}|h1b-sponsors|off-campus-drives|blog|browse"
    r"|funded-startups|india-jobs(?:/[\w-]+)?|(?:us|europe)-jobs/[\w-]+|remote-jobs/[\w-]+(?:/[\w-]+)?"
    r"|jobs-in/[\w-]+(?:/[\w-]+)?|remote-jobs-in/[\w-]+(?:/[\w-]+)?"
    r"|fresher-jobs(?:/[\w-]+)?|internships/[\w-]+|hiring(?:/[^/]+)?|roles/[\w-]+"
    r"|reports/(?:fresher|us-new-grad)-hiring(?:/[\w-]+)?|tools/stipend-calculator)$"
)
# Job pages are kept only for crawlers: people's visits are counted on the page, so they always
# go to the database. Crawlers (AI search reads tens of thousands of these) get the stored copy,
# so a burst of crawling can't slow the server down or time out.
_JOB_PATH = re.compile(r"^/jobs/[0-9a-z]{6,40}(?:/(?!(?:tailor|go|contact)$)[\w-]+)?$")
BOT_UA = re.compile(
    r"bot|crawler|spider|slurp|mediapartners|facebookexternalhit|whatsapp|telegrambot|"
    r"linkedinbot|twitterbot|applebot|bingpreview|headless|lighthouse|uptime|monitor|pingdom|curl|wget|"
    r"chatgpt-user|perplexity-user|claude-user|mistralai-user|meta-externalagent|meta-webindexer|google-extended|"
    r"page-cache",
    re.I,
)


def is_bot(request: Request) -> bool:
    return bool(BOT_UA.search(request.headers.get("user-agent", "")))


# Filters with a small set of values; anything else (a search, junk) isn't kept.
_PARAMS = {"page", "field", "city", "type", "role", "market", "remote", "posted", "exp", "visa"}
# Campaign/attribution query params don't change the HTML (PostHog reads them in JS;
# same_origin_posts saves ?ref= in the session before pagecache runs).
_TRACKING_PARAMS = {"ref", "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "fbclid", "gclid"}
# Marks the server's own background refresh, so it skips the stored copy. A random value per process.
_REFRESH_HEADER = "x-hs-page-refresh"
_TOKEN = secrets.token_urlsafe(24)

_locks: dict[str, asyncio.Lock] = {}
_refreshing: set[str] = set()
_tasks: set[asyncio.Task] = set()
_refresh_sem: tuple[asyncio.AbstractEventLoop, asyncio.Semaphore] | None = None
_writes = 0
log = logging.getLogger("sonar.pagecache")


def _get_refresh_sem() -> asyncio.Semaphore:
    global _refresh_sem
    loop = asyncio.get_running_loop()
    if _refresh_sem is None or _refresh_sem[0] is not loop:
        _refresh_sem = (loop, asyncio.Semaphore(MAX_CONCURRENT_REFRESHES))
    return _refresh_sem[1]


def clear() -> None:
    global _refresh_sem
    _locks.clear()
    _refreshing.clear()
    _refresh_sem = None
    if os.path.isdir(DIR):
        for name in os.listdir(DIR):
            os.remove(os.path.join(DIR, name))


def drop(key: str) -> None:
    """Remove one cached page (e.g. when a job is boosted or unboosted)."""
    try:
        os.remove(_file(key))
    except OSError:
        pass


def _cacheable(request: Request) -> bool:
    if request.method != "GET" or request.session.get("uid") or request.session.get("flash"):
        return False
    path = request.url.path
    params = set(request.query_params)
    allowed = _PARAMS | _TRACKING_PARAMS
    if _JOB_PATH.match(path):
        return is_bot(request) and params <= allowed
    return bool(_PATHS.match(path)) and params <= allowed


def _key(request: Request) -> str:
    path = request.url.path
    if _JOB_PATH.match(path):
        # A job page is the same whatever the slug or query says: one stored copy per job.
        return "/jobs/" + path.split("/")[2]
    # Tracking params (?ref=, ?utm_*, ?fbclid=, ?gclid=) don't change the HTML.
    q = [(k, v) for k, v in request.query_params.multi_items() if k not in _TRACKING_PARAMS]
    return path + ("?" + "&".join(f"{k}={v}" for k, v in sorted(q)) if q else "")


def _file(key: str) -> str:
    return os.path.join(DIR, hashlib.sha1(key.encode()).hexdigest() + ".html.gz")


def _read(key: str):
    try:
        with open(_file(key), "rb") as f:
            return time.time() - os.fstat(f.fileno()).st_mtime, f.read()
    except FileNotFoundError:
        return None


def _write(key: str, html: bytes) -> bytes:
    global _writes
    gz = gzip.compress(html, 6)
    os.makedirs(DIR, exist_ok=True)
    tmp = _file(key) + f".{os.getpid()}.tmp"
    with open(tmp, "wb") as f:
        f.write(gz)
    os.replace(tmp, _file(key))
    _writes += 1
    return gz


def _clean() -> None:
    """Drop copies nobody has asked for in a while, and the oldest ones above MAX_FILES.
    Runs in a worker thread: listing thousands of files must not hold up the event loop."""
    global _cleaning
    try:
        entries = []
        with os.scandir(DIR) as it:
            for e in it:
                try:
                    entries.append((e.stat().st_mtime, e.path))
                except OSError:
                    pass
        cutoff = time.time() - STALE
        entries.sort(reverse=True)  # newest first
        for i, (mtime, path) in enumerate(entries):
            if mtime < cutoff or i >= MAX_FILES:
                try:
                    os.remove(path)
                except OSError:
                    pass
    except OSError:
        log.warning("page cache clean-up failed", exc_info=True)
    finally:
        _cleaning = False


_cleaning = False


def _clean_later() -> None:
    global _cleaning
    if _cleaning:
        return
    _cleaning = True
    task = asyncio.get_running_loop().run_in_executor(None, _clean)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def _serve(request: Request, gz: bytes, state: str) -> Response:
    headers = {"x-page-cache": state, "vary": "Accept-Encoding"}  # the session layer adds Cookie
    if "gzip" in request.headers.get("accept-encoding", ""):
        headers["content-encoding"] = "gzip"
        body = gz
    else:
        body = gzip.decompress(gz)
    return Response(body, headers=headers, media_type="text/html; charset=utf-8")


def _refresh_later(request: Request, key: str) -> None:
    if key in _refreshing or len(_refreshing) >= MAX_PENDING_REFRESHES:
        return
    _refreshing.add(key)
    host, port = request.scope.get("server") or ("127.0.0.1", 8000)
    headers = {_REFRESH_HEADER: _TOKEN, "user-agent": "hiringsonar-page-cache",
               "host": request.headers.get("host", f"{host}:{port}")}
    if proto := request.headers.get("x-forwarded-proto"):
        headers["x-forwarded-proto"] = proto

    async def run():
        try:
            async with _get_refresh_sem():
                async with httpx.AsyncClient(timeout=120) as c:
                    await c.get(f"http://{host}:{port}{key}", headers=headers)
        except Exception:
            log.warning("page refresh failed for %s", key, exc_info=True)
        finally:
            _refreshing.discard(key)

    task = asyncio.get_running_loop().create_task(run())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def middleware(request: Request, call_next):
    if not _cacheable(request):
        return await call_next(request)
    is_job = bool(_JOB_PATH.match(request.url.path))
    fresh = JOB_FRESH if is_job else FRESH
    key = _key(request)
    refresh = request.headers.get(_REFRESH_HEADER) == _TOKEN
    if not refresh and (hit := _read(key)):
        age, gz = hit
        if age < fresh:
            return _serve(request, gz, "hit")
        if not is_job and age < STALE:
            _refresh_later(request, key)
            return _serve(request, gz, "stale")
    lock = _locks.setdefault(key, asyncio.Lock())
    try:
        async with lock:
            # Someone else may have built it while this request waited.
            if not refresh and (hit := _read(key)) and hit[0] < fresh:
                return _serve(request, hit[1], "hit")
            resp = await call_next(request)
            if resp.status_code != 200 or not resp.headers.get("content-type", "").startswith("text/html"):
                return resp
            html = b"".join([chunk async for chunk in resp.body_iterator])
            try:
                gz = await asyncio.to_thread(_write, key, html)
            except OSError:
                log.warning("could not keep a copy of %s", key, exc_info=True)
                gz = gzip.compress(html, 6)
            else:  # only a copy that was saved counts toward the next clean-up
                if _writes % CLEAN_EVERY == 0:
                    _clean_later()
            return _serve(request, gz, "miss")
    finally:
        if not lock.locked():
            _locks.pop(key, None)
