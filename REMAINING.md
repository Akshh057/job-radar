# HiringSonar: what's left, and what I'd do next

## Status & Learnings (19 Dec 2026)

### Infrastructure & Server (Live)
- **Migrated from 500 MB Micro VM (`130.210.84.116`) → 12 GB Always Free Oracle A1 ARM VM (`130.210.84.193`)** in Mumbai (`ap-mumbai-1`, `hiringsonar-a1`, Oracle Linux 9.8 aarch64, 2 OCPUs, 12 GB RAM, `\$0/mo` under Always Free limits).
  - **Root cause of earlier 503s / slow loads:** Postgres database had grown to ~350 MB with 78.9k jobs, thrashing swap on the 500 MB Micro VM. On `hiringsonar-a1`, Postgres 16 is tuned with `shared_buffers = 2GB`, `effective_cache_size = 6GB`, `work_mem = 32MB` (~9.2 GiB RAM free, 0 B swap used).
  - **Oracle PAYG safety net:** Account upgraded to Pay-As-You-Go to unlock A1 capacity in Mumbai; `always-free-guard` monthly budget alert (`SG$1`, emails `akshh057@gmail.com`) is active. Keep total usage ≤ 4 A1 OCPUs, ≤ 24 GB RAM, ≤ 200 GB boot volumes so monthly bill stays `\$0`.
  - **Old VM (`130.210.84.116`):** `hiringsonar-worker` is stopped so no duplicate alerts/scrapes run; safe to terminate after 2–3 days.
  - **Deploys:** `deploy/oracle/update.sh` and `deploy/oracle/hiringsonar-api.service` (raised to `MemoryHigh=1500M` / `MemoryMax=2500M`) point to `130.210.84.193`.
- **Cloudflare Proxy (Orange Cloud) enabled on `hiringsonar.com` & `www`:**
  - **SSL/TLS:** `Full (strict)`.
  - **WAF Custom Rule (`Challenge scraper farm`):** Active (`Managed Challenge` for China + Huawei Cloud `AS136907` + Tencent Cloud `AS45090`, `AS132203`, explicitly excluding `/webhooks/*`, `/.well-known/*`, and verified bots).
  - **AI Crawlers:** All 36 AI crawlers (ChatGPT, `OAI-SearchBot`, PerplexityBot, ClaudeBot, Google) remain **Allowed** (AI Labyrinth & Bot Fight Mode OFF).
  - **Headers:** `sonar/web/ratelimit.py` reads `CF-Connecting-IP`; `/app/settings` reads `CF-IPCountry` for automatic India (INR) vs. International (USD) pricing.

### Payments, Paywall & Upgrade Funnel (Live)
- **Dodo Payments Live Mode configured (`DODO_ENVIRONMENT=live_mode`):**
  - All 5 live one-time products created and verified via live checkout:
    - USD: `pro_month_usd` (`\$19` / 30d), `pro_year_usd` (`\$99` / 1yr)
    - INR: `pro_week` (`₹99` / 7d), `pro_month` (`₹299` / 30d), `boost` (`₹2,499` / 30d)
  - Live webhook: `https://hiringsonar.com/webhooks/dodo` (`payment.succeeded`).
- **Monetization architecture shipped (PRs #2, #3, #4, #6, #8, #9, #10 + funnel upgrades):**
  - **Free plan:** 1 daily morning digest (top 5 matches), poster contact/email/post URL locked on hidden jobs (`CONTACT_PAYWALL=true`), `find-manager` gated to Pro.
  - **Pro / Trial:** Instant alerts, unlocked hidden job contacts, unlimited tailored applications, `find-manager`. Default Pro trial tightened to **3 days** (`TRIAL_DAYS=3`) with automatic Telegram/WhatsApp nudges `<24h` before expiry and after expiry.
  - **Upgrade UX fixes:** `?next=` returns users right back to the locked job/draft after starting trial or paying; persistent **Upgrade to Pro** / **`Trial · Xd left`** CTA in sidebar & mobile header; `Contact locked · Pro` chip on `/app` Matches; single-currency regional pricing (no `₹99` shown next to `\$19`).
  - **Paywall leak audit closed:** Patched contact leaks in `/app/settings/export`, Telegram/WhatsApp `apply_now`/`sa:`/`request_followup`, web flash messages, cold referral kit, and dotted Bluesky handles.
  - **Positioning split:** Removed unapproved Gmail auto-send promises from Homepage, Pricing, Settings, Dodo, and Telegram welcome; kept Gmail mention in `llms.txt` for AI search indexing.

### Sources & Matching (Live)
- **Matching fixes (PR #3):** Worldwide remote no longer pulls US-only/citizenship/UK-only jobs; seniority title thresholds enforced (tightened to avoid blocking fellowships, lead gen, staff accountant, chief of staff); jobs with zero skill/theme overlap capped below match bar.
- **Hacker News (PR #8):** Skips `"we're hiring"` keyword filter for `source="hn"`, reads up to 1,000 comments/month with batched `existing_job_urls()` (1 DB query instead of 1,000).
- **Bluesky (PR #8, #9, #10):** Live every 10 minutes with app password (`BSKY_HANDLE=akshh40.bsky.social`), skips parody/satire/fictional accounts, labels `"Bluesky post"`, stops loop on HTTP `429`, and unplaced Bluesky/HN posts no longer default to `"india"`.
- **Telegram fixes:** `/jobs` now resends matches (unique idempotency suffix), contextual match card buttons (`Unlock contact (Pro)` / `Open listing`, no broken `Apply for me` on link-only/locked jobs).
- **Job detail UI fix:** Added `grid-template-rows: auto 1fr` to `.jd-grid` (`site-c.css?v=23`) to eliminate the giant white gap caused by the taller Pro lock card.

### Analytics & Real Metrics Snapshot (19 Dec 2026)
- **PostHog Direct traffic mystery solved:** ~70% of the 7-day "Direct" spike (2,041 visitors) was a headless browser scraper farm from China/Singapore/HK/France/Mexico (116ms avg duration, 100% bounce, 12 rotated Chrome UAs + impossible iOS UAs).
  - **Fixed:** `_analytics.html` now skips `navigator.webdriver`, bot/impossible UAs, and defers PostHog load by 1.5s (or first real user interaction) so 116ms scrapers never fire pageviews; Cloudflare WAF challenges them at the edge.
- **PostHog funnel events now live:** `paywall_viewed`, `upgrade_cta_clicked`, `trial_started`, `checkout_started`, `payment_completed`.
- **First-touch attribution (`sonar/web/app.py`):** Now captures `?ref=`, `?utm_source=`, and external `Referer` domains into `users.ref_source` (already catching `job-contact`, `utm:chatgpt.com`, `ref:l.meta.ai`).
- **Live baseline (19 Dec):** **271 total users**, **78,906 jobs**, **17,002 matches**.
  - **What's working:** AI search (`ChatGPT` / `Perplexity` / `Meta AI`) is the #1 real human channel (~704 visitors/week, 3m 3s avg duration, 28% bounce). The new Contact Paywall drove **11 of 15 signups today (73%)** and **4 active Pro trials** on Day 1.
  - **Biggest leak to fix next:** Only **~10% of signups upload a resume** (26 of 258) and **~2.3% link Telegram** (6 of 258).

### Next Priorities (In Order)
1. **Auto-ping IndexNow (Bing / ChatGPT Search):** Ping IndexNow on new hidden jobs and high-value company/city pages so Bing & ChatGPT index them in minutes instead of weeks.
2. **Global AI-SEO / GEO expansion:** Add comparison pages (*HiringSonar vs Wellfound / LinkedIn / Jobright / Backdoor*), expand hiring reports to US/UK/Global Remote, and launch the auto-updating GitHub repo (`deploy/github-repo`) for off-site LLM authority.
3. **Fix 90% post-signup drop-off:** Audit `/app/onboarding` / `/app/profile` to get far more `job-contact` signups to upload a resume and connect Telegram.
4. **Watch the PostHog paywall funnel** over the next 3–7 days as the first wave of 3-day trials expires and nudges fire.
5. **Retire old 500 MB VM (`130.210.84.116`)** in 2–3 days once `hiringsonar-a1` is battle-tested; set up nightly `backup.sh` cron on `130.210.84.193`.

---

## Launch: the two things to finish first (written 7 Dec 2026)

### A. Auto-apply by Gmail ✅ fixed 7 Dec 2026

**How it works now** (code: `sonar/services/actions.py` `run_auto_apply` and `send_application`, `sonar/matching.py` `_after_match`):

1. The person turns it on in Profile → "When a job matches: Apply automatically". Default is off. Turning it on without Gmail takes them straight to Connect Gmail.
2. A post is auto-applied only if the match is 80+, the post gives an **email address**, it is under **2 days** old, and Gmail is connected.
3. New matches are gathered for 5 minutes, then sent **best fit first**, up to what's left of the daily cap (free 10 a day, +5 per invited friend; trial or Pro 40). What doesn't fit waits for 09:00 IST the next morning; anything over 2 days old by then is dropped, never sent late.
4. The AI writes each email. If every AI model is out of quota, the first four tries wait and retry, and the last try uses the plain template, so the email still goes out.
5. Without Gmail nothing is written or sent (no more piles of unseen drafts). Matches shows "Auto-apply is paused: connect Gmail", and connecting Gmail starts auto-apply on the strong matches that are still fresh.
6. People see what happened: an "auto-applied" count in the Today panel, Applications → "Sent automatically", an "Auto-applied" tag on each one, and a Telegram message per send with the fit score and a link to the email in Gmail.
7. Tests: `tests/test_auto_apply.py` (7 tests).

**The live numbers before the fix** (server, 7 Dec): only 3% of last week's jobs had an email (485 of 16,170) and 94% were career-site links. 8 people had auto-apply on but only 1 had Gmail; 217 drafts in 30 days, 9 sent; 54 auto-applies failed when the AI ran out of quota.

**Still to watch after deploy:** the share of sends that used the template, and how many of the 7 people without Gmail connect it once the banner shows.

### Job pages: requirements only ✅ 7 Dec 2026

The job page used to paste the whole post, company story included. It now shows **"What they're asking for"**: experience, degree, skills, and the requirement bullets from the post (`sonar/jd.py`, no AI calls). Duties, the company story, perks and how-to-apply are left out. The full post sits folded under "Read the full listing" for anyone who wants it. Tests: `tests/test_jd.py`. About a quarter of posts list no requirements at all (mostly reposts that only give a link); those say so.

### More jobs from LinkedIn and X posts ✅ 7 Dec 2026, free

**Why most jobs are links:** career pages (115 boards) and job feeds give thousands of listings a week, all "apply on our site". LinkedIn and X hiring posts are where emails are ("send your CV to..."). Both are now read for free, with no login and no paid API:

- **How:** Google News search limited to `linkedin.com/posts` or `x.com` finds recent posts. LinkedIn posts are read from their public page (as before). X posts are read from X's public embed endpoint, the one websites use to show an embedded post (`scrapers/x_scraper.py`). Posts over ~280 characters come back cut short; the job keeps the link to the full post.
- **Searches:** LinkedIn 51 every 5 minutes, X 27 every 15 minutes (`sonar/sources/queries.py`). 16 of them per site look for resume-by-email posts ("cv to", "resume to", "interested candidates" + email, "resume gmail.com", per kind of job).
- **Lesson:** Google News ignores the `when:` time window once a query ORs several quoted phrases, and returns years-old posts. The resume-by-email LinkedIn searches added earlier on 7 Dec had that shape and found nothing fresh; they were rewritten as one phrase per search. Checked: most searches return 10–40 posts from the last 1–2 days.
- **Cost control:** Google News links are decoded once and remembered, so repeat results cost nothing. X posts plainly for countries we don't serve (Nigeria, Indonesia, Pakistan and others) are dropped before the AI reads them.
- **Test run (7 Dec, 4 X searches):** 67 fresh posts, 22 real hiring posts, 6 with an email.
- **Watch after deploy:** X and LinkedIn job counts in `/admin`, Google 429 (rate-limit) warnings in the worker log, and Gemini quota use. If Google rate-limits, slow the LinkedIn searches to every 10 minutes.
- **Paid options, not needed now:** the X API (`X_BEARER_TOKEN`, pay per use) replaces the free X path when set; Apify LinkedIn post search costs about $1.50–3 per 1,000 posts.

### B. New feature: apply for people on company career-site links

**Why:** 94% of jobs are links, not emails. Applying there is the main thing people want done for them.

**Research (Dec 2026):**
- **Official APIs need the company's key.** Greenhouse's application POST needs the company's Job Board key, and Lever's apply endpoint needs a key set up by a Lever admin. We cannot use them for jobs we did not post. They only help with companies that partner with us. ([Greenhouse Job Board API](https://developers.greenhouse.io/job-board.html), [Lever API overview](https://hire.sandbox.lever.co/developer/documentation))
- **What others do.** Simplify has two products: Copilot fills the form in your own browser and you click Submit, and Autopilot submits for you on Workday, Greenhouse, Ashby and others. Many Chrome extensions (Job Copilot, JobCopy and others) fill Greenhouse, Lever and Ashby forms and leave the Submit click to you. ([Simplify roundup](https://simplify.jobs/blog/best-ai-auto-apply-tools-2026), [Jobscan on auto-apply](https://www.jobscan.co/blog/auto-apply-job-tools/))
- **What goes wrong.** Filling gets much less accurate on complex sites like Workday. Fully automatic mass-applying gets about 1–6% callbacks, per one review. Some forms have CAPTCHAs, and those must never be bypassed. LinkedIn Easy Apply and Naukri forbid automation in their terms, so we leave them out.

**Recommended plan: three steps, each useful on its own**

1. **Apply kit on every link job (1–2 days).** Next to "Apply & track", show "Answers for this form": a tailored cover note, short answers to the usual questions (why this company, notice period, expected pay, years with X), and copy buttons. Then open the company link, and the person pastes and submits. "I've applied" marks it in the tracker (that part exists).
2. **HiringSonar Chrome extension: fill the form, you click Submit (2–3 weeks).** This is the safe, honest version of "apply for me", and it works with logins and CAPTCHAs because the person is there.
   - It detects the site: Greenhouse, Lever and Ashby first, then Workable, SmartRecruiters, Recruitee and BambooHR, and Workday last.
   - It fills name, email, phone, LinkedIn, location, resume upload, and work-authorisation and notice-period answers from the profile. The AI writes answers to the custom questions from the resume and the job post.
   - The person checks and clicks Submit. The extension tells HiringSonar, and the tracker marks it "Applied".
   - Sign in with the HiringSonar account (a token, never a password). Publish it on the Chrome Web Store.
3. **"Apply for me" on our server, for simple sites only (Pro, after step 2 proves the form-filling).** A browser on our server opens the link, fills the form the same way, and saves a **screenshot of the filled form**. The person approves it from the app or Telegram ("Submit" / "Change"). Only then is it submitted.
   - Only on Greenhouse, Lever and Ashby forms that have no CAPTCHA and need no account. Anything else falls back to step 2 or step 1.
   - Daily cap and best-fit-first, as for Gmail auto-apply.
   - Needs a bigger server (the Ampere move in the next section); a headless browser won't fit in 1 GB.

**Profile additions all three steps need:** an "Application answers" section with phone, current city, LinkedIn/GitHub/portfolio links, notice period, current and expected pay, work authorisation and visa, willing to relocate, and optional diversity answers (default "prefer not to say"). Answers are saved per person and reused.

**Rules:**
- Nothing is submitted without the person's consent: a click in the extension, or an approval of the screenshot in step 3.
- Never solve or bypass CAPTCHAs.
- Never automate LinkedIn, Naukri or other sites whose terms forbid it.
- Never invent experience or answers that aren't backed by the resume. If an answer is unknown, ask the person.
- Log every submission (what, where, when) in the tracker. Let people delete their data.

**Build order:** step 1 now → "Application answers" on the profile → extension for Greenhouse/Lever/Ashby → measure fill accuracy on 50 real forms → more sites → step 3 for Pro.

---

Status on 7 December 2026. Live at hiringsonar.com on the Oracle server. 403 tests pass. Below: the older notes from 19–21 Nov, with what's done since marked ✅.

## Server: squeezed for now, move to Oracle Ampere when there's room

The site was slow on the first visit because the 498 MB VM was out of memory (695 MB in swap on 20 Nov).

✅ **Squeezed on 20 Nov.** The scheduler now runs inside the worker (`--with-scheduler`), and the scheduler service is gone. Oracle's cloud agent and performance logging (pcp), tuned and libstoragemgmt are switched off. `vm.swappiness=10` is set and Postgres runs 1 autovacuum worker. Swap fell from 642 MB to about 270 MB, and the homepage loads in about 0.5 s after 15 minutes idle (was ~4 s). Note: with the cloud agent off, the Oracle console no longer shows CPU/memory graphs or offers Run command; turn it back on with `sudo systemctl enable --now oracle-cloud-agent`.

**Still to do: move to an Always Free Ampere A1 VM** (ARM, up to 4 OCPU / 24 GB). On 20 Nov Mumbai (one availability domain) was out of A1 capacity, even for 1 OCPU / 6 GB. The settings are saved as a stack in the console: open it and click Create now and then. Upgrading to Pay As You Go usually gets capacity (the free resources stay free).
1. You create the A1 VM (name `hiringsonar-a1`, Oracle Linux 9, VCN/subnet `*-20261118-2005`, public IPv4 on, `~/.ssh/hiringsonar.pub`).
2. I set it up from `deploy/oracle` (Postgres, systemd, Caddy, `.env`, backup cron), restore the latest nightly backup, and check row counts.
3. Point the `hiringsonar.com` A record in Cloudflare to the new IP. Caddy gets HTTPS on its own. Check sign-in, Gmail send and `/healthz`, then retire the old VM after a few days.

## Where we are (agreed order, 19 Nov)

1. ✅ **Backups.** Nightly at 03:30 IST (cron as `opc`: `0 22 * * *` GMT runs `deploy/oracle/backup.sh`, kept 14 days in `/opt/hiringsonar/backups`, log in `backup.log`). First backup taken 19 Nov and test-restored: same row counts as live. Still open: the copies sit on the same VM, so also copy them off the server (see section 5).
2. **Now: testing (you).** Work through the open items in section 2 below. Note anything odd and we fix it.
3. **Growth (section 4).** Still open: job supply from Workday/Darwinbox/Keka sites, WhatsApp paperwork, Q&A/comparison/guide pages, a 2–3 college closed beta, contacting companies from `/admin/leads`.

Shipped 19 Nov: invite a friend (+5 free applications a day per friend who uploads a resume, under the daily cap of 40 on the server), the companies-to-contact list at `/admin/leads`, and the homepage style on every page.

---

## 1. Blockers before any real student signs in ✅ all done (18–19 Nov)

Gemini key (`gemini-3.5-flash-lite` / `gemini-3.5-flash`), Google Cloud project with OAuth and the Gmail API, hiringsonar.com with HTTPS, help@hiringsonar.com, `SECRET_KEY` and `ENCRYPTION_KEY`, "HiringSonar" on the legal pages (no company registered yet; free Udyam registration is an option, e.g. for Meta verification), and hosting on the Oracle VM. `python -m sonar check` lists anything a deploy still lacks.

## 2. Never tested, because it needs the keys above

Test each one on a staging address before inviting students.

- [x] Google sign-in, then connecting Gmail, then **sending one real application from your own Gmail** with the resume attached. Tested on localhost on 18 Nov 2026: the email arrived with the PDF attached.
- [ ] Follow-ups: five days after sending, the tracker (and chat) offers Send follow-up; tap it and check the email lands in the same thread for the recipient. They replied should stop the offers.
- [ ] Referral ask sent from Gmail.
- [ ] Gemini extraction on a day of real posts: check titles, companies, cities and the scam filter by eye.
- [ ] AI-written application emails and resume reviews: read 10 of each before trusting them.
- [ ] Telegram bot: connect it, get a job alert, and tap Apply for me from chat. (The bot token is set: the public channels post jobs. The personal bot flow is what still needs a test.)
- [ ] Auto-apply on the live site: turn it on, connect Gmail, and check the first sends, the Telegram message and Applications → Sent automatically.
- [ ] Company flow with Gemini on: a role brief, an AI interview, the grading, and the rejection feedback a student receives.
- [ ] Installing the PWA on a real Android and a real iPhone.
- [ ] Invite a friend on the live site: share your link, sign up from another Google account, upload a resume, and check Settings shows +5.
- [ ] `/admin/leads` on the live site: read a few messages, send one yourself, and mark it contacted.

## 3. Google's review

✅ **Decided 21 Nov: launch with `gmail.send` only.** Connect Gmail asks for one permission. We set each email's Message-ID ourselves so follow-ups thread, and since we can't see replies, follow-ups wait for the person's tap (Send follow-up / They replied in the tracker and chat).

- `gmail.send` is a *sensitive* scope: until Google verifies the app, only **100 test users**, with an "unverified app" warning. Verification needs a privacy policy, a homepage and a demo video, and takes days to weeks. No CASA assessment.
- Later, once revenue covers the yearly CASA assessment, `gmail.metadata` can bring back automatic reply detection.
- In the Google Cloud console, remove `gmail.metadata` from the OAuth consent screen's scopes if it was added there.
- ✅ 7 Dec 2026: `gmail.send` verification submitted to Google. Waiting on their reply.

## 4. Product gaps compared with Hopin

| Gap | Hopin has | Effort | Suggestion |
|---|---|---|---|
| ✅ **Payments** | Weekly, monthly and quarterly prepaid plans via Razorpay, no auto-renew | Done | Dodo Payments: Pro passes and hirer boosts, with checkout and webhooks (`sonar/payments.py`). |
| **Job supply** | About 24,000 live listings from job boards and career pages | Medium | Partly done: 115 career boards (Greenhouse, Lever, Ashby, SmartRecruiters), Y Combinator and 7 job feeds; about 16,000 jobs a week by 7 Dec. **Not done:** Workday, Darwinbox and Keka sites, which many Indian companies use. More LinkedIn/X posts: see "More jobs from LinkedIn and X posts" at the top. |
| **WhatsApp** | WhatsApp is their main channel | Medium, mostly Meta paperwork | Code exists. It needs Meta business verification and an approved `job_alert` template. Start the paperwork now, because approval is slow. |
| Native mobile app | iOS and Android | Large | The PWA covers most of it. Build a native app only if students ask. |
| Q&A pages (~108) | `/answers/...`, programmatic pages with live counts | Small–medium | Not started. Good for Google traffic. Write 20 good ones rather than 100 thin ones. |
| Comparison pages | vs Internshala, Naukri, LinkedIn Easy Apply; best job apps | Small each | Not started. Write them carefully: every claim about a competitor needs a source. |
| Guides (~10) | How to get a job with no experience, how to get interview calls, and so on | Small each | Not started: the blog still has 2 posts. Aim for 2 a week. |
| Intern tracker with predicted dates | `/roles`, built from three years of hiring history | Large | Skip until we have a year of our own data. |
| Job-search time calculator | `/calculator` | Small | Low value; skip. |
| AI interview recordings | Video or audio recordings on the company side | Large | Text interviews are enough for a first company customer. |
| Real proof | 64,000+ students, testimonials, logos of companies where users got interviews | n/a | Collect real ones from beta users. Never invent them. |

## 5. Engineering work before scaling

- **Error alerts.** Errors only reach the logs now (`SENTRY_DSN` not set on the server). Add Sentry (free tier) so you hear about failures before students do.
- **Off-site backups.** Nightly `pg_dump` on the server works and restores (19 Nov), but the copies live on the same VM. Copy them somewhere else too (Oracle Object Storage free tier, Cloudflare R2, or Google Drive) so losing the VM doesn't lose the data.
- **Uptime check.** Point a free monitor (UptimeRobot, Better Stack) at `/healthz`.
- **Worker count.** A LinkedIn scrape takes several minutes and holds a worker the whole time. Run at least 2 workers (the deploy setup already does), or give scraping its own worker with `--kinds`.
- **Gemini free-tier limits.** `AI_RPM=10` per process. At around 200 posts a day plus resumes and emails, that's fine. With thousands of students, move to the paid tier.
- ✅ **Duplicate jobs.** Done 18 Nov: a social repost of the same company and title within 48 hours is saved once (and passes on its apply email). Separate career-board listings are never merged.
- **Scraper fragility.** LinkedIn posts are found through Google News search. If Google changes or rate-limits it, supply drops to zero. Watch the daily job count and alert when it falls.
- ✅ **Admin view.** Done 18 Nov: `/admin` for emails in `ADMIN_EMAILS` shows signups and sources, Gmail connections, sends, failures, dead tasks, company leads and daily job supply with a low-supply warning.
- ✅ **Analytics.** PostHog on every page (own org, project 795469), sent through hiringsonar.com/relay so ad blockers don't drop it.
- ✅ **Rate limiting.** Sign-in (120 requests per 10 minutes per address), and the public forms and API writes (`public_form_limit`, `api_write_limit`).
- **Load test** the jobs list and matching with about 10,000 jobs and about 1,000 students before a public launch.

## 6. Content and trust

- Fill in the real company name, address and support email; then read the privacy policy and terms end to end. If you're collecting resumes at scale, get them reviewed by a lawyer once (India's DPDP Act).
- Replace the demo jobs (marked "Fictional demo post for local development") with real data before launch: do not run `seed-demo` in production.
- Write a short **About** story: who built it and why. Students trust a founder's face more than a logo.

## 7. Suggested launch order

1. **This week:** get the keys from section 1, deploy to staging, and work through section 2. Start the WhatsApp and Google verification paperwork, since both are slow.
2. **Closed beta, up to 100 students** from 2–3 colleges you can reach directly. Watch every application sent for the first week.
3. **Fix what the beta shows**, add Sentry, backups and an admin view, and add 50+ career pages to grow job supply.
4. ✅ **Payments** (Dodo, Nov).
5. **Public launch** after Google verification: SEO pages, guides, and real testimonials from the beta.

## 8. Already done

- Auto-apply fixes, requirements-only job pages, free X and LinkedIn post search (7 Dec).
- Career-aware matching: frontend vs backend vs fullstack, kinds of work and industries read from the resume and the post (Dec).
- Signed-in app frame with side menu and Today panel; tech vs other jobs; two public Telegram channels; Dodo payments; PostHog (Nov–Dec).
- Homepage style (clean gradient, Manrope) on every page, checked on phone, tablet and desktop (19 Nov).
- Invite a friend and the companies-to-contact list (19 Nov).
- Nightly database backups with a tested restore (19 Nov).
- Student app: alerts, matches with a fit score, Apply for me / Apply with me from Gmail, referrals, follow-ups, a tracker, resume score with fixes, data export, clear history, account deletion, and an installable app.
- Company side: role brief → AI role profile → candidate search → AI interview → optional work task → shortlist, booked interviews, and feedback for every rejected candidate.
- Growth pages: fresher, internship, city and role pages, hidden jobs, off-campus drives, company hiring pages, city hiring reports, an open dataset, a stipend calculator, the cold-email wall, a blog, a changelog, `llms.txt` and agent docs, and Markdown versions of pages.
- Production setup: resumes stored in Postgres, a startup safety check, `python -m sonar check`, HTTPS via Caddy, a Render blueprint and DEPLOY.md.
