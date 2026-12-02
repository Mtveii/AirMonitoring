from helpers import FakeBot

import worker_api
from database import User
from sources import ThreatEvent


def _event(source: str, level: int = 1, stamp: str = "2026-12-02 20:15:14") -> ThreatEvent:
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
        session.add(User(chat_id=1, oblast="Київська область", alert_level=3))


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
        bot, [_event("ubilling"), _event("@kpszsu", level=2), _event("@air_alert_ua", level=3)]
    )

    assert len(bot.sent) == 3
    levels = [call[1].split("\n")[0] for call in bot.sent]
    assert "ТРИВОГА В ОБЛАСТІ" in levels[0]
    assert "ОПЕРАТИВНИЙ ВЕКТОР" in levels[1]
    assert "ПРЯМА ЗАГРОЗА" in levels[2]


async def test_same_episode_is_not_sent_twice(with_db) -> None:
    await _add_user(with_db)
    bot = FakeBot()

    await worker_api.process_events(bot, [_event("ubilling")])
    await worker_api.process_events(bot, [_event("jaam")])

    assert len(bot.sent) == 1


async def test_episode_bucket() -> None:
    earlier = [
        _event("ubilling", stamp="2026-12-02 20:01:00"),
        _event("jaam", stamp="2026-12-02 20:04:00"),
    ]
    later = [_event("neptun", stamp="2026-12-02 20:06:00")]

    assert worker_api.episode_bucket(earlier) == worker_api.episode_bucket(earlier)
    assert worker_api.episode_bucket(earlier) != worker_api.episode_bucket(later)
