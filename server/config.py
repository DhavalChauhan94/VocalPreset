"""All settings come from the environment (or a git-ignored .env). Nothing secret has a default."""
from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="VP_", env_file=".env", extra="ignore")

    env: Literal["development", "test", "production"] = "development"
    secret_key: str = Field(min_length=32)          # signs OAuth state; no default on purpose
    database_url: str                               # least-privilege app role
    migration_database_url: str | None = None       # schema owner, used only by Alembic
    redis_url: str | None = None                    # rate limits; falls back to in-process counters
    public_url: str = "http://localhost:8092"
    allowed_hosts: list[str] = ["localhost", "127.0.0.1"]
    trust_proxy: bool = False                       # honour X-Forwarded-For only behind your own proxy

    # sessions
    session_days: int = 14
    session_idle_hours: int = 72

    # brute force
    login_max_failures: int = 5                     # per account, then lock
    login_lock_minutes: int = 15                    # doubles on each further lock, capped at 24 h
    login_ip_per_15min: int = 20

    # uploads and work
    data_dir: str | None = None                     # renders + uploads; default <project>/out
    max_upload_mb: int = 80
    max_concurrent_jobs: int = 2                    # heavy renders running at once (CPU bound)
    max_queued_jobs: int = 20
    guest_take_hours: int = 24
    user_take_days: int = 7

    # billing
    free_processes: int = 1
    currency: str = "INR"

    # integrations (all optional)
    google_client_id: str | None = None
    google_client_secret: str | None = None
    razorpay_key_id: str | None = None
    razorpay_key_secret: str | None = None
    razorpay_webhook_secret: str | None = None
    smtp_url: str | None = None                     # smtp+starttls://user:pass@host:587 ; empty = write to out/mail
    mail_from: str = "VocalPreset <no-reply@localhost>"
    key_service_url: str | None = None
    phantom_cmd: str | None = None

    @field_validator("google_client_id", "google_client_secret", "razorpay_key_id", "razorpay_key_secret",
                     "razorpay_webhook_secret", "smtp_url", "redis_url", "key_service_url", "phantom_cmd",
                     mode="before")
    @classmethod
    def _blank_is_none(cls, v):
        return v or None

    @property
    def prod(self) -> bool:
        return self.env == "production"

    @property
    def https(self) -> bool:
        return self.public_url.startswith("https://")

    @property
    def google_enabled(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret)

    @property
    def payments_enabled(self) -> bool:
        return bool(self.razorpay_key_id and self.razorpay_key_secret)


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    if s.prod:
        assert s.https, "VP_PUBLIC_URL must be https in production"
        assert "localhost" not in s.allowed_hosts, "set VP_ALLOWED_HOSTS to your domain in production"
    return s
