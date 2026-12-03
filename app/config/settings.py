from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    APP_NAME: str = "Cold Storage Monitoring API"
    ENVIRONMENT: str = "development"
    DATABASE_URL: str

    # Auth: signs the login tokens. Use a long random value (see .env.example).
    JWT_SECRET: str
    JWT_EXPIRE_MINUTES: int = 60

    # Monitoring rules (assumptions until a real manager confirms them).
    STALE_AFTER_MINUTES: int = 10  # N: no reading for longer -> "no recent data"
    # Default range for a new room; each room then keeps its own min/max.
    TEMP_MIN_C: float = 2.0  # exactly 2.0 is safe
    TEMP_MAX_C: float = 8.0  # exactly 8.0 is safe
    # An out-of-range alert closes only when the temperature is back inside
    # the range by this much (stops one alert per reading near the edge).
    RESOLVE_MARGIN_C: float = 0.5

    # Alerts: if nobody acknowledges an alert within this time after the
    # primary contact was told, the backup contact is told too.
    ESCALATE_AFTER_MINUTES: int = 15
    # How often the checker looks for silent sensors and due notifications.
    CHECK_INTERVAL_SECONDS: int = 30

    # History: the most readings returned in one page.
    HISTORY_PAGE_MAX: int = 5000


settings = Settings()  # type: ignore[call-arg]
