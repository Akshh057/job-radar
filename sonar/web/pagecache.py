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
MAX_FILES = 4000
MAX_CONCURRENT_REFRESHES = 2
MAX_PENDING_REFRESHES = 20
DIR = os.environ.get("PAGE_CACHE_DIR", "/tmp/hiringsonar-pages")

_PATHS = re.compile(
    r"^/(?:|jobs|us-jobs|europe-jobs|remote-jobs|remote-internships|hidden-jobs|off-campus-drives|blog|browse"
    r"|fresher-jobs(?:/[\w-]+)?|internships/[\w-]+|hiring(?:/[^/]+)?|roles/[\w-]+"
    r"|reports/fresher-hiring(?:/[\w-]+)?|tools/stipend-calculator)$"
)
_JOB_PATH = re.compile(r"^/jobs/([a-zA-Z0-9_-]{6,64})(?:/[^/]+)?$")
# Filters with a small set of values; anything else (a search, junk) isn't kept.
_PARAMS = {"page", "field", "city", "type", "role", "market", "remote"}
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
    params = set(request.query_params)
    if _JOB_PATH.match(request.url.path):
        return params <= _TRACKING_PARAMS
    return bool(_PATHS.match(request.url.path)) and params <= (_PARAMS | _TRACKING_PARAMS)


def _key(request: Request) -> str:
    # Job pages canonicalise by job_id so /jobs/<id>, /jobs/<id>/<slug> and ?utm_* share one copy.
    if m := _JOB_PATH.match(request.url.path):
        return f"/jobs/{m.group(1)}"
    q = [(k, v) for k, v in request.query_params.multi_items() if k not in _TRACKING_PARAMS]
    return request.url.path + ("?" + "&".join(f"{k}={v}" for k, v in sorted(q)) if q else "")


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
    if _writes % 200 == 0:  # drop stale copies and cap total files so bot crawls can't fill /tmp
        _prune_dir()
    return gz


def _prune_dir() -> None:
    cutoff = time.time() - STALE
    kept: list[tuple[float, str]] = []
    try:
        names = os.listdir(DIR)
    except OSError:
        return
    for name in names:
        path = os.path.join(DIR, name)
        try:
            mtime = os.path.getmtime(path)
            if mtime < cutoff:
                os.remove(path)
            else:
                kept.append((mtime, path))
        except OSError:
            pass
    if len(kept) > MAX_FILES:
        kept.sort()
        target = int(MAX_FILES * 0.8)
        for _, path in kept[: len(kept) - target]:
            try:
                os.remove(path)
            except OSError:
                pass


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
                gz = _write(key, html)
            except OSError:
                log.warning("could not keep a copy of %s", key, exc_info=True)
                gz = gzip.compress(html, 6)
            return _serve(request, gz, "miss")
    finally:
        if not lock.locked():
            _locks.pop(key, None)
