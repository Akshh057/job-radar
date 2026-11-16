# ⚡ HiringSonar: Real-Time Tech Hiring Sonar

> **Apply before the crowd shows up.** An automated system that scans LinkedIn and Hacker News for raw hiring posts from founders and engineering leads, broadcasts instant alerts to segmented Telegram channels, and renders a live, interactive Job Board with audio alerts and 1-click cold outreach.

---

## 💡 The Pain Point & Opportunity

When a startup founder or hiring manager posts on LinkedIn or Hacker News:
- **The First 25 Applicants get 80% of the interview invites.**
- By hour 6, the poster's inbox is inundated with 400+ generic resumes and they stop reviewing.
- Traditional job boards take 24–48 hours to crawl and index positions.

**HiringSonar bridges this gap** by detecting raw posts within minutes of publication, decoding authentic millisecond timestamps, classifying poster types (Founder vs In-House HR vs Agency), extracting direct contact emails, and arming job seekers with **1-click personalized Cold DMs and emails**.

---

## 🏗️ Architecture

```
LinkedIn Posts (Founders/Recruiters)        Hacker News "Who's Hiring" Thread
              │                                             │
              ▼                                             ▼
  Google News RSS Indexing                      Official Firebase REST API
(Zero-login, zero IP ban risk)               (Real-time top-level comment ingest)
              │                                             │
              └──────────────────────┬──────────────────────┘
                                     │
                                     ▼
                    Heuristic & NLP Extraction Engine
         • Exact role titles & company names (zero placeholders)
         • True post age via 64-bit Snowflake timestamp decoding
         • Direct recruiter email extraction & cleaning
         • Experience levels (Freshers / 0-1y, 1-3y, 5+y)
         • Salary & LPA compensation detection
         • 3-Tone Cold DM pitch generator (Portfolio, Immediate, Senior)
         • Geographic market tagging (India Tech vs Global Remote)
                                     │
                                     ▼
                      SQLite Storage (data/jobs.db)
                (WAL mode, deduplication, indexing)
                                     │
                 ┌───────────────────┴───────────────────┐
                 ▼                                       ▼
       Telegram Broadcasts                        Web Application
• 🇮🇳 @hiringsonar_india (India tech)         • Live audio chime for sub-hour posts
• 🌍 @hiringsonar_global (Global/US Remote)   • City filters (BLR, HYD, DEL, etc.)
• Instant markdown cards with direct apply • 1-Click Cold DM & Direct Email modal
                                           • VIP alert subscriptions & bookmarks
```

---

## 🚀 Quick Start

### 1. Requirements & Setup
```bash
# Clone the repository
git clone https://github.com/Akshh057/job-radar.git
cd job-radar

# Install dependencies (only requests is required; everything else is Python standard library)
pip install -r requirements.txt
```

### 2. Launch the Job Board
```bash
python3 run.py --serve
```
Open **`http://localhost:5050`** in your browser.

---

### 3. Connect Telegram Channels (Optional)

1. Open Telegram, message `@BotFather`, and create a new bot (`/newbot`).
2. Copy your **Bot Token** (e.g. `123456789:ABCdefGHI...`).
3. Create your public or private Telegram channels (e.g. `@hiringsonar_india` and `@hiringsonar_global`).
4. **Add your bot as an Administrator** to both channels with permission to post messages.
5. In `config.json`, configure:

```json
"telegram": {
  "enabled": true,
  "bot_token": "YOUR_BOT_TOKEN_HERE",
  "channels": {
    "india": {
      "channel_id": "@hiringsonar_india",
      "invite_link": "https://t.me/hiringsonar_india",
      "title": "🇮🇳 HiringSonar India"
    },
    "global": {
      "channel_id": "@hiringsonar_global",
      "invite_link": "https://t.me/hiringsonar_global",
      "title": "🌍 HiringSonar Global"
    }
  }
}
```

6. Verify your connection:
```bash
python3 run.py --test-telegram
```

---

### 4. Run Scraping

To run a single real-time scrape cycle right now (LinkedIn + Hacker News):
```bash
python3 run.py --scrape
```

To run continuous background monitoring (scans every 5 minutes):
```bash
python3 run.py --daemon
```

To run **both** the background sonar daemon and the web server together:
```bash
python3 run.py --all
```

---

## 💰 Monetization Model

1. **Featured Post Pinning ($49 / ₹2,999)**:
   - Recruiters and founders click **"⭐ Post a Job"** on the website.
   - Pinned at the top of the board for 30 days + broadcasted to the free Telegram channels.
2. **VIP Role Alerts (₹199 – ₹299 / month)**:
   - Candidates receive real-time direct notifications within 60 seconds matching their exact tech stack, experience level, and preferred city.
3. **Automated B2B Outbound**:
   - Automated courtesy emails sent to founders whose scraped posts receive high view volume, offering a 1-click upgrade to pin their listing.

---

## ⚙️ Configuration Reference (`config.json`)

| Field | Description | Default |
| :--- | :--- | :--- |
| `website_url` | Base URL used in Telegram buttons | `http://localhost:5050` |
| `check_interval_seconds` | Sonar cycle interval | `300` (5 mins) |
| `max_post_age_days` | Maximum age limit for posts | `2.0` (48 hours) |
| `search_queries` | Targeted Google dork queries for LinkedIn | List of `site:linkedin.com/posts ...` |
| `telegram.enabled` | Whether to broadcast to Telegram | `false` |
| `website.port` | Web server port | `5050` |
| `website.featured_job_price_usd` | Pricing for recruiter featured listing | `49` |

---

## 🛡️ Anti-Ban Architecture

LinkedIn actively bans accounts running headless browsers (Puppeteer/Selenium). 
**HiringSonar completely avoids this risk** by:
1. Monitoring Google's public News RSS index of `site:linkedin.com/posts`.
2. Resolving article tokens using `googlenewsdecoder`.
3. Fetching public OpenGraph metadata (`og:title`, `og:description`) which LinkedIn serves openly to search crawlers without requiring login sessions.
4. Using official Hacker News Firebase REST endpoints with zero scraping friction.
