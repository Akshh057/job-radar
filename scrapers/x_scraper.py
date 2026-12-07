"""Hiring posts on X, found without the paid X API or any login.

1. Google News search, limited to x.com, finds recent hiring posts (the same way LinkedIn
   posts are found).
2. X's public embed endpoint (what websites use to show an embedded post) gives the text,
   the author and the time. Posts longer than ~280 characters come back cut short; the
   rest stays on X, and the job keeps the link to it.
"""

from __future__ import annotations

import html
import re
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

import requests

from scrapers.linkedin_scraper import decode_gnews, fetch_rss_feed_items

EMBED_URL = "https://cdn.syndication.twimg.com/tweet-result"
_STATUS = re.compile(r"^https?://(?:www\.|mobile\.)?(?:x|twitter)\.com/([A-Za-z0-9_]{1,15})/status/(\d{5,25})")
TWITTER_EPOCH_MS = 1288834974657
# Hiring on X is busy in countries we don't serve. Posts plainly for those places are dropped
# here, before the AI reads them (each read spends free-tier quota).
_ELSEWHERE = re.compile(
    r"₦|\bnaira\b|\bNGN\b|\b(?:lagos|abuja|ibadan|port harcourt|nigeria|nigerian)\b|"
    r"\b(?:accra|ghana|nairobi|kenya|kampala|uganda|johannesburg|cape town|south africa)\b|"
    r"#?\bloker\w*|\blowongan\b|\b(?:jakarta|indonesia|surabaya|bandung|malang)\b|\bRp\.?\s?\d|"
    r"\b(?:karachi|lahore|islamabad|pakistan|PKR)\b|\b(?:manila|philippines)\b|₱|"
    r"\b(?:dhaka|bangladesh|colombo|sri lanka|kathmandu|nepal)\b",
    re.I)


def out_of_market(text: str) -> bool:
    return bool(_ELSEWHERE.search(text or ""))


def status_url(url: str) -> Optional[tuple[str, str, str]]:
    """(clean url, handle, post id) for an x.com post address, else None. Drops /photo/1 and ?s=20."""
    m = _STATUS.match(url or "")
    if not m or m.group(1).lower() in ("i", "search", "home", "explore"):
        return None
    handle, tid = m.group(1), m.group(2)
    return f"https://x.com/{handle}/status/{tid}", handle, tid


def post_time(tid: str) -> Optional[datetime]:
    """X post ids carry their creation time (milliseconds since 4 Nov 2010) in the top bits."""
    try:
        return datetime.fromtimestamp(((int(tid) >> 22) + TWITTER_EPOCH_MS) / 1000, tz=timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def _text(data: Dict[str, Any]) -> str:
    text = html.unescape(data.get("text") or "")
    for u in (data.get("entities") or {}).get("urls") or []:  # t.co links -> where they go
        if u.get("url") and u.get("expanded_url"):
            text = text.replace(u["url"], u["expanded_url"])
    for m in (data.get("entities") or {}).get("media") or []:
        if m.get("url"):
            text = text.replace(m["url"], "")
    text = text.strip()
    if data.get("note_tweet") and not text.endswith("…"):
        text += "…"  # a long post: X only gives the start
    return text


def fetch_post(tid: str, session: Optional[requests.Session] = None) -> Optional[Dict[str, Any]]:
    """Text, author and time of one public post, from X's embed endpoint."""
    get = (session or requests).get
    try:
        r = get(EMBED_URL, params={"id": tid, "token": "a", "lang": "en"},
                headers={"User-Agent": "Mozilla/5.0 (compatible; HiringSonar/1.0; +https://hiringsonar.com)"},
                timeout=(5, 10))
    except requests.RequestException:
        return None
    if r.status_code != 200:
        return None
    try:
        data = r.json()
    except ValueError:
        return None
    if data.get("__typename") not in (None, "Tweet") or not data.get("text"):
        return None  # deleted, protected or age-restricted
    return data


def discover_x_posts(
    queries: List[str],
    is_job_seen_fn: Callable[[str], bool],
    max_per_query: int = 40,
    max_age_days: float = 2.0,
    polite_delay: float = 0.4,
    deadline: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """New hiring posts on X as raw post dicts for sonar.ingest.ingest_raw."""
    out: List[Dict[str, Any]] = []
    seen: set[str] = set()
    now = datetime.now(timezone.utc)
    session = requests.Session()
    for query in queries:
        if deadline and time.monotonic() > deadline:
            break
        for item in fetch_rss_feed_items(query, max_items=max_per_query):
            found = status_url(decode_gnews(item["rss_link"]) or "")
            if not found:
                continue
            url, handle, tid = found
            if url in seen:
                continue
            seen.add(url)
            when = post_time(tid)
            if when and (now - when).total_seconds() > max_age_days * 86400:
                continue
            if is_job_seen_fn(url):
                continue
            data = fetch_post(tid, session)
            time.sleep(polite_delay)
            if not data:
                continue
            text = _text(data)
            if out_of_market(text):
                continue
            user = data.get("user") or {}
            created = data.get("created_at")
            try:
                posted = datetime.fromisoformat(created.replace("Z", "+00:00")) if created else when
            except ValueError:
                posted = when
            out.append({
                "raw_text": text,
                "post_url": url,
                "poster_name": user.get("name", ""),
                "poster_headline": f"@{user.get('screen_name') or handle} on X",
                "poster_url": f"https://x.com/{user.get('screen_name') or handle}",
                "source": "x",
                "posted_at": posted or now,
            })
    out.sort(key=lambda p: p["posted_at"], reverse=True)
    return out
