import math
from datetime import timedelta

from helpers import FakeBot
from sqlalchemy import select

import dispatcher
from config import settings
from database import AlertCooldown, User, utcnow
from sources import ThreatEvent


async def _add_user(
    session_factory: object,
    chat_id: int,
    level: int = 1,
    oblast: str = "Київська область",
) -> None:
    async with session_factory() as session, session.begin():
        session.add(User(chat_id=chat_id, oblast=oblast, hromada="Київ", alert_level=level))


async def test_cooldown_is_per_alert_and_does_not_block_critical(with_db: object) -> None:
    await _add_user(with_db, 111, level=1)
    await _add_user(with_db, 222, level=3)
    bot = FakeBot()

    send = dispatcher.send_alert_to_users
    assert await send(bot, "Київська область", "t1", min_level=2, alert_key="api:1") == 1
    assert await send(bot, "Київська область", "t1", min_level=2, alert_key="api:1") == 0
    assert await send(bot, "Київська область", "t3", min_level=3, alert_key="api:2") == 2
    assert [chat_id for chat_id, _, _ in bot.sent] == [111, 111, 222]


async def test_user_threshold_receives_selected_level_and_higher(with_db: object) -> None:
    await _add_user(with_db, 101, level=1)
    await _add_user(with_db, 102, level=2)
    await _add_user(with_db, 103, level=3)
    bot = FakeBot()

    await dispatcher.send_alert_to_users(
        bot, "Київська область", "area alert", min_level=2, alert_key="area:1"
    )
    assert [chat_id for chat_id, _, _ in bot.sent] == [101, 102]

    await dispatcher.send_alert_to_users(
        bot, "Київська область", "urgent signal", min_level=3, alert_key="urgent:1"
    )
    assert [chat_id for chat_id, _, _ in bot.sent] == [101, 102, 101, 102, 103]


async def test_inactive_users_and_wrong_level_are_skipped(with_db: object) -> None:
    await _add_user(with_db, 10, level=1)
    await _add_user(with_db, 20, level=2)
    async with with_db() as session, session.begin():
        user = await session.get(User, 10)
        user.is_active = False
    bot = FakeBot()

    assert await dispatcher.send_alert_to_users(bot, "Київська область", "x", min_level=2) == 1
    assert [chat_id for chat_id, _, _ in bot.sent] == [20]


async def test_forbidden_user_is_deactivated(with_db: object) -> None:
    await _add_user(with_db, 33)
    from aiogram.exceptions import TelegramForbiddenError
    from aiogram.methods import SendMessage

    error = TelegramForbiddenError(method=SendMessage(chat_id=33, text="x"), message="Forbidden")
    bot = FakeBot(errors={33: error})

    assert (
        await dispatcher.send_alert_to_users(
            bot, "Київська область", "x", alert_key="api:9"
        )
        == 0
    )
    async with with_db() as session:
        user = await session.get(User, 33)
        assert user.is_active is False
        rows = (await session.execute(select(AlertCooldown))).scalars().all()
        assert rows == []


async def test_unknown_oblast_is_ignored(with_db: object) -> None:
    bot = FakeBot()
    assert await dispatcher.send_alert_to_users(bot, "Narnia", "x") == 0
    assert bot.sent == []


async def test_fingerprint_suppresses_duplicate_with_new_key(with_db: object) -> None:
    await _add_user(with_db, 44, level=3)
    bot = FakeBot()
    send = dispatcher.send_alert_to_users

    assert await send(
        bot, "Київська область", "a", min_level=3, alert_key="k1", fingerprint="of:1"
    ) == 1
    assert await send(
        bot, "Київська область", "b", min_level=3, alert_key="k2", fingerprint="of:1"
    ) == 0
    assert len(bot.sent) == 1


async def test_different_fingerprint_is_delivered(with_db: object) -> None:
    await _add_user(with_db, 45, level=3)
    bot = FakeBot()
    send = dispatcher.send_alert_to_users

    assert await send(
        bot, "Київська область", "a", min_level=3, alert_key="k1", fingerprint="of:1"
    ) == 1
    assert await send(
        bot, "Київська область", "b", min_level=3, alert_key="k2", fingerprint="of:2"
    ) == 1
    assert len(bot.sent) == 2


async def test_expired_fingerprint_allows_new_alert(with_db: object) -> None:
    await _add_user(with_db, 46, level=3)
    bot = FakeBot()
    send = dispatcher.send_alert_to_users

    await send(bot, "Київська область", "a", min_level=3, alert_key="k1", fingerprint="of:1")
    stale = utcnow() - timedelta(seconds=settings.ALERT_TEXT_DEDUP_SECONDS + 1)
    async with with_db() as session, session.begin():
        rows = (await session.execute(select(AlertCooldown))).scalars().all()
        for row in rows:
            row.sent_at = stale

    assert (
        await send(bot, "Київська область", "b", min_level=3, alert_key="k2", fingerprint="of:1")
        == 1
    )


async def test_levels_four_and_five_filter_regular_alerts_without_location(
    with_db: object,
) -> None:
    await _add_user(with_db, 47, level=5)
    await _add_user(with_db, 48, level=4)
    bot = FakeBot()

    assert await dispatcher.send_alert_to_users(
        bot, "Київська область", "ordinary", min_level=3, alert_key="ordinary:high"
    ) == 0
    assert await dispatcher.send_alert_to_users(
        bot, "Київська область", "level five", min_level=5, alert_key="ordinary:five"
    ) == 2
    assert sorted(chat_id for chat_id, _, _ in bot.sent) == [47, 48]


def _event_at_distance(distance: float, accuracy: float | None = 0) -> ThreatEvent:
    longitude = math.degrees(distance / 6_371_008.8)
    return ThreatEvent(
        source="@kpszsu",
        oblast="Київська область",
        level=3,
        title="Повідомлення",
        details="координатна подія",
        episode="tg:kpszsu:900",
        latitude=0,
        longitude=longitude,
        location_accuracy_meters=accuracy,
    )


async def _add_proximity_user(
    session_factory: object,
    chat_id: int,
    level: int,
    *,
    accuracy: float | None = 0,
    live_until=None,
) -> None:
    async with session_factory() as session, session.begin():
        session.add(
            User(
                chat_id=chat_id,
                oblast="Київська область",
                alert_level=level,
                proximity_enabled=True,
                latitude=0,
                longitude=0,
                location_accuracy_meters=accuracy,
                location_live_until=live_until,
            )
        )


async def test_proximity_levels_use_conservative_radius_boundaries(with_db: object) -> None:
    await _add_proximity_user(with_db, 501, level=4)
    await _add_proximity_user(with_db, 502, level=5)
    bot = FakeBot()

    assert await dispatcher.send_proximity_alert_to_users(bot, _event_at_distance(400)) == 2
    assert "Рівень 5" in bot.sent[0][1]
    assert await dispatcher.send_proximity_alert_to_users(bot, _event_at_distance(800)) == 1
    assert bot.sent[-1][0] == 501
    assert "Рівень 4" in bot.sent[-1][1]
    assert await dispatcher.send_proximity_alert_to_users(bot, _event_at_distance(801)) == 0


async def test_proximity_rejects_missing_or_inaccurate_event_coordinates(with_db: object) -> None:
    await _add_proximity_user(with_db, 503, level=4)
    bot = FakeBot()

    assert await dispatcher.send_proximity_alert_to_users(
        bot, _event_at_distance(100, accuracy=None)
    ) == 0
    assert await dispatcher.send_proximity_alert_to_users(
        bot, _event_at_distance(100, accuracy=101)
    ) == 0
    assert bot.sent == []


async def test_proximity_requires_known_user_location_accuracy(with_db: object) -> None:
    await _add_proximity_user(with_db, 506, level=4, accuracy=None)
    bot = FakeBot()

    assert await dispatcher.send_proximity_alert_to_users(
        bot, _event_at_distance(100, accuracy=10)
    ) == 0
    assert bot.sent == []


async def test_proximity_includes_user_accuracy_and_ignores_expired_live_point(
    with_db: object,
) -> None:
    await _add_proximity_user(with_db, 504, level=5, accuracy=60)
    await _add_proximity_user(
        with_db, 505, level=4, live_until=utcnow() - timedelta(seconds=1)
    )
    bot = FakeBot()

    # 350 m + 50 m event uncertainty + 60 m user uncertainty exceeds level 5's 400 m.
    assert await dispatcher.send_proximity_alert_to_users(
        bot, _event_at_distance(350, accuracy=50)
    ) == 0
    assert bot.sent == []
