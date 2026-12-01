from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    APP_NAME: str = "Cold Storage Monitoring API"
    ENVIRONMENT: str = "development"
    DATABASE_URL: str

    # Monitoring rules (assumptions until a real manager confirms them).
    # They move to a per-room setting when the rooms table exists (R9).
    STALE_AFTER_MINUTES: int = 10  # N: no reading for longer -> "no recent data"
    TEMP_MIN_C: float = 2.0  # exactly 2.0 is safe
    TEMP_MAX_C: float = 8.0  # exactly 8.0 is safe


settings = Settings()  # type: ignore[call-arg]
