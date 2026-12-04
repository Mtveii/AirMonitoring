import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timezone

from aiohttp import ClientSession

from config import settings
from http_client import get_http_session
from regions import normalize_oblast

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ThreatEvent:
    source: str
    oblast: str
    level: int
    title: str
    details: str
    episode: str
    latitude: float | None = None
    longitude: float | None = None
    location_accuracy_meters: float | None = None

    @property
    def source_label(self) -> str:
        return SOURCE_LABELS.get(self.source, self.source)


SOURCE_LABELS = {
    "ubilling": "Ubilling",
    "jaam": "JAAM",
    "tryvoha": "Тривога.online",
    "neptun": "NEPTUN",
    "official": "alerts.in.ua",
}

_SOURCE_URL_LABELS = {
    settings.PUBLIC_ALERTS_URL: SOURCE_LABELS["ubilling"],
    settings.JAAM_URL: SOURCE_LABELS["jaam"],
    settings.TRYVOHA_URL: SOURCE_LABELS["tryvoha"],
    settings.NEPTUN_URL: SOURCE_LABELS["neptun"],
    settings.ALERTS_API_URL: SOURCE_LABELS["official"],
}
_source_last_success: dict[str, datetime] = {}


def get_source_health() -> dict[str, datetime | None]:
    sources = {
        SOURCE_LABELS["ubilling"],
        SOURCE_LABELS["jaam"],
        SOURCE_LABELS["tryvoha"],
        SOURCE_LABELS["neptun"],
    }
    if settings.use_official_api:
        sources.add(SOURCE_LABELS["official"])
    return {name: _source_last_success.get(name) for name in sorted(sources)}


def _event(
    source: str,
    oblast: str,
    title: str,
    details: str,
    episode: str,
    level: int = 1,
    latitude: float | None = None,
    longitude: float | None = None,
    location_accuracy_meters: float | None = None,
) -> ThreatEvent | None:
    canonical = normalize_oblast(oblast)
    if canonical is None:
        return None
    return ThreatEvent(
        source,
        canonical,
        level,
        title,
        details,
        episode,
        latitude,
        longitude,
        location_accuracy_meters,
    )


async def _get_json(session: ClientSession, url: str) -> dict | None:
    headers = {"User-Agent": settings.NOMINATIM_USER_AGENT}
    try:
        async with session.get(url, headers=headers) as response:
            if response.status != 200:
                logger.warning("%s returned status %s", url, response.status)
                return None
            data = await response.json()
            if not isinstance(data, dict):
                logger.warning("%s returned an unexpected JSON shape", url)
                return None
            source = _SOURCE_URL_LABELS.get(url)
            if source:
                _source_last_success[source] = datetime.now(timezone.utc)
            return data
    except Exception:
        logger.exception("Failed to fetch %s", url)
        return None


async def fetch_ubilling(session: ClientSession) -> list[ThreatEvent]:
    data = await _get_json(session, settings.PUBLIC_ALERTS_URL)
    if data is None:
        return []
    events = []
    for name, state in data.get("states", {}).items():
        if not state.get("alertnow"):
            continue
        event = _event(
            "ubilling",
            name,
            "Повітряна тривога",
            "Офіційний сигнал тривоги в області",
            f"ubilling:{name}:{state.get('changed', '')}",
            level=2,
        )
        if event:
            events.append(event)
    return events


async def fetch_jaam(session: ClientSession) -> list[ThreatEvent]:
    data = await _get_json(session, settings.JAAM_URL)
    if data is None:
        return []
    version = data.get("version", "")
    events = []
    for name, active in data.get("states", {}).items():
        if not active:
            continue
        event = _event(
            "jaam",
            name,
            "Повітряна тривога",
            "Сигнал тривоги з мережі JAAM",
            f"jaam:{name}:{version}",
            level=2,
        )
        if event:
            events.append(event)
    return events


async def fetch_tryvoha(session: ClientSession) -> list[ThreatEvent]:
    data = await _get_json(session, settings.TRYVOHA_URL)
    if data is None:
        return []
    events = []
    for alert in data.get("alerts", []):
        if alert.get("type") != "state":
            continue
        name = str(alert.get("name_uk") or "")
        level = str(alert.get("level") or "")
        event = _event(
            "tryvoha",
            name,
            "Повітряна тривога",
            f"Рівень загрози: {level}" if level else "Тривога в області",
            f"tryvoha:{alert.get('slug')}:{alert.get('started_at')}",
            level=2,
        )
        if event:
            events.append(event)
    return events


async def fetch_neptun(session: ClientSession) -> list[ThreatEvent]:
    data = await _get_json(session, settings.NEPTUN_URL)
    if data is None:
        return []
    events = []
    for alert in data.get("oblasts", []):
        name = str(alert.get("name") or "")
        level = str(alert.get("level") or "")
        event = _event(
            "neptun",
            name,
            "Повітряна тривога",
            f"Рівень загрози: {level}" if level else "Тривога в області",
            f"neptun:{alert.get('key')}:{alert.get('since')}",
            level=2,
        )
        if event:
            events.append(event)
    return events


async def fetch_official(session: ClientSession) -> list[ThreatEvent]:
    if not settings.use_official_api:
        return []
    headers = {"Authorization": f"Bearer {settings.ALERTS_API_TOKEN}"}
    try:
        async with session.get(settings.ALERTS_API_URL, headers=headers) as response:
            if response.status != 200:
                logger.warning("alerts.in.ua returned status %s", response.status)
                return []
            data = await response.json()
            if not isinstance(data, dict):
                logger.warning("alerts.in.ua returned an unexpected JSON shape")
                return []
            _source_last_success[SOURCE_LABELS["official"]] = datetime.now(timezone.utc)
    except Exception:
        logger.exception("Failed to fetch alerts.in.ua")
        return []
    events = []
    for alert in data.get("alerts", []):
        if alert.get("alert_type") != "air_raid" or not alert.get("id"):
            continue
        event = _event(
            "official", str(alert.get("location_title") or ""), "Повітряна тривога",
            str(alert.get("notes") or "Офіційне повідомлення"),
            f"official:{alert['id']}",
            level=2,
        )
        if event:
            events.append(event)
    return events


async def fetch_all() -> list[ThreatEvent]:
    session = await get_http_session()
    results = await asyncio.gather(
        fetch_ubilling(session),
        fetch_jaam(session),
        fetch_tryvoha(session),
        fetch_neptun(session),
        fetch_official(session),
        return_exceptions=True,
    )
    events: list[ThreatEvent] = []
    for result in results:
        if isinstance(result, BaseException):
            logger.warning("Source fetch failed: %s", result)
        else:
            events.extend(result)
    return events
