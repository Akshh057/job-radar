"""Read whole company career pages, every job in every place, and save them in bulk.

    python -m sonar sync-boards                       # every board in the three boards files
    python -m sonar sync-boards --kind smartrecruiters --country in
    python -m sonar sync-boards --limit 50 --minutes 10

The three-hourly scrape (sonar.tasks scrape_boards) finds news in a few hundred companies and alerts people.
This is the other half: many more companies, once a day. Like backfill_remote it saves in bulk with no matching,
no alerts and no pings to search engines. Each run also renews `open_until` on the jobs an employer still lists;
a job that has left its page is not renewed, so it drops off our lists four days later.

SmartRecruiters needs one more call per new job for the description. Its public API allows 10 calls a second;
we stay under that, and jobs we already have cost nothing.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import httpx
from sqlalchemy import select, update

from sonar.db import session_scope
from sonar.models import Job
from sonar.services.backfill_remote import _save
from sonar.sources import boards
from sonar.sources.pay_grade import low_paid

log = logging.getLogger("sonar.board_sync")

BATCH = 400
SR_CALLS_PER_SECOND = 8
_SR_ID = re.compile(r"/(\d{9,})(?:-|$|\?)")
_LEAVE_OUT = re.compile(  # paid surveys and unpaid work dressed as jobs
    r"\b(?:research (?:panel|participants?)|paid (?:survey|research|focus group)|survey (?:taker|participant)|focus group|"
    r"opinion research|market research[- ]participant|(?:event|conference|hospice|unpaid)[\w ]* volunteers?|volunteer \(unpaid\))\b", re.I)


def wanted(title: str, location: str) -> bool:
    return bool((title or "").strip()) and not _LEAVE_OUT.search(title) and not low_paid(title)


class _Pace:
    """At most `rate` calls a second, over all threads."""

    def __init__(self, rate: float):
        self.gap, self.next, self.lock = 1 / rate, 0.0, threading.Lock()

    def wait(self) -> None:
        with self.lock:
            now = time.monotonic()
            self.next = max(self.next + self.gap, now)
            pause = self.next - now
        if pause > 0:
            time.sleep(pause)


_sr_pace = _Pace(SR_CALLS_PER_SECOND)


def _sr_get(client: httpx.Client, url: str, params: dict | None = None) -> dict:
    for attempt in range(4):
        _sr_pace.wait()
        r = client.get(url, params=params)
        if r.status_code != 429:
            r.raise_for_status()
            return r.json()
        time.sleep(min(60, float(r.headers.get("retry-after") or 10 * (attempt + 1))))
    raise httpx.HTTPError(f"still told to slow down: {url}")


def _sr_have(name: str) -> dict[str, str]:
    """SmartRecruiters' own job number -> our id, for the jobs we have from this company."""
    prefix = f"https://jobs.smartrecruiters.com/{name}/".lower()
    with session_scope() as s:
        rows = s.execute(select(Job.id, Job.post_url).where(
            Job.source == "smartrecruiters", Job.post_url.ilike(prefix.replace("_", r"\_") + "%"))).all()
    return {m[1]: i for i, u in rows if (m := _SR_ID.search(u))}


def _sr_item(name: str, j: dict, client: httpx.Client) -> dict | None:
    try:
        d = _sr_get(client, f"https://api.smartrecruiters.com/v1/companies/{name}/postings/{j['id']}")
    except (httpx.HTTPError, ValueError) as e:
        log.warning("smartrecruiters %s/%s: %s", name, j.get("id"), e)
        return None
    sections = (d.get("jobAd") or {}).get("sections") or {}
    desc = "".join(f"<h3>{(sections.get(k) or {}).get('title', '')}</h3>{(sections.get(k) or {}).get('text', '')}"
                   for k in ("jobDescription", "qualifications", "additionalInformation", "companyDescription"))
    where = j.get("location") or {}
    loc = where.get("fullLocation") or ""
    if where.get("remote") and "remote" not in loc.lower():
        loc = f"{loc} (remote)".strip()
    company = (j.get("company") or {}).get("name") or name
    url = d.get("postingUrl") or f"https://jobs.smartrecruiters.com/{name}/{j['id']}"
    return boards._raw("smartrecruiters", company.title() if company.isupper() and len(company) > 5 else company,
                       j["name"], loc, url, desc, j.get("releasedDate"))


def _smartrecruiters(name: str, client: httpx.Client, country: str, deadline: float):
    """Yields lists of new jobs; renews the ones we have as it goes."""
    base, offset, have = f"https://api.smartrecruiters.com/v1/companies/{name}/postings", 0, _sr_have(name)
    with ThreadPoolExecutor(4) as pool:
        while time.monotonic() < deadline:
            page = _sr_get(client, base, {"limit": 100, "offset": offset, **({"country": country} if country else {})})
            rows = [j for j in page.get("content", []) if wanted(j.get("name", ""), "")
                    and not boards._too_old(j.get("releasedDate"), boards.REMOTE_MAX_AGE)]
            if still := [have[str(j["id"])] for j in rows if str(j["id"]) in have]:
                until = datetime.now(timezone.utc) + boards.SEEN_FOR
                with session_scope() as s:
                    s.execute(update(Job), [{"id": i, "open_until": until} for i in still])
            new = [j for j in rows if str(j["id"]) not in have]
            yield [i for i in pool.map(lambda j: _sr_item(name, j, client), new) if i], len(still)
            offset += 100
            if offset >= (page.get("totalFound") or 0):
                return


def _read(kind: str, name: str, client: httpx.Client, country: str, deadline: float):
    if kind == "smartrecruiters":
        yield from _smartrecruiters(name, client, country, deadline)
        return
    got = boards.FETCHERS[kind](name, client, wanted)
    if real := boards.NAMES.get((kind, name)):
        for p in got:
            p["raw_text"] = p["raw_text"].replace(f" at {p['company']}\n", f" at {real}\n", 1)
            p["company"] = p["poster_name"] = real
    yield [p for p in got if p["posted_at"] and not boards._too_old(p["posted_at"], boards.REMOTE_MAX_AGE)], 0


def all_boards() -> list[tuple[str, str]]:
    # Board names ignore case ("BoschGroup" and "boschgroup" are one company).
    return list({(k, n.lower()): (k, n) for f in (boards.MORE_FILE, boards.REMOTE_FILE, boards.BOARDS_FILE) for k, n in boards.load_boards(f)}.values())


def _tidy() -> None:
    """After thousands of new and renewed rows Postgres needs this to count from the index alone; without it
    the job lists get several times slower until it gets round to it itself."""
    from sqlalchemy import text

    from sonar.db import engine

    with engine().connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        c.execute(text("VACUUM (ANALYZE) jobs"))


def run(kind: str = "", country: str = "", limit: int = 0, minutes: float = 0) -> dict:
    deadline = time.monotonic() + minutes * 60 if minutes else float("inf")
    todo = [b for b in all_boards() if not kind or b[0] == kind]
    todo = todo[:limit] if limit else todo
    added = renewed = failed = done = tidied = 0
    with httpx.Client(timeout=30, headers={"User-Agent": "HiringSonar/1.0 (job board)"}) as client:
        for k, name in todo:
            if time.monotonic() >= deadline:
                break
            here = 0
            try:
                for items, still in _read(k, name, client, country, deadline):
                    renewed += still
                    for p in items:
                        p["entry"] = False  # read by rules: the free AI quota is for hiring posts
                        p["whole_board"] = True
                        p["raw_text"] = p["raw_text"].replace("\x00", "")  # Postgres refuses it
                    for i in range(0, len(items), BATCH):
                        a, f = _save(items[i:i + BATCH])
                        here, renewed = here + a, renewed + f
            except Exception as e:  # one dead board must not stop the rest
                failed += 1
                log.warning("board %s:%s failed: %s", k, name, str(e)[:200])
            added, done = added + here, done + 1
            if (added + renewed) // 50_000 > tidied:
                tidied = (added + renewed) // 50_000
                _tidy()
            print(f"{done}/{len(todo)} {k}:{name} +{here:,} | added {added:,}, renewed {renewed:,}, failed {failed}", flush=True)
    _tidy()
    return {"boards": done, "of": len(todo), "added": added, "renewed": renewed, "failed": failed}
