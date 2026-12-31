"""Queue handlers. Importing this module registers them with sonar.queue."""

from __future__ import annotations

import logging
from datetime import datetime

from sqlalchemy import select, update

from sonar import matching
from sonar.channels import bot
from sonar.db import session_scope
from sonar.ingest import READ_SOURCES, ingest_raw, park
from sonar.models import Job, SeenPost
from sonar.queue import enqueue, handler
from sonar.services import actions
from sonar.services.outbox import deliver, notify
from sonar.settings import get_settings
from sonar.sources import scrape

log = logging.getLogger("sonar.tasks")


def _fan_out(posts: list[dict], source: str) -> int:
    """One ingest task per new post so AI extraction runs in parallel across workers.
    Posts we already have are dropped here, so a scrape doesn't fill the queue with no-op tasks."""
    from sonar.ingest import job_id_for

    with session_scope() as s:
        ids = {job_id_for(p["post_url"]) for p in posts}
        have = set(s.scalars(select(Job.id).where(Job.id.in_(ids)))) if ids else set()
        have |= set(s.scalars(select(SeenPost.id).where(SeenPost.id.in_(ids)))) if ids else set()
        if have:  # still listed by the employer or feed, so still open
            until = {job_id_for(p["post_url"]): p["open_until"] for p in posts if p.get("open_until")}
            rows = [{"id": i, "open_until": until[i]} for i in have if i in until]  # only career pages and feeds have one
            if rows:
                s.execute(update(Job), rows)
        posts = [p for p in posts if job_id_for(p["post_url"]) not in have]
        for p in posts:
            p = dict(p)
            if isinstance(p.get("posted_at"), datetime):
                p["posted_at"] = p["posted_at"].isoformat()
            if isinstance(p.get("open_until"), datetime):
                p["open_until"] = p["open_until"].isoformat()
            p.pop("_age_days", None)
            enqueue(s, "ingest_post", p, dedupe_key=f"ingest:{p['post_url'][:180]}")
    log.info("%s: queued %d posts", source, len(posts))
    return len(posts)


@handler("scrape_linkedin")
def _scrape_linkedin(payload: dict) -> None:
    _fan_out(scrape.linkedin_posts(payload.get("queries")), "linkedin")


@handler("scrape_boards")
def _scrape_boards(payload: dict) -> None:
    from sonar.models import CompanyBrief
    from sonar.sources.boards import FETCHERS, REMOTE_FILE, board_posts, is_remote_post, load_boards

    with session_scope() as s:  # SmartRecruiters roles we have: skip their description calls
        urls = s.scalars(select(Job.post_url).where(Job.source == "smartrecruiters")).all()
        discovered = s.scalars(select(CompanyBrief.ats_board).where(CompanyBrief.ats_board != "")).all()
    known = {"/".join(u.split("/")[3:5]).split("-", 1)[0].lower() for u in urls}
    board_list = list(load_boards())
    seen = set(board_list)
    for entry in discovered:
        if ":" in entry:
            kind, _, name = entry.partition(":")
            pair = (kind.strip(), name.strip())
            if pair[0] in FETCHERS and pair[1] and pair not in seen:
                seen.add(pair)
                board_list.append(pair)
    _fan_out(board_posts(boards=board_list, known_sr=known), "boards")
    # Remote-hiring companies, a few at a time: all their descriptions at once would not fit in memory.
    remote = [b for b in load_boards(REMOTE_FILE) if b not in seen]
    for i in range(0, len(remote), 40):
        _fan_out([p for p in board_posts(boards=remote[i:i + 40]) if is_remote_post(p)], "remote boards")


@handler("discover_funded")
def _discover_funded(payload: dict) -> None:
    from sonar.sources.funded import discover_funded_startups

    res = discover_funded_startups(
        queries=payload.get("queries"),
        limit=int(payload.get("limit") or 20),
    )
    if res.get("posts"):
        _fan_out(res["posts"], "funded")


@handler("enrich_companies")
def _enrich_companies(payload: dict) -> None:
    from sonar.services.company_intel import enrich_recent_companies

    n = enrich_recent_companies(limit=int(payload.get("limit") or 25))
    log.info("enriched %d company briefs", n)


@handler("scrape_feeds")
def _scrape_feeds(payload: dict) -> None:
    from sonar.sources.feeds import all_feed_posts

    _fan_out(all_feed_posts(), "feeds")


@handler("scrape_hn")
def _scrape_hn(payload: dict) -> None:
    _fan_out(scrape.hn_posts(), "hn")


@handler("scrape_bluesky")
def _scrape_bluesky(payload: dict) -> None:
    from sonar.sources.bluesky import bluesky_posts

    _fan_out(bluesky_posts(), "bluesky")


@handler("scrape_x")
def _scrape_x(payload: dict) -> None:
    _fan_out(scrape.x_posts(), "x")


@handler("ingest_post")
def _ingest(payload: dict) -> None:
    if isinstance(payload.get("posted_at"), str):
        payload["posted_at"] = datetime.fromisoformat(payload["posted_at"])
    if payload.get("source") in READ_SOURCES:
        park(payload)  # read a few minutes later, several in one AI call (read_posts)
        return
    ingest_raw(payload, get_settings().max_post_age_days)


@handler("read_posts")
def _read_posts(payload: dict) -> None:
    from sonar.ingest import read_waiting

    log.info("read posts: %d new jobs", read_waiting())


@handler("match_job")
def _match_job(payload: dict) -> None:
    with session_scope() as s:
        n = matching.match_job(s, payload["job_id"])
    log.info("job %s matched %d students", payload["job_id"], n)


@handler("match_user")
def _match_user(payload: dict) -> None:
    with session_scope() as s:
        matching.match_user(s, payload["user_id"], payload.get("since_days", matching.BACKFILL_DAYS))


@handler("parse_resume")
def _parse_resume(payload: dict) -> None:
    from sonar.models import Profile
    from sonar.resumes import apply_parsed, estimate_years

    uid = payload["user_id"]
    try:
        with session_scope() as s:
            apply_parsed(s, uid)
            enqueue(s, "match_user", {"user_id": uid}, dedupe_key=f"match_user:{uid}")
    except Exception:
        # The AI is out of quota or down: fill the years from the text now, so matching
        # doesn't wait on it, and let the task retry for the rest.
        with session_scope() as s:
            from sonar import career

            p = s.get(Profile, uid)
            if p and p.resume_text:
                if not p.career_profile:
                    p.career_profile = career.analyze_resume(p.resume_text, p.resume_summary or "")
                if p.experience_years is None:
                    p.experience_years = estimate_years(p.resume_text)
                if p.experience_years is not None or p.career_profile:
                    enqueue(s, "match_user", {"user_id": uid}, dedupe_key=f"match_user:{uid}")
        raise


@handler("notify_matches")
def _notify(payload: dict) -> None:
    with session_scope() as s:
        actions.notify_matches(s, payload["user_id"], key_suffix=payload.get("key_suffix", ""))


@handler("deliver")
def _deliver(payload: dict) -> None:
    with session_scope() as s:
        deliver(s, payload["outbox_id"])


@handler("chat_event")
def _chat(payload: dict) -> None:
    bot.process(payload)


@handler("auto_apply_user")
def _auto_apply_user(payload: dict) -> None:
    n = actions.run_auto_apply(payload["user_id"])
    log.info("auto-apply for user %s: %d queued", payload["user_id"], n)


@handler("auto_apply")
def _auto_apply(payload: dict) -> None:
    """Older one-job tasks still in the queue: run the best-fit batch for that person instead."""
    actions.run_auto_apply(payload["user_id"])


@handler("send_application")
def _send_app(payload: dict) -> None:
    actions.send_application(payload["application_id"])


@handler("reextract")
def _reextract(payload: dict) -> None:
    from sonar.ingest import reextract_recent

    reextract_recent()


@handler("daily_digest")
def _daily_digest(payload: dict) -> None:
    with session_scope() as s:
        actions.send_digests(s)


@handler("checkout_reminders")
def _checkout_reminders(payload: dict) -> None:
    from sonar.services import mailer

    with session_scope() as s:
        mailer.remind_abandoned_checkouts(s)


@handler("free_contact_emails")
def _free_contact_emails(payload: dict) -> None:
    from sonar.services import free_contact_email

    free_contact_email.send_some()


@handler("job_alerts")
def _job_alerts(payload: dict) -> None:
    from sonar.services import job_alerts

    job_alerts.send_due()


@handler("followups_scan")
def _followups_scan(payload: dict) -> None:
    actions.process_followups()


@handler("followup")
def _followup(payload: dict) -> None:
    actions.followup(payload["application_id"])


@handler("send_referral")
def _send_ref(payload: dict) -> None:
    actions.send_referral(payload["request_id"])


@handler("find_referrers")
def _find_referrers(payload: dict) -> None:
    with session_scope() as s:
        found = actions.harvest_referrers_from_jobs(s, payload["company"], use_ai=True)
    if not found:
        posts = scrape.referrer_posts(payload["company"])
        with session_scope() as s:
            found = actions.save_referrers_from_posts(s, payload["company"], posts)
    with session_scope() as s:
        if found:
            msg = actions.request_referral(s, payload["user_id"], payload["job_id"])
            log.info("referral for %s: %s", payload["company"], msg)
        else:
            notify(s, payload["user_id"], f"no_referrer:{payload['user_id']}:{payload['job_id']}",
                   f"I couldn't find anyone at {payload['company']} who has posted that they give referrals. "
                   "Applying directly is your best move here.",
                   buttons=[{"label": "Apply for me", "data": f"af:{payload['job_id']}"}])


@handler("fetch_logos")
def _fetch_logos(payload: dict) -> None:
    from sonar.services import logos

    logos.fetch()


@handler("cleanup")
def _cleanup(payload: dict) -> None:
    from sqlalchemy import text

    with session_scope() as s:
        # High-volume scrape/match/index tasks carry large JSON payloads; 6h is plenty after completion.
        s.execute(text(
            "DELETE FROM tasks WHERE status='done' "
            "AND kind IN ('ingest_post', 'match_job', 'index_job', 'notify_matches') "
            "AND finished_at < now() - interval '6 hours'"
        ))
        s.execute(text("DELETE FROM tasks WHERE status='done' AND finished_at < now() - interval '3 days'"))
        s.execute(text(
            "DELETE FROM tasks WHERE status IN ('dead', 'failed') "
            "AND coalesce(finished_at, created_at) < now() - interval '14 days'"
        ))
        s.execute(text("DELETE FROM seen_posts WHERE seen_at < now() - interval '14 days'"))
        s.execute(text("DELETE FROM outbox WHERE status='sent' AND sent_at < now() - interval '30 days'"))


@handler("grade_interview")
def _grade_interview(payload: dict) -> None:
    from sonar.services import recruiting

    recruiting.grade_interview(payload["screening_id"])


@handler("grade_task")
def _grade_task(payload: dict) -> None:
    from sonar.services import recruiting

    recruiting.grade_task(payload["screening_id"])


@handler("index_job")
def _index_job(payload: dict) -> None:
    from sonar.services import google_indexing
    from sonar.web.deps import slugify

    with session_scope() as s:
        job = s.get(Job, payload["job_id"])
        if not job:
            return
        url = f"{get_settings().base_url.rstrip('/')}/jobs/{job.id}/{slugify((job.title or '') + ' ' + (job.company or ''))}"
        google = google_indexing.for_google(job)
    google_indexing.notify_job_url(url, google=google)
