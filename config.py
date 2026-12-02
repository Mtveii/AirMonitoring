from functools import lru_cache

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
    API_POLL_INTERVAL: int = 30
    AGGREGATION_WINDOW_SECONDS: int = 300
    ALERT_COOLDOWN_SECONDS: int = 180
    ALERT_TEXT_DEDUP_SECONDS: int = 900
    SEEN_ALERT_TTL_DAYS: int = 7
    NOMINATIM_USER_AGENT: str = "AirMonitoringTrackerBot/1.0 (contact: @air_monitoring_support)"

    @property
    def monitored_channels(self) -> tuple[str, ...]:
        return tuple(ch.strip() for ch in self.MONITORED_CHANNELS.split(",") if ch.strip())

    @property
    def mtproto_enabled(self) -> bool:
        return bool(self.API_ID and self.API_HASH)

    @property
    def use_official_api(self) -> bool:
        return bool(self.ALERTS_API_TOKEN) and self.ALERTS_API_TOKEN != "not_configured"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
