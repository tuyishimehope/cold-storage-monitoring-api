from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    APP_NAME: str = "Cold Storage Monitoring API"
    ENVIRONMENT: str = "development"
    DATABASE_URL: str
    # Where people reach this API; used in the acknowledge links in alerts.
    PUBLIC_BASE_URL: str = "http://localhost:8000"
    # The site's time zone, for contacts' on-duty hours.
    SITE_TIMEZONE: str = "UTC"

    # Auth: signs the login tokens. Use a long random value (see .env.example).
    JWT_SECRET: str
    JWT_EXPIRE_MINUTES: int = 60

    # Monitoring rules (assumptions until a real manager confirms them).
    STALE_AFTER_MINUTES: int = 10  # N: no reading for longer -> "no recent data"
    # Defaults for a new room; each room then keeps its own values.
    TEMP_MIN_C: float = 2.0  # exactly 2.0 is safe
    TEMP_MAX_C: float = 8.0  # exactly 8.0 is safe
    ALERT_DELAY_MINUTES: int = 5  # out of range this long before anyone is told
    # An out-of-range alert closes only when the value is back inside the
    # range by this much (stops one alert per reading near the edge).
    RESOLVE_MARGIN_C: float = 0.5

    # Alerts: if nobody acknowledges within this time, the next contact in
    # the room's list is told too.
    ESCALATE_AFTER_MINUTES: int = 15
    # While an alert stays open, everyone told about it is reminded this often.
    REMINDER_INTERVAL_MINUTES: int = 240
    # How long the acknowledge link in an alert message works.
    ACK_LINK_EXPIRE_HOURS: int = 24
    # How often the checker looks for silent sensors and due notifications.
    CHECK_INTERVAL_SECONDS: int = 30
    # /health/checker reports the checker dead after this long without a run.
    CHECKER_STALE_AFTER_SECONDS: int = 120

    # Notification channels. A channel without settings only logs its messages.
    SMTP_HOST: str | None = None
    SMTP_PORT: int = 587
    SMTP_USERNAME: str | None = None
    SMTP_PASSWORD: str | None = None
    SMTP_FROM: str = "alerts@localhost"
    SMTP_STARTTLS: bool = True
    TWILIO_ACCOUNT_SID: str | None = None
    TWILIO_AUTH_TOKEN: str | None = None
    TWILIO_FROM: str | None = None
    # Signs webhook bodies (header X-Signature: sha256=<hex HMAC>).
    WEBHOOK_SECRET: str | None = None
    NOTIFY_TIMEOUT_SECONDS: float = 10.0

    # Sensor health.
    BATTERY_LOW_PCT: float = 20.0

    # History: the most readings returned in one page.
    HISTORY_PAGE_MAX: int = 5000

    # Retention: where archived months are written.
    ARCHIVE_DIR: str = "archives"

    @field_validator("SITE_TIMEZONE")
    @classmethod
    def _known_zone(cls, value: str) -> str:
        # Fail at start-up, not when the first alert goes out.
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as e:
            raise ValueError(f"unknown time zone {value!r}") from e
        return value


settings = Settings()  # type: ignore[call-arg]
