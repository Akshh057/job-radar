"""Keeps a copy of the busy public pages for signed-out visitors.

Job lists, company pages, role pages and the hiring reports run several database queries
each and took 2 to 20 seconds on the server. Every signed-out visitor sees the same page,
so one copy is kept and served from memory:

- for FRESH seconds the copy is served as is;
- after that, until STALE, the old copy is still served at once while one background
  request builds a new one, so no visitor waits for the database;
- when many visitors ask for the same page at once, only one of them builds it.

Signed-in visitors, pages with a flash message and anything that isn't a 200 HTML page
always go to the database.
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
import time
from collections import OrderedDict

import httpx
from fastapi import Request
from starlette.responses import Response

FRESH = 300
STALE = 3600
MAX_PAGES = 800

_PATHS = re.compile(
    r"^/(?:|jobs|us-jobs|europe-jobs|remote-jobs|remote-internships|hidden-jobs|off-campus-drives|blog"
    r"|fresher-jobs(?:/[\w-]+)?|internships/[\w-]+|hiring(?:/[^/]+)?|roles/[\w-]+"
    r"|reports/fresher-hiring(?:/[\w-]+)?|tools/stipend-calculator)$"
)
# Marks the server's own background refresh, so it skips the stored copy. A random value per process.
_REFRESH_HEADER = "x-hs-page-refresh"
_TOKEN = secrets.token_urlsafe(24)

_pages: OrderedDict[str, tuple[float, int, dict, bytes]] = OrderedDict()
_locks: dict[str, asyncio.Lock] = {}
_refreshing: set[str] = set()
_tasks: set[asyncio.Task] = set()
log = logging.getLogger("sonar.pagecache")


def clear() -> None:
    _pages.clear()
    _locks.clear()
    _refreshing.clear()


def _cacheable(request: Request) -> bool:
    return (request.method == "GET" and bool(_PATHS.match(request.url.path))
            and not request.session.get("uid") and not request.session.get("flash"))


def _replay(entry, state: str) -> Response:
    _, status, headers, body = entry
    resp = Response(body, status_code=status, headers=headers)
    resp.headers["x-page-cache"] = state
    return resp


def _store(key: str, status: int, headers: dict, body: bytes) -> None:
    _pages[key] = (time.monotonic(), status, headers, body)
    _pages.move_to_end(key)
    while len(_pages) > MAX_PAGES:
        old, _ = _pages.popitem(last=False)
        lock = _locks.get(old)
        if lock and not lock.locked():
            _locks.pop(old, None)


def _refresh_later(request: Request, key: str) -> None:
    if key in _refreshing:
        return
    _refreshing.add(key)
    host, port = request.scope.get("server") or ("127.0.0.1", 8000)
    headers = {_REFRESH_HEADER: _TOKEN, "user-agent": "hiringsonar-page-cache",
               "host": request.headers.get("host", f"{host}:{port}")}
    if proto := request.headers.get("x-forwarded-proto"):
        headers["x-forwarded-proto"] = proto

    async def run():
        try:
            async with httpx.AsyncClient(timeout=90) as c:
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
    key = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    refresh = request.headers.get(_REFRESH_HEADER) == _TOKEN
    if not refresh and (hit := _pages.get(key)):
        age = time.monotonic() - hit[0]
        if age < FRESH:
            return _replay(hit, "hit")
        if age < STALE:
            _refresh_later(request, key)
            return _replay(hit, "stale")
    lock = _locks.setdefault(key, asyncio.Lock())
    async with lock:
        # Someone else may have built it while this request waited.
        if not refresh and (hit := _pages.get(key)) and time.monotonic() - hit[0] < FRESH:
            return _replay(hit, "hit")
        resp = await call_next(request)
        if resp.status_code != 200 or not resp.headers.get("content-type", "").startswith("text/html"):
            return resp
        body = b"".join([chunk async for chunk in resp.body_iterator])
        headers = {k: v for k, v in resp.headers.items() if k.lower() not in ("content-length", "set-cookie")}
        _store(key, resp.status_code, headers, body)
        return _replay(_pages[key], "miss")
