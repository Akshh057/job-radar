# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Software engineers hunting for a job, India and Global/US-remote audiences weighted equally (confirmed by owner, 2026-11-10). They return often, on phone and desktop, to catch new hiring posts and apply before the poster's inbox fills up.

Secondary: recruiters and founders who pay to pin a featured opening.

## Product Purpose

HiringSonar scans LinkedIn and Hacker News "Who is Hiring" for raw hiring posts from founders, engineering leads, and recruiters, and surfaces them within minutes. The job board's job is to let a visitor scan the freshest posts and apply or message the poster fast. Success is a visitor reaching the original post, a direct email, or a copied outreach pitch in as few steps as possible.

## Positioning

Speed. Posts are detected minutes after publication, with true post age, poster type (founder / direct team / staffing partner), and direct contact where available, before conventional job boards index them.

## Operating Context

- Web board served by a zero-dependency Python HTTP server (`web/server.py`) with static HTML/CSS/JS in `web/static/`. No build step, no framework.
- Two Telegram channels (India, Global Remote) broadcast the same posts.
- Visitors filter by market, Indian city, skill tag, remote, and free-text search; save and mark-applied state lives in localStorage.

## Capabilities and Constraints

- Feed with market tabs (India, Global, All, Saved), city filter (India only), skill tags, remote toggle, search (Cmd/Ctrl+K).
- Per post: open original post, direct email when extracted, outreach pitch composer with three tones, save, mark applied.
- Audio chime when a new sub-hour post arrives; can be muted.
- Role alert subscription form (email, optional Telegram handle, city, keywords).
- Featured job submission form, $49, pinned 30 days, reviewed and invoiced by email.
- API: `/api/jobs`, `/api/stats`, `/api/alerts/subscribe`, `/api/featured/submit`.
- Scraped post text is noisy (hashtags, emoji, poster name repeated as company). The UI must tolerate that.

## Brand Commitments

- Name: HiringSonar, by Somtech.
- Existing line: "Apply before the crowd shows up."

## Evidence on Hand

- Live counts from `/api/stats` (India, Global, total tracked).
- No testimonials, customer logos, or measured outcome data exist. The "first 25 applicants get 80% of interview invites" and "< 3 mins detection latency" lines in the old page are unsourced; do not present them as measured facts.

## Product Principles

1. Freshness is the product: post age is the most important fact on every row.
2. The feed is the page. Anything above it must earn its height.
3. One step to act: open, email, or copy a pitch without leaving the feed.
4. Show what the scraper actually knows; never dress up missing data.
