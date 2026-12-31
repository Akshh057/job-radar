"""python -m sonar <command>

  api                 web app + webhooks (uvicorn)
  worker [--kinds a,b] queue worker; run as many as load needs
                      (--with-scheduler also runs the scheduler inside it)
  scheduler           enqueues periodic scrapes/follow-ups
  migrate             apply database migrations
  scrape              queue one scrape of every source now
  seed-demo           insert fictional sample jobs for local development
  telegram-webhook    point the Telegram bot at BASE_URL/webhooks/telegram
"""

from __future__ import annotations

import argparse
import logging
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def _migrate() -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config(os.path.join(ROOT, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(ROOT, "migrations"))
    command.upgrade(cfg, "head")


def _seed_demo() -> None:
    from datetime import datetime, timedelta, timezone

    from sonar.fmt import indian_digits
    from sonar.ingest import job_id_for, save_job

    now = datetime.now(timezone.utc)
    demo = [
        ("Product Analyst Intern", "Northwind Foods", "data", "internship", "intern", ["Bengaluru"], False, ["sql", "excel", "python"], 25000, 30000, "careers@northwind.example", 4),
        ("Growth Associate", "Kestrel Pay", "growth", "full_time", "fresher", ["Bengaluru"], False, ["excel", "sql", "communication"], None, None, "", 38),
        ("Founder's Office Intern", "Lumen Health", "business", "internship", "intern", ["Gurugram"], False, ["excel", "research"], 20000, 20000, "founders@lumen.example", 95),
        ("Social Media Marketing Intern", "Papercraft Studio", "marketing", "internship", "intern", [], True, ["canva", "instagram", "content"], 10000, 12000, "hello@papercraft.example", 140),
        ("SDE Intern (Backend)", "Orbit Logistics", "software", "internship", "intern", ["Pune"], False, ["python", "django", "sql"], 40000, 50000, "eng-hiring@orbit.example", 300),
        ("Business Analyst, 2026 batch", "Tessera Capital", "finance", "full_time", "fresher", ["Mumbai"], False, ["excel", "financial modelling"], None, None, "", 1300),
        ("UI/UX Design Intern", "Fable Learning", "design", "internship", "intern", ["Delhi"], True, ["figma", "user research"], 15000, 15000, "design@fable.example", 2900),
        ("Data Analyst (0-1 years)", "Monsoon Retail", "data", "full_time", "fresher", ["Hyderabad"], False, ["sql", "power bi", "python"], None, None, "talent@monsoon.example", 50),
    ]
    n = 0
    for i, (title, co, role, jt, lvl, cities, remote, skills, smin, smax, email, mins) in enumerate(demo):
        url = f"https://demo.example/posts/{i}-{co.lower().replace(' ', '-')}"
        text = (f"We're hiring! {co} is looking for a {title}"
                + (f" in {', '.join(cities)}" if cities else " (remote)") + ". "
                + f"Skills: {', '.join(skills)}. "
                + (f"Stipend ₹{indian_digits(smin)}/month. " if smin else "")
                + (f"Send your resume to {email}." if email else "DM me with your resume.")
                + "\n\n(Fictional demo post for local development.)")
        n += save_job({
            "id": job_id_for(url), "post_url": url, "title": title, "company": co, "role_category": role,
            "job_type": jt, "level": lvl, "cities": cities, "remote": remote, "skills": skills, "tags": skills,
            "location": ", ".join(cities) or "Remote", "market": "india", "stipend_min": smin, "stipend_max": smax,
            "raw_text": text, "summary": text.split("\n")[0][:280], "direct_email": email,
            "apply_type": "email" if email else "dm", "apply_contact": email, "poster_name": "Demo Poster",
            "poster_title": f"Hiring at {co}", "source": "linkedin", "posted_at": now - timedelta(minutes=mins),
        })
    print(f"inserted {n} demo jobs")


def main() -> None:
    parser = argparse.ArgumentParser(prog="sonar", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    api = sub.add_parser("api")
    api.add_argument("--host", default="0.0.0.0")
    api.add_argument("--port", type=int, default=int(os.getenv("PORT", "8000")))
    api.add_argument("--reload", action="store_true")
    w = sub.add_parser("worker")
    w.add_argument("--kinds", default="", help="comma-separated task kinds (default: all)")
    w.add_argument("--with-scheduler", action="store_true", help="also run the scheduler in this process")
    w.add_argument("--requeue-on-start", action="store_true",
                   help="single-worker servers: put tasks cut off by the last restart back in the queue")
    sub.add_parser("scheduler")
    sub.add_parser("rework-jobs", help="apply the current job quality rules to every stored job")
    lg = sub.add_parser("fetch-logos", help="look up logos for the companies with the most recent jobs")
    lg.add_argument("--limit", type=int, default=60)
    sub.add_parser("migrate")
    sub.add_parser("scrape")
    sub.add_parser("seed-demo")
    sub.add_parser("telegram-webhook")
    sub.add_parser("check", help="list settings a production deploy still needs")
    sub.add_parser("dodo-products", help="create the Pro and boost products in Dodo; prints the .env lines")
    em = sub.add_parser("enrich-managers", help="find and cache verified hiring-manager emails for recent link-only jobs")
    em.add_argument("--limit", type=int, default=25)
    ec = sub.add_parser("enrich-companies", help="cache source-grounded funding and product briefs for recent companies")
    ec.add_argument("--limit", type=int, default=25)
    df = sub.add_parser("discover-funded", help="find recently funded startups, cache briefs, and probe public ATS boards")
    df.add_argument("--limit", type=int, default=20)
    ix = sub.add_parser("index-jobs", help="ping Google Indexing API and IndexNow with the freshest job URLs")
    ix.add_argument("--limit", type=int, default=100)
    br = sub.add_parser("backfill-remote", help="read a remote job feed from end to end, once")
    br.add_argument("--pages", type=int, default=8000)
    bs = sub.add_parser("sync-boards", help="read every company career page we know, whole, and save new jobs in bulk")
    bs.add_argument("--kind", default="")
    bs.add_argument("--country", default="", help="SmartRecruiters only: a two-letter country, e.g. in")
    bs.add_argument("--limit", type=int, default=0)
    bs.add_argument("--minutes", type=float, default=0)
    bs.add_argument("--feed", default="", help="Workable only: a copy of its feed (gzip) to read instead of downloading it")
    sub.add_parser("index-seo", help="ping IndexNow with US & Global SEO/GEO landing pages and blog posts")
    sub.add_parser("place-remote", help="read again who may apply to remote jobs that don't say")
    sub.add_parser("index-open-jobs", help="tell IndexNow about every open job, 10,000 a call")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

    if args.cmd == "api":
        # Tight Postgres timeouts on the web process only (worker tasks like
        # enrich_recent_companies hold longer transactions across HTTP/AI calls).
        os.environ.setdefault("DB_STATEMENT_TIMEOUT_MS", "15000")
        os.environ.setdefault("DB_IDLE_IN_TX_TIMEOUT_MS", "30000")
        import uvicorn

        from sonar.settings import get_settings

        st = get_settings()
        limit_concurrency = st.api_limit_concurrency or None
        uvicorn.run("sonar.web.app:app", host=args.host, port=args.port, reload=args.reload,
                    proxy_headers=True, forwarded_allow_ips="*",
                    limit_concurrency=limit_concurrency, timeout_graceful_shutdown=10)
    elif args.cmd == "check":
        from sonar.settings import get_settings

        st = get_settings()
        problems = st.launch_problems()
        optional = [name for name, ok in (("TELEGRAM_BOT_TOKEN (chat alerts)", bool(st.telegram_bot_token)),
                                          ("WHATSAPP_TOKEN (WhatsApp alerts)", bool(st.whatsapp_token)),
                                          ("X_BEARER_TOKEN (paid X API; X posts are read for free without it)",
                                           bool(st.x_bearer_token))) if not ok]
        print("Required for launch:" if problems else "Required for launch: all set.")
        for p in problems:
            print(f"  - {p}")
        if optional:
            print("Optional, currently off:")
            for o in optional:
                print(f"  - {o}")
        raise SystemExit(1 if problems else 0)
    elif args.cmd == "worker":
        # Worker runs at most 3 threads (interactive lane, background lane, scheduler);
        # keep its DB pool small so API + worker never exhaust Postgres connections.
        os.environ.setdefault("DB_POOL_SIZE", "3")
        os.environ.setdefault("DB_MAX_OVERFLOW", "3")
        from sonar.queue import work

        if args.with_scheduler:
            from sonar.scheduler import start_in_thread

            start_in_thread()
        work([k for k in args.kinds.split(",") if k] or None, requeue_on_start=args.requeue_on_start)
    elif args.cmd == "scheduler":
        from sonar.scheduler import run

        run()
    elif args.cmd == "migrate":
        _migrate()
    elif args.cmd == "scrape":
        from sonar.db import session_scope
        from sonar.queue import enqueue
        from sonar.settings import get_settings

        with session_scope() as s:
            for kind in ("scrape_linkedin", "scrape_x", "scrape_hn", "scrape_feeds", "scrape_boards"):
                enqueue(s, kind, {}, dedupe_key=f"periodic:{kind}")
        print("queued; a worker will pick them up")
    elif args.cmd == "seed-demo":
        _seed_demo()
    elif args.cmd == "telegram-webhook":
        from sonar.channels.telegram import set_webhook
        from sonar.settings import get_settings

        st = get_settings()
        print(set_webhook(f"{st.base_url}/webhooks/telegram", st.telegram_webhook_secret))
    elif args.cmd == "dodo-products":
        from sonar.payments import create_products

        print("\n".join(create_products()))
    elif args.cmd == "enrich-managers":
        from sonar.services.manager_finder import enrich_recent_jobs

        print(f"verified {enrich_recent_jobs(args.limit)} hiring-manager emails")
    elif args.cmd == "rework-jobs":
        from sonar import quality
        from sonar.db import session_scope

        total = 0
        while True:
            with session_scope() as s:
                n = quality.backfill(s, 1000)
            total += n
            print(f"{total} jobs done", flush=True)
            if not n:
                break
    elif args.cmd == "fetch-logos":
        from sonar.services import logos

        print(f"saved {logos.fetch(args.limit)} logos")
    elif args.cmd == "enrich-companies":
        from sonar.services.company_intel import enrich_recent_companies

        print(f"enriched {enrich_recent_companies(args.limit)} company briefs")
    elif args.cmd == "discover-funded":
        from sonar.sources.funded import discover_funded_startups
        from sonar.tasks import _fan_out

        res = discover_funded_startups(limit=args.limit)
        queued = _fan_out(res["posts"], "funded") if res["posts"] else 0
        print(f"leads={res['leads']} briefs={res['briefs']} boards={len(res['boards'])} queued_jobs={queued}")
    elif args.cmd == "index-jobs":
        from sonar.services.google_indexing import index_recent_jobs

        res = index_recent_jobs(args.limit)
        print(f"submitted {res['total']} jobs (google={res['google']}, indexnow={res['indexnow']})")
    elif args.cmd == "backfill-remote":
        from sonar.services import backfill_remote

        print(backfill_remote.run(pages=args.pages))
    elif args.cmd == "sync-boards":
        from sonar.services import board_sync

        from datetime import datetime, timezone

        from sonar.services.google_indexing import index_open_jobs

        began = datetime.now(timezone.utc)
        print(board_sync.run(kind=args.kind, country=args.country, limit=args.limit, minutes=args.minutes, feed=args.feed))
        print("announced to search engines:", index_open_jobs(since=began))
    elif args.cmd == "place-remote":
        from sonar import quality
        from sonar.db import session_scope

        with session_scope() as s:
            print(quality.place_remote(s))
    elif args.cmd == "index-open-jobs":
        from sonar.services.google_indexing import index_open_jobs

        print(index_open_jobs())
    elif args.cmd == "index-seo":
        from sonar.services.google_indexing import index_seo_pages

        res = index_seo_pages()
        print(f"submitted {res['total']} SEO pages (indexnow={res['indexnow']})")


if __name__ == "__main__":
    main()
