from zoneinfo import ZoneInfo

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # pydantic-settings reads these from the .env file (or real env vars).
    # Field names are matched to env var names case-insensitively,
    # e.g. database_url <-> DATABASE_URL
    database_url: str
    # Only used by the test suite. Optional so the app still boots without it.
    test_database_url: str | None = None
    secret_key: str
    algorithm: str = "HS256"
    access_token_expire_minutes: int = 30

    # The business operates on this local timezone. Working hours, breaks
    # and days off are wall-clock concepts, so they are interpreted here,
    # while every timestamp is still *stored* in UTC.
    business_timezone: str = "Europe/Istanbul"

    # Customers can't cancel/reschedule closer than this to the start
    # time. Admins and the assigned professional are not bound by it.
    cancellation_cutoff_hours: int = 2

    # --- Redis (optional) ---
    # Unset -> no caching and no rate limiting, the API still works.
    redis_url: str | None = None
    slots_cache_ttl_seconds: int = 60
    rate_limit_login_per_minute: int = 10
    rate_limit_booking_per_minute: int = 30

    # --- Reminders (in-process background loop) ---
    reminders_enabled: bool = False
    reminder_interval_seconds: int = 60
    reminder_lead_hours: int = 24

    # --- Logging ---
    log_level: str = "INFO"
    log_json: bool = True

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        # .env also has POSTGRES_* vars for docker-compose, which this
        # class doesn't need. Without this, pydantic-settings errors out
        # on every env var it doesn't recognize as a field.
        extra="ignore",
    )

    @field_validator("database_url", "test_database_url")
    @classmethod
    def use_psycopg3_driver(cls, value: str | None) -> str | None:
        """Pin the driver explicitly. A bare postgresql:// means psycopg2 on
        SQLAlchemy 2.0 but psycopg 3 on 2.1, and hosts like Render/Neon hand
        out postgres:// - normalise all of them to the driver we install."""
        if value is None:
            return value
        for prefix in ("postgresql://", "postgres://"):
            if value.startswith(prefix):
                return "postgresql+psycopg://" + value[len(prefix):]
        return value


# Single settings instance, imported wherever config is needed
settings = Settings()

BUSINESS_TIMEZONE = ZoneInfo(settings.business_timezone)
