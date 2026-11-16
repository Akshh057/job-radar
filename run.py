#!/usr/bin/env python3
"""
HiringSonar - Master Orchestrator CLI.
Monitors LinkedIn for fresh founder hiring posts, saves to SQLite, broadcasts to Telegram,
and serves the modern Job Board web app.
Strictly filters out rants, discussion posts, and posts older than max_post_age_days.
"""

import sys
import os
import time
import json
import argparse
import threading

# Add current directory to path
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

from database import (
    init_db, save_job, job_exists, get_unposted_telegram_jobs,
    mark_telegram_posted, purge_stale_and_invalid_jobs, DEFAULT_DB_PATH
)
from extractor import parse_job_post
from scrapers.linkedin_scraper import discover_new_posts
from scrapers.hn_scraper import ingest_hn_who_is_hiring
from scrapers.sample_data import get_seed_posts
from telegram_bot import send_telegram_alert, test_telegram_connection
from web.server import run_server

CONFIG_PATH = os.path.join(BASE_DIR, "config.json")

def load_config() -> dict:
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r") as f:
            return json.load(f)
    return {}

def seed_database():
    """Populate database with verified live LinkedIn roles."""
    init_db(DEFAULT_DB_PATH)
    config = load_config()
    print("🌱 Seeding database with fresh, live LinkedIn openings...")
    run_scrape_cycle(config)

def broadcast_pending_telegram(config: dict):
    """Broadcast newly discovered jobs to their market-specific Telegram channels."""
    tg_conf = config.get("telegram", {})
    if not tg_conf.get("enabled"):
        print("[Telegram] Broadcast skipped (Telegram is disabled in config.json)")
        return
        
    bot_token = tg_conf.get("bot_token")
    if not bot_token:
        print("[Telegram] Bot token missing in config.json")
        return

    channels = tg_conf.get("channels", {})
    india_channel = channels.get("india", {}).get("channel_id") or tg_conf.get("channel_id")
    global_channel = channels.get("global", {}).get("channel_id")
    website_url = config.get("website_url", "http://localhost:5050")
    
    unposted = get_unposted_telegram_jobs(limit=15)
    if not unposted:
        return
        
    print(f"[Telegram] Routing {len(unposted)} new jobs to Telegram channels...")
    for job in unposted:
        market = job.get("market", "india")
        target_channel = india_channel if market == "india" else global_channel
        
        if not target_channel:
            print(f"[Telegram] Notice: No channel configured for market '{market}' ({job['title']}), skipping broadcast.")
            continue
            
        print(f"[Telegram] Sending {market.upper()} role ({job['title']}) -> {target_channel}")
        success, msg_id = send_telegram_alert(job, bot_token, target_channel, website_url)
        if success:
            mark_telegram_posted(job["id"], msg_id)
        time.sleep(1.5)

def run_scrape_cycle(config: dict):
    """Executes a single LinkedIn post discovery and extraction cycle."""
    init_db(DEFAULT_DB_PATH)
    max_age_days = float(config.get("max_post_age_days", 3.0))
    
    # Pre-clean any stale or invalid jobs from previous runs
    purged = purge_stale_and_invalid_jobs(max_age_days=max_age_days)
    if purged > 0:
        print(f"🧹 Cleaned up {purged} stale or discussion posts from database.")

    queries = config.get("search_queries", [
        "site:linkedin.com/posts \"we're hiring\" \"remote\" (\"engineer\" OR \"developer\") when:3d",
        "site:linkedin.com/posts \"looking for a founding engineer\" when:3d"
    ])
    
    max_per_query = int(config.get("max_per_query", 35))
    print(f"\n🔍 Starting fresh LinkedIn post discovery cycle (up to {max_per_query} posts/query, < {max_age_days}d old)...")
    raw_posts = discover_new_posts(
        queries=queries,
        is_job_seen_fn=lambda url: job_exists(url, DEFAULT_DB_PATH),
        max_per_query=max_per_query,
        polite_delay=0.8,
        max_age_days=max_age_days
    )
    
    saved_count = 0
    for raw in raw_posts:
        parsed = parse_job_post(
            raw_text=raw["raw_text"],
            post_url=raw["post_url"],
            poster_name=raw.get("poster_name", ""),
            poster_headline=raw.get("poster_headline", ""),
            max_age_days=max_age_days
        )
        if parsed:
            if save_job(parsed, DEFAULT_DB_PATH):
                saved_count += 1
                print(f"  ✨ Saved new role: {parsed['title']} at {parsed['company']}")
                
    print(f"✅ Scraping cycle completed. Saved {saved_count} new hiring posts.")
    
    # Broadcast to Telegram if configured
    broadcast_pending_telegram(config)

def run_daemon(config: dict):
    """Continuous background loop scanning for openings."""
    interval = config.get("check_interval_seconds", 300)
    print(f"🛰️ Running HiringSonar in continuous sonar mode (every {interval} seconds). Press Ctrl+C to stop.")
    while True:
        try:
            run_scrape_cycle(config)
            print(f"⏳ Sleeping for {interval}s until next scan...\n")
            time.sleep(interval)
        except KeyboardInterrupt:
            print("\nShutting down sonar loop...")
            break
        except Exception as e:
            print(f"⚠️ Error during scan cycle: {e}")
            time.sleep(30)

def main():
    parser = argparse.ArgumentParser(description="HiringSonar - LinkedIn Early Job Broadcaster & Web App")
    parser.add_argument("--seed", action="store_true", help="Seed database with realistic initial sample jobs")
    parser.add_argument("--purge", action="store_true", help="Purge stale (>3 days old) or invalid rant posts from database")
    parser.add_argument("--scrape", action="store_true", help="Run a single scrape cycle now")
    parser.add_argument("--hn", action="store_true", help="Ingest latest Hacker News Who is Hiring posts")
    parser.add_argument("--daemon", action="store_true", help="Run continuous background scraping sonar")
    parser.add_argument("--serve", action="store_true", help="Start the Job Board web server")
    parser.add_argument("--test-telegram", action="store_true", help="Test Telegram bot token and channel connection")
    parser.add_argument("--all", action="store_true", help="Seed, start background sonar, and start web server")
    
    args = parser.parse_args()
    config = load_config()
    init_db(DEFAULT_DB_PATH)
    
    if args.purge:
        max_age = float(config.get("max_post_age_days", 3.0))
        purged = purge_stale_and_invalid_jobs(max_age_days=max_age)
        print(f"🧹 Successfully purged {purged} stale/invalid posts from database.")
        return

    if args.seed:
        seed_database()
        return

    if args.test_telegram:
        tg_conf = config.get("telegram", {})
        token = tg_conf.get("bot_token")
        channels = tg_conf.get("channels", {})
        india_channel = channels.get("india", {}).get("channel_id") or tg_conf.get("channel_id")
        global_channel = channels.get("global", {}).get("channel_id")
        
        print("Testing Telegram configuration...")
        if india_channel:
            print(f"Testing India channel ({india_channel})...")
            ok, msg = test_telegram_connection(token, india_channel)
            print(f"{'✅' if ok else '❌'} India: {msg}")
        if global_channel:
            print(f"Testing Global channel ({global_channel})...")
            ok, msg = test_telegram_connection(token, global_channel)
            print(f"{'✅' if ok else '❌'} Global: {msg}")
        if not india_channel and not global_channel:
            print("❌ No channels configured in config.json")
        return

    if args.hn:
        count = ingest_hn_who_is_hiring(max_comments=60, db_path=DEFAULT_DB_PATH)
        print(f"🎉 Ingested {count} Hacker News openings.")
        return

    if args.scrape:
        run_scrape_cycle(config)
        return

    if args.daemon:
        run_daemon(config)
        return

    if args.serve:
        host = config.get("website", {}).get("host", "0.0.0.0")
        port = config.get("website", {}).get("port", 5050)
        run_server(host, port)
        return

    if args.all:
        seed_database()
        # Start web server in background thread
        host = config.get("website", {}).get("host", "0.0.0.0")
        port = config.get("website", {}).get("port", 5050)
        web_thread = threading.Thread(target=run_server, args=(host, port), daemon=True)
        web_thread.start()
        
        # Run daemon on main thread
        run_daemon(config)
        return

    # Default action if no flag passed: print help
    parser.print_help()

if __name__ == "__main__":
    main()
