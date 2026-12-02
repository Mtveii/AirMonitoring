from contextlib import asynccontextmanager

import geo


class FakeResponse:
    status = 200

    async def json(self) -> dict:
        return {"address": {"state": "Київська область", "city": "Київ"}}

    async def __aenter__(self) -> "FakeResponse":
        return self

    async def __aexit__(self, *args: object) -> None:
        return None


class FakeSession:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict, dict]] = []

    @asynccontextmanager
    async def get(self, url: str, params: dict, headers: dict):
        self.calls.append((url, params, headers))
        yield FakeResponse()


async def test_reverse_geocode_normalizes_and_caches(monkeypatch) -> None:
    session = FakeSession()

    async def get_session():
        return session

    monkeypatch.setattr(geo, "get_http_session", get_session)
    monkeypatch.setattr(geo.asyncio, "sleep", _noop)
    geo.clear_geocode_cache()

    assert await geo.reverse_geocode(50.45, 30.52) == ("Київська область", "Київ")
    assert await geo.reverse_geocode(50.45, 30.52) == ("Київська область", "Київ")
    assert len(session.calls) == 1
    assert session.calls[0][1]["zoom"] == 16
    assert "AirMonitoringTrackerBot" in session.calls[0][2]["User-Agent"]


async def _noop(*args: object) -> None:
    return None
