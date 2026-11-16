"""
Hacker News "Who's Hiring" Ingestor for HiringSonar.
Queries the official Hacker News Firebase REST API to ingest direct founder and engineering lead
openings from the monthly 'Ask HN: Who is hiring?' thread.
"""

import requests
import html
import re
import json
import os
import sys
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import List, Dict, Any, Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from database import save_job, job_exists, DEFAULT_DB_PATH
from extractor import (
    extract_direct_email,
    extract_experience_level,
    extract_salary,
    extract_location_and_market,
    extract_tags,
    generate_multi_pitch
)

HN_BASE_URL = "https://hacker-news.firebaseio.com/v0"

def get_latest_who_is_hiring_thread() -> Optional[Dict[str, Any]]:
    """Retrieve the latest active 'Ask HN: Who is hiring?' monthly story."""
    try:
        user_resp = requests.get(f"{HN_BASE_URL}/user/whoishiring.json", timeout=10)
        if user_resp.status_code != 200:
            return None
            
        submitted = user_resp.json().get("submitted", [])
        for item_id in submitted[:8]:
            item_resp = requests.get(f"{HN_BASE_URL}/item/{item_id}.json", timeout=8)
            if item_resp.status_code == 200:
                item = item_resp.json()
                if item and "Ask HN: Who is hiring?" in item.get("title", ""):
                    return item
        return None
    except Exception as e:
        print(f"[HN Scraper] Error fetching whoishiring user: {e}")
        return None

def parse_hn_comment(comment: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Convert raw HN comment into HiringSonar job schema."""
    if not comment or comment.get("deleted") or comment.get("dead"):
        return None
        
    raw_html = comment.get("text", "")
    if not raw_html:
        return None
        
    # Clean HTML entities and break tags
    text = html.unescape(raw_html)
    text = re.sub(r'<p>', '\n\n', text)
    text = re.sub(r'</p>', '', text)
    text = re.sub(r'<a\s+href="([^"]+)"[^>]*>([^<]+)</a>', r'\1', text)
    text = re.sub(r'<[^>]+>', ' ', text).strip()
    
    lines = [line.strip() for line in text.split("\n") if line.strip()]
    if not lines:
        return None
        
    header = lines[0]
    author = comment.get("by", "Founder")
    item_id = comment.get("id")
    post_url = f"https://news.ycombinator.com/item?id={item_id}"
    
    # Parse pipe-delimited header: Company | Role | Location | Remote/Onsite | Compensation
    parts = [p.strip() for p in header.split("|") if p.strip()]
    
    company = "Tech Startup"
    role = "Software Engineer"
    
    if len(parts) >= 2:
        company = parts[0].strip(" -:")
        role = parts[1].strip(" -:")
    elif len(parts) == 1:
        company = author
        role = parts[0][:50]
        
    # Cleanup role and company
    role = re.sub(r'^(?:looking for a|we are hiring|we\'re hiring)\s+', '', role, flags=re.IGNORECASE).strip()
    if not role or len(role) > 60:
        role = "Founding / Lead Software Engineer"
        
    # Location and market
    loc_input = header + " " + text[:300]
    location, market = extract_location_and_market(loc_input)
    
    # Specific HN Remote checks
    if any(k in header.lower() for k in ["remote", "anywhere", "worldwide"]):
        if market != "india":
            location = "Remote (Worldwide)"
            
    # Metadata extraction
    direct_email = extract_direct_email(text)
    exp = extract_experience_level(text)
    sal = extract_salary(header + "\n" + text)
    tags = extract_tags(text + " " + role)
    if "HackerNews" not in tags:
        tags.insert(0, "HackerNews")
        
    # Pitch generation
    pitches = generate_multi_pitch(role, company, author, tags, direct_email)
    pitch_json = json.dumps(pitches)
    
    # Summary
    body_lines = lines[1:] if len(lines) > 1 else lines
    summary = " ".join(body_lines)[:260].strip()
    if len(summary) > 250:
        summary = summary[:247] + "..."
        
    # Timestamps
    created_time = comment.get("time", int(datetime.now(timezone.utc).timestamp()))
    posted_at_iso = datetime.fromtimestamp(created_time, tz=timezone.utc).isoformat()
    
    return {
        "title": role,
        "company": company,
        "location": location,
        "market": market,
        "poster_name": author,
        "poster_title": f"Founder / Hiring Lead (@{author})",
        "poster_url": f"https://news.ycombinator.com/user?id={author}",
        "post_url": post_url,
        "raw_text": text,
        "summary": summary,
        "apply_type": "email" if direct_email else "url",
        "apply_contact": direct_email or post_url,
        "tags": tags,
        "cold_dm_pitch": pitch_json,
        "direct_email": direct_email,
        "poster_type": "founder",
        "experience_level": exp,
        "salary_range": sal,
        "source": "hacker_news",
        "is_featured": 0,
        "posted_to_telegram": 0,
        "created_at": posted_at_iso,
        "posted_at": posted_at_iso
    }

def fetch_single_comment(cid: int) -> Optional[Dict[str, Any]]:
    try:
        r = requests.get(f"{HN_BASE_URL}/item/{cid}.json", timeout=6)
        if r.status_code == 200:
            return r.json()
    except Exception:
        pass
    return None

def ingest_hn_who_is_hiring(max_comments: int = 80, db_path: str = DEFAULT_DB_PATH) -> int:
    """Ingest new openings from the latest HN Who is Hiring thread."""
    thread = get_latest_who_is_hiring_thread()
    if not thread:
        print("[HN Scraper] No active Who is Hiring thread found.")
        return 0
        
    title = thread.get("title", "")
    kids = thread.get("kids", [])
    print(f"\n🟠 [HN Scraper] Active Thread: '{title}' ({len(kids)} total comments)")
    print(f"🟠 [HN Scraper] Fetching up to {max_comments} top comments in parallel...")
    
    unseen_cids = [
        cid for cid in kids[:max_comments] 
        if not job_exists(f"https://news.ycombinator.com/item?id={cid}", db_path)
    ]
    
    if not unseen_cids:
        print("🟠 [HN Scraper] All recent comments already ingested.")
        return 0
        
    print(f"🟠 [HN Scraper] Processing {len(unseen_cids)} unseen comments...")
    
    saved_count = 0
    with ThreadPoolExecutor(max_workers=10) as executor:
        future_to_cid = {executor.submit(fetch_single_comment, cid): cid for cid in unseen_cids}
        for future in as_completed(future_to_cid):
            raw_c = future.result()
            if not raw_c:
                continue
            parsed = parse_hn_comment(raw_c)
            if parsed and save_job(parsed, db_path):
                saved_count += 1
                email_pill = f"📧 {parsed['direct_email']}" if parsed['direct_email'] else ""
                print(f"  ✨ [HN] Saved: {parsed['title']} at {parsed['company']} ({parsed['market'].upper()}) {email_pill}")
                
    print(f"✅ [HN Scraper] Ingest cycle completed. Saved {saved_count} new HN jobs.")
    return saved_count

if __name__ == "__main__":
    ingest_hn_who_is_hiring(max_comments=40)
