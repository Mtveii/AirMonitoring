from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import bot as bot_module
from database import User, as_utc


class FakeMessage:
    def __init__(
        self,
        chat_id: int,
        location: object = None,
        text: str | None = None,
        *,
        user_id: int | None = None,
        chat_type: str = "private",
    ) -> None:
        self.chat = SimpleNamespace(id=chat_id, type=chat_type)
        self.from_user = SimpleNamespace(id=user_id if user_id is not None else chat_id)
        self.location = location
        self.text = text
        self.answers: list[tuple[str, dict]] = []
        self.edits: list[tuple[str, dict]] = []

    async def answer(self, text: str, **kwargs: object) -> None:
        self.answers.append((text, kwargs))

    async def edit_text(self, text: str, **kwargs: object) -> None:
        self.edits.append((text, kwargs))


class FakeCallback:
    def __init__(self, data: str, message: FakeMessage) -> None:
        self.data = data
        self.message = message
        self.from_user = message.from_user
        self.answered: list[tuple[object, dict]] = []

    async def answer(self, text: object = None, **kwargs: object) -> None:
        self.answered.append((text, kwargs))


async def test_start_shows_disclaimer_and_controls(with_db, monkeypatch) -> None:
    monkeypatch.setattr(bot_module, "Message", FakeMessage)
    message = FakeMessage(1)

    await bot_module.cmd_start(message)

    assert len(message.answers) == 2
    assert "Повітряна тривога" in message.answers[0][0]
    assert message.answers[0][1]["reply_markup"].inline_keyboard
    assert message.answers[1][1]["reply_markup"].keyboard


async def test_start_for_configured_user_offers_settings(with_db, monkeypatch) -> None:
    monkeypatch.setattr(bot_module, "Message", FakeMessage)
    async with with_db() as session, session.begin():
        session.add(User(chat_id=2, oblast="Київська область"))
    message = FakeMessage(2)

    await bot_module.cmd_start(message)

    markup = message.answers[0][1]["reply_markup"]
    assert markup.inline_keyboard[0][0].callback_data == "choose_region"


async def test_location_creates_user_and_normalizes(with_db, monkeypatch) -> None:
    async def geocode(lat: float, lon: float) -> tuple[str, str]:
        return "Київська область", "Київ"

    monkeypatch.setattr(bot_module, "reverse_geocode", geocode)
    message = FakeMessage(77, SimpleNamespace(latitude=50.45, longitude=30.52))

    await bot_module.handle_location(message)

    async with with_db() as session:
        user = await session.get(User, 77)
        assert user is not None
        assert user.oblast == "Київська область"
        assert user.hromada == "Київ"
        assert user.alert_level == 1


async def test_text_input_sets_region(with_db, monkeypatch) -> None:
    monkeypatch.setattr(bot_module, "Message", FakeMessage)
    message = FakeMessage(12, text="Миколаїв")

    await bot_module.handle_text_region(message)

    async with with_db() as session:
        user = await session.get(User, 12)
        assert user.oblast == "Миколаївська область"
        assert user.hromada is None


async def test_region_callback_saves_area(with_db, monkeypatch) -> None:
    monkeypatch.setattr(bot_module, "Message", FakeMessage)
    message = FakeMessage(13)
    callback = FakeCallback("region:Харківська область", message)

    await bot_module.cb_region(callback)

    async with with_db() as session:
        user = await session.get(User, 13)
        assert user.oblast == "Харківська область"
    assert callback.answered


async def test_level_callback_saves_level(with_db, monkeypatch) -> None:
    monkeypatch.setattr(bot_module, "Message", FakeMessage)
    async with with_db() as session, session.begin():
        session.add(User(chat_id=14, oblast="Київська область"))
    message = FakeMessage(14)
    callback = FakeCallback("level_3", message)

    await bot_module.handle_level_selection(callback)

    async with with_db() as session:
        user = await session.get(User, 14)
        assert user.alert_level == 3
    assert message.edits[0][1]["reply_markup"].inline_keyboard


async def test_invalid_level_is_rejected(with_db, monkeypatch) -> None:
    monkeypatch.setattr(bot_module, "Message", FakeMessage)
    callback = FakeCallback("level_99", FakeMessage(15))

    await bot_module.handle_level_selection(callback)

    assert callback.answered[0][0] == "Невірний формат запиту"


async def test_all_levels_are_available_without_location() -> None:
    markup = bot_module.get_levels_keyboard()
    callbacks = [
        button.callback_data
        for row in markup.inline_keyboard
        for button in row
        if button.callback_data and button.callback_data.startswith("level_")
    ]

    assert callbacks == ["level_1", "level_2", "level_3", "level_4", "level_5"]


async def test_levels_four_and_five_can_be_selected_without_location(with_db, monkeypatch) -> None:
    monkeypatch.setattr(bot_module, "Message", FakeMessage)
    async with with_db() as session, session.begin():
        session.add(User(chat_id=74, oblast="Київська область"))

    for level in (4, 5):
        message = FakeMessage(74)
        callback = FakeCallback(f"level_{level}", message)

        await bot_module.handle_level_selection(callback)

        async with with_db() as session:
            user = await session.get(User, 74)
            assert user.alert_level == level
        assert callback.answered[-1][0] == "Збережено"


async def test_proximity_enable_requires_consent_and_no_point_is_stored(
    with_db, monkeypatch
) -> None:
    monkeypatch.setattr(bot_module, "Message", FakeMessage)
    async with with_db() as session, session.begin():
        session.add(User(chat_id=50, oblast="Київська область"))
    message = FakeMessage(50)
    callback = FakeCallback("proximity_enable", message)

    await bot_module.cb_proximity_enable(callback)

    async with with_db() as session:
        user = await session.get(User, 50)
        assert user.proximity_enabled is True
        assert user.latitude is None
        assert user.longitude is None
    assert callback.answered[0][0] == "Згоду збережено"
    assert "Надішліть звичайну геолокацію" in message.answers[0][0]


async def test_status_command_marks_sources_without_successful_response(monkeypatch) -> None:
    monkeypatch.setattr(bot_module.settings, "ADMIN_USER_IDS", "52")
    monkeypatch.setattr(bot_module, "get_source_health", lambda: {"Ubilling": None})
    message = FakeMessage(52)

    await bot_module.cmd_status(message)

    assert "Ubilling: ще не отримано" in message.answers[0][0]
    assert "не свіжість або точність даних" in message.answers[0][0]


async def test_status_command_rejects_non_admin(monkeypatch) -> None:
    monkeypatch.setattr(bot_module.settings, "ADMIN_USER_IDS", "5149883442")
    message = FakeMessage(52)

    await bot_module.cmd_status(message)

    assert message.answers == [("⛔ Доступ заборонено.", {})]


async def test_admin_commands_require_private_chat(monkeypatch) -> None:
    monkeypatch.setattr(bot_module.settings, "ADMIN_USER_IDS", "5149883442")
    message = FakeMessage(5149883442, chat_type="group")

    await bot_module.cmd_status(message)

    assert message.answers == [("⛔ Доступ заборонено.", {})]


async def test_admin_broadcast_is_labeled_and_html_escaped() -> None:
    text = bot_module._admin_message_text("<b>небезпека</b>")

    assert "<b>небезпека</b>" not in text
    assert "&lt;b&gt;небезпека&lt;/b&gt;" in text
    assert "Повідомлення від адміністрації" in text
    assert "а не сповіщення про загрозу" in text


async def test_admin_user_list_includes_telegram_usernames(with_db) -> None:
    async with with_db() as session, session.begin():
        session.add_all(
            [
                User(chat_id=801, oblast="Київська область"),
                User(chat_id=802, oblast="Одеська область"),
            ]
        )
    fake_bot = SimpleNamespace(
        get_chat=AsyncMock(side_effect=lambda chat_id: SimpleNamespace(username=f"user{chat_id}"))
    )

    text, keyboard = await bot_module._admin_users_page(fake_bot, 0)

    assert "@user801" in text
    assert "@user802" in text
    assert any("user801" in button.text for row in keyboard.inline_keyboard for button in row)


async def test_admin_toggle_changes_only_selected_user(with_db, monkeypatch) -> None:
    monkeypatch.setattr(bot_module, "Message", FakeMessage)
    monkeypatch.setattr(bot_module.settings, "ADMIN_USER_IDS", "5149883442")
    async with with_db() as session, session.begin():
        session.add(User(chat_id=803, oblast="Київська область", is_active=True))
    fake_bot = SimpleNamespace(
        get_chat=AsyncMock(return_value=SimpleNamespace(username="sample_user"))
    )
    callback = FakeCallback("admin:toggle:803", FakeMessage(5149883442))

    await bot_module.handle_admin_callback(callback, AsyncMock(), fake_bot)

    async with with_db() as session:
        user = await session.get(User, 803)
        assert user.is_active is False
    assert "вимкнений" in callback.message.edits[0][0]


async def test_admin_delete_requires_confirmation(with_db, monkeypatch) -> None:
    monkeypatch.setattr(bot_module, "Message", FakeMessage)
    monkeypatch.setattr(bot_module.settings, "ADMIN_USER_IDS", "5149883442")
    async with with_db() as session, session.begin():
        session.add(User(chat_id=804, oblast="Київська область"))
    fake_bot = SimpleNamespace()
    message = FakeMessage(5149883442)
    callback = FakeCallback("admin:delete:804", message)

    await bot_module.handle_admin_callback(callback, AsyncMock(), fake_bot)

    async with with_db() as session:
        assert await session.get(User, 804) is not None
    assert "Цю дію не можна скасувати" in message.edits[0][0]
    confirm_data = message.edits[0][1]["reply_markup"].inline_keyboard[0][0].callback_data
    confirm_callback = FakeCallback(confirm_data, message)

    await bot_module.handle_admin_callback(confirm_callback, AsyncMock(), fake_bot)

    async with with_db() as session:
        assert await session.get(User, 804) is None


async def test_legacy_level_settings_show_migration_warning() -> None:
    user = User(chat_id=51, oblast="Київська область", alert_level=5)

    text = bot_module._settings_text(user)

    assert "окремої згоди та актуальної точки" in text
    assert "залишається фільтром" in text


async def test_settings_shows_current_values(with_db, monkeypatch) -> None:
    monkeypatch.setattr(bot_module, "Message", FakeMessage)
    async with with_db() as session, session.begin():
        session.add(User(chat_id=16, oblast="Київська область", alert_level=2))
    message = FakeMessage(16)

    await bot_module.cmd_settings(message)

    assert "Київська область" in message.answers[0][0]
    markup = message.answers[0][1]["reply_markup"]
    buttons = [
        button
        for row in markup.inline_keyboard
        for button in row
    ]
    assert any(button.callback_data == "request_location" for button in buttons)
    assert all(button.callback_data != "stop_ask" for button in buttons)
    assert all(button.callback_data != "proximity_setup" for button in buttons)


async def test_request_location_shows_location_keyboard(monkeypatch) -> None:
    monkeypatch.setattr(bot_module, "Message", FakeMessage)
    message = FakeMessage(75)
    callback = FakeCallback("request_location", message)

    await bot_module.cb_request_location(callback)

    assert "лише за вашою окремою згодою" in message.answers[0][0]
    keyboard = message.answers[0][1]["reply_markup"].keyboard
    assert keyboard[0][0].request_location is True
    assert callback.answered


async def test_stop_requires_confirmation(with_db, monkeypatch) -> None:
    monkeypatch.setattr(bot_module, "Message", FakeMessage)
    async with with_db() as session, session.begin():
        session.add(User(chat_id=17, oblast="Київська область"))
    message = FakeMessage(17)

    await bot_module.cmd_stop(message)

    async with with_db() as session:
        assert await session.get(User, 17) is not None
    markup = message.answers[0][1]["reply_markup"]
    assert markup.inline_keyboard[0][0].callback_data == "stop_confirm"

    await bot_module.cb_stop_confirm(FakeCallback("stop_confirm", message))
    async with with_db() as session:
        assert await session.get(User, 17) is None


async def test_location_is_saved_only_after_consent(with_db, monkeypatch) -> None:
    async def geocode(lat: float, lon: float) -> tuple[str, str]:
        return "Київська область", "Київ"

    monkeypatch.setattr(bot_module, "reverse_geocode", geocode)
    async with with_db() as session, session.begin():
        session.add(User(chat_id=70, oblast="Київська область", proximity_enabled=True))
    message = FakeMessage(
        70,
        SimpleNamespace(latitude=50.45, longitude=30.52, horizontal_accuracy=25.0),
    )

    await bot_module.handle_location(message)

    async with with_db() as session:
        user = await session.get(User, 70)
        assert (user.latitude, user.longitude) == (50.45, 30.52)
        assert user.location_accuracy_meters == 25
        assert user.location_live_until is None


async def test_live_location_updates_expire(with_db) -> None:
    async with with_db() as session, session.begin():
        session.add(
            User(
                chat_id=71,
                oblast="Київська область",
                proximity_enabled=True,
                latitude=50.0,
                longitude=30.0,
            )
        )
    message = FakeMessage(
        71,
        SimpleNamespace(latitude=50.1, longitude=30.1, horizontal_accuracy=15.0),
    )
    message.live_period = 3600
    message.date = datetime.now(timezone.utc)

    await bot_module.handle_live_location_update(message)

    async with with_db() as session:
        user = await session.get(User, 71)
        assert (user.latitude, user.longitude) == (50.1, 30.1)
        assert as_utc(user.location_live_until) == message.date + timedelta(seconds=3600)
        assert bot_module._location_available(user)


async def test_settings_explains_unknown_location_accuracy() -> None:
    user = User(
        chat_id=73,
        oblast="Київська область",
        alert_level=4,
        proximity_enabled=True,
        latitude=50.0,
        longitude=30.0,
    )

    assert "точність невідома" in bot_module._settings_text(user)


async def test_disabling_proximity_erases_point_but_keeps_level(with_db, monkeypatch) -> None:
    monkeypatch.setattr(bot_module, "Message", FakeMessage)
    async with with_db() as session, session.begin():
        session.add(
            User(
                chat_id=72,
                oblast="Київська область",
                alert_level=5,
                proximity_enabled=True,
                latitude=50.0,
                longitude=30.0,
            )
        )
    message = FakeMessage(72)

    await bot_module.cb_proximity_disable(FakeCallback("proximity_disable", message))

    async with with_db() as session:
        user = await session.get(User, 72)
        assert user.proximity_enabled is False
        assert user.latitude is None
        assert user.longitude is None
        assert user.alert_level == 5
