import asyncio
from types import SimpleNamespace

import worker_mtproto
from config import settings


async def test_message_goes_to_queue_with_source_and_level() -> None:
    queue: asyncio.Queue = asyncio.Queue()
    event = SimpleNamespace(
        chat=SimpleNamespace(username="kpszsu"),
        chat_id=-100123,
        message=SimpleNamespace(
            id=42, message="Балістика в Миколаївській області!"
        ),
    )

    await worker_mtproto.handle_message(event, queue)

    assert queue.qsize() == 1
    threat = queue.get_nowait()
    assert threat.source == "@kpszsu"
    assert threat.oblast == "Миколаївська область"
    assert threat.level == 3


async def test_nonurgent_channel_message_is_unverified_level_one() -> None:
    queue: asyncio.Queue = asyncio.Queue()
    event = SimpleNamespace(
        chat=SimpleNamespace(username="air_alert_ua"),
        chat_id=-100123,
        message=SimpleNamespace(id=43, message="Шахеди помічені в Сумській області"),
    )

    await worker_mtproto.handle_message(event, queue)

    threat = queue.get_nowait()
    assert threat.level == 1
    assert "непідтверджене" in threat.title.lower()


async def test_location_with_known_accuracy_is_attached_to_event() -> None:
    queue: asyncio.Queue = asyncio.Queue()
    event = SimpleNamespace(
        chat=SimpleNamespace(username="kpszsu"),
        chat_id=-100123,
        message=SimpleNamespace(
            id=44,
            message="Шахеди в Сумській області",
            geo=SimpleNamespace(lat=50.1, long=34.2, accuracy_radius=75),
            media=None,
        ),
    )

    await worker_mtproto.handle_message(event, queue)

    threat = queue.get_nowait()
    assert (threat.latitude, threat.longitude) == (50.1, 34.2)
    assert threat.location_accuracy_meters == 75
    assert threat.episode == "tg:kpszsu:44"


async def test_non_threat_ignored() -> None:
    queue: asyncio.Queue = asyncio.Queue()
    event = SimpleNamespace(
        chat=SimpleNamespace(username="kpszsu"),
        chat_id=1,
        message=SimpleNamespace(id=1, message="кабель і погода"),
    )

    await worker_mtproto.handle_message(event, queue)

    assert queue.empty()


async def test_multiple_channels_configured() -> None:
    channels = settings.monitored_channels

    assert len(channels) >= 5
    assert "kpszsu" in channels
    assert "air_alert_ua" in channels


def test_health_reports_disabled_without_credentials(monkeypatch) -> None:
    monkeypatch.setattr(settings, "API_ID", None)
    monkeypatch.setattr(settings, "API_HASH", None)

    assert worker_mtproto.get_mtproto_health() == ("вимкнено", None)
