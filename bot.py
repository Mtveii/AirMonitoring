import html
import logging
import math
import re
from datetime import datetime, timedelta, timezone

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
from config import settings
from database import AlertCooldown, User, as_utc, utcnow
from geo import reverse_geocode
from levels import (
    ACTIVE_LEVELS,
    LEVEL_4_RADIUS_METERS,
    LEVEL_5_RADIUS_METERS,
    LEVEL_HINTS,
    MAX_STANDARD_LEVEL,
    level_hint,
    level_label,
)
from regions import ALL_OBLASTS, normalize_oblast
from sources import get_source_health
from worker_mtproto import get_mtproto_health

router = Router()
logger = logging.getLogger(__name__)

BOT_COMMANDS = (
    ("start", "Почати / перезапустити налаштування"),
    ("region", "Обрати область"),
    ("level", "Змінити рівень сповіщень"),
    ("settings", "Мої налаштування"),
    ("status", "Стан джерел даних"),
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
    "Бот не надсилає повідомлень про відбій.\n\n"
    "Для визначення області координати передаються зовнішньому сервісу геокодування. "
    "Бот не зберігає їх без окремої згоди на близькі сповіщення.\n\n"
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
            [InlineKeyboardButton(text="📍 Близькі сповіщення", callback_data="proximity_setup")],
            [InlineKeyboardButton(text="❓ Що означають рівні?", callback_data="help_info")],
            [InlineKeyboardButton(text="🛑 Припинити розсилку", callback_data="stop_ask")],
        ]
    )


def get_levels_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=level_label(level),
                    callback_data=f"level_{level}",
                )
            ]
            for level in ACTIVE_LEVELS
        ]
        + [[InlineKeyboardButton(text="⬅️ До налаштувань", callback_data="open_settings")]]
    )


def get_proximity_consent_keyboard(enabled: bool) -> InlineKeyboardMarkup:
    if enabled:
        rows = [
            [
                InlineKeyboardButton(
                    text="🗑 Вимкнути й видалити точку",
                    callback_data="proximity_disable",
                )
            ]
        ]
    else:
        rows = [
            [
                InlineKeyboardButton(
                    text="✅ Увімкнути близькі сповіщення",
                    callback_data="proximity_enable",
                )
            ]
        ]
    rows.append([InlineKeyboardButton(text="⬅️ До налаштувань", callback_data="open_settings")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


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


async def _save_region(
    chat_id: int,
    oblast: str,
    hromada: str | None,
    *,
    latitude: float | None = None,
    longitude: float | None = None,
    accuracy: float | None = None,
    live_until: datetime | None = None,
) -> None:
    async with db.async_session() as session, session.begin():
        user = await session.get(User, chat_id)
        if user is None:
            user = User(
                chat_id=chat_id,
                oblast=oblast,
                hromada=hromada,
                alert_level=1,
                is_active=True,
            )
            session.add(user)
        user.oblast = oblast
        user.hromada = hromada
        user.is_active = True
        if (
            user.proximity_enabled
            and latitude is not None
            and longitude is not None
            and _valid_coordinates(latitude, longitude)
        ):
            user.latitude = latitude
            user.longitude = longitude
            user.location_accuracy_meters = accuracy
            user.location_updated_at = utcnow()
            user.location_live_until = live_until


def _valid_coordinates(latitude: float, longitude: float) -> bool:
    return (
        math.isfinite(latitude)
        and math.isfinite(longitude)
        and -90 <= latitude <= 90
        and -180 <= longitude <= 180
    )


def _location_available(user: User) -> bool:
    if (
        not user.proximity_enabled
        or user.latitude is None
        or user.longitude is None
        or user.location_accuracy_meters is None
        or not _valid_coordinates(user.latitude, user.longitude)
        or not math.isfinite(user.location_accuracy_meters)
        or user.location_accuracy_meters < 0
    ):
        return False
    return user.location_live_until is None or as_utc(user.location_live_until) > utcnow()


def _location_details(message: Message, location: object) -> tuple[float | None, datetime | None]:
    accuracy_value = getattr(location, "horizontal_accuracy", None)
    accuracy = (
        float(accuracy_value)
        if isinstance(accuracy_value, (int, float))
        and math.isfinite(accuracy_value)
        and accuracy_value >= 0
        else None
    )
    live_period = getattr(message, "live_period", None)
    if not isinstance(live_period, int) or live_period <= 0:
        return accuracy, None
    sent_at = getattr(message, "date", None)
    live_until = (
        as_utc(sent_at) + timedelta(seconds=live_period)
        if sent_at
        else utcnow() + timedelta(seconds=live_period)
    )
    return accuracy, live_until


async def _save_live_location_update(message: Message) -> None:
    location = message.location
    live_period = getattr(message, "live_period", None)
    if (
        location is None
        or not isinstance(live_period, int)
        or live_period <= 0
        or not _valid_coordinates(location.latitude, location.longitude)
    ):
        return
    accuracy, live_until = _location_details(message, location)
    async with db.async_session() as session, session.begin():
        user = await session.get(User, message.chat.id)
        if user is None or not user.proximity_enabled or not user.is_active:
            return
        user.latitude = location.latitude
        user.longitude = location.longitude
        user.location_accuracy_meters = accuracy
        user.location_updated_at = utcnow()
        user.location_live_until = live_until


@router.edited_message(F.location)
async def handle_live_location_update(message: Message) -> None:
    await _save_live_location_update(message)


def _settings_text(user: User) -> str:
    level = user.alert_level
    if _location_available(user):
        updated = (
            as_utc(user.location_updated_at).strftime("%Y-%m-%d %H:%M UTC")
            if user.location_updated_at
            else "час невідомий"
        )
        proximity_status = f"✅ Увімкнено; точка оновлена: {updated}."
    elif (
        user.proximity_enabled
        and user.location_live_until is not None
        and as_utc(user.location_live_until) <= utcnow()
    ):
        proximity_status = (
            "⏸ Live-геолокація завершилась; близькі сповіщення призупинені до нової точки."
        )
    elif (
        user.proximity_enabled
        and user.latitude is not None
        and user.location_accuracy_meters is None
    ):
        proximity_status = (
            "⚠️ Точку збережено, але її точність невідома; надішліть геолокацію з точністю."
        )
    elif user.proximity_enabled:
        proximity_status = "📍 Згода є, але актуальної точки немає; надішліть геолокацію."
    else:
        proximity_status = "Вимкнено; координати не зберігаються."

    level_note = ""
    if level > MAX_STANDARD_LEVEL and not _location_available(user):
        level_note = (
            "\n⚠️ Близькі сповіщення потребують окремої згоди та актуальної точки. "
            "Вибраний рівень залишається фільтром для звичайних сповіщень."
        )
    return (
        "⚙️ <b>Ваші налаштування:</b>\n\n"
        f"📍 Область: <b>{html.escape(user.oblast or 'Не вказано')}</b>\n"
        f"🏘 Громада: {html.escape(user.hromada or 'не вказана')}\n"
        f"🎚 Рівень: {html.escape(level_label(level))}\n"
        f"<i>{html.escape(level_hint(level))}</i>"
        f"{html.escape(level_note)}\n\n"
        f"📍 Близькі сповіщення: {html.escape(proximity_status)}\n"
        "Потрібна відома точність вашої точки та точність координат події до 100 м; "
        "без них близьке сповіщення не надсилається.\n\n"
        "Змініть параметри кнопками нижче 👇"
    )


def _level_selection_text() -> str:
    return (
        "🎚 Оберіть мінімальний рівень сповіщень. Рівні 4–5 доступні без геолокації.\n"
        f"Для близьких сповіщень рівня 4 (до {LEVEL_4_RADIUS_METERS} м) та рівня 5 "
        f"(до {LEVEL_5_RADIUS_METERS} м) потрібні окрема згода й актуальна точка. "
        "Похибка координат події має бути не більшою за 100 м."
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
            _settings_text(user),
            parse_mode="HTML",
            reply_markup=get_settings_keyboard(),
        )
        return
    await message.answer(
        "👋 Я трекер повітряних загроз України.\n\n"
        f"{DISCLAIMER_TEXT}\n\n"
        "Оберіть область кнопкою або напишіть її назву текстом. "
        "Геолокацію надсилати не обов'язково.",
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
        "Стан останнього успішного отримання даних: /status.\n"
        f"<b>Рівні чутливості (мінімальний поріг):</b>\n{levels_desc}\n\n"
        "Рівень 1 отримує всі повідомлення, рівень 2 — сигнали про тривогу та термінові "
        "повідомлення, рівень 3 — лише термінові повідомлення каналів. Вони не підтверджують "
        "пряму загрозу. Рівень 4 сповіщає в межах 800 м, рівень 5 — 400 м; "
        "вони потребують згоди на зберігання вашої точки та точних координат події.\n"
        "Бот не надсилає повідомлень про відбій; перевіряйте офіційний застосунок.\n"
        "Розсилку можна вимкнути командою /stop.",
        parse_mode="HTML",
        reply_markup=get_settings_keyboard(),
    )


@router.message(Command("status"))
async def cmd_status(message: Message) -> None:
    now = datetime.now(timezone.utc)
    stale_after = max(60, settings.API_POLL_INTERVAL * 2)
    lines = ["🛰️ <b>Стан джерел даних</b>"]
    for source, last_success in get_source_health().items():
        if last_success is None:
            status = "ще не отримано"
        else:
            age = max(0, int((now - last_success).total_seconds()))
            status = (
                f"відповідь отримано {age} с тому"
                if age <= stale_after
                else f"застаріло: остання відповідь {age} с тому"
            )
        lines.append(f"• {html.escape(source)}: {status}")
    mtproto_state, mtproto_last_connected = get_mtproto_health()
    mtproto_status = mtproto_state
    if mtproto_last_connected is not None:
        connected_at = mtproto_last_connected.strftime("%Y-%m-%d %H:%M UTC")
        mtproto_status = f"{mtproto_state}, останнє підключення {connected_at}"
    lines.append(f"• Telegram-канали: {html.escape(mtproto_status)}")
    lines.extend(
        [
            "",
            "Це лише стан HTTP-відповідей, а не підтвердження точності чи актуальності даних.",
            "Бот не надсилає повідомлень про відбій.",
            "Для критичних сповіщень використовуйте офіційний застосунок.",
        ]
    )
    await message.answer("\n".join(lines), parse_mode="HTML")


@router.message(Command("region"))
async def cmd_region(message: Message) -> None:
    await message.answer("🗺 Оберіть область:", reply_markup=get_oblast_keyboard(0))


@router.message(Command("level"))
async def cmd_level(message: Message) -> None:
    await message.answer(
        _level_selection_text(),
        reply_markup=get_levels_keyboard(),
    )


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

    accuracy, live_until = _location_details(message, location)
    await _save_region(
        message.chat.id,
        oblast,
        hromada,
        latitude=location.latitude,
        longitude=location.longitude,
        accuracy=accuracy,
        live_until=live_until,
    )
    user = await _get_user(message.chat.id)
    if user is not None and user.proximity_enabled:
        location_note = (
            "Близьку точку збережено відповідно до вашої згоди."
            if user.location_accuracy_meters is not None
            else "Точку збережено, але Telegram не передав її точність; близькі сповіщення "
            "не працюватимуть, доки не буде надіслано точку з відомою точністю."
        )
    else:
        location_note = "Координати використані для визначення області й не збережені."
    await message.answer(
        "✅ Регіон успішно визначено:\n"
        f"📍 Область: <b>{html.escape(oblast)}</b>\n"
        f"🏘 Громада/Місто: <b>{html.escape(hromada or 'Не визначено')}</b>\n\n"
        f"{location_note}\n\n{_level_selection_text()}",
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
        f"✅ Область: <b>{html.escape(oblast)}</b>.\n\n{_level_selection_text()}",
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
        f"✅ Область: <b>{html.escape(oblast)}</b>.\n\n{_level_selection_text()}",
        parse_mode="HTML",
        reply_markup=get_levels_keyboard(),
    )
    await callback.answer("Область збережено")


@router.callback_query(F.data == "choose_level")
async def cb_choose_level(callback: CallbackQuery) -> None:
    message = await _editable(callback)
    if message is None:
        return
    await message.edit_text(
        _level_selection_text(),
        reply_markup=get_levels_keyboard(),
    )
    await callback.answer()


@router.callback_query(F.data == "proximity_setup")
async def cb_proximity_setup(callback: CallbackQuery) -> None:
    message = await _editable(callback)
    if message is None:
        return
    user = await _get_user(message.chat.id)
    if user is None:
        await message.edit_text(
            "Спочатку оберіть область, щоб налаштувати сповіщення.",
            reply_markup=get_start_keyboard(),
        )
        await callback.answer()
        return
    await message.edit_text(
        "📍 <b>Близькі сповіщення 4–5</b>\n\n"
        "Рівень 4: загроза в межах 800 м. Рівень 5: у межах 400 м. "
        "Відстань рахується від збереженої вами точки; для уникнення хибних сповіщень "
        "потрібна відома точність обох координат, а похибки додаються до відстані.\n\n"
        "Якщо погодитеся, бот зберігатиме вашу геолокацію в базі даних до вимкнення "
        "цієї функції або команди /stop. Live-точка перестане використовуватися після "
        "завершення трансляції, доки ви не надішлете нову.\n\n"
        "Оповіщення надсилається лише коли повідомлення-джерело містить координату "
        "з відомою похибкою до 100 м. Якщо такої координати немає, близьке сповіщення "
        "не надсилається. Координати також передаються зовнішньому сервісу геокодування "
        "для визначення області.",
        parse_mode="HTML",
        reply_markup=get_proximity_consent_keyboard(bool(user.proximity_enabled)),
    )
    await callback.answer()


@router.callback_query(F.data == "proximity_enable")
async def cb_proximity_enable(callback: CallbackQuery) -> None:
    message = await _editable(callback)
    if message is None:
        return
    async with db.async_session() as session, session.begin():
        user = await session.get(User, message.chat.id)
        if user is None:
            await callback.answer("Спочатку налаштуйте область", show_alert=True)
            return
        user.proximity_enabled = True
        user.is_active = True
    user = await _get_user(message.chat.id)
    if user is None:
        await callback.answer("Не вдалося завантажити налаштування", show_alert=True)
        return
    await message.edit_text(
        _settings_text(user),
        parse_mode="HTML",
        reply_markup=get_settings_keyboard(),
    )
    await message.answer(
        "Надішліть звичайну геолокацію або поділіться live-геолокацією, щоб установити "
        "точку для рівнів 4–5.",
        reply_markup=get_main_keyboard(),
    )
    await callback.answer("Згоду збережено")


@router.callback_query(F.data == "proximity_disable")
async def cb_proximity_disable(callback: CallbackQuery) -> None:
    message = await _editable(callback)
    if message is None:
        return
    async with db.async_session() as session, session.begin():
        user = await session.get(User, message.chat.id)
        if user is not None:
            user.proximity_enabled = False
            user.latitude = None
            user.longitude = None
            user.location_accuracy_meters = None
            user.location_updated_at = None
            user.location_live_until = None
    user = await _get_user(message.chat.id)
    if user is None:
        await message.edit_text(
            "Налаштувань немає. /start — щоб почати знову.",
            reply_markup=get_start_keyboard(),
        )
    else:
        await message.edit_text(
            _settings_text(user),
            parse_mode="HTML",
            reply_markup=get_settings_keyboard(),
        )
    await callback.answer("Згоду відкликано, збережену точку видалено")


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
        "Рівень 1 отримує всі повідомлення, 2 — рівні 2–3, 3 — лише термінові сигнали "
        "каналів. Сигнали каналів можуть бути неточними і не підтверджують пряму загрозу. "
        "Усі рівні можна вибрати без геолокації. Для близьких сповіщень рівня 4 (800 м) "
        "і рівня 5 (400 м) потрібні окрема згода, актуальна точка та координати події "
        "з похибкою до 100 м.",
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
