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
