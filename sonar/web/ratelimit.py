"""Per-IP request limits for sign-in, shared by every web process through Postgres.

Fixed windows: each (key, window) row counts requests; past the limit the request is
refused with 429 until the window rolls over. Counters live in their own transaction,
so a failed request still counts.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

from fastapi import Request
from sqlalchemy import text

from sonar.db import session_scope


class RateLimited(Exception):
    def __init__(self, retry_after: int):
        self.retry_after = retry_after


def client_ip(request: Request) -> str:
    # Behind Cloudflare Orange Cloud, CF-Connecting-IP carries the real visitor address;
    # otherwise uvicorn with proxy_headers resolves X-Forwarded-For from Caddy/Render.
    cf_ip = (request.headers.get("cf-connecting-ip") or "").strip()
    if cf_ip:
        return cf_ip[:64]
    return request.client.host if request.client else "unknown"


def hit(key: str, limit: int, window_seconds: int, now: datetime | None = None) -> int:
    """Count one request; returns seconds to wait if it is over the limit, else 0."""
    now = now or datetime.now(timezone.utc)
    start = datetime.fromtimestamp(int(now.timestamp()) // window_seconds * window_seconds, tz=timezone.utc)
    with session_scope() as s:
        count = s.execute(text(
            "INSERT INTO rate_limits (key, window_start, count) VALUES (:k, :w, 1) "
            "ON CONFLICT (key, window_start) DO UPDATE SET count = rate_limits.count + 1 RETURNING count"
        ), {"k": key, "w": start}).scalar_one()
        if random.random() < 0.01:  # tidy up old windows now and then
            s.execute(text("DELETE FROM rate_limits WHERE window_start < :t"), {"t": now - timedelta(days=1)})
    if count > limit:
        return max(1, int((start + timedelta(seconds=window_seconds) - now).total_seconds()))
    return 0


def limit(name: str, per_ip: int, window_seconds: int):
    """FastAPI dependency: at most `per_ip` requests per window from one address."""
    def dep(request: Request) -> None:
        wait = hit(f"{name}:{client_ip(request)}", per_ip, window_seconds)
        if wait:
            raise RateLimited(wait)
    return dep


# Sign-in: a student makes about 4 requests (Google sign-in, then Gmail), and a whole class on
# one college Wi-Fi shares an address, so this allows ~30 students per 10 minutes per network
# while still stopping a script hammering the callback.
signin_limit = limit("signin", per_ip=120, window_seconds=600)
# Public write forms (company contact, cold-email wall, featured job, alerts).
public_form_limit = limit("public_form", per_ip=15, window_seconds=600)
# Sign-in codes by email: each one is a real email sent.
email_code_limit = limit("email_code", per_ip=10, window_seconds=600)
api_write_limit = limit("api_write", per_ip=30, window_seconds=600)


def check_try_limit(request: Request) -> int:
    """Strict per-IP guard for the unauthenticated /try preview:
    at most 3 fresh previews per 10 minutes and 5 per 24 hours per IP.
    Returns seconds to wait if over either limit, else 0."""
    ip = client_ip(request)
    wait_short = hit(f"try_10m:{ip}", limit=3, window_seconds=600)
    if wait_short:
        return wait_short
    return hit(f"try_day:{ip}", limit=5, window_seconds=86400)
