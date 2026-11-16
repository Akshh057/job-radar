"""Source adapters. Each returns raw post dicts for sonar.ingest.ingest_raw:
{raw_text, post_url, poster_name, poster_headline, poster_url, source, posted_at?}
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import httpx

from sonar.ingest import job_exists
from sonar.settings import get_settings
from sonar.sources.queries import X_QUERY, linkedin_queries

log = logging.getLogger("sonar.sources")


def linkedin_posts(queries: list[str] | None = None, max_per_query: int = 25) -> list[dict]:
    from scrapers.linkedin_scraper import discover_new_posts

    posts = discover_new_posts(
        queries=queries or linkedin_queries(),
        is_job_seen_fn=job_exists,
        max_per_query=max_per_query,
        polite_delay=0.8,
        max_age_days=get_settings().max_post_age_days,
    )
    for p in posts:
        p["source"] = "linkedin"
    return posts


def hn_posts(max_comments: int = 80) -> list[dict]:
    from scrapers.hn_scraper import fetch_single_comment, get_latest_who_is_hiring_thread, parse_hn_comment

    thread = get_latest_who_is_hiring_thread()
    if not thread:
        return []
    ids = [cid for cid in thread.get("kids", [])[:max_comments]
           if not job_exists(f"https://news.ycombinator.com/item?id={cid}")]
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
    """X API v2 recent search. Needs a paid X API plan (X_BEARER_TOKEN)."""
    token = get_settings().x_bearer_token
    if not token:
        return []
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


def referrer_posts(company: str) -> list[dict]:
    """LinkedIn posts where someone at `company` offers referrals."""
    from scrapers.linkedin_scraper import discover_new_posts
    from sonar.sources.queries import referrer_queries

    return discover_new_posts(
        queries=referrer_queries(company),
        is_job_seen_fn=lambda _u: False,
        max_per_query=15,
        polite_delay=0.8,
        max_age_days=45,
    )
