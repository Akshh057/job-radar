"""Periodic work. Only enqueues; workers do the work.

Safe to run more than one copy: every periodic task uses a dedupe key, so a second
scheduler can't create a duplicate while the first task is queued or running.
"""

from __future__ import annotations

import logging
import threading
import time

from sonar import fields, payments, quality
from sonar.channels import broadcast, social
from sonar.db import session_scope
from sonar.queue import enqueue
from sonar.services import warm
from sonar.settings import get_settings

log = logging.getLogger("sonar.scheduler")


def schedule() -> list[tuple[str, int, bool]]:
    s = get_settings()
    return [
        # (task kind, every N seconds, enabled)
        ("scrape_linkedin", 300, True),
        ("read_posts", 240, True),  # the social posts found since, five to an AI call
        ("scrape_x", 6 * 3600, True),  # nothing since 18 Dec 2026, and its searches count against LinkedIn's; free path through Google News; the paid X API if X_BEARER_TOKEN is set
        ("scrape_hn", 3600, True),
        ("scrape_bluesky", 600, bool(s.bsky_handle and s.bsky_app_password)),  # official API, needs an app password
        ("scrape_feeds", 2 * 3600, True),   # Y Combinator, Remotive, RemoteOK, Himalayas, Arbeitnow, Jobicy, WWR
        ("scrape_boards", 3 * 3600, True),  # company career pages change slowly
        ("discover_funded", 12 * 3600, True),  # recently funded startups + auto-discovered ATS boards
        ("enrich_companies", 6 * 3600, True),  # cache source-grounded product/funding briefs once per company
        ("reextract", 1800, s.ai_enabled),  # posts saved while Gemini was down get read again
        ("followups_scan", 1800, True),
        ("daily_digest", 900, s.free_alerts == "digest"),  # each free user once a day, in their morning
        ("checkout_reminders", 900, bool(s.resend_api_key and s.email_from)),  # one email per unfinished checkout
        ("free_contact_emails", 900, bool(s.resend_api_key and s.email_from)),  # one email to earlier sign-ups
        ("job_alerts", 600, bool(s.resend_api_key and s.email_from)),  # email alerts that are due
        ("fetch_logos", 300, True),  # company logos for the job lists, a few dozen at a time
        ("cleanup", 86400, True),
    ]


def run(tick: float = 10.0) -> None:
    last: dict[str, float] = {}
    log.info("scheduler started")
    while True:
        now = time.monotonic()
        for kind, every, enabled in schedule():
            if enabled and now - last.get(kind, -1e9) >= every:
                try:
                    with session_scope() as s:
                        enqueue(s, kind, {}, dedupe_key=f"periodic:{kind}", max_attempts=2)
                    last[kind] = now
                except Exception:  # a database blip must not stop the schedule; retry next tick
                    log.exception("could not enqueue %s", kind)
        if now - last.get("job_fields", -1e9) >= 60:  # tech / other for new posts (quick, no model calls)
            try:
                with session_scope() as s:
                    fields.backfill(s)
                with session_scope() as s:
                    quality.backfill(s)  # titles, experience and repeats, after a rule change
                last["job_fields"] = now
            except Exception:
                log.exception("could not fill job fields")
        if now - last.get("landing_counts", -1e9) >= 900:
            warm.count()
            last["landing_counts"] = now
        if now - last.get("warm_pages", -1e9) >= warm.EVERY:  # landing pages ready for ChatGPT's visits
            warm.start()
            last["warm_pages"] = now
        if now - last.get("channel_posts", -1e9) >= 1800:  # a few jobs to each Telegram channel
            try:
                with session_scope() as s:
                    broadcast.post_fresh_jobs(s)
                last["channel_posts"] = now
            except Exception:
                log.exception("could not post to the channels")
        if now - last.get("social_posts", -1e9) >= 3600:  # one remote job to our Bluesky / X accounts
            try:
                with session_scope() as s:
                    social.post_fresh_jobs(s)
                last["social_posts"] = now
            except Exception:
                log.exception("could not post to the social accounts")
        if now - last.get("expire_boosts", -1e9) >= 3600:  # quick SQL, no worker needed
            try:
                with session_scope() as s:
                    payments.expire_boosts(s)
                last["expire_boosts"] = now
            except Exception:
                log.exception("could not expire boosts")
        time.sleep(tick)


def start_in_thread() -> threading.Thread:
    """Run the scheduler inside another process (the worker), saving a process on small servers."""
    t = threading.Thread(target=run, name="scheduler", daemon=True)
    t.start()
    return t
