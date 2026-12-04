from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    BOT_TOKEN: str
    DATABASE_URL: str
    ADMIN_USER_IDS: str = ""
    ALERTS_API_TOKEN: str | None = None
    PUBLIC_ALERTS_URL: str = "https://ubilling.net.ua/aerialalerts/"
    JAAM_URL: str = "https://jaam.net.ua/alerts_statuses_v3.json"
    TRYVOHA_URL: str = "https://tryvoha.online/api/v1/alerts"
    NEPTUN_URL: str = "https://neptun.in.ua/api/v1/alerts"

    API_ID: int | None = None
    API_HASH: str | None = None
    MTPROTO_PHONE: str | None = None
    MONITORED_CHANNELS: str = "kpszsu,air_alert_ua,UkraineAlarmSignal,rozvidkaneba,eRadarrua"

    LOG_LEVEL: str = "INFO"
    AUTO_CREATE_DB: bool = False
    ALERTS_API_URL: str = "https://api.alerts.in.ua/v1/alerts/active.json"
    API_POLL_INTERVAL: int = Field(default=30, gt=0)
    AGGREGATION_WINDOW_SECONDS: int = Field(default=5, ge=0)
    ALERT_COOLDOWN_SECONDS: int = Field(default=180, ge=0)
    ALERT_TEXT_DEDUP_SECONDS: int = Field(default=900, ge=0)
    SEEN_ALERT_TTL_DAYS: int = Field(default=7, gt=0)
    NOMINATIM_USER_AGENT: str = "AirMonitoringTrackerBot/1.0 (contact: @air_monitoring_support)"

    @field_validator("ADMIN_USER_IDS")
    @classmethod
    def validate_admin_user_ids(cls, value: str) -> str:
        for item in value.split(","):
            item = item.strip()
            if not item:
                continue
            if (
                not item.isdecimal()
                or int(item) <= 0
                or int(item) > 9_223_372_036_854_775_807
            ):
                raise ValueError(
                    "ADMIN_USER_IDS must be comma-separated positive Telegram user IDs"
                )
        return value

    @property
    def admin_user_ids(self) -> tuple[int, ...]:
        return tuple(
            int(item.strip())
            for item in self.ADMIN_USER_IDS.split(",")
            if item.strip()
        )

    @property
    def monitored_channels(self) -> tuple[str, ...]:
        return tuple(ch.strip() for ch in self.MONITORED_CHANNELS.split(",") if ch.strip())

    @property
    def mtproto_enabled(self) -> bool:
        return bool(self.API_ID and self.API_HASH)

    @property
    def use_official_api(self) -> bool:
        return bool(self.ALERTS_API_TOKEN) and self.ALERTS_API_TOKEN != "not_configured"

    @property
    def aggregation_window_seconds(self) -> int:
        return min(self.AGGREGATION_WINDOW_SECONDS, 30)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
