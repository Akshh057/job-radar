"""
LinkedIn Post Scraper for HiringSonar.
Monitors public LinkedIn founder & hiring posts via high-speed Google News indexing
and resolves posts to full public OpenGraph metadata without requiring login or risking bans.
Strictly enforces recency windows to eliminate stale or years-old posts.
"""

import time
import random
import urllib.parse
import re
import os
from datetime import datetime, timezone
from typing import List, Dict, Any, Optional
import requests
from bs4 import BeautifulSoup
import googlenewsdecoder

USER_AGENTS = [
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:122.0) Gecko/20100101 Firefox/122.0"
]

def get_proxies() -> Optional[Dict[str, str]]:
    """Optional proxy routing for production datacenter deployments."""
    proxy = os.getenv("SCRAPER_PROXY", "").strip()
    if proxy:
        return {"http": proxy, "https": proxy}
    return None

def get_headers() -> Dict[str, str]:
    return {
        "User-Agent": random.choice(USER_AGENTS),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "DNT": "1"
    }

def get_linkedin_post_age_days(url: str) -> Optional[float]:
    """
    Decodes the 64-bit snowflake ID from a LinkedIn URL to compute exact post age.
    First 42 bits are the UNIX epoch timestamp in milliseconds.
    """
    m = re.search(r'activity-(\d+)', url)
    if not m:
        return None
    act_id = int(m.group(1))
    ms = act_id >> 22
    try:
        dt = datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)
        now = datetime.now(timezone.utc)
        return (now - dt).total_seconds() / 86400.0
    except Exception:
        return None

# Google News answers 429 once we ask too often; asking again only extends it (227 refusals
# on 20 Dec, all in a row within each run). After one, every query waits out the pause.
RSS_PAUSE_SECONDS = 20 * 60
_rss_paused_until = 0.0


def rss_paused() -> bool:
    return time.monotonic() < _rss_paused_until


def fetch_rss_feed_items(query: str, max_items: int = 40) -> List[Dict[str, str]]:
    """Query Google News RSS for freshly indexed LinkedIn posts."""
    global _rss_paused_until
    if rss_paused():
        return []
    # Ensure time window is always appended if not already present
    if "when:" not in query:
        query = f"{query} when:1d"
        
    encoded_query = urllib.parse.quote(query)
    url = f"https://news.google.com/rss/search?q={encoded_query}&hl=en-US&gl=US&ceid=US:en"
    
    try:
        resp = requests.get(url, headers=get_headers(), proxies=get_proxies(), timeout=(5, 8))
        if resp.status_code == 429:
            _rss_paused_until = time.monotonic() + RSS_PAUSE_SECONDS
            print(f"[Scraper] Google RSS returned 429; pausing RSS queries for {RSS_PAUSE_SECONDS // 60} min")
            return []
        if resp.status_code != 200:
            print(f"[Scraper] Warning: Google RSS returned status {resp.status_code}")
            return []
            
        soup = BeautifulSoup(resp.text, "xml")
        items = soup.find_all("item")
        
        feed_items = []
        for item in items[:max_items]:
            title = item.title.text if item.title else ""
            link = item.link.text if item.link else ""
            pub_date = item.pubDate.text if item.pubDate else ""
            
            if link:
                feed_items.append({
                    "title": title,
                    "rss_link": link,
                    "pub_date": pub_date
                })
        return feed_items
    except Exception as e:
        print(f"[Scraper] RSS Fetch Error for query '{query}': {e}")
        return []

# Google News links seen in earlier runs, decoded once. Each decode is two requests to Google,
# and the same posts come back in every 5-minute run, so this saves most of the work.
_DECODED: Dict[str, Optional[str]] = {}
_DECODED_MAX = 20_000  # ~8 MB; the server has little memory
# Kept on disk too: without it every restart asked Google about a thousand links again.
_DECODED_FILE = os.environ.get("GNEWS_CACHE", "")
_decoded_read = False


def _read_decoded() -> None:
    global _decoded_read
    _decoded_read = True
    try:
        with open(_DECODED_FILE, encoding="utf-8") as f:
            lines = f.read().splitlines()[-_DECODED_MAX // 2:]
        _DECODED.update((k, v or None) for k, _, v in (x.partition("\t") for x in lines))
        with open(_DECODED_FILE, "w", encoding="utf-8") as f:
            f.write("".join(x + "\n" for x in lines))
    except OSError:
        pass


def decode_gnews(rss_link: str) -> Optional[str]:
    """The real address behind a Google News RSS link, or None."""
    if _DECODED_FILE and not _decoded_read:
        _read_decoded()
    if rss_link in _DECODED:
        return _DECODED[rss_link]
    try:
        result = googlenewsdecoder.gnewsdecoder(rss_link)
        url = result.get("decoded_url") if result and result.get("success") else None
    except Exception:
        return None  # a network error: try again next run
    if len(_DECODED) >= _DECODED_MAX:
        _DECODED.clear()
    _DECODED[rss_link] = url
    if _DECODED_FILE:
        try:
            with open(_DECODED_FILE, "a", encoding="utf-8") as f:
                f.write(f"{rss_link}\t{url or ''}\n")
        except OSError:
            pass
    return url


def resolve_linkedin_url(rss_link: str) -> Optional[str]:
    """Decode Google News redirect token to the direct LinkedIn post URL."""
    url = decode_gnews(rss_link)
    if url and ("linkedin.com/posts/" in url or "linkedin.com/feed/update/" in url):
        return url
    return None

def _parse_og_author(og_title: str, full_text: str) -> tuple[str, str]:
    """Extract (poster_name, poster_headline) from LinkedIn og:title metadata."""
    poster_name = ""
    poster_headline = ""
    title = (og_title or "").strip()

    # Format 1: "Author Name on LinkedIn: ..."
    m_on = re.match(r"^([^|#]{2,60}?)\s+on\s+LinkedIn\b", title, re.I)
    if m_on:
        cand = re.sub(r"\s+", " ", m_on.group(1)).strip()
        if 1 <= len(cand.split()) <= 4 and not re.search(r"\d+\s+(?:comment|like|reaction)", cand, re.I):
            return cand, ""

    # Format 2: "Author Name | Company or Headline | 499 likes · 6 comments | LinkedIn"
    # or "#hashtags ... | Author Name | 12 comments"
    if "|" in title:
        parts = [re.sub(r"\s+", " ", p).strip() for p in title.split("|")]
        parts = [
            p for p in parts
            if p and p.lower() != "linkedin"
            and not re.search(r"\d+\s+(?:comment|like|reaction)", p, re.I)
        ]
        # Drop leading hashtag blocks or role-title-like segments when picking the person's name.
        bad_name = ("#", "hiring", "bengaluru", "bangalore", "mumbai", "delhi", "hyderabad",
                    "pune", "chennai", "remote", "intern", "engineer", "developer", "analyst", "manager")
        if parts:
            first = parts[0]
            if (not first.startswith("#") and 1 <= len(first.split()) <= 4
                    and not any(k in first.lower() for k in bad_name)
                    and not re.search(r"[!:?()]", first)):
                poster_name = first
                if len(parts) > 1 and not parts[1].startswith("#"):
                    poster_headline = parts[1][:300]
            else:
                for part in reversed(parts[1:]):
                    if (not part.startswith("#") and 1 <= len(part.split()) <= 4
                            and not any(k in part.lower() for k in bad_name)):
                        poster_name = part
                        break

    if not poster_name:
        m_author = re.search(r'\|\s*([A-Z][a-zA-Z\.\-]+(?:\s+[A-Z][a-zA-Z\.\-]+){1,3})\s*(?:\||\n|$)', full_text)
        if m_author:
            cand = m_author.group(1).strip()
            if not any(k in cand.lower() for k in ["comment", "like", "reaction", "linkedin", "bengaluru", "hiring"]):
                poster_name = cand

    return poster_name, poster_headline


def fetch_linkedin_post_details(post_url: str) -> Optional[Dict[str, Any]]:
    """Fetch public OpenGraph metadata for the post."""
    try:
        resp = requests.get(post_url, headers=get_headers(), proxies=get_proxies(), timeout=(5, 8))
        if resp.status_code != 200:
            return None
            
        soup = BeautifulSoup(resp.text, "html.parser")
        
        og_title_tag = soup.find("meta", property="og:title")
        og_desc_tag = soup.find("meta", property="og:description")
        
        og_title = og_title_tag["content"] if og_title_tag and og_title_tag.get("content") else ""
        og_desc = og_desc_tag["content"] if og_desc_tag and og_desc_tag.get("content") else ""
        
        full_text = f"{og_title}\n\n{og_desc}".strip()
        if not full_text:
            return None
            
        poster_name, poster_headline = _parse_og_author(og_title, full_text)
                    
        return {
            "post_url": post_url,
            "raw_text": full_text,
            "poster_name": poster_name,
            "poster_headline": poster_headline
        }
    except Exception as e:
        print(f"[Scraper] Failed to fetch post details for {post_url}: {e}")
        return None

def discover_new_posts(
    queries: List[str],
    is_job_seen_fn,
    max_per_query: int = 35,
    polite_delay: float = 1.0,
    max_age_days: float = 2.0
) -> List[Dict[str, Any]]:
    """
    Orchestrates search, decoding, recency checking, and fetching of new unseen LinkedIn posts.
    Prioritizes sub-hour and fresh openings.
    """
    discovered_posts = []
    seen_urls_in_batch = set()
    
    for i, query in enumerate(queries):
        if rss_paused():
            print(f"[Scraper] RSS paused after a 429; skipping {len(queries) - i} queries this run")
            break
        if i:
            time.sleep(random.uniform(0.5, 1.2))  # spread queries out instead of a burst
        print(f"[Scraper] Checking query: {query}")
        items = fetch_rss_feed_items(query, max_items=max_per_query)
        
        for item in items:
            rss_link = item["rss_link"]
            resolved_url = resolve_linkedin_url(rss_link)
            
            if not resolved_url:
                continue
                
            clean_url = resolved_url.split("?")[0].strip()
            
            # Check snowflake timestamp age immediately before network request
            age_days = get_linkedin_post_age_days(clean_url)
            if age_days is not None and age_days > max_age_days:
                # Silently skip stale post
                continue
            
            if clean_url in seen_urls_in_batch or is_job_seen_fn(clean_url):
                continue
                
            seen_urls_in_batch.add(clean_url)
            
            time_label = ""
            if age_days is not None:
                mins = int(age_days * 1440)
                if mins < 60:
                    time_label = f"⚡ {mins}m ago"
                elif mins < 1440:
                    time_label = f"🔥 {mins // 60}h {mins % 60}m ago"
                else:
                    time_label = f"{age_days:.1f}d ago"
            else:
                time_label = "recent"
                
            print(f"[Scraper] Found fresh unseen post ({time_label}): {clean_url}")
            details = fetch_linkedin_post_details(clean_url)
            
            if details and details.get("raw_text"):
                details["_age_days"] = age_days if age_days is not None else 999.0
                discovered_posts.append(details)
                
            # Be polite to LinkedIn servers
            time.sleep(polite_delay)
            
    # Sort posts so the freshest (lowest age) are processed and saved first
    discovered_posts.sort(key=lambda p: p.get("_age_days", 999.0))
    print(f"[Scraper] Discovered {len(discovered_posts)} fresh valid posts in this cycle (sorted by recency).")
    return discovered_posts
