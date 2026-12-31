"""Read whole company career pages, every job in every place, and save them in bulk.

    python -m sonar sync-boards                       # every board in the three boards files
    python -m sonar sync-boards --kind smartrecruiters --country in
    python -m sonar sync-boards --limit 50 --minutes 10

The three-hourly scrape (sonar.tasks scrape_boards) finds news in a few hundred companies and alerts people.
This is the other half: many more companies, once a day. Like backfill_remote it saves in bulk with no matching,
no alerts and no pings to search engines. Each run also renews `open_until` on the jobs an employer still lists;
a job that has left its page is not renewed, so it drops off our lists four days later.

SmartRecruiters, Breezy and Oracle need one more call per new job for the description. SmartRecruiters allows 10 calls a
second and we stay under that; each Oracle site gets at most 5 a second. Jobs we already have cost nothing.
"""

from __future__ import annotations

import codecs
import logging
import os
import re
import tempfile
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import httpx
from sqlalchemy import select, update

from sonar.db import session_scope
from sonar.models import Job
from sonar.services.backfill_remote import _save
from sonar.sources import boards
from sonar.sources.pay_grade import low_paid

log = logging.getLogger("sonar.board_sync")

BATCH = 400
# Each system has its own queue, so waiting for one doesn't hold up the others: companies read at the same time, and
# calls a second. On 29 Dec 2026, without this, Workable and Greenhouse refused 8,066 companies in one run.
LANES = {"smartrecruiters": (2, 8), "oracle": (2, 0), "greenhouse": (2, 4), "breezy": (2, 4)}
LANE = (1, 4)  # the rest
WORKABLE_WAIT = Path(tempfile.gettempdir()) / "hiringsonar-workable-wait"  # its time is when we may ask again
ALL = "*"  # in place of a company's name: everything the system has
TRIES = 5  # after a "too many requests", waiting 30 seconds, then 1, 2 and 4 minutes
ORACLE_CALLS_PER_SECOND = 5  # to any one employer's site
_JOB_NO = {  # a job's own number in its address
    "smartrecruiters": re.compile(r"/(\d{9,})(?:-|$|\?)"),
    "breezy": re.compile(r"^https://([^/]+)/p/([0-9a-f]+)"),
    "oracle": re.compile(r"^https://([^/]+)/.*/job/([^/?]+)"),
}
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

    def hold(self, seconds: float) -> None:
        """Told to slow down: nobody calls for a while, and then a little less often."""
        with self.lock:
            self.next = max(self.next, time.monotonic() + seconds)
            self.gap = min(self.gap * 1.25, 10)


class _Refused(Exception):
    """A system that still says "too many requests" after every wait: leave it alone until the next run."""


_paces: dict[str, _Pace] = {}  # one for each system, set at the start of a run


def _get(client: httpx.Client, pace: _Pace, url: str, params: dict | None = None) -> dict:
    for attempt in range(4):
        pace.wait()
        r = client.get(url, params=params)
        if r.status_code != 429:
            r.raise_for_status()
            return r.json()
        time.sleep(min(60, float(r.headers.get("retry-after") or 10 * (attempt + 1))))
    raise httpx.HTTPError(f"still told to slow down: {url}")


def _number(kind: str, url: str) -> str:
    m = _JOB_NO[kind].search(url)
    return "/".join(m.groups()) if m else ""


def _known(kind: str) -> dict[str, str]:
    """The employer's own job number -> our id, for every job we have from this system. Read once a run."""
    with session_scope() as s:
        rows = s.execute(select(Job.id, Job.post_url).where(Job.source == kind).execution_options(yield_per=5000))
        return {n: i for i, u in rows if (n := _number(kind, u))}


def _sr_item(name: str, j: dict, client: httpx.Client, pace: _Pace) -> dict:
    d = _get(client, pace, f"https://api.smartrecruiters.com/v1/companies/{name}/postings/{j['id']}")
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


def _sr_page(name: str, client: httpx.Client, pace: _Pace, offset: int, country: str) -> tuple[list[dict], int]:
    d = _get(client, pace, f"https://api.smartrecruiters.com/v1/companies/{name}/postings",
             {"limit": 100, "offset": offset, **({"country": country} if country else {})})
    return [{**j, "no": str(j["id"]), "title": j.get("name", ""), "at": j.get("releasedDate")} for j in d.get("content", [])], \
        d.get("totalFound") or 0


_ORACLE = "https://{}/hcmRestApi/resources/latest/recruitingCEJobRequisition"


def _oracle_page(name: str, client: httpx.Client, pace: _Pace, offset: int, country: str) -> tuple[list[dict], int]:
    host, _, site = name.partition("/")
    d = (_get(client, pace, _ORACLE.format(host) + "s", {
        "onlyData": "true", "expand": "requisitionList.secondaryLocations",
        "finder": f"findReqs;siteNumber={site},limit=200,offset={offset},sortBy=POSTING_DATES_DESC"}).get("items") or [{}])[0]
    return [{**j, "no": f"{host}/{j['Id']}", "title": j.get("Title", ""), "at": f"{j['PostedDate']}T00:00:00+00:00"}
            for j in d.get("requisitionList") or [] if j.get("PostedDate")], d.get("TotalJobsCount") or 0


def _oracle_item(name: str, j: dict, client: httpx.Client, pace: _Pace) -> dict:
    host, _, site = name.partition("/")
    d = (_get(client, pace, _ORACLE.format(host) + "Details", {
        "onlyData": "true", "expand": "all", "finder": f'ById;Id="{j["Id"]}",siteNumber={site}'}).get("items") or [{}])[0]
    # Only the fields the public page shows; the "Internal..." ones are for the employer's own staff.
    desc = "".join(f"<p>{d[k]}</p>" for k in ("ExternalDescriptionStr", "ExternalResponsibilitiesStr", "ExternalQualificationsStr",
                                             "CorporateDescriptionStr") if d.get(k))
    more = [x.get("Name") for x in j.get("secondaryLocations") or [] if x.get("Name")]
    loc = "; ".join(dict.fromkeys([j.get("PrimaryLocation") or "", *more]))[:180].strip("; ")
    if (j.get("WorkplaceTypeCode") or d.get("WorkplaceTypeCode")) == "ORA_REMOTE" and "remote" not in loc.lower():
        loc = f"{loc} (remote)".strip()
    return boards._raw("oracle", boards.NAMES.get(("oracle", name)) or host.split(".")[0], j["title"], loc,
                       f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{j['Id']}",
                       desc or j.get("ShortDescriptionStr") or "", d.get("ExternalPostedStartDate") or j["at"])


def _breezy_page(name: str, client: httpx.Client, pace: _Pace, offset: int, country: str) -> tuple[list[dict], int]:
    rows = _get(client, pace, f"https://{name}.breezy.hr/json")
    return [{**j, "no": f"{name}.breezy.hr/{j['id']}", "title": j.get("name", ""), "at": j.get("published_date")} for j in rows], len(rows)


def _breezy_item(name: str, j: dict, client: httpx.Client, pace: _Pace) -> dict:
    pace.wait()
    r = client.get(j["url"])
    r.raise_for_status()
    # The description is the block of that class, up to the form under it.
    m = re.search(r'<div[^>]*class="description"[^>]*>(.*?)(?:<div[^>]*class="[^"]*\b(?:apply|application|share)|<form|</section|<footer)', r.text, re.S)
    return boards._raw("breezy", boards.NAMES.get(("breezy", name)) or (j.get("company") or {}).get("name") or name.title(), j["title"],
                       boards.breezy_place(j), f"https://{name}.breezy.hr/p/{j['id']}", m[1] if m else "", j["at"], pay=j.get("salary") or "")


_PAGED = {"smartrecruiters": (_sr_page, _sr_item, 100), "oracle": (_oracle_page, _oracle_item, 200),
          "breezy": (_breezy_page, _breezy_item, 100_000)}


def _paged(kind: str, name: str, client: httpx.Client, country: str, deadline: float, have: dict[str, str]):
    """Yields each page's new jobs; renews the ones we have as it goes."""
    page, item, size = _PAGED[kind]
    pace, offset = _Pace(ORACLE_CALLS_PER_SECOND) if kind == "oracle" else _paces[kind], 0

    def full(j: dict) -> dict | None:
        try:
            return item(name, j, client, pace)
        except (httpx.HTTPError, ValueError, KeyError) as e:
            log.warning("%s %s %s: %s", kind, name, j["no"], str(e)[:120])
            return None

    with ThreadPoolExecutor(3) as pool:
        while time.monotonic() < deadline:
            rows, total = page(name, client, pace, offset, country)
            rows = [j for j in rows if wanted(j["title"], "") and not boards._too_old(j["at"], boards.REMOTE_MAX_AGE)]
            if still := [have[j["no"]] for j in rows if j["no"] in have]:
                until = datetime.now(timezone.utc) + boards.SEEN_FOR
                with session_scope() as s:
                    s.execute(update(Job), [{"id": i, "open_until": until} for i in still])
            yield [i for i in pool.map(full, [j for j in rows if j["no"] not in have]) if i], len(still)
            offset += size
            if offset >= total:
                return


def _seconds(retry_after: str | None) -> float:
    try:
        return min(float(retry_after or 0), 900)
    except ValueError:  # it may also be a date
        return 0


def _unzipped(f):
    z, chars = zlib.decompressobj(31), codecs.getincrementaldecoder("utf-8")("replace")
    while part := f.read(1 << 18):
        yield chars.decode(z.decompress(part))


def _workable(client: httpx.Client, feed: str = ""):
    """All of Workable in one download. Asked company by company it refuses us for hours (30 Dec 2026: 4,400 jobs
    instead of tens of thousands). Its rules for the feed: at most one download an hour, compressed; more than that and it
    blocks us for a day, so a refusal is remembered and nothing is asked again before then. The oldest jobs come first.
    feed: a copy already downloaded, to read instead."""
    with (open(feed, "rb") if feed else tempfile.TemporaryFile()) as f:
        if not feed:
            if time.time() < (WORKABLE_WAIT.stat().st_mtime if WORKABLE_WAIT.exists() else 0):
                raise _Refused("workable")
            size = 0
            try:
                with client.stream("GET", boards.WORKABLE_FEED, headers={"Accept-Encoding": "gzip"}, timeout=120) as r:
                    if r.status_code == 429:
                        until = time.time() + (float(r.headers.get("retry-after") or 0) or 86400)
                        WORKABLE_WAIT.touch()
                        os.utime(WORKABLE_WAIT, (until, until))
                        raise _Refused("workable")
                    r.raise_for_status()
                    for part in r.iter_raw():
                        size += f.write(part)
            except httpx.RemoteProtocolError:  # it hangs up on slow downloads: what came is still good
                log.warning("workable's feed stopped after %.0f MB; reading that much", size / 1e6)
            f.seek(0)
        batch: list[dict] = []
        for p in boards.workable_feed(_unzipped(f), wanted):
            batch.append(p)
            if len(batch) >= BATCH:
                yield batch, 0
                batch = []
        yield batch, 0


def _read(kind: str, name: str, client: httpx.Client, country: str, deadline: float, have: dict[str, str], feed: str = ""):
    if name == ALL:
        yield from _workable(client, feed)
        return
    if kind in _PAGED:
        yield from _paged(kind, name, client, country, deadline, have)
        return
    pace = _paces[kind]
    for attempt in range(TRIES):
        pace.wait()
        try:
            got = boards.FETCHERS[kind](name, client, wanted)
            break
        except httpx.HTTPStatusError as e:
            if e.response.status_code != 429:
                raise
            if attempt == TRIES - 1:
                raise _Refused(kind) from e
            pace.hold(max(_seconds(e.response.headers.get("retry-after")), 30 * 2 ** attempt))
    if real := boards.NAMES.get((kind, name)):
        for p in got:
            p["raw_text"] = p["raw_text"].replace(f" at {p['company']}\n", f" at {real}\n", 1)
            p["company"] = p["poster_name"] = real
    yield [p for p in got if p["posted_at"] and not boards._too_old(p["posted_at"], boards.REMOTE_MAX_AGE)], 0


def all_boards() -> list[tuple[str, str]]:
    # Board names ignore case ("BoschGroup" and "boschgroup" are one company). Workable's companies are all in one feed.
    named = {(k, n.lower()): (k, n) for f in (boards.MORE_FILE, boards.REMOTE_FILE, boards.BOARDS_FILE) for k, n in boards.load_boards(f)}
    return [("workable", ALL)] + [b for b in named.values() if b[0] != "workable"]


def _tidy() -> None:
    """After thousands of new and renewed rows Postgres needs this to count from the index alone; without it
    the job lists get several times slower until it gets round to it itself."""
    from sqlalchemy import text

    from sonar.db import engine

    with engine().connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        c.execute(text("VACUUM (ANALYZE) jobs"))


def run(kind: str = "", country: str = "", limit: int = 0, minutes: float = 0, feed: str = "") -> dict:
    logging.getLogger("httpx").setLevel(logging.WARNING)  # a line per call would fill the server's log
    deadline = time.monotonic() + minutes * 60 if minutes else float("inf")
    todo = [b for b in all_boards() if not kind or b[0] == kind]
    todo = todo[:limit] if limit else todo
    have = {k: _known(k) for k in _PAGED if any(b[0] == k for b in todo)}
    n = {"boards": 0, "of": len(todo), "added": 0, "renewed": 0, "failed": 0}
    lock, tidied = threading.Lock(), 0
    _paces.clear()
    _paces.update({k: _Pace(LANES.get(k, LANE)[1] or 1) for k, _ in todo})
    refused: set[str] = set()

    def one(board: tuple[str, str]) -> None:
        nonlocal tidied
        k, name = board
        if time.monotonic() >= deadline or k in refused:
            return
        added = renewed = failed = 0
        try:
            for items, still in _read(k, name, client, country, deadline, have.get(k, {}), feed):
                renewed += still
                for p in items:
                    p["entry"] = False  # read by rules: the free AI quota is for hiring posts
                    p["whole_board"] = True
                    p["raw_text"] = p["raw_text"].replace("\x00", "")  # Postgres refuses it
                for i in range(0, len(items), BATCH):
                    a, f = _save(items[i:i + BATCH])
                    added, renewed = added + a, renewed + f
        except _Refused:
            failed = 1
            refused.add(k)
            log.warning("%s still refuses after %s waits: left until the next run", k, TRIES - 1)
        except Exception as e:  # one dead board must not stop the rest
            failed = 1
            log.warning("board %s:%s failed: %s", k, name, str(e)[:200])
        with lock:
            n["boards"], n["added"], n["renewed"], n["failed"] = n["boards"] + 1, n["added"] + added, n["renewed"] + renewed, n["failed"] + failed
            tidy = (n["added"] + n["renewed"]) // 50_000 > tidied
            tidied += tidy
            if added or n["boards"] % 50 == 0:
                print(f"{n['boards']}/{len(todo)} {k}:{name} +{added:,} | added {n['added']:,}, renewed {n['renewed']:,}, "
                      f"failed {n['failed']}", flush=True)
        if tidy:
            _tidy()

    with httpx.Client(timeout=30, headers={"User-Agent": "HiringSonar/1.0 (job board)"}) as client:
        lanes: dict[str, list] = {}
        for b in todo:
            lanes.setdefault(b[0], []).append(b)
        pools = [(ThreadPoolExecutor(LANES.get(k, LANE)[0]), of) for k, of in lanes.items()]
        for done in [pool.map(one, of) for pool, of in pools]:
            list(done)
        for pool, _ in pools:
            pool.shutdown()
    _tidy()
    return n
