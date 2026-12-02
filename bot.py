import html
import logging
import re

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    ErrorEvent,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)
from sqlalchemy import delete

import database as db
from database import AlertCooldown, User
from geo import reverse_geocode
from levels import LEVEL_HINTS, level_hint, level_label
from regions import ALL_OBLASTS, normalize_oblast

router = Router()
logger = logging.getLogger(__name__)

BOT_COMMANDS = (
    ("start", "Почати / перезапустити налаштування"),
    ("region", "Обрати область"),
    ("level", "Змінити рівень сповіщень"),
    ("settings", "Мої налаштування"),
    ("stop", "Припинити розсилку"),
    ("help", "Довідка"),
)

_OBLASTS_PER_PAGE = 8
_LEVEL_PATTERN = re.compile(r"^level_([1-5])$")

DISCLAIMER_TEXT = (
    "⚠️ <b>УВАГА ТА ДИСКЛЕЙМЕР</b>\n\n"
    "Цей бот є <b>додатковим інформаційним трекером</b> загроз на основі відкритих даних "
    "та моніторингу.\n"
    "Він <b>НЕ є</b> основною системою оповіщення і не може гарантувати доставку "
    "сповіщень у беззвучному режимі вночі.\n\n"
    "Для критичного сповіщення про загрозу використовуйте виключно офіційний додаток "
    "<b>«Повітряна тривога»</b>!"
)




def get_main_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="📍 Поділитися геолокацією", request_location=True)]],
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def get_start_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🗺 Обрати область", callback_data="choose_region")],
            [InlineKeyboardButton(text="🎚 Рівень сповіщень", callback_data="choose_level")],
            [
                InlineKeyboardButton(text="⚙️ Налаштування", callback_data="open_settings"),
                InlineKeyboardButton(text="❓ Довідка", callback_data="help_info"),
            ],
        ]
    )


def get_settings_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🗺 Змінити область", callback_data="choose_region"),
                InlineKeyboardButton(text="🎚 Змінити рівень", callback_data="choose_level"),
            ],
            [InlineKeyboardButton(text="❓ Що означають рівні?", callback_data="help_info")],
            [InlineKeyboardButton(text="🛑 Припинити розсилку", callback_data="stop_ask")],
        ]
    )


def get_levels_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=level_label(level), callback_data=f"level_{level}")]
            for level in range(1, 6)
        ]
        + [[InlineKeyboardButton(text="⬅️ До налаштувань", callback_data="open_settings")]]
    )


def get_oblast_keyboard(page: int) -> InlineKeyboardMarkup:
    start = page * _OBLASTS_PER_PAGE
    names = ALL_OBLASTS[start : start + _OBLASTS_PER_PAGE]
    rows = [
        [
            InlineKeyboardButton(text=names[i], callback_data=f"region:{names[i]}"),
            InlineKeyboardButton(text=names[i + 1], callback_data=f"region:{names[i + 1]}"),
        ]
        for i in range(0, len(names) - 1, 2)
    ]
    if len(names) % 2:
        rows.append([InlineKeyboardButton(text=names[-1], callback_data=f"region:{names[-1]}")])
    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"region_page:{page - 1}"))
    if start + _OBLASTS_PER_PAGE < len(ALL_OBLASTS):
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"region_page:{page + 1}"))
    nav.append(InlineKeyboardButton(text="До налаштувань", callback_data="open_settings"))
    rows.append(nav)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_stop_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Так, видалити", callback_data="stop_confirm"),
                InlineKeyboardButton(text="❌ Скасувати", callback_data="open_settings"),
            ]
        ]
    )


async def _get_user(chat_id: int) -> User | None:
    async with db.async_session() as session:
        return await session.get(User, chat_id)


async def _save_region(chat_id: int, oblast: str, hromada: str | None) -> None:
    async with db.async_session() as session, session.begin():
        user = await session.get(User, chat_id)
        if user is None:
            session.add(
                User(
                    chat_id=chat_id,
                    oblast=oblast,
                    hromada=hromada,
                    alert_level=1,
                    is_active=True,
                )
            )
        else:
            user.oblast = oblast
            user.hromada = hromada
            user.is_active = True


def _settings_text(user: User) -> str:
    level = user.alert_level
    return (
        "⚙️ <b>Ваші налаштування:</b>\n\n"
        f"📍 Область: <b>{html.escape(user.oblast or 'Не вказано')}</b>\n"
        f"🏘 Громада: {html.escape(user.hromada or 'не вказана')}\n"
        f"🎚 Рівень: {html.escape(level_label(level))}\n"
        f"<i>{html.escape(level_hint(level))}</i>\n\n"
        "Змініть параметри кнопками нижче 👇"
    )


async def _editable(callback: CallbackQuery) -> Message | None:
    message = callback.message
    if not isinstance(message, Message):
        await callback.answer("Повідомлення недоступне")
        return None
    return message


@router.message(Command("start"))
async def cmd_start(message: Message) -> None:
    user = await _get_user(message.chat.id)
    if user is not None and user.is_active:
        await message.answer(
            "👋 Ви вже налаштували бот. Керуйте ним кнопками нижче.",
            parse_mode="HTML",
            reply_markup=get_settings_keyboard(),
        )
        return
    await message.answer(
        "👋 Я трекер повітряних загроз України.\n\n"
        f"{DISCLAIMER_TEXT}\n\n"
        "Оберіть область кнопкою або напишіть її назву текстом. "
        "Геолокацію можна надіслати окремим повідомленням — точні координати не зберігаються.",
        parse_mode="HTML",
        reply_markup=get_start_keyboard(),
    )
    await message.answer(
        "📍 Або надішліть геолокацію кнопкою нижче:",
        reply_markup=get_main_keyboard(),
    )


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    levels_desc = "\n".join(
        f"• <b>Рівень {lvl}</b>: {html.escape(hint)}" for lvl, hint in LEVEL_HINTS.items()
    )
    await message.answer(
        "📋 <b>Як користуватися:</b>\n\n"
        "1️⃣ Обрати область: кнопка «Обрати область», команда /region або назва області текстом.\n"
        "2️⃣ Обрати рівень: /level або кнопка «Рівень сповіщень».\n"
        "3️⃣ Перевірити налаштування: /settings.\n\n"
        f"<b>5 рівнів чутливості (мінімальний поріг):</b>\n{levels_desc}\n\n"
        "Ви отримуєте сповіщення починаючи з обраного рівня і вище "
        "(на 1 — всі, на 5 — тільки пряма загроза).\n"
        "Розсилку можна вимкнути командою /stop.",
        parse_mode="HTML",
        reply_markup=get_settings_keyboard(),
    )


@router.message(Command("region"))
async def cmd_region(message: Message) -> None:
    await message.answer("🗺 Оберіть область:", reply_markup=get_oblast_keyboard(0))


@router.message(Command("level"))
async def cmd_level(message: Message) -> None:
    await message.answer("🎚 Оберіть рівень сповіщень:", reply_markup=get_levels_keyboard())


@router.message(F.location)
async def handle_location(message: Message) -> None:
    location = message.location
    if location is None:
        return
    oblast, hromada = await reverse_geocode(location.latitude, location.longitude)
    if not oblast:
        await message.answer(
            "❌ Не вдалося визначити область за координатами. Оберіть її зі списку "
            "або напишіть назву текстом.",
            reply_markup=get_oblast_keyboard(0),
        )
        return

    await _save_region(message.chat.id, oblast, hromada)
    await message.answer(
        "✅ Регіон успішно визначено:\n"
        f"📍 Область: <b>{html.escape(oblast)}</b>\n"
        f"🏘 Громада/Місто: <b>{html.escape(hromada or 'Не визначено')}</b>\n\n"
        "Тепер оберіть <b>рівень деталізації сповіщень</b>:",
        parse_mode="HTML",
        reply_markup=get_levels_keyboard(),
    )


@router.message(F.text & ~F.text.startswith("/"))
async def handle_text_region(message: Message) -> None:
    oblast = normalize_oblast(message.text)
    if oblast is None:
        await message.answer(
            "🤔 Не розпізнав назву області. Оберіть її кнопками або напишіть /help.",
            reply_markup=get_oblast_keyboard(0),
        )
        return
    await _save_region(message.chat.id, oblast, None)
    await message.answer(
        f"✅ Область: <b>{html.escape(oblast)}</b>. Тепер оберіть рівень:",
        parse_mode="HTML",
        reply_markup=get_levels_keyboard(),
    )


@router.callback_query(F.data == "open_settings")
async def cb_open_settings(callback: CallbackQuery) -> None:
    message = await _editable(callback)
    if message is None:
        return
    user = await _get_user(message.chat.id)
    if user is None:
        await message.edit_text(
            "⚠️ Спочатку оберіть область кнопкою «Обрати область».",
            reply_markup=get_start_keyboard(),
        )
    else:
        await message.edit_text(
            _settings_text(user),
            parse_mode="HTML",
            reply_markup=get_settings_keyboard(),
        )
    await callback.answer()


@router.callback_query(F.data == "choose_region")
async def cb_choose_region(callback: CallbackQuery) -> None:
    message = await _editable(callback)
    if message is None:
        return
    await message.edit_text("🗺 Оберіть область:", reply_markup=get_oblast_keyboard(0))
    await callback.answer()


@router.callback_query(F.data.startswith("region_page:"))
async def cb_region_page(callback: CallbackQuery) -> None:
    message = await _editable(callback)
    if message is None:
        return
    page = int((callback.data or "").split(":")[1])
    await message.edit_text("🗺 Оберіть область:", reply_markup=get_oblast_keyboard(page))
    await callback.answer()


@router.callback_query(F.data.startswith("region:"))
async def cb_region(callback: CallbackQuery) -> None:
    message = await _editable(callback)
    if message is None:
        return
    oblast = normalize_oblast((callback.data or "").removeprefix("region:"))
    if oblast is None:
        await callback.answer("Невідома область", show_alert=True)
        return
    await _save_region(message.chat.id, oblast, None)
    await message.edit_text(
        f"✅ Область: <b>{html.escape(oblast)}</b>. Тепер оберіть рівень:",
        parse_mode="HTML",
        reply_markup=get_levels_keyboard(),
    )
    await callback.answer("Область збережено")


@router.callback_query(F.data == "choose_level")
async def cb_choose_level(callback: CallbackQuery) -> None:
    message = await _editable(callback)
    if message is None:
        return
    await message.edit_text("🎚 Оберіть рівень сповіщень:", reply_markup=get_levels_keyboard())
    await callback.answer()


@router.callback_query(F.data.startswith("level_"))
async def handle_level_selection(callback: CallbackQuery) -> None:
    match = _LEVEL_PATTERN.fullmatch(callback.data or "")
    if match is None:
        await callback.answer("Невірний формат запиту")
        return
    message = await _editable(callback)
    if message is None:
        return
    level = int(match.group(1))
    chat_id = message.chat.id

    async with db.async_session() as session, session.begin():
        user = await session.get(User, chat_id)
        if user is None:
            await message.edit_text(
                "⚠️ Спочатку оберіть область.", reply_markup=get_start_keyboard()
            )
            await callback.answer()
            return
        user.alert_level = level
        summary = _settings_text(user)

    await message.edit_text(
        f"✅ Рівень збережено: {html.escape(level_label(level))}\n\n{summary}",
        parse_mode="HTML",
        reply_markup=get_settings_keyboard(),
    )
    await callback.answer("Збережено")


@router.callback_query(F.data == "stop_ask")
async def cb_stop_ask(callback: CallbackQuery) -> None:
    message = await _editable(callback)
    if message is None:
        return
    await message.edit_text(
        "🛑 Видалити всі налаштування і припинити розсилку? Цю дію не можна скасувати.",
        reply_markup=get_stop_keyboard(),
    )
    await callback.answer()


@router.callback_query(F.data == "stop_confirm")
async def cb_stop_confirm(callback: CallbackQuery) -> None:
    message = await _editable(callback)
    if message is None:
        return
    chat_id = message.chat.id
    async with db.async_session() as session, session.begin():
        await session.execute(delete(User).where(User.chat_id == chat_id))
        await session.execute(delete(AlertCooldown).where(AlertCooldown.chat_id == chat_id))
    await message.answer(
        "🛑 Розсилку припинено, дані видалено. Повернутися: /start",
        reply_markup=ReplyKeyboardRemove(),
    )
    await message.edit_text("Налаштувань немає. /start — щоб почати знову.")
    await callback.answer("Дані видалено")


@router.callback_query(F.data == "help_info")
async def cb_help(callback: CallbackQuery) -> None:
    message = await _editable(callback)
    if message is None:
        return
    levels_desc = "\n".join(
        f"• <b>Рівень {lvl}</b>: {html.escape(hint)}" for lvl, hint in LEVEL_HINTS.items()
    )
    await message.edit_text(
        f"<b>5 рівнів сповіщень:</b>\n{levels_desc}\n\n"
        "Рівень 1 показує всі попередження (від можливих до прямих), "
        "рівень 5 — тільки пряму загрозу.",
        parse_mode="HTML",
        reply_markup=get_settings_keyboard(),
    )
    await callback.answer()


@router.message(Command("settings"))
async def cmd_settings(message: Message) -> None:
    user = await _get_user(message.chat.id)
    if user is None or not user.is_active:
        await message.answer(
            "⚠️ Ви ще не налаштували бот. Оберіть область:",
            reply_markup=get_start_keyboard(),
        )
        return
    await message.answer(
        _settings_text(user),
        parse_mode="HTML",
        reply_markup=get_settings_keyboard(),
    )


@router.message(Command("stop"))
async def cmd_stop(message: Message) -> None:
    await message.answer(
        "🛑 Видалити всі налаштування і припинити розсилку? Цю дію не можна скасувати.",
        reply_markup=get_stop_keyboard(),
    )


@router.errors()
async def on_update_error(event: ErrorEvent) -> None:
    logger.exception("Update handling failed", exc_info=event.exception)
    update = event.update
    if isinstance(update, Message):
        await update.answer("⚠️ Сталася помилка. Спробуйте ще раз або /help.")
    elif isinstance(update, CallbackQuery) and isinstance(update.message, Message):
        await update.message.answer("⚠️ Сталася помилка. Спробуйте ще раз або /help.")
