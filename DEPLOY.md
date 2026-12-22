# Going live

Everything in the code is ready. What's left needs your accounts, so only you can do it. Plan on about two hours, plus Google's review time.

Run this at any point to see what's still missing:

```bash
python -m sonar check
```

## 1. Accounts and keys

| What | Where | Put it in |
|---|---|---|
| A domain | Any registrar (GoDaddy, Namecheap, Cloudflare) | `BASE_URL=https://yourdomain.com` |
| Support inbox | Google Workspace or Zoho Mail on that domain | `SUPPORT_EMAIL` |
| Secret key | Run `python -c "import secrets; print(secrets.token_urlsafe(48))"` | `SECRET_KEY` |
| Encryption key | Run `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` | `ENCRYPTION_KEY` (keep a copy: losing it logs every student out of Gmail) |
| Google sign-in and Gmail | console.cloud.google.com → new project → enable **Gmail API** → OAuth consent screen (External) → Credentials → OAuth client (Web). Redirect URI: `https://yourdomain.com/auth/google/callback` | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` |
| AI (required: without it job titles and companies are read by regex and often come out wrong) | aistudio.google.com/apikey (free tier) | `GEMINI_API_KEY` |
| Telegram alerts | Message @BotFather → `/newbot` | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_BOT_USERNAME`, then run `python -m sonar telegram-webhook` once after deploy |
| Company name for legal pages | Your registered entity | `LEGAL_ENTITY`, `LEGAL_CITY` |

Optional: WhatsApp (needs Meta business verification and an approved `job_alert` template), and X as a source (paid X API plan).

### About Google's review

Until Google verifies the app, at most **100 people** can sign in, and each one sees an "unverified app" warning. That's fine for a beta. Add early users under OAuth consent screen → Test users. Two scopes need review:

- `gmail.send` (sending applications) is a *sensitive* scope. It needs Google's verification: a privacy policy URL (`/privacy`), a homepage, and a short video of the sign-in flow. This usually takes a few days to a few weeks.
- `gmail.metadata` (spotting replies, so follow-ups stop) is a *restricted* scope. It also needs a yearly third-party security assessment (CASA), which costs money.

Decide before you submit: keep reply detection and do the assessment, or launch with send-only and have students mark replies in their tracker. Hopin launched with send-only.

## 2a. Deploy on one server (cheapest, about ₹500–1,000 a month)

A 2 GB VPS (DigitalOcean, Hetzner, AWS Lightsail) running Docker.

```bash
git clone https://github.com/Akshh057/job-radar.git && cd job-radar
cp .env.example .env    # fill in everything from step 1, set ENV=prod, DOMAIN=yourdomain.com, POSTGRES_PASSWORD=<random>
docker compose --profile https up -d --build --scale worker=2
docker compose run --rm api python -m sonar check
```

Point the domain's A record at the server first. Caddy fetches the HTTPS certificate on its own. Postgres data and Caddy certificates live in Docker volumes. Back up Postgres daily (`pg_dump`), or use a managed database and set `DATABASE_URL`.

## 2b. Deploy on Render (no server to manage, about $25 a month)

1. render.com → New → **Blueprint** → pick this repo. It reads `render.yaml` and creates the database, the web app, a worker and the scheduler.
2. Fill in the empty variables in the `hiringsonar` environment group (step 1), then redeploy.
3. Settings → Custom domain → add yours, and set `BASE_URL` to it.

Migrations run on every deploy before the new version takes traffic.

## 3. After the first deploy

- [ ] Open `https://yourdomain.com/healthz`. It should say `{"ok": true}`.
- [ ] Sign in with Google, upload a resume, and check your matches and resume score.
- [ ] Connect Gmail and send yourself one application from a test job.
- [ ] `python -m sonar telegram-webhook`, then message the bot and tap the connect link.
- [ ] Submit the sitemap (`/sitemap.xml`) in Google Search Console.
- [ ] Read `/privacy` and `/terms` once with your real company name in place.

## What runs where

| Process | Command | Scale |
|---|---|---|
| Web | `python -m sonar api` | Stateless, run 1–N |
| Worker | `python -m sonar worker` | 1–N. Sends email, matches jobs, reads posts |
| Scheduler | `python -m sonar scheduler` | One is enough; two is safe |
| Migrations | `python -m sonar migrate` | Once per deploy |

Resumes are stored in Postgres, so web and worker processes can sit on different machines.

## Payments and the free plan's alerts

Pro checkout runs through Dodo Payments. Nothing shows a buy button until the keys are set:

```
DODO_API_KEY=...
DODO_WEBHOOK_KEY=whsec_...        # signing secret of the /webhooks/dodo endpoint
DODO_ENVIRONMENT=test_mode        # live_mode for real money
DODO_PRODUCT_PRO_WEEK_USD=...     # $5 for 7 days
DODO_PRODUCT_PRO_MONTH_USD=...    # $10 for 30 days
DODO_PRODUCT_PRO_YEAR_USD=...     # $99 for a year
DODO_PRODUCT_PRO_WEEK=...         # ₹99 for 7 days (India)
DODO_PRODUCT_PRO_MONTH=...        # ₹299 for 30 days (India)
DODO_PRODUCT_BOOST=...            # ₹2,499 hirer boost
```

`python -m sonar dodo-products` creates any missing product in Dodo and prints these lines.
Each pair of Pro buttons shows only when both of its product ids are set.

Free users get one digest of matches a day, around 8-9am in their first market; Pro and trial
users get each match the minute it's found. `FREE_ALERTS=instant` turns the digest off and sends
everyone alerts instantly, as before.

## Bluesky hiring posts

Bluesky's search only answers signed-in requests, so HiringSonar signs in with an app
password (not your main password):

1. Create a Bluesky account for HiringSonar (or use yours).
2. In Bluesky, open Settings > Privacy and security > App passwords and add one.
3. Set these and restart the worker:

```
BSKY_HANDLE=yourname.bsky.social
BSKY_APP_PASSWORD=xxxx-xxxx-xxxx-xxxx
```

The worker then searches new English posts for hiring phrases every 10 minutes. Without
these two lines, Bluesky is skipped.
