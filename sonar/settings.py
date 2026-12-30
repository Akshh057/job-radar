"""All runtime configuration comes from environment variables (or a .env file).

Nothing secret lives in the repo. Every integration is optional: when its keys are
missing the feature switches off and the rest of the system keeps working.
"""

from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "HiringSonar"
    base_url: str = "http://localhost:8000"
    env: str = "dev"  # dev | prod

    database_url: str = "postgresql+psycopg://localhost/hiringsonar"
    # Connection pool per process. Kept modest so API + worker stay well below
    # Postgres max_connections (25 on the small VPS, 22 non-superuser slots).
    db_pool_size: int = 5
    db_max_overflow: int = 5
    db_pool_timeout: int = 30
    db_pool_recycle: int = 1800
    # Per-connection Postgres timeouts (ms). Default 0 (off) for workers/migrations;
    # `sonar api` sets tight defaults so a stalled request can never wedge the pool.
    db_statement_timeout_ms: int = 0
    db_idle_in_tx_timeout_ms: int = 0
    # Cap concurrent HTTP requests in uvicorn so overload fails fast with 503 instead
    # of piling up sockets and thrashing RAM on a small VPS. 0 = unlimited.
    api_limit_concurrency: int = 48

    # Signs session cookies and link tokens. MUST be overridden in prod.
    secret_key: str = "dev-secret-change-me"
    # Fernet key (urlsafe base64, 32 bytes) used to encrypt OAuth tokens at rest.
    encryption_key: str = ""

    # Gemini (Google AI Studio key). Free tier for now: requests are rate-limited,
    # and on the free tier Google may use prompts to improve its products.
    gemini_api_key: str = ""
    # Cheap, high-limit model for reading posts and resumes.
    ai_model_fast: str = "gemini-3.5-flash-lite"
    # Better writer for application emails, referral asks and tailoring.
    ai_model_writer: str = "gemini-3.5-flash"
    # Requests per minute this process allows itself (stay under the free-tier limit).
    ai_rpm: int = 10
    # Groq (console.groq.com), the backup when Gemini is out of quota or busy. Free-tier
    # quotas are per model, so each model in the list adds its own daily allowance.
    groq_api_key: str = ""
    groq_models: str = "openai/gpt-oss-120b,openai/gpt-oss-20b,qwen/qwen3.8-27b"
    groq_rpm: int = 25  # free tier allows 30 a minute per model
    # Requests a day each model allows on the free tier (Gemini resets at midnight Pacific,
    # Groq per UTC day), as the providers reported them in Dec 2026. Models not listed are
    # only benched for the day once they answer "daily quota exceeded".
    ai_daily_limits: str = ("gemini-3.5-flash-lite=500,openai/gpt-oss-120b=100,"
                            "openai/gpt-oss-20b=100,qwen/qwen3.8-27b=100")
    # Background work (reading scraped posts, funding news) may use this share of each model's
    # day; the rest stays for drafts, tailoring and resume reads for people using the site.
    ai_background_share: float = 0.7

    # Google OAuth (sign-in + Gmail send)
    google_client_id: str = ""
    google_client_secret: str = ""

    # Telegram bot (personal chat with each job seeker)
    telegram_bot_token: str = ""
    telegram_webhook_secret: str = ""
    telegram_bot_username: str = ""
    # Public jobs channels the bot posts fresh jobs to (the bot must be an admin in each).
    # Tech jobs go to TELEGRAM_CHANNEL, every other job to TELEGRAM_CHANNEL_GENERAL (sonar.fields
    # decides which). Only jobs people in India can take are posted (sonar.channels.broadcast).
    # Empty = that channel is off.
    telegram_channel: str = ""
    telegram_channel_general: str = ""
    telegram_channel_batch: int = 4  # jobs per channel per run (a run every 30 minutes)

    # WhatsApp Cloud API
    whatsapp_token: str = ""
    whatsapp_phone_number_id: str = ""
    whatsapp_verify_token: str = ""
    whatsapp_app_secret: str = ""
    # Approved template used to reach users outside the 24h customer-service window.
    whatsapp_alert_template: str = "job_alert"

    # X (Twitter) API v2 recent search, optional paid source.
    x_bearer_token: str = ""
    # Bluesky hiring posts (sonar.sources.bluesky): a Bluesky account's handle and an app password
    # (Bluesky > Settings > Privacy and security > App passwords). Empty = Bluesky is skipped.
    bsky_handle: str = ""
    bsky_app_password: str = ""
    # HiringSonar's own accounts that post remote jobs (sonar.channels.social). Empty = off.
    social_bsky_handle: str = ""
    social_bsky_app_password: str = ""
    social_posts_per_run: int = 1  # a run every hour
    social_x_api_key: str = ""
    social_x_api_secret: str = ""
    social_x_access_token: str = ""
    social_x_access_secret: str = ""
    social_x_per_day: int = 0  # X charges per post, so off until set

    # Hiring-manager email finder (optional verification APIs; falls back to free MX + SMTP check).
    hunter_api_key: str = ""
    email_verify_api_url: str = ""
    email_verify_api_key: str = ""
    smtp_verify_enabled: bool = True
    max_sends_per_manager_week: int = 5

    # PostHog product analytics (project API key, starts with "phc_"). Empty = no tracking
    # script at all. The browser library loads only after the page has finished loading.
    posthog_key: str = ""
    # Where the browser sends events. In prod this is our own /relay path (Caddy forwards it
    # to PostHog) so ad blockers don't drop events; the default goes to PostHog directly.
    posthog_host: str = "https://us.i.posthog.com"  # https://eu.i.posthog.com for the EU cloud
    posthog_ui_host: str = "https://us.posthog.com"

    # Resume storage: local folder in dev, S3-compatible bucket later.
    upload_dir: str = "data/uploads"

    # Scraping
    max_post_age_days: float = 2.0
    scraper_proxy: str = ""

    # Search Console & instant indexing (optional).
    # GOOGLE_SITE_VERIFICATION renders the <meta name="google-site-verification"> tag.
    # GOOGLE_INDEXING_SA_FILE points to a Google Cloud service-account JSON for the Indexing API.
    # INDEXNOW_KEY enables instant Bing/Yandex/DuckDuckGo/ChatGPT Search pings + /<key>.txt verification.
    google_site_verification: str = ""
    google_indexing_sa_file: str = ""
    indexnow_key: str = ""

    # Where stored copies of busy public pages are kept (up to ~100 MB). Use a disk folder if /tmp is in RAM.
    page_cache_dir: str = "/tmp/hiringsonar-pages"
    # The web process's own address (http://127.0.0.1:8000): the worker keeps landing pages ready there. Empty = off.
    warm_pages_url: str = ""
    # Where the worker leaves the landing page counts for the web process to read. Empty = the web process counts.
    landing_counts_file: str = ""

    # Public pages (about, contact, legal). Fill these in before launch.
    support_email: str = "help@example.com"
    # Emails from HiringSonar itself (checkout reminders), sent through Resend. Off until both are set.
    resend_api_key: str = ""
    email_from: str = ""  # e.g. "HiringSonar <hello@mail.hiringsonar.com>", on a domain verified in Resend
    # Job alerts by email (sonar.services.job_alerts). Resend's free tier is 100 emails a day in all.
    alert_emails_per_day: int = 60
    alert_confirms_per_day: int = 25
    free_contact_emails_per_day: int = 0  # off since 27 Dec 2026 (280 sent; its text says one contact, accounts now open 3)
    email_postal_address: str = ""  # shown at the foot of alert emails; US law asks for one in marketing email
    legal_entity: str = "HiringSonar"
    legal_city: str = "India"

    # Comma-separated emails that can open /admin (signups, sends, failures, job supply).
    admin_emails: str = ""

    # Plans. Free students get this many applications a day; trial/unlimited lift it.
    free_applies_per_day: int = 10
    # How free users get job alerts: "digest" (one message a day, Pro and trial get them the
    # minute they're found) or "instant" (everyone gets them instantly, as before).
    free_alerts: str = "digest"
    digest_max_items: int = 5
    # Post-only jobs: the poster's name and how to reach them show only to Pro and trial users.
    contact_paywall: bool = True
    # Career-page jobs: how many company apply links the free plan opens in any 7 days. 0 = no limit.
    free_apply_links_per_week: int = 3
    # Hidden jobs: how many posters' contacts each free account opens, once ever. 0 = none, Pro only.
    # 1 from 23 to 27 Dec 2026: 134 people used it, 2 opened checkout, nobody paid. 3 since, in place of the trial.
    free_contacts: int = 3
    # Starter, paid once: this many contacts on top of the free ones, and apply links in any 7 days.
    starter_contacts: int = 25
    starter_apply_links_per_week: int = 25
    trial_days: int = 0  # a no-card Pro trial. 0 = none (off since 27 Dec 2026: 17 used it, none paid)
    # Offer the free trial right at the contact lock too (job page, draft). Off: 17 trials there,
    # 15 grabbed one contact in a minute and left, none paid. Needs TRIAL_DAYS.
    trial_at_paywall: bool = False
    # Invite a friend: extra free applications a day for each invited friend who uploads a resume.
    invite_bonus_applies: int = 5
    # Hard safety cap for every plan, so a student's Gmail never looks like a spammer.
    max_auto_applies_per_day: int = 40
    followup_after_days: int = 5

    # Dodo Payments (merchant of record): Pro passes for job seekers and post boosts for
    # hirers. Empty key = checkout buttons are hidden. Product ids come from
    # `python -m sonar dodo-products`, which creates the products and prints these lines.
    dodo_api_key: str = ""
    dodo_webhook_key: str = ""  # the webhook endpoint's signing secret, "whsec_..."
    dodo_environment: str = "test_mode"  # "live_mode" for real money
    dodo_product_pro_week: str = ""
    dodo_product_pro_month: str = ""
    dodo_product_pro_week_usd: str = ""   # $5 for 7 days, for everyone outside India
    dodo_product_pro_month_usd: str = ""  # $10 for 30 days, for everyone outside India
    dodo_product_pro_year_usd: str = ""   # $99 for a year
    dodo_product_starter: str = ""      # ₹399 once, India
    dodo_product_starter_usd: str = ""  # $4 once, everywhere else
    dodo_product_boost: str = ""

    @property
    def is_prod(self) -> bool:
        return self.env == "prod"

    @property
    def ai_enabled(self) -> bool:
        return bool(self.gemini_api_key or self.groq_api_key)

    @property
    def ai_daily_limit_map(self) -> dict[str, int]:
        out = {}
        for part in self.ai_daily_limits.split(","):
            name, _, n = part.strip().rpartition("=")
            if name and n.strip().isdigit():
                out[name.strip()] = int(n)
        return out

    @property
    def groq_model_list(self) -> list[str]:
        return [m.strip() for m in self.groq_models.split(",") if m.strip()]

    @property
    def admin_email_set(self) -> set[str]:
        return {e.strip().lower() for e in self.admin_emails.split(",") if e.strip()}

    @property
    def google_enabled(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret)

    @field_validator("database_url")
    @classmethod
    def _psycopg_driver(cls, v: str) -> str:
        # Hosts hand out postgres:// or postgresql:// URLs; SQLAlchemy needs the psycopg (v3) driver named.
        for prefix in ("postgres://", "postgresql://"):
            if v.startswith(prefix):
                return "postgresql+psycopg://" + v[len(prefix):]
        return v

    def launch_problems(self) -> list[str]:
        """Settings that make a production deploy broken or unsafe. Empty list = good to go."""
        problems = []
        if self.secret_key in ("", "dev-secret-change-me", "change-me-to-64-random-chars") or len(self.secret_key) < 32:
            problems.append("SECRET_KEY: set 32+ random characters")
        if not self.encryption_key:
            problems.append("ENCRYPTION_KEY: generate a Fernet key")
        if not self.base_url.startswith("https://") or "localhost" in self.base_url:
            problems.append("BASE_URL: your public https:// address")
        if not self.google_enabled:
            problems.append("GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET: needed for sign-in (dev sign-in is off in prod)")
        if not self.ai_enabled:
            problems.append("GEMINI_API_KEY or GROQ_API_KEY: without one job titles and companies are read by regex and often come out wrong")
        if self.support_email.endswith("@example.com"):
            problems.append("SUPPORT_EMAIL: a real inbox, shown on legal and help pages")
        return problems


@lru_cache
def get_settings() -> Settings:
    return Settings()
