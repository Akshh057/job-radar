#!/usr/bin/env python3
"""Fetch fresh hidden hiring posts from HiringSonar and regenerate README.md.

Zero external dependencies (Python standard library only). Runs on GitHub Actions every 2 hours.
"""

from __future__ import annotations

import json
import os
import urllib.request
from datetime import datetime, timezone

FEED_URL = os.environ.get("HIRINGSONAR_FEED_URL", "https://hiringsonar.com/api/hidden-jobs.json?field=tech&days=7")
SITE_URL = os.environ.get("HIRINGSONAR_SITE_URL", "https://hiringsonar.com")

SECTIONS = [
    ("us", "🇺🇸 United States — Fresh Hidden Startup, New Grad & Tech Roles"),
    ("global", "🌍 Global Remote — Work From Anywhere"),
    ("europe", "🇪🇺 UK & Europe — Fresh Hidden Tech Roles"),
    ("india", "🇮🇳 India — Fresh Hidden Tech & Startup Roles"),
]

SOURCE_LABEL = {
    "linkedin": "LinkedIn post",
    "x": "X post",
    "bluesky": "Bluesky post",
    "hn": "Hacker News",
    "yc": "Y Combinator",
}


def esc(text: str) -> str:
    return (text or "").replace("|", "\\|").replace("\n", " ").strip()


def fetch_jobs(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "HiringSonar-GitHub-Feed/1.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def render_markdown(payload: dict) -> str:
    jobs = payload.get("jobs") or []
    now_str = datetime.now(timezone.utc).strftime("%d %b %Y %H:%M UTC")
    lines = [
        "# ⚡ Hidden Tech & Startup Jobs (Updated Every 2 Hours)",
        "",
        "Fresh hiring posts shared directly by founders, engineering managers, and team leads on **LinkedIn, X, Bluesky, and Hacker News** — before they hit crowded job portals.",
        "",
        f"⭐ **Star this repo** to bookmark it · 🇺🇸 **[US Hidden Jobs]({SITE_URL}/us-hidden-jobs?ref=github-repo)** · 🎓 **[US New Grad Jobs]({SITE_URL}/new-grad-jobs?ref=github-repo)** · 🔔 **[Get instant Telegram alerts on HiringSonar]({SITE_URL}/?ref=github-repo)** · 🧪 **[Try matching your resume with zero signup]({SITE_URL}/#try)**",
        "",
        f"_Last updated: **{now_str}** · Showing **{len(jobs)}** fresh posts from the last 72 hours._",
        "",
        "---",
        "",
    ]

    by_market: dict[str, list[dict]] = {k: [] for k, _ in SECTIONS}
    for j in jobs:
        m = j.get("market") or "global"
        by_market.setdefault(m if m in by_market else "global", []).append(j)

    for key, heading in SECTIONS:
        rows = by_market.get(key) or []
        if not rows:
            continue
        lines.append(f"## {heading}")
        lines.append("")
        lines.append("| Company | Role | Location | Source | Posted | Apply |")
        lines.append("| :--- | :--- | :--- | :--- | :--- | :--- |")
        for j in rows[:35]:
            src = SOURCE_LABEL.get(j.get("source", ""), j.get("source", "Post"))
            cta = "Direct Gmail →" if j.get("has_direct_email") else "Open role →"
            lines.append(
                f"| **{esc(j.get('company', ''))}** | {esc(j.get('title', ''))} | "
                f"{esc(j.get('location', ''))} | {esc(src)} | {esc(j.get('age', ''))} | "
                f"[{cta}]({j.get('url', SITE_URL)}) |"
            )
        lines.append("")

    lines += [
        "---",
        "",
        "### Why hidden posts beat job portals",
        "- **Less noise:** Most LinkedIn/X founder posts get under 30 replies in the first hour vs 1,000+ on standard job boards.",
        "- **Direct to the person hiring:** Many posts include a direct email so you skip the ATS black hole.",
        f"- **Free alerts & resume matching:** [HiringSonar]({SITE_URL}/?ref=github-repo) watches LinkedIn, X, Hacker News, and 115+ career pages every 5 minutes.",
        "",
    ]
    return "\n".join(lines)


def fetch_all_markets() -> dict:
    """Fetch per-market slices so US, Global Remote, Europe, and India each get a full table."""
    seen: set[str] = set()
    jobs: list[dict] = []
    for market, lim in (("us", 35), ("global", 35), ("europe", 20), ("india", 25)):
        sep = "&" if "?" in FEED_URL else "?"
        try:
            payload = fetch_jobs(f"{FEED_URL}{sep}market={market}&limit={lim}")
        except Exception:
            continue
        for j in payload.get("jobs") or []:
            jid = j.get("id") or j.get("url")
            if jid and jid not in seen:
                seen.add(jid)
                jobs.append(j)
    return {"jobs": jobs}


def main() -> None:
    payload = fetch_all_markets()
    md = render_markdown(payload)
    with open("README.md", "w", encoding="utf-8") as f:
        f.write(md)
    print(f"Updated README.md with {len(payload.get('jobs') or [])} jobs")


if __name__ == "__main__":
    main()
