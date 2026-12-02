from types import SimpleNamespace

import bot as bot_module
from database import User


class FakeMessage:
    def __init__(self, chat_id: int, location: object = None, text: str | None = None) -> None:
        self.chat = SimpleNamespace(id=chat_id)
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


async def test_settings_shows_current_values(with_db, monkeypatch) -> None:
    monkeypatch.setattr(bot_module, "Message", FakeMessage)
    async with with_db() as session, session.begin():
        session.add(User(chat_id=16, oblast="Київська область", alert_level=2))
    message = FakeMessage(16)

    await bot_module.cmd_settings(message)

    assert "Київська область" in message.answers[0][0]
    markup = message.answers[0][1]["reply_markup"]
    assert any(button.callback_data == "stop_ask" for button in markup.inline_keyboard[2])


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
