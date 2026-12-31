"""FastAPI app: public site + SEO pages, student app, company portal, chat webhooks,
and the v1 JSON API the existing board (web/static) still uses.

Stateless: sessions live in a signed cookie and everything else in Postgres, so any
number of copies can run behind a load balancer.
"""

from __future__ import annotations

import logging
import os
import re
import time
from urllib.parse import quote, urlparse

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from sonar.settings import get_settings
from sonar.web.deps import LoginRequired, render
from sonar.web.ratelimit import RateLimited

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class CachedStatic(StaticFiles):
    """Lets browsers keep CSS, JS and icons instead of asking the server again on every page.

    Templates link files as `/static/x.css?v=N` and bump N on change, so a versioned URL
    can be cached for a year. Unversioned files (icons) are kept for a day.
    """

    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        if resp.status_code in (200, 304):
            versioned = b"v=" in scope.get("query_string", b"")
            resp.headers["Cache-Control"] = (
                "public, max-age=31536000, immutable" if versioned else "public, max-age=86400")
        return resp


_BOT_UA_RE = re.compile(
    r"meta-webindexer|meta-externalagent|gptbot|oai-searchbot|chatgpt-user|perplexitybot|"
    r"claudebot|claude-searchbot|google-extended|ccbot|applebot|googlebot|bingbot|yandexbot|"
    r"bytespider|ahrefsbot|semrushbot|mj12bot|dotbot|petalbot|amazonbot|duckduckbot|baiduspider|scrapy",
    re.I,
)
_BOT_BLOCKED_PREFIXES = ("/auth", "/login", "/boost", "/app", "/company", "/admin", "/screen", "/try")


class BlockBotsOnPrivatePaths:
    """Reject automated crawlers hitting disallowed auth/action/private routes before
    SessionMiddleware, rate_limits writes, or DB queries run."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            path = scope.get("path") or ""
            if any(path == p or path.startswith(p + "/") for p in _BOT_BLOCKED_PREFIXES):
                ua = ""
                for k, v in scope.get("headers") or ():
                    if k == b"user-agent":
                        ua = v.decode("latin-1", "ignore")
                        break
                if ua and _BOT_UA_RE.search(ua):
                    await send({
                        "type": "http.response.start",
                        "status": 403,
                        "headers": [
                            (b"content-type", b"text/plain; charset=utf-8"),
                            (b"x-robots-tag", b"noindex, nofollow"),
                            (b"cache-control", b"no-store"),
                        ],
                    })
                    await send({"type": "http.response.body", "body": b"Disallowed for automated crawlers."})
                    return
        await self.app(scope, receive, send)


_LINK_FROM_JOB = re.compile(r"^/(?:app/jobs/([0-9a-z]{6,40})(?:/\w+)?|jobs/([0-9a-z]{6,40})/go)$")
_JOB_PAGE = re.compile(r"^(?:https?://[^/]+)?/jobs/([0-9a-z]{6,40})(?:/(?!(?:go|contact|tailor)$)[\w-]+)?(?:[?#].*)?$")


class AnswerCookielessCheaply:
    """A scraper dressed as Chrome, on hundreds of addresses, follows every link on every job page: about 1,700 requests
    a minute on 31 Dec 2026, half of them apply and sign-in links, each a chain of redirects and database reads. It sends no
    cookie even when it says it came from one of our pages, while a browser that saw a job page has one. It gets a tiny page
    here, before the session and the database; anyone who does turn cookies off can go on from it."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path") or ""
        if scope["type"] == "http" and scope["method"] == "GET" and path.startswith(("/jobs/", "/app/jobs/")):
            h = {k: v for k, v in scope.get("headers") or ()}
            alone = h.get(b"sec-fetch-site") == b"same-origin" and b"cookie" not in h
            m = _LINK_FROM_JOB.match(path) if alone else None
            # From one job page to another: the first one gave a cookie to anyone who takes them (routes_public.job_page).
            onward = _JOB_PAGE.match(path) if alone and not m and h.get(b"sec-fetch-dest", b"document") == b"document" \
                and b"ok=1" not in (scope.get("query_string") or b"") and _JOB_PAGE.match(h.get(b"referer", b"").decode("latin-1")) else None
            if m or onward:
                link, words = (f"/jobs/{onward[1]}?ok=1", "Open the job") if onward else (
                    (f"/login?next=/jobs/{m[1]}", "Sign in to continue") if m[1] else (f"/jobs/{m[2]}?ok=1", "Back to the job"))
                body = ("<!doctype html><meta name=viewport content='width=device-width'><title>HiringSonar</title>"
                        "<body style='font:18px/1.5 system-ui;max-width:32rem;margin:15vh auto;padding:0 1rem'>"
                        f"<p>This link needs cookies, and your browser sent none.<p><a rel=nofollow href='{link}'>{words}</a>").encode()
                await send({"type": "http.response.start", "status": 403, "headers": [
                    (b"content-type", b"text/html; charset=utf-8"), (b"x-robots-tag", b"noindex, nofollow"), (b"cache-control", b"no-store")]})
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)


# Who opened what for an AI search answer. ChatGPT-User is a person asking right now; OAI-SearchBot decides
# what ChatGPT can find. Read them with: journalctl -u hiringsonar-api | grep aivisit
log = logging.getLogger("sonar.web")
_AI_VISIT_RE = re.compile(r"chatgpt-user|oai-searchbot|perplexity-user|perplexitybot|claude-user|claude-searchbot|bingbot", re.I)


class LogAiVisits:
    """One log line per page an AI search bot opens: name, status, milliseconds, path."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        ua = next((v.decode("latin-1", "ignore") for k, v in scope.get("headers") or () if k == b"user-agent"), "") \
            if scope["type"] == "http" else ""
        found = _AI_VISIT_RE.search(ua)
        if not found:
            return await self.app(scope, receive, send)
        began, status = time.monotonic(), 0

        async def watch(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, watch)
        finally:
            # The address tells a real OpenAI visit from someone using its name (openai.com/searchbot.json).
            ip = next((v.decode("latin-1", "ignore") for k, v in scope.get("headers") or () if k == b"cf-connecting-ip"), "-")
            log.info("aivisit %s %s %dms %s %s", found[0].lower(), status, (time.monotonic() - began) * 1000, scope.get("path", ""), ip)


class HeadAsGet:
    """Answer HEAD like GET without the body. Routes are GET-only, so uptime monitors and link
    previews that send HEAD got 405."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "HEAD":
            return await self.app(scope, receive, send)
        state = dict(scope.get("state") or {})
        state["is_head"] = True
        scope = {**scope, "method": "GET", "state": state}

        async def no_body(message):
            if message["type"] == "http.response.body":
                message = {**message, "body": b"", "more_body": False} if not message.get("more_body") else None
                if message is None:
                    return
            await send(message)

        await self.app(scope, receive, no_body)


def create_app() -> FastAPI:
    s = get_settings()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if s.is_prod and (problems := s.launch_problems()):
        raise RuntimeError("Production settings are incomplete:\n  - " + "\n  - ".join(problems))
    app = FastAPI(title=s.app_name, docs_url=None if s.is_prod else "/docs", redoc_url=None)

    # Registered first so it runs inside the middleware below (which records ?ref= on every visit).
    if s.is_prod or os.environ.get("PAGE_CACHE") == "1":
        from sonar.web import pagecache

        app.middleware("http")(pagecache.middleware)

    @app.middleware("http")
    async def same_origin_posts(request: Request, call_next):
        # CSRF guard for cookie-authenticated form posts. Webhooks and the public
        # JSON API authenticate differently and are exempt.
        if request.method == "POST" and not request.url.path.startswith(("/webhooks/", "/api/")):
            if request.headers.get("sec-fetch-site") == "cross-site":
                return JSONResponse({"error": "cross-site request blocked"}, status_code=403)
            origin = request.headers.get("origin") or request.headers.get("referer") or ""
            if origin and urlparse(origin).netloc != request.url.netloc:
                return JSONResponse({"error": "cross-site request blocked"}, status_code=403)
        # Remember the first page/campaign/referrer that brought a visitor, for signup attribution.
        if request.method == "GET" and "ref" not in request.session and not request.url.path.startswith(("/static/", "/api/", "/webhooks/", "/healthz")):
            ref = request.query_params.get("ref")
            if not ref:
                utm_src = request.query_params.get("utm_source")
                if utm_src:
                    utm_camp = request.query_params.get("utm_campaign") or request.query_params.get("utm_medium")
                    ref = f"utm:{utm_src}/{utm_camp}" if utm_camp else f"utm:{utm_src}"
            if not ref:
                hdr_ref = request.headers.get("referer") or ""
                ref_host = (urlparse(hdr_ref).netloc or "").lower().removeprefix("www.")
                own_host = (request.url.netloc or "").lower().removeprefix("www.")
                if ref_host and ref_host != own_host:
                    ref = f"ref:{ref_host}"
            if ref:
                request.session["ref"] = re.sub(r"[^a-zA-Z0-9_:./-]", "", ref)[:100]
        return await call_next(request)

    app.add_middleware(HeadAsGet)
    app.add_middleware(SessionMiddleware, secret_key=s.secret_key, session_cookie="hs_session",
                       max_age=60 * 60 * 24 * 30, same_site="lax", https_only=s.is_prod)
    app.add_middleware(BlockBotsOnPrivatePaths)
    app.add_middleware(AnswerCookielessCheaply)
    app.add_middleware(LogAiVisits)  # outermost: sees every answer, stored pages and refusals too

    @app.exception_handler(RateLimited)
    async def _limited(request: Request, exc: RateLimited):
        resp = render(request, "rate_limited.html", {"minutes": max(1, round(exc.retry_after / 60))}, status_code=429)
        resp.headers["Retry-After"] = str(exc.retry_after)
        return resp

    def _wants_html(request: Request) -> bool:
        return not request.url.path.startswith(("/api/", "/webhooks/", "/static/")) and \
            "text/html" in request.headers.get("accept", "text/html")

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException):
        if not _wants_html(request) or exc.status_code not in (403, 404, 405):
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=getattr(exc, "headers", None))
        from sonar.db import session_scope
        from sonar.models import User

        uid = request.session.get("uid")
        with session_scope() as s:  # keep the signed-in menu on the error page
            user = s.get(User, uid) if uid else None
            if user:
                s.expunge(user)
        if exc.status_code == 403:
            heading = "Company accounts only" if "company" in str(exc.detail).lower() else "Access denied"
            message = (
                "You're signed in with a job-seeker account. Sign out and sign in with your work Google account to hire."
                if "company" in str(exc.detail).lower()
                else "You don't have access to that page."
            )
        else:
            heading = "Page not found"
            message = "That page doesn't exist or has moved. The job may have been taken down."
        return render(request, "error.html", {
            "user": user,
            "heading": heading,
            "message": message,
            "show_logout": exc.status_code == 403 and bool(user)},
            status_code=exc.status_code)

    @app.exception_handler(Exception)
    async def _crash(request: Request, exc: Exception):
        logging.getLogger("sonar.web").exception("unhandled error on %s %s", request.method, request.url.path)
        if not _wants_html(request):
            return JSONResponse({"detail": "Something went wrong"}, status_code=500)
        from sonar.web.deps import templates  # not render(): the session isn't available out here

        return templates.TemplateResponse(request, "error.html", {
            "user": None, "flash": None, "heading": "Something went wrong",
            "message": "That's on us, and we've logged it. Try again in a minute."}, status_code=500)

    @app.exception_handler(LoginRequired)
    async def _login(request: Request, exc: LoginRequired):
        return RedirectResponse(f"/login?next={quote(exc.next_url)}", status_code=303)

    from sonar.web import (
        routes_admin, routes_alerts, routes_apply, routes_auth, routes_company, routes_content, routes_discover, routes_payments,
        routes_public, routes_screen, routes_sponsors, routes_student, routes_webhooks,
    )

    app.include_router(routes_webhooks.router)
    app.include_router(routes_payments.router)
    app.include_router(routes_alerts.router)
    app.include_router(routes_apply.router)
    app.include_router(routes_auth.router)
    app.include_router(routes_admin.router)
    app.include_router(routes_student.router)
    app.include_router(routes_company.router)
    app.include_router(routes_screen.router)
    app.include_router(routes_content.router)
    app.include_router(routes_discover.router)
    app.include_router(routes_sponsors.router)
    app.include_router(routes_public.router)

    app.mount("/static", CachedStatic(directory=os.path.join(os.path.dirname(__file__), "static")), name="static")
    # v1 board assets
    app.mount("/board-assets", StaticFiles(directory=os.path.join(ROOT, "web", "static")), name="board")

    @app.get("/healthz")
    def healthz():
        from sqlalchemy import text

        from sonar.db import session_scope

        with session_scope() as db:
            db.execute(text("select 1"))
        return {"ok": True}

    app.include_router(routes_discover.typed_router)  # last: takes any one word left over
    return app


app = create_app()
