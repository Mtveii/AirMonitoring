import asyncio
import logging

import aiohttp

from config import settings
from http_client import get_http_session
from regions import normalize_oblast

logger = logging.getLogger(__name__)

NOMINATIM_URL = "https://nominatim.openstreetmap.org/reverse"

_nominatim_lock = asyncio.Semaphore(1)
_cache: dict[tuple[float, float], tuple[str | None, str | None]] = {}
_cache_lock = asyncio.Lock()


def clear_geocode_cache() -> None:
    _cache.clear()


async def _fetch(lat: float, lon: float) -> tuple[str | None, str | None]:
    session = await get_http_session()
    params = {
        "format": "json",
        "lat": lat,
        "lon": lon,
        "zoom": 16,
        "addressdetails": 1,
        "accept-language": "uk",
    }
    headers = {"User-Agent": settings.NOMINATIM_USER_AGENT}

    for attempt in range(3):
        try:
            async with session.get(NOMINATIM_URL, params=params, headers=headers) as response:
                if response.status == 200:
                    address = (await response.json()).get("address", {})
                    oblast = normalize_oblast(address.get("state") or address.get("region"))
                    hromada = (
                        address.get("city")
                        or address.get("town")
                        or address.get("village")
                        or address.get("county")
                    )
                    return oblast, hromada
                if response.status == 429 or response.status >= 500:
                    await asyncio.sleep(2**attempt)
                    continue
                logger.warning("Nominatim returned status %s", response.status)
                break
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            logger.warning("Reverse geocode attempt %s failed: %s", attempt + 1, exc)
            if attempt < 2:
                await asyncio.sleep(2**attempt)
    return None, None


async def reverse_geocode(lat: float, lon: float) -> tuple[str | None, str | None]:
    """Return (oblast, hromada) for lat/lon; results are cached and rate-limited."""
    key = (round(lat, 5), round(lon, 5))
    async with _cache_lock:
        if key in _cache:
            return _cache[key]

    async with _nominatim_lock:
        async with _cache_lock:
            if key in _cache:
                return _cache[key]
        result = await _fetch(lat, lon)
        async with _cache_lock:
            _cache[key] = result
        await asyncio.sleep(1.0)
        return result
