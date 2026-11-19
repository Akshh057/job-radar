"""FastAPI app: public site + SEO pages, student app, company portal, chat webhooks,
and the v1 JSON API the existing board (web/static) still uses.

Stateless: sessions live in a signed cookie and everything else in Postgres, so any
number of copies can run behind a load balancer.
"""

from __future__ import annotations

import logging
import os
import re
from urllib.parse import quote, urlparse

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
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


def create_app() -> FastAPI:
    s = get_settings()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if s.is_prod and (problems := s.launch_problems()):
        raise RuntimeError("Production settings are incomplete:\n  - " + "\n  - ".join(problems))
    app = FastAPI(title=s.app_name, docs_url=None if s.is_prod else "/docs", redoc_url=None)

    @app.middleware("http")
    async def same_origin_posts(request: Request, call_next):
        # CSRF guard for cookie-authenticated form posts. Webhooks and the public
        # JSON API authenticate differently and are exempt.
        if request.method == "POST" and not request.url.path.startswith(("/webhooks/", "/api/")):
            origin = request.headers.get("origin") or request.headers.get("referer") or ""
            if origin and urlparse(origin).netloc != request.url.netloc:
                return JSONResponse({"error": "cross-site request blocked"}, status_code=403)
        # Remember the first page/campaign that brought a visitor (?ref=...), for signup attribution.
        ref = request.query_params.get("ref")
        if ref and request.method == "GET" and "ref" not in request.session:
            request.session["ref"] = re.sub(r"[^a-zA-Z0-9_:./-]", "", ref)[:100]
        return await call_next(request)

    app.add_middleware(SessionMiddleware, secret_key=s.secret_key, session_cookie="hs_session",
                       max_age=60 * 60 * 24 * 30, same_site="lax", https_only=s.is_prod)

    @app.exception_handler(RateLimited)
    async def _limited(request: Request, exc: RateLimited):
        resp = render(request, "rate_limited.html", {"minutes": max(1, round(exc.retry_after / 60))}, status_code=429)
        resp.headers["Retry-After"] = str(exc.retry_after)
        return resp

    @app.exception_handler(LoginRequired)
    async def _login(request: Request, exc: LoginRequired):
        return RedirectResponse(f"/login?next={quote(exc.next_url)}", status_code=303)

    from sonar.web import (
        routes_admin, routes_auth, routes_company, routes_content, routes_public, routes_screen, routes_student,
        routes_webhooks,
    )

    app.include_router(routes_webhooks.router)
    app.include_router(routes_auth.router)
    app.include_router(routes_admin.router)
    app.include_router(routes_student.router)
    app.include_router(routes_company.router)
    app.include_router(routes_screen.router)
    app.include_router(routes_content.router)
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

    return app


app = create_app()
