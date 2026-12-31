"""Source adapters. Each returns raw post dicts for sonar.ingest.ingest_raw:
{raw_text, post_url, poster_name, poster_headline, poster_url, source, posted_at?}
"""

from __future__ import annotations

import logging
import re
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timezone

import httpx

from sonar.ingest import existing_job_urls, job_exists, post_seen
from sonar.ingest import job_exists as _default_job_exists
from sonar.settings import get_settings
from sonar.sources.queries import X_QUERY, linkedin_queries, x_queries

log = logging.getLogger("sonar.sources")


_abroad_at = float("-inf")


def _linkedin_round() -> list[str]:
    """India's searches every time, the rest once an hour: they bring a few jobs a day, and Google cuts us off for 20
    minutes when we ask too much."""
    global _abroad_at
    if time.monotonic() - _abroad_at >= 3600:
        _abroad_at = time.monotonic()
        return linkedin_queries()
    return linkedin_queries(abroad=False)


def linkedin_posts(queries: list[str] | None = None, max_per_query: int = 40) -> list[dict]:
    from scrapers.linkedin_scraper import discover_new_posts

    posts = discover_new_posts(
        queries=queries or _linkedin_round(),
        is_job_seen_fn=post_seen,
        max_per_query=max_per_query,
        polite_delay=0.8,
        max_age_days=get_settings().max_post_age_days,
    )
    for p in posts:
        p["source"] = "linkedin"
    return posts


def hn_posts(max_comments: int = 1000) -> list[dict]:
    """New top-level comments in this month's "Ask HN: Who is hiring?" thread. The thread gets
    400 to 700 of them through the month, so every one we don't have yet is read, not only the
    first few (with 80, the source went quiet once those were saved)."""
    from scrapers.hn_scraper import fetch_single_comment, get_latest_who_is_hiring_thread, parse_hn_comment

    thread = get_latest_who_is_hiring_thread()
    if not thread:
        return []
    kids = thread.get("kids", [])[:max_comments]
    urls = [f"https://news.ycombinator.com/item?id={cid}" for cid in kids]
    if job_exists is _default_job_exists:
        seen = existing_job_urls(urls)
        ids = [cid for cid, u in zip(kids, urls) if u not in seen]
    else:
        ids = [cid for cid, u in zip(kids, urls) if not job_exists(u)]
    out = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        for raw in ex.map(fetch_single_comment, ids):
            parsed = parse_hn_comment(raw) if raw else None
            if not parsed:
                continue
            out.append({
                "raw_text": parsed["raw_text"],
                "post_url": parsed["post_url"],
                "poster_name": parsed["poster_name"],
                "poster_headline": parsed["poster_title"],
                "poster_url": parsed["poster_url"],
                "source": "hn",
                "posted_at": datetime.fromisoformat(parsed["posted_at"]),
                "parsed": parsed,
            })
    return out


def x_posts(max_results: int = 50) -> list[dict]:
    """Hiring posts on X. Free by default: Google News finds them and X's public embed endpoint
    reads them. With X_BEARER_TOKEN set, the paid X API search is used instead."""
    token = get_settings().x_bearer_token
    if not token:
        from scrapers.x_scraper import discover_x_posts

        return discover_x_posts(x_queries(), is_job_seen_fn=post_seen,
                                max_age_days=get_settings().max_post_age_days,
                                deadline=time.monotonic() + 15 * 60)
    r = httpx.get(
        "https://api.x.com/2/tweets/search/recent",
        params={
            "query": X_QUERY,
            "max_results": max(10, min(max_results, 100)),
            "tweet.fields": "created_at,author_id",
            "expansions": "author_id",
            "user.fields": "name,username,description",
        },
        headers={"Authorization": f"Bearer {token}"},
        timeout=20,
    )
    r.raise_for_status()
    data = r.json()
    users = {u["id"]: u for u in data.get("includes", {}).get("users", [])}
    out = []
    for t in data.get("data", []):
        u = users.get(t["author_id"], {})
        url = f"https://x.com/{u.get('username', 'i')}/status/{t['id']}"
        if job_exists(url):
            continue
        out.append({
            "raw_text": t["text"],
            "post_url": url,
            "poster_name": u.get("name", ""),
            "poster_headline": u.get("description", ""),
            "poster_url": f"https://x.com/{u.get('username', '')}",
            "source": "x",
            "posted_at": datetime.fromisoformat(t["created_at"].replace("Z", "+00:00")) if t.get("created_at") else datetime.now(timezone.utc),
        })
    return out


_REF_SPAM = re.compile(
    r"\b(?:podcast|bni|open\s*to\s*work|newsletter|referral\s+strategy|beyond\s+referrals|"
    r"referral\s+program|affiliate|cannot\s+refer|can['’]?t\s+refer|looking\s+for\s+(?:a\s+)?referral)\b",
    re.I,
)
_REF_HINT = re.compile(r"\b(?:refer|referral|referring|hiring|resume|cv|dm\s+me)\b", re.I)


def referrer_posts(company: str, max_seconds: float = 18.0) -> list[dict]:
    """Fast, pre-filtered LinkedIn search for employees at `company` offering referrals."""
    from scrapers.linkedin_scraper import (
        fetch_linkedin_post_details, fetch_rss_feed_items, get_linkedin_post_age_days, resolve_linkedin_url,
    )
    from sonar.ai import normalise_company
    from sonar.sources.queries import referrer_queries

    deadline = time.monotonic() + max_seconds
    co_key = normalise_company(company)
    co_low = (company or "").strip().lower()

    candidates: list[tuple[int, dict]] = []
    seen_rss: set[str] = set()
    for q in referrer_queries(company):
        if time.monotonic() >= deadline - 4.0:
            break
        for item in fetch_rss_feed_items(q, max_items=18):
            link = item.get("rss_link", "")
            title = item.get("title", "")
            if not link or link in seen_rss or _REF_SPAM.search(title):
                continue
            seen_rss.add(link)
            t_low = title.lower()
            score = (3 if (co_low and co_low in t_low) or (co_key and co_key in re.sub(r"[^a-z0-9]+", "", t_low)) else 0)
            score += (2 if re.search(r"\brefer(?:ral|rals|ring)?\b", title, re.I) else (1 if _REF_HINT.search(title) else 0))
            candidates.append((score, item))

    candidates.sort(key=lambda pair: -pair[0])
    # Only resolve the most relevant items so searches finish within max_seconds.
    top = [item for _, item in candidates[:10]]
    if not top or time.monotonic() >= deadline:
        return []

    def _resolve(item: dict) -> dict | None:
        if time.monotonic() >= deadline:
            return None
        url = resolve_linkedin_url(item["rss_link"])
        if not url:
            return None
        age = get_linkedin_post_age_days(url)
        if age is not None and age > 90:
            return None
        if time.monotonic() >= deadline:
            return None
        return fetch_linkedin_post_details(url)

    out: list[dict] = []
    seen_urls: set[str] = set()
    ex = ThreadPoolExecutor(max_workers=4)
    try:
        pending = {ex.submit(_resolve, item) for item in top}
        while pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            done, pending = wait(pending, timeout=remaining, return_when=FIRST_COMPLETED)
            if not done:
                break
            for fut in done:
                try:
                    post = fut.result()
                except Exception:
                    continue
                if post and post.get("post_url") not in seen_urls:
                    seen_urls.add(post["post_url"])
                    out.append(post)
    finally:
        # Never block past deadline waiting on hung network sockets.
        ex.shutdown(wait=False, cancel_futures=True)
    return out
