"""Hiring posts on Bluesky, through its official API.

Bluesky's public search endpoint refuses requests without a session, so this signs in
with an app password (Settings > Privacy and security > App passwords in Bluesky) set as
BSKY_HANDLE and BSKY_APP_PASSWORD. Without them, Bluesky is skipped.

Each run searches the newest posts for a few hiring phrases, in English, since a little
before the last run. Posts we already have are dropped later by URL, so overlapping runs
cost nothing. A session lasts about two hours; it is kept in memory and made again when
it runs out, well under Bluesky's limit on new sessions.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx

from sonar.settings import get_settings

log = logging.getLogger("sonar.sources.bluesky")

PDS = "https://bsky.social/xrpc"
QUERIES = ['"we\'re hiring"', '"we are hiring"', '"is hiring"', '"now hiring"', "#hiring", '"job opening"',
           '"join our team"', '"open role"']
LOOKBACK = timedelta(hours=3)  # each run reaches back past the last one, so a missed run loses nothing
TIMEOUT = 20

_session: dict = {}


class BlueskyError(Exception):
    pass


def enabled() -> bool:
    st = get_settings()
    return bool(st.bsky_handle and st.bsky_app_password)


def _login(client: httpx.Client) -> str:
    st = get_settings()
    r = client.post(f"{PDS}/com.atproto.server.createSession",
                    json={"identifier": st.bsky_handle, "password": st.bsky_app_password}, timeout=TIMEOUT)
    if r.status_code >= 400:
        raise BlueskyError(f"Bluesky sign-in failed ({r.status_code}): {r.text[:200]}")
    _session.update(jwt=r.json()["accessJwt"], until=time.monotonic() + 90 * 60)
    return _session["jwt"]


def _token(client: httpx.Client, fresh: bool = False) -> str:
    if not fresh and _session.get("jwt") and _session.get("until", 0) > time.monotonic():
        return _session["jwt"]
    return _login(client)


def _search(client: httpx.Client, q: str, since: datetime) -> Optional[list[dict]]:
    params = {"q": q, "sort": "latest", "lang": "en", "limit": 100, "since": since.strftime("%Y-%m-%dT%H:%M:%SZ")}
    for attempt in range(2):
        r = client.get(f"{PDS}/app.bsky.feed.searchPosts", params=params, timeout=TIMEOUT,
                       headers={"Authorization": f"Bearer {_token(client, fresh=attempt > 0)}"})
        if attempt == 0 and (r.status_code == 401 or (r.status_code == 400 and "xpired" in r.text)):
            continue  # the session ran out: sign in again once
        if r.status_code == 429:
            log.warning("Bluesky rate limit on %r; stopping this run", q)
            return None
        if r.status_code >= 400:
            raise BlueskyError(f"Bluesky search {q!r} -> {r.status_code}: {r.text[:200]}")
        return r.json().get("posts", [])
    return []


def _full_text(record: dict) -> str:
    """The post's text with shortened links put back in full (Bluesky shows 'site.com/jo...')."""
    text = record.get("text", "") or ""
    raw = text.encode("utf-8")
    links = []
    for f in record.get("facets") or []:
        uri = next((x.get("uri") for x in f.get("features") or []
                    if x.get("$type") == "app.bsky.richtext.facet#link" and x.get("uri")), None)
        idx = f.get("index") or {}
        if uri and isinstance(idx.get("byteStart"), int) and isinstance(idx.get("byteEnd"), int):
            links.append((idx["byteStart"], idx["byteEnd"], uri))
    for start, end, uri in sorted(links, reverse=True):
        if 0 <= start < end <= len(raw):
            raw = raw[:start] + uri.encode("utf-8") + raw[end:]
    return raw.decode("utf-8", "replace")


# Bluesky has many joke and parody accounts that "hire" for made-up places.
_FICTION = re.compile(
    r"\b(starfleet|star\s*fleet|tranquility base|hogwarts|ministry of magic|wayne enterprises|stark industries|"
    r"umbrella corporation|aperture science|black mesa|weyland[- ]yutani|cyberdyne|dunder mifflin|initech|hooli|"
    r"pied piper|monsters,? inc|wonka|galactic empire|rebel alliance|death star|the shire|mordor|gotham|"
    r"springfield nuclear|vault[- ]tec|shinra|los pollos hermanos|sterling cooper|bluth company|krusty krab)\b", re.I)
# Job-feed bots repost real openings and stay; parody and role-play accounts go.
_NOT_A_PERSON = re.compile(r"\b(parody|satire|satirical|fictional|joke account|shitpost(?:s|ing)?|role-?play)\b", re.I)


def is_joke_or_bot(post: dict) -> bool:
    """A parody or satire account, or a post about a made-up company."""
    author = post.get("author") or {}
    who = " ".join([author.get("displayName") or "", (author.get("handle") or "").replace(".", " "),
                    author.get("description") or ""])
    if _NOT_A_PERSON.search(who):
        return True
    labels = [lbl.get("val", "") for lbl in (author.get("labels") or []) + (post.get("labels") or [])]
    if any(v in ("parody", "satire", "spam") for v in labels):
        return True
    return bool(_FICTION.search((post.get("record") or {}).get("text", "") or ""))


def to_raw(post: dict) -> Optional[dict]:
    """One searchPosts result -> the raw post dict sonar.ingest takes."""
    uri = post.get("uri", "")
    author = post.get("author") or {}
    record = post.get("record") or {}
    handle = author.get("handle", "")
    if not (uri.startswith("at://") and handle and record.get("text")):
        return None
    if record.get("reply"):
        return None  # replies are conversation, not openings
    if is_joke_or_bot(post):
        return None
    rkey = uri.rsplit("/", 1)[-1]
    try:
        posted = datetime.fromisoformat((record.get("createdAt") or post.get("indexedAt") or "").replace("Z", "+00:00"))
    except ValueError:
        posted = datetime.now(timezone.utc)
    if posted.tzinfo is None:
        posted = posted.replace(tzinfo=timezone.utc)
    return {
        "raw_text": _full_text(record),
        "post_url": f"https://bsky.app/profile/{handle}/post/{rkey}",
        "poster_name": author.get("displayName") or handle,
        "poster_headline": f"@{handle} on Bluesky",
        "poster_url": f"https://bsky.app/profile/{handle}",
        "source": "bluesky",
        "posted_at": min(posted, datetime.now(timezone.utc)),
    }


def bluesky_posts(now: Optional[datetime] = None) -> list[dict]:
    if not enabled():
        return []
    since = (now or datetime.now(timezone.utc)) - LOOKBACK
    seen, out = set(), []
    with httpx.Client() as client:
        for q in QUERIES:
            try:
                posts = _search(client, q, since)
            except BlueskyError:
                log.exception("Bluesky search failed")
                break
            if posts is None:  # rate-limited: stop the run instead of hammering remaining queries
                break
            for p in posts:
                raw = to_raw(p)
                if raw and raw["post_url"] not in seen:
                    seen.add(raw["post_url"])
                    out.append(raw)
    log.info("bluesky: %d posts", len(out))
    return out
