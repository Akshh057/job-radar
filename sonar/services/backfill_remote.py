"""Read a remote feed from end to end once, for the jobs we never saw while reading only its newest pages.

    python -m sonar backfill-remote            # the whole Himalayas feed, about 40 minutes
    python -m sonar backfill-remote --pages 50

Jobs open only to people in the US are left out: we have more of those than anyone reads. Rows go in in bulk,
with no matching, no alerts and no pings to search engines, since none of this is news.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from sonar import ingest, quality
from sonar.db import session_scope
from sonar.models import Job
from sonar.services import logos
from sonar.sources import feeds

log = logging.getLogger("sonar.backfill")
OLDEST = timedelta(days=90)


def _save(items: list[dict]) -> tuple[int, int]:
    """New rows added, and rows we had whose countries or closing date were filled in."""
    by_id = {ingest.job_id_for(i["post_url"]): i for i in items}
    with session_scope() as s:
        have = dict(s.execute(select(Job.id, Job.open_to).where(Job.id.in_(by_id))).all())
        fix = [{"id": i, "open_until": by_id[i]["open_until"], "open_to": by_id[i].get("open_to") or list(have[i] or [])} for i in have]
        if fix:
            s.execute(update(Job), fix)
        rows = []
        for i, item in by_id.items():
            if i not in have and (job := ingest.build_job(item, 365)):
                logos.want(s, job.get("company", ""), job.pop("company_logo", "") or "")
                job = quality.for_dict(job)
                rows.append({**job, "dedupe_key": ingest.dedupe_key(job.get("company", ""), job.get("title", ""))})
        if rows:
            s.execute(insert(Job).values(rows).on_conflict_do_nothing())
            quality.mark_repeats(s, [r["group_key"] for r in rows])
        return len(rows), len(fix)


def run(pages: int = 8000, pause: float = 0.05) -> dict:
    oldest = datetime.now(timezone.utc) - OLDEST
    added = fixed = read = page = 0
    cursor, batch, tries = "", [], 0
    with httpx.Client(timeout=30, headers={"User-Agent": "HiringSonar/1.0 (job board)"}) as client:
        while page < pages:
            try:
                cursor_next, jobs = next(iter(feeds.himalayas_pages(client, 1, cursor)))
                tries = 0
            except (httpx.HTTPError, ValueError) as e:
                tries += 1
                if tries > 6:
                    log.warning("backfill stopped at page %s: %s", page, e)
                    break
                time.sleep(5 * tries)
                continue
            page += 1
            read += len(jobs)
            items = [i for j in jobs if (i := feeds._himalayas_item(j))]
            batch += [i for i in items if i["posted_at"] and i["posted_at"] >= oldest and i["open_to"] != ["us"]]
            done = not cursor_next or not jobs or all(i["posted_at"] and i["posted_at"] < oldest for i in items)
            if len(batch) >= 400 or done and batch:
                a, f = _save(batch)
                added, fixed, batch = added + a, fixed + f, []
                print(f"page {page}: read {read:,}, added {added:,}, refreshed {fixed:,}", flush=True)
            if done:
                break
            cursor = cursor_next
            time.sleep(pause)
    return {"pages": page, "read": read, "added": added, "refreshed": fixed}
