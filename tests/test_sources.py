from contextlib import asynccontextmanager

import sources
from config import settings
from sources import (
    ThreatEvent,
    fetch_jaam,
    fetch_neptun,
    fetch_official,
    fetch_tryvoha,
    fetch_ubilling,
    get_source_health,
)


class FakeResponse:
    status = 200

    def __init__(self, payload: dict) -> None:
        self.payload = payload

    async def json(self) -> dict:
        return self.payload

    async def __aenter__(self) -> "FakeResponse":
        return self

    async def __aexit__(self, *args: object) -> None:
        return None


class FakeSession:
    def __init__(self, payloads: dict[str, dict]) -> None:
        self.payloads = payloads

    @asynccontextmanager
    async def get(self, url: str, headers: dict | None = None):
        yield FakeResponse(self.payloads[url])


async def test_ubilling_maps_active_oblast() -> None:
    session = FakeSession(
        {
            settings.PUBLIC_ALERTS_URL: {
                "states": {
                    "Київська область": {"alertnow": True, "changed": "2026-12-02 20:15:14"},
                    "Вінницька область": {"alertnow": False, "changed": "2026-12-02 21:00:16"},
                }
            }
        }
    )

    events = await fetch_ubilling(session)

    assert len(events) == 1
    assert events[0].oblast == "Київська область"
    assert events[0].source_label == "Ubilling"
    assert "20:15" in events[0].episode


async def test_successful_source_response_updates_health(monkeypatch) -> None:
    monkeypatch.setattr(sources, "_source_last_success", {})
    session = FakeSession(
        {settings.PUBLIC_ALERTS_URL: {"states": {"Київська область": {"alertnow": False}}}}
    )

    await fetch_ubilling(session)

    assert get_source_health()["Ubilling"] is not None


async def test_jaam_maps_boolean_states() -> None:
    session = FakeSession(
        {
            settings.JAAM_URL: {
                "version": 3,
                "states": {"Одеська область": True, "Сумська область": False},
            }
        }
    )

    events = await fetch_jaam(session)

    assert [event.oblast for event in events] == ["Одеська область"]


async def test_tryvoha_uses_only_oblast_level_alerts() -> None:
    session = FakeSession(
        {
            settings.TRYVOHA_URL: {
                "alerts": [
                    {
                        "type": "district",
                        "name_uk": "Броварський район",
                        "slug": "brovarskii-raion",
                        "level": "red",
                        "started_at": "2026-12-02T18:00:00Z",
                    },
                    {
                        "type": "state",
                        "name_uk": "м. Харків та Харківська територіальна громада",
                        "slug": "m-xarkiv",
                        "level": "red",
                        "started_at": "2026-12-02T18:34:44Z",
                    },
                ]
            }
        }
    )

    events = await fetch_tryvoha(session)

    assert len(events) == 1
    assert events[0].oblast == "Харківська область"
    assert events[0].source_label == "Тривога.online"


async def test_neptun_filters_unknown_regions() -> None:
    session = FakeSession(
        {
            settings.NEPTUN_URL: {
                "oblasts": [
                    {
                        "key": "луганська",
                        "name": "Луганська область",
                        "since": "2026-12-02T18:00:00Z",
                    },
                    {
                        "key": "криm",
                        "name": "Автономна Республіка Крим",
                        "since": "2022-12-10T22:22:00Z",
                    },
                ]
            }
        }
    )

    events = await fetch_neptun(session)

    assert [event.oblast for event in events] == ["Луганська область"]


async def test_official_api_alert_uses_area_alert_level(monkeypatch) -> None:
    monkeypatch.setattr(settings, "ALERTS_API_TOKEN", "test-token")
    session = FakeSession(
        {
            settings.ALERTS_API_URL: {
                "alerts": [
                    {
                        "alert_type": "air_raid",
                        "id": 123,
                        "location_title": "Одеська область",
                    }
                ]
            }
        }
    )

    events = await fetch_official(session)

    assert len(events) == 1
    assert events[0].level == 2


async def test_fetch_all_flattens_and_skips_failures(monkeypatch) -> None:
    async def ok(session: object) -> list[ThreatEvent]:
        return [ThreatEvent("jaam", "Сумська область", 1, "t", "d", "ep")]

    async def fail(session: object) -> list[ThreatEvent]:
        raise RuntimeError("source down")

    monkeypatch.setattr(sources, "fetch_ubilling", ok)
    monkeypatch.setattr(sources, "fetch_jaam", fail)
    monkeypatch.setattr(sources, "fetch_tryvoha", ok)
    monkeypatch.setattr(sources, "fetch_neptun", ok)
    monkeypatch.setattr(sources, "fetch_official", ok)

    async def get_session():
        return None

    monkeypatch.setattr(sources, "get_http_session", get_session)

    events = await sources.fetch_all()

    assert len(events) == 4
