from datetime import timedelta

from helpers import FakeBot
from sqlalchemy import select

import dispatcher
from config import settings
from database import AlertCooldown, User, utcnow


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
    assert await send(bot, "Київська область", "t1", alert_key="api:1") == 2
    assert await send(bot, "Київська область", "t1", alert_key="api:1") == 0
    assert await send(bot, "Київська область", "t3", min_level=3, alert_key="api:2") == 1
    assert [chat_id for chat_id, _, _ in bot.sent] == [111, 222, 222]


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

    assert await send(bot, "Київська область", "a", alert_key="k1", fingerprint="of:1") == 1
    assert await send(bot, "Київська область", "b", alert_key="k2", fingerprint="of:1") == 0
    assert len(bot.sent) == 1


async def test_different_fingerprint_is_delivered(with_db: object) -> None:
    await _add_user(with_db, 45, level=3)
    bot = FakeBot()
    send = dispatcher.send_alert_to_users

    assert await send(bot, "Київська область", "a", alert_key="k1", fingerprint="of:1") == 1
    assert await send(bot, "Київська область", "b", alert_key="k2", fingerprint="of:2") == 1
    assert len(bot.sent) == 2


async def test_expired_fingerprint_allows_new_alert(with_db: object) -> None:
    await _add_user(with_db, 46, level=3)
    bot = FakeBot()
    send = dispatcher.send_alert_to_users

    await send(bot, "Київська область", "a", alert_key="k1", fingerprint="of:1")
    stale = utcnow() - timedelta(seconds=settings.ALERT_TEXT_DEDUP_SECONDS + 1)
    async with with_db() as session, session.begin():
        rows = (await session.execute(select(AlertCooldown))).scalars().all()
        for row in rows:
            row.sent_at = stale

    assert await send(bot, "Київська область", "b", alert_key="k2", fingerprint="of:1") == 1
