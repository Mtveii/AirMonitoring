import asyncio

import aiohttp

_session: aiohttp.ClientSession | None = None
_lock = asyncio.Lock()


async def get_http_session() -> aiohttp.ClientSession:
    global _session
    async with _lock:
        if _session is None or _session.closed:
            _session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=15),
                connector=aiohttp.TCPConnector(limit=20),
            )
        return _session


async def close_http_session() -> None:
    global _session
    async with _lock:
        if _session is not None and not _session.closed:
            await _session.close()
        _session = None
