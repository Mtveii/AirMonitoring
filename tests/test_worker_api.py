from helpers import FakeBot

import worker_api
from database import User
from sources import ThreatEvent


def _event(source: str, level: int = 2, stamp: str = "2026-12-02 20:15:14") -> ThreatEvent:
    return ThreatEvent(
        source=source,
        oblast="Київська область",
        level=level,
        title="Повітряна тривога",
        details="signal",
        episode=f"{source}: Kyiv: {stamp}",
    )


async def _add_user(with_db: object) -> None:
    async with with_db() as session, session.begin():
        session.add(User(chat_id=1, oblast="Київська область", alert_level=1))


async def test_sources_are_merged_into_one_message(with_db) -> None:
    await _add_user(with_db)
    bot = FakeBot()

    sent = await worker_api.process_events(
        bot, [_event("ubilling"), _event("jaam"), _event("neptun")]
    )

    assert sent == 1
    text = bot.sent[0][1]
    assert "Ubilling" in text
    assert "JAAM" in text
    assert "NEPTUN" in text
    assert "📡 Джерела:" in text


async def test_level_escalation_is_delivered_separately(with_db) -> None:
    await _add_user(with_db)
    bot = FakeBot()

    await worker_api.process_events(
        bot,
        [
            _event("@air_alert_ua", level=1),
            _event("ubilling", level=2),
            _event("@kpszsu", level=3),
        ],
    )

    assert len(bot.sent) == 3
    levels = [call[1].split("\n")[0] for call in bot.sent]
    assert "НЕПІДТВЕРДЖЕНЕ ПОВІДОМЛЕННЯ" in levels[0]
    assert "ТРИВОГА В ОБЛАСТІ ЗА ДАНИМИ ДЖЕРЕЛ" in levels[1]
    assert "НЕ ПІДТВЕРДЖЕНО" in levels[2]
    assert all("UTC" in call[1] for call in bot.sent)
    assert all("можливі затримки та помилки" in call[1] for call in bot.sent)


async def test_same_episode_is_not_sent_twice(with_db) -> None:
    await _add_user(with_db)
    bot = FakeBot()

    await worker_api.process_events(bot, [_event("ubilling")])
    await worker_api.process_events(bot, [_event("jaam")])

    assert len(bot.sent) == 1


async def test_failed_delivery_is_retried_on_next_poll(with_db) -> None:
    await _add_user(with_db)
    bot = FakeBot(errors={1: RuntimeError("temporary Telegram failure")})
    event = _event("ubilling")

    assert await worker_api.process_events(bot, [event]) == 0
    assert await worker_api.process_events(bot, [event]) == 1
    assert len(bot.sent) == 1


async def test_episode_bucket() -> None:
    earlier = [
        _event("ubilling", stamp="2026-12-02 20:01:00"),
        _event("jaam", stamp="2026-12-02 20:04:00"),
    ]
    later = [_event("neptun", stamp="2026-12-02 20:06:00")]

    assert worker_api.episode_bucket(earlier) == worker_api.episode_bucket(earlier)
    assert worker_api.episode_bucket(earlier) != worker_api.episode_bucket(later)


async def test_new_episode_with_new_timestamp_is_not_hidden_by_fingerprint(with_db) -> None:
    await _add_user(with_db)
    bot = FakeBot()

    await worker_api.process_events(bot, [_event("ubilling", stamp="2026-12-02 20:15:14")])
    await worker_api.process_events(bot, [_event("ubilling", stamp="2026-12-02 20:35:14")])

    assert len(bot.sent) == 2


async def test_distinct_telegram_messages_in_same_time_bucket_are_delivered(with_db) -> None:
    await _add_user(with_db)
    bot = FakeBot()
    events = [
        ThreatEvent(
            source="@kpszsu",
            oblast="Київська область",
            level=3,
            title="Urgent channel message",
            details=f"message {message_id}",
            episode=f"tg:kpszsu:{message_id}:2026-12-02 20:15:14",
        )
        for message_id in (101, 102)
    ]

    await worker_api.process_events(bot, [events[0]])
    await worker_api.process_events(bot, [events[1]])

    assert len(bot.sent) == 2


async def test_collect_queued_events_waits_only_for_configured_window() -> None:
    import asyncio

    first = _event("jaam")
    second = _event("neptun")
    queue: asyncio.Queue[ThreatEvent] = asyncio.Queue()
    await queue.put(first)

    async def put_second() -> None:
        await asyncio.sleep(0.01)
        await queue.put(second)

    producer = asyncio.create_task(put_second())
    events = await worker_api.collect_queued_events(
        queue, first_timeout=0.1, aggregation_window=0.05
    )
    await producer

    assert events == [first, second]
