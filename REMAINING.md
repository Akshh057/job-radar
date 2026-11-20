# HiringSonar: what's left, and what I'd do next

Status on 19 November 2026, `main` at `fd95c89`. Live at hiringsonar.com on the Oracle server. 75 tests pass.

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
3. **Later: discuss growth (section 4).** Job supply from Workday/Darwinbox/Keka sites, WhatsApp paperwork, Q&A/comparison/guide pages, a 2–3 college closed beta, contacting companies from `/admin/leads`.

Shipped 19 Nov: invite a friend (+5 free applications a day per friend who uploads a resume, under the daily cap of 40 on the server), the companies-to-contact list at `/admin/leads`, and the homepage style on every page.

---

## 1. Blockers before any real student signs in

These need your accounts, so only you can do them. Step-by-step instructions are in [DEPLOY.md](DEPLOY.md). Run `python -m sonar check` to see what's still missing.

| # | What | Why it blocks | Where |
|---|---|---|---|
| 1 | ✅ **Gemini API key** (done 18 Nov; the code now uses `gemini-3.5-flash-lite` / `gemini-3.5-flash`, because 2.5 is closed to new keys) | Without it, job titles and companies come out garbled (for example "Indianairforce Afcat2026 Hiringfreshers", or the poster's name as the company). Production refuses to start without it. | aistudio.google.com/apikey |
| 2 | ✅ **Google Cloud project**: OAuth client plus Gmail API (done 18 Nov, project `hiringsonar`, in Testing mode; add `https://<domain>/auth/google/callback` once the domain is bought) | No one can sign in, and Apply for me can't send. Dev sign-in is off in production. | console.cloud.google.com |
| 3 | ✅ **Domain and HTTPS** (done 18 Nov: hiringsonar.com via BigRock, DNS on Cloudflare, HTTPS by Caddy) | Google sign-in needs a public `https://` address. | Any registrar |
| 4 | ✅ **Support inbox** (done 18 Nov: help@hiringsonar.com forwards to Gmail via Cloudflare Email Routing) | It's shown on the legal, help and contact pages. Right now it reads `help@example.com`. | Google Workspace / Zoho |
| 5 | ✅ **`SECRET_KEY` and `ENCRYPTION_KEY`** (set on the server, checked 19 Nov) | Sessions and stored Gmail tokens depend on them. | Commands in DEPLOY.md |
| 6 | ✅ **Company name** (18 Nov: legal pages say "HiringSonar"; no company registered yet. Free Udyam registration is an option later, e.g. for Meta verification.) | | |
| 7 | ✅ **Hosting** (done 18 Nov: Oracle Always Free micro VM, Postgres on the VM, systemd + Caddy; files in deploy/oracle, update with `sh deploy/oracle/update.sh`) | There's nowhere to run it yet. | DEPLOY.md, step 2 |

## 2. Never tested, because it needs the keys above

Test each one on a staging address before inviting students.

- [x] Google sign-in, then connecting Gmail, then **sending one real application from your own Gmail** with the resume attached. Tested on localhost on 18 Nov 2026: the email arrived with the PDF attached.
- [ ] Follow-ups: five days after sending, the tracker (and chat) offers Send follow-up; tap it and check the email lands in the same thread for the recipient. They replied should stop the offers.
- [ ] Referral ask sent from Gmail.
- [ ] Gemini extraction on a day of real posts: check titles, companies, cities and the scam filter by eye.
- [ ] AI-written application emails and resume reviews: read 10 of each before trusting them.
- [ ] Telegram bot: connect it, get a job alert, and tap Apply for me from chat. (`TELEGRAM_BOT_TOKEN` is not set on the server yet.)
- [ ] Company flow with Gemini on: a role brief, an AI interview, the grading, and the rejection feedback a student receives.
- [ ] Installing the PWA on a real Android and a real iPhone.
- [ ] Invite a friend on the live site: share your link, sign up from another Google account, upload a resume, and check Settings shows +5.
- [ ] `/admin/leads` on the live site: read a few messages, send one yourself, and mark it contacted.

## 3. Google's review

✅ **Decided 21 Nov: launch with `gmail.send` only.** Connect Gmail asks for one permission. We set each email's Message-ID ourselves so follow-ups thread, and since we can't see replies, follow-ups wait for the person's tap (Send follow-up / They replied in the tracker and chat).

- `gmail.send` is a *sensitive* scope: until Google verifies the app, only **100 test users**, with an "unverified app" warning. Verification needs a privacy policy, a homepage and a demo video, and takes days to weeks. No CASA assessment.
- Later, once revenue covers the yearly CASA assessment, `gmail.metadata` can bring back automatic reply detection.
- In the Google Cloud console, remove `gmail.metadata` from the OAuth consent screen's scopes if it was added there.

## 4. Product gaps compared with Hopin

| Gap | Hopin has | Effort | Suggestion |
|---|---|---|---|
| **Payments** (unlimited auto-apply) | Weekly, monthly and quarterly prepaid plans via Razorpay, no auto-renew | Medium | You said later. The plan and trial logic already exists, so only checkout and webhooks are missing. |
| **Job supply** | About 24,000 live listings from job boards and career pages | Medium | **Biggest risk.** We get roughly 30–60 relevant posts a day. On 18 Nov `data/boards.txt` grew from 24 to 77 checked boards, and SmartRecruiters was added (Swiggy, Bosch, Freshworks, ServiceNow); one run now finds ~138 entry-level India roles, up from ~45. Many Indian startups use Workday, Darwinbox or Keka, which we don't read yet. |
| **WhatsApp** | WhatsApp is their main channel | Medium, mostly Meta paperwork | Code exists. It needs Meta business verification and an approved `job_alert` template. Start the paperwork now, because approval is slow. |
| Native mobile app | iOS and Android | Large | The PWA covers most of it. Build a native app only if students ask. |
| Q&A pages (~108) | `/answers/...`, programmatic pages with live counts | Small–medium | Good for Google traffic. Write 20 good ones rather than 100 thin ones. |
| Comparison pages | vs Internshala, Naukri, LinkedIn Easy Apply; best job apps | Small each | Write them carefully: every claim about a competitor needs a source. |
| Guides (~10) | How to get a job with no experience, how to get interview calls, and so on | Small each | The blog has 2 posts. Aim for 2 a week. |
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
- **Analytics.** Signup sources are recorded (`?ref=`), but no dashboard shows them. Add privacy-friendly analytics (Plausible, Umami) to the public pages.
- **Rate limiting.** Sign-in is done (18 Nov: 120 requests per 10 minutes per address, shared across processes through Postgres). Still to do: the cold-email submission form and the company contact form, which can reuse `sonar.web.ratelimit.limit`.
- **Load test** the jobs list and matching with about 10,000 jobs and about 1,000 students before a public launch.

## 6. Content and trust

- Fill in the real company name, address and support email; then read the privacy policy and terms end to end. If you're collecting resumes at scale, get them reviewed by a lawyer once (India's DPDP Act).
- Replace the demo jobs (marked "Fictional demo post for local development") with real data before launch: do not run `seed-demo` in production.
- Write a short **About** story: who built it and why. Students trust a founder's face more than a logo.

## 7. Suggested launch order

1. **This week:** get the keys from section 1, deploy to staging, and work through section 2. Start the WhatsApp and Google verification paperwork, since both are slow.
2. **Closed beta, up to 100 students** from 2–3 colleges you can reach directly. Watch every application sent for the first week.
3. **Fix what the beta shows**, add Sentry, backups and an admin view, and add 50+ career pages to grow job supply.
4. **Payments** once students are sending applications every day and hitting the free limit.
5. **Public launch** after Google verification: SEO pages, guides, and real testimonials from the beta.

## 8. Already done

- Homepage style (clean gradient, Manrope) on every page, checked on phone, tablet and desktop (19 Nov).
- Invite a friend and the companies-to-contact list (19 Nov).
- Nightly database backups with a tested restore (19 Nov).
- Student app: alerts, matches with a fit score, Apply for me / Apply with me from Gmail, referrals, follow-ups, a tracker, resume score with fixes, data export, clear history, account deletion, and an installable app.
- Company side: role brief → AI role profile → candidate search → AI interview → optional work task → shortlist, booked interviews, and feedback for every rejected candidate.
- Growth pages: fresher, internship, city and role pages, hidden jobs, off-campus drives, company hiring pages, city hiring reports, an open dataset, a stipend calculator, the cold-email wall, a blog, a changelog, `llms.txt` and agent docs, and Markdown versions of pages.
- Production setup: resumes stored in Postgres, a startup safety check, `python -m sonar check`, HTTPS via Caddy, a Render blueprint and DEPLOY.md.
