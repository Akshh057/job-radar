"""All runtime configuration comes from environment variables (or a .env file).

Nothing secret lives in the repo. Every integration is optional: when its keys are
missing the feature switches off and the rest of the system keeps working.
"""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "HiringSonar"
    base_url: str = "http://localhost:8000"
    env: str = "dev"  # dev | prod

    database_url: str = "postgresql+psycopg://localhost/hiringsonar"

    # Signs session cookies and link tokens. MUST be overridden in prod.
    secret_key: str = "dev-secret-change-me"
    # Fernet key (urlsafe base64, 32 bytes) used to encrypt OAuth tokens at rest.
    encryption_key: str = ""

    # Gemini (Google AI Studio key). Free tier for now: requests are rate-limited,
    # and on the free tier Google may use prompts to improve its products.
    gemini_api_key: str = ""
    # Cheap, high-limit model for reading posts and resumes.
    ai_model_fast: str = "gemini-2.5-flash-lite"
    # Better writer for application emails, referral asks and tailoring.
    ai_model_writer: str = "gemini-2.5-flash"
    # Requests per minute this process allows itself (stay under the free-tier limit).
    ai_rpm: int = 10

    # Google OAuth (sign-in + Gmail send)
    google_client_id: str = ""
    google_client_secret: str = ""

    # Telegram bot (personal chat with each student)
    telegram_bot_token: str = ""
    telegram_webhook_secret: str = ""
    telegram_bot_username: str = ""

    # WhatsApp Cloud API
    whatsapp_token: str = ""
    whatsapp_phone_number_id: str = ""
    whatsapp_verify_token: str = ""
    whatsapp_app_secret: str = ""
    # Approved template used to reach users outside the 24h customer-service window.
    whatsapp_alert_template: str = "job_alert"

    # X (Twitter) API v2 recent search, optional paid source.
    x_bearer_token: str = ""

    # Resume storage: local folder in dev, S3-compatible bucket later.
    upload_dir: str = "data/uploads"

    # Scraping
    max_post_age_days: float = 2.0
    scraper_proxy: str = ""

    # Public pages (about, contact, legal). Fill these in before launch.
    support_email: str = "help@example.com"
    legal_entity: str = "HiringSonar (company name pending)"
    legal_city: str = "India"

    # Plans. Free students get this many applications a day; trial/unlimited lift it.
    free_applies_per_day: int = 10
    trial_days: int = 7
    # Hard safety cap for every plan, so a student's Gmail never looks like a spammer.
    max_auto_applies_per_day: int = 40
    followup_after_days: int = 5

    @property
    def is_prod(self) -> bool:
        return self.env == "prod"

    @property
    def ai_enabled(self) -> bool:
        return bool(self.gemini_api_key)

    @property
    def google_enabled(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret)


@lru_cache
def get_settings() -> Settings:
    return Settings()
