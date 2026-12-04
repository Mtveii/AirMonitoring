import html
import logging
import math
import re
from datetime import datetime, timedelta, timezone

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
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
from sqlalchemy import delete, func, select

import database as db
from config import settings
from database import AlertCooldown, SeenAlert, User, as_utc, utcnow
from dispatcher import get_stats, send_admin_message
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
_ADMIN_USERS_PER_PAGE = 8
_LEVEL_PATTERN = re.compile(r"^level_([1-5])$")
_ADMIN_ID_PATTERN = re.compile(r"^[1-9]\d{0,18}$")
_BOT_STARTED_AT = datetime.now(timezone.utc)


class AdminStates(StatesGroup):
    lookup_user_id = State()
    broadcast_user_id = State()
    broadcast_text = State()
    broadcast_confirm = State()


def _parse_telegram_id(value: str | None) -> int | None:
    if value is None or not _ADMIN_ID_PATTERN.fullmatch(value.strip()):
        return None
    chat_id = int(value.strip())
    return chat_id if chat_id <= 9_223_372_036_854_775_807 else None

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
            [InlineKeyboardButton(text="❓ Що означають рівні?", callback_data="help_info")],
            [
                InlineKeyboardButton(
                    text="📍 Надіслати геолокацію",
                    callback_data="request_location",
                )
            ],
        ]
    )


def get_admin_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📊 Стан системи",
                    callback_data="admin:overview",
                ),
                InlineKeyboardButton(text="📡 Джерела", callback_data="admin:sources"),
            ],
            [
                InlineKeyboardButton(
                    text="👥 Підписники",
                    callback_data="admin:users:0",
                ),
                InlineKeyboardButton(text="🔎 Пошук за ID", callback_data="admin:lookup"),
            ],
            [InlineKeyboardButton(text="📨 Повідомлення", callback_data="admin:broadcast")],
        ]
    )


def get_admin_users_keyboard(
    page: int,
    users: list[tuple[int, str]],
    has_next: bool,
) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text=label[:64],
                callback_data=f"admin:user:{chat_id}",
            )
        ]
        for chat_id, label in users
    ]
    navigation: list[InlineKeyboardButton] = []
    if page > 0:
        navigation.append(
            InlineKeyboardButton(text="⬅️", callback_data=f"admin:users:{page - 1}")
        )
    if has_next:
        navigation.append(
            InlineKeyboardButton(text="➡️", callback_data=f"admin:users:{page + 1}")
        )
    if navigation:
        rows.append(navigation)
    rows.append([InlineKeyboardButton(text="⬅️ Панель", callback_data="admin:overview")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _is_admin(user_id: int | None) -> bool:
    return user_id is not None and user_id in settings.admin_user_ids


async def _require_admin_message(message: Message) -> bool:
    if not _is_admin(message.from_user.id if message.from_user else None) or (
        message.chat.type != "private"
    ):
        await message.answer("⛔ Доступ заборонено.")
        return False
    return True


async def _admin_callback_message(callback: CallbackQuery) -> Message | None:
    if not _is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ заборонено.", show_alert=True)
        return None
    message = await _editable(callback)
    if message is None:
        return None
    if message.chat.type != "private":
        await callback.answer("Адмін-панель доступна лише в особистому чаті.", show_alert=True)
        return None
    return message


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


def _format_age(seconds: int) -> str:
    hours, remainder = divmod(max(0, seconds), 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours} г {minutes} хв"
    if minutes:
        return f"{minutes} хв {seconds} с"
    return f"{seconds} с"


async def _admin_overview_text() -> str:
    async with db.async_session() as session:
        await session.execute(select(1))
        total_users = await session.scalar(select(func.count()).select_from(User)) or 0
        active_users = await session.scalar(
            select(func.count()).select_from(User).where(User.is_active.is_(True))
        ) or 0
        inactive_users = total_users - active_users
        proximity_users = await session.scalar(
            select(func.count())
            .select_from(User)
            .where(User.proximity_enabled.is_(True))
        ) or 0
        stored_points = await session.scalar(
            select(func.count())
            .select_from(User)
            .where(User.latitude.is_not(None), User.longitude.is_not(None))
        ) or 0
        cooldown_count = await session.scalar(
            select(func.count()).select_from(AlertCooldown)
        ) or 0
        seen_count = await session.scalar(
            select(func.count()).select_from(SeenAlert)
        ) or 0
        level_rows = (
            await session.execute(
                select(User.alert_level, func.count())
                .group_by(User.alert_level)
                .order_by(User.alert_level)
            )
        ).all()
        oblast_rows = (
            await session.execute(
                select(User.oblast, func.count())
                .where(User.oblast.is_not(None))
                .group_by(User.oblast)
                .order_by(func.count().desc(), User.oblast)
                .limit(8)
            )
        ).all()

    now = datetime.now(timezone.utc)
    uptime = _format_age(int((now - _BOT_STARTED_AT).total_seconds()))
    mtproto_state, _ = get_mtproto_health()
    delivery = get_stats()
    levels_text = ", ".join(f"{level}: {count}" for level, count in level_rows) or "немає"
    oblast_text = "\n".join(
        f"• {html.escape(oblast)}: {count}" for oblast, count in oblast_rows
    ) or "• немає даних"
    return (
        "🛠 <b>Адмін-панель AirMonitoring</b>\n\n"
        "🖥 <b>Система</b>\n"
        f"• Бот: працює; uptime процесу {uptime}\n"
        "• База даних: з'єднання успішне\n"
        f"• Період опитування API: {settings.API_POLL_INTERVAL} с\n"
        f"• alerts.in.ua: {'увімкнено' if settings.use_official_api else 'вимкнено'}\n"
        f"• MTProto: {html.escape(mtproto_state)}\n\n"
        "👥 <b>Користувачі</b>\n"
        f"• Усього: {total_users}; активних: {active_users}; неактивних: {inactive_users}\n"
        f"• Рівні: {html.escape(levels_text)}\n"
        f"• Згодились на близькі сповіщення: {proximity_users}; збережені точки: "
        f"{stored_points}\n"
        f"• Кількість за областями (топ-8):\n{oblast_text}\n\n"
        "📨 <b>Доставка з моменту запуску</b>\n"
        f"• Надіслано: {delivery['sent']}; заблокували бота: {delivery['blocked']}; "
        f"помилок: {delivery['failed']}\n"
        f"• Записів cooldown: {cooldown_count}; побачених подій: {seen_count}"
    )


def _source_status_text() -> str:
    now = datetime.now(timezone.utc)
    stale_after = max(60, settings.API_POLL_INTERVAL * 2)
    lines = ["📡 <b>Джерела та працівники</b>"]
    for source, last_success in get_source_health().items():
        if last_success is None:
            status = "ще не отримано"
        else:
            age = max(0, int((now - last_success).total_seconds()))
            status = (
                f"успішна відповідь {_format_age(age)} тому"
                if age <= stale_after
                else f"застаріло: {_format_age(age)} тому"
            )
        lines.append(f"• {html.escape(source)}: {status}")
    mtproto_state, mtproto_last_connected = get_mtproto_health()
    mtproto_status = mtproto_state
    if mtproto_last_connected is not None:
        age = max(0, int((now - as_utc(mtproto_last_connected)).total_seconds()))
        mtproto_status = f"{mtproto_state}, підключався {_format_age(age)} тому"
    lines.append(f"• Telegram-канали (MTProto): {html.escape(mtproto_status)}")
    lines.extend(
        [
            "",
            "Статус HTTP показує лише успішність відповіді, а не свіжість або точність даних.",
            "Бот не надсилає повідомлень про відбій.",
        ]
    )
    return "\n".join(lines)


async def _telegram_user_label(bot: Bot, chat_id: int) -> str:
    try:
        chat = await bot.get_chat(chat_id)
    except TelegramAPIError as exc:
        logger.warning("Could not retrieve Telegram profile for chat %s: %s", chat_id, exc)
        return f"профіль недоступний ({type(exc).__name__})"
    username = getattr(chat, "username", None)
    return f"@{username}" if username else "username не задано"


async def _admin_users_page(
    bot: Bot,
    page: int,
) -> tuple[str, InlineKeyboardMarkup]:
    page = max(0, page)
    offset = page * _ADMIN_USERS_PER_PAGE
    async with db.async_session() as session:
        total = await session.scalar(select(func.count()).select_from(User)) or 0
        result = await session.execute(
            select(User.chat_id, User.oblast, User.alert_level, User.is_active)
            .order_by(User.created_at.desc(), User.chat_id)
            .offset(offset)
            .limit(_ADMIN_USERS_PER_PAGE + 1)
        )
        records = result.all()

    has_next = len(records) > _ADMIN_USERS_PER_PAGE
    records = records[:_ADMIN_USERS_PER_PAGE]
    button_users: list[tuple[int, str]] = []
    lines = [f"👥 <b>Підписники</b> — {total}; сторінка {page + 1}"]
    for chat_id, oblast, level, is_active in records:
        username = await _telegram_user_label(bot, chat_id)
        button_users.append((chat_id, f"{username} · {chat_id}"))
        area = oblast or "область не задана"
        status = "активний" if is_active else "вимкнений"
        lines.append(
            f"• {html.escape(username)} — <code>{chat_id}</code>; "
            f"{html.escape(area)}; рівень {level}; {status}"
        )
    if not records:
        lines.append("Підписників поки немає.")
    return (
        "\n".join(lines),
        get_admin_users_keyboard(page, button_users, has_next),
    )


async def _admin_user_detail(
    bot: Bot,
    chat_id: int,
) -> tuple[str, InlineKeyboardMarkup] | None:
    async with db.async_session() as session:
        user = await session.get(User, chat_id)
        if user is None:
            return None
        cooldowns = await session.scalar(
            select(func.count())
            .select_from(AlertCooldown)
            .where(AlertCooldown.chat_id == chat_id)
        ) or 0
        oblast = user.oblast
        hromada = user.hromada
        level = user.alert_level
        is_active = user.is_active
        proximity_enabled = user.proximity_enabled
        has_point = user.latitude is not None and user.longitude is not None
        location_updated_at = user.location_updated_at
        created_at = user.created_at
    username = await _telegram_user_label(bot, chat_id)
    updated = (
        as_utc(location_updated_at).strftime("%Y-%m-%d %H:%M UTC")
        if location_updated_at is not None
        else "немає"
    )
    created = created_at.strftime("%Y-%m-%d %H:%M UTC")
    text = (
        "👤 <b>Користувач</b>\n\n"
        f"• Telegram: {html.escape(username)}\n"
        f"• ID: <code>{chat_id}</code>\n"
        f"• Статус: {'активний' if is_active else 'вимкнений'}\n"
        f"• Область/громада: {html.escape(oblast or 'не задана')} / "
        f"{html.escape(hromada or 'не задана')}\n"
        f"• Рівень сповіщень: {level}\n"
        f"• Згода на близькі сповіщення: {'так' if proximity_enabled else 'ні'}\n"
        f"• Точку збережено: {'так' if has_point else 'ні'} "
        f"(останнє оновлення: {updated})\n"
        f"• Створено: {created}\n"
        f"• Записів cooldown: {cooldowns}"
    )
    toggle_label = "⏸ Вимкнути підписку" if is_active else "▶️ Увімкнути підписку"
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=toggle_label,
                    callback_data=f"admin:toggle:{chat_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="📨 Написати користувачу",
                    callback_data=f"admin:message:{chat_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🗑 Видалити користувача",
                    callback_data=f"admin:delete:{chat_id}",
                )
            ],
            [InlineKeyboardButton(text="⬅️ До підписників", callback_data="admin:users:0")],
        ]
    )
    return text, keyboard


def _admin_broadcast_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📢 Усім активним",
                    callback_data="admin:broadcast:all",
                )
            ],
            [
                InlineKeyboardButton(
                    text="👤 Одному за ID",
                    callback_data="admin:broadcast:user",
                )
            ],
            [InlineKeyboardButton(text="⬅️ Панель", callback_data="admin:overview")],
        ]
    )


def _admin_cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="❌ Скасувати", callback_data="admin:cancel")]
        ]
    )


def _admin_broadcast_confirm_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Підтвердити розсилку",
                    callback_data="admin:send-confirm",
                ),
                InlineKeyboardButton(text="❌ Скасувати", callback_data="admin:cancel"),
            ]
        ]
    )


def _admin_message_text(content: str) -> str:
    return (
        "📢 <b>Повідомлення від адміністрації AirMonitoring</b>\n\n"
        f"{html.escape(content)}\n\n"
        "<i>Це повідомлення адміністрації, а не сповіщення про загрозу. "
        "Для безпеки користуйтеся офіційним застосунком «Повітряна тривога».</i>"
    )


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
    if not await _require_admin_message(message):
        return
    await message.answer(_source_status_text(), parse_mode="HTML")


@router.message(Command("admin"))
async def cmd_admin(message: Message) -> None:
    if not await _require_admin_message(message):
        return
    await message.answer(
        await _admin_overview_text(),
        parse_mode="HTML",
        reply_markup=get_admin_keyboard(),
    )


@router.callback_query(F.data.startswith("admin:"))
async def handle_admin_callback(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    message = await _admin_callback_message(callback)
    if message is None:
        return

    data = callback.data or ""
    parts = data.split(":")
    action = parts[1] if len(parts) > 1 else ""

    if action == "overview":
        await message.edit_text(
            await _admin_overview_text(),
            parse_mode="HTML",
            reply_markup=get_admin_keyboard(),
        )
    elif action == "sources":
        await message.edit_text(
            _source_status_text(),
            parse_mode="HTML",
            reply_markup=get_admin_keyboard(),
        )
    elif action == "users" and len(parts) == 3 and parts[2].isdecimal():
        text, keyboard = await _admin_users_page(bot, int(parts[2]))
        await message.edit_text(text, parse_mode="HTML", reply_markup=keyboard)
    elif action == "user" and len(parts) == 3 and _ADMIN_ID_PATTERN.fullmatch(parts[2]):
        detail = await _admin_user_detail(bot, int(parts[2]))
        if detail is None:
            await message.edit_text("Користувача не знайдено.", reply_markup=get_admin_keyboard())
        else:
            text, keyboard = detail
            await message.edit_text(text, parse_mode="HTML", reply_markup=keyboard)
    elif action == "lookup":
        await state.set_state(AdminStates.lookup_user_id)
        await message.answer(
            "Надішліть числовий Telegram ID користувача.",
            reply_markup=_admin_cancel_keyboard(),
        )
    elif action == "toggle" and len(parts) == 3 and _ADMIN_ID_PATTERN.fullmatch(parts[2]):
        chat_id = int(parts[2])
        async with db.async_session() as session, session.begin():
            user = await session.get(User, chat_id)
            if user is not None:
                user.is_active = not user.is_active
        detail = await _admin_user_detail(bot, chat_id)
        if detail is None:
            await message.edit_text("Користувача не знайдено.", reply_markup=get_admin_keyboard())
        else:
            text, keyboard = detail
            await message.edit_text(text, parse_mode="HTML", reply_markup=keyboard)
    elif action == "delete" and len(parts) == 3 and _ADMIN_ID_PATTERN.fullmatch(parts[2]):
        chat_id = int(parts[2])
        await message.edit_text(
            f"Видалити користувача <code>{chat_id}</code> та його cooldown-записи? "
            "Цю дію не можна скасувати.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text="✅ Так, видалити",
                            callback_data=f"admin:delete-confirm:{chat_id}",
                        ),
                        InlineKeyboardButton(
                            text="❌ Скасувати",
                            callback_data=f"admin:user:{chat_id}",
                        ),
                    ]
                ]
            ),
        )
    elif action == "delete-confirm" and len(parts) == 3 and _ADMIN_ID_PATTERN.fullmatch(parts[2]):
        chat_id = int(parts[2])
        async with db.async_session() as session, session.begin():
            await session.execute(delete(User).where(User.chat_id == chat_id))
            await session.execute(delete(AlertCooldown).where(AlertCooldown.chat_id == chat_id))
        await message.edit_text(
            f"Користувача <code>{chat_id}</code> і його дані видалено.",
            parse_mode="HTML",
            reply_markup=get_admin_keyboard(),
        )
    elif action == "broadcast":
        if len(parts) == 2:
            await message.edit_text(
                "📨 <b>Повідомлення від адміністрації</b>\n"
                "Кожне повідомлення буде чітко позначене як адміністративне, "
                "а не як сигнал загрози.",
                parse_mode="HTML",
                reply_markup=_admin_broadcast_keyboard(),
            )
        elif parts[2] == "all":
            async with db.async_session() as session:
                count = await session.scalar(
                    select(func.count())
                    .select_from(User)
                    .where(User.is_active.is_(True))
                ) or 0
            await state.update_data(target_type="all", target_chat_id=None)
            await state.set_state(AdminStates.broadcast_text)
            await message.answer(
                f"Введіть текст для {count} активних підписників. "
                "Перед відправкою буде показано попередній перегляд і підтвердження.",
                reply_markup=_admin_cancel_keyboard(),
            )
        elif parts[2] == "user":
            await state.set_state(AdminStates.broadcast_user_id)
            await message.answer(
                "Введіть Telegram ID одержувача.",
                reply_markup=_admin_cancel_keyboard(),
            )
    elif action == "message" and len(parts) == 3 and _ADMIN_ID_PATTERN.fullmatch(parts[2]):
        chat_id = int(parts[2])
        user = await _get_user(chat_id)
        if user is None:
            await callback.answer("Користувача не знайдено.", show_alert=True)
            return
        await state.update_data(target_type="user", target_chat_id=chat_id)
        await state.set_state(AdminStates.broadcast_text)
        await message.answer(
            f"Введіть текст повідомлення для користувача <code>{chat_id}</code>.",
            parse_mode="HTML",
            reply_markup=_admin_cancel_keyboard(),
        )
    elif action == "send-confirm":
        if await state.get_state() != AdminStates.broadcast_confirm.state:
            await callback.answer("Чернетка вже завершена або застаріла.", show_alert=True)
            return
        draft_data = await state.get_data()
        content = draft_data.get("content")
        target_type = draft_data.get("target_type")
        target_chat_id = draft_data.get("target_chat_id")
        if not isinstance(content, str) or target_type not in {"all", "user"}:
            await state.clear()
            await callback.answer("Чернетка некоректна.", show_alert=True)
            return
        if target_type == "all":
            async with db.async_session() as session:
                result = await session.execute(
                    select(User.chat_id).where(User.is_active.is_(True))
                )
                recipients = list(result.scalars())
        elif isinstance(target_chat_id, int):
            user = await _get_user(target_chat_id)
            recipients = [target_chat_id] if user is not None else []
        else:
            recipients = []
        await callback.answer("Розсилку запущено")
        if not recipients:
            await state.clear()
            await message.edit_text(
                "Немає одержувачів для цієї розсилки.",
                reply_markup=get_admin_keyboard(),
            )
            return
        await message.edit_text(
            f"⏳ Надсилаю адміністративне повідомлення {len(recipients)} одержувачам…"
        )
        sent, failed = await send_admin_message(bot, recipients, _admin_message_text(content))
        await state.clear()
        await message.edit_text(
            f"✅ Розсилку завершено.\n• Одержувачів: {len(recipients)}\n"
            f"• Доставлено: {sent}\n• Не доставлено: {failed}",
            reply_markup=get_admin_keyboard(),
        )
        return
    elif action == "cancel":
        await state.clear()
        await message.edit_text(
            await _admin_overview_text(),
            parse_mode="HTML",
            reply_markup=get_admin_keyboard(),
        )
    else:
        await callback.answer("Невідома команда адмін-панелі.", show_alert=True)
        return

    await callback.answer()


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


@router.message(StateFilter(None), F.text & ~F.text.startswith("/"))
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


@router.callback_query(F.data == "request_location")
async def cb_request_location(callback: CallbackQuery) -> None:
    message = await _editable(callback)
    if message is None:
        return
    await message.answer(
        "Натисніть кнопку нижче, щоб поділитися геолокацією. "
        "Для близьких сповіщень точка збережеться лише за вашою окремою згодою.",
        reply_markup=get_main_keyboard(),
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


@router.message(
    Command("cancel"),
    StateFilter(
        AdminStates.lookup_user_id,
        AdminStates.broadcast_user_id,
        AdminStates.broadcast_text,
        AdminStates.broadcast_confirm,
    ),
)
async def admin_cancel_input(message: Message, state: FSMContext) -> None:
    await state.clear()
    if await _require_admin_message(message):
        await message.answer("Дію скасовано.", reply_markup=get_admin_keyboard())


@router.message(AdminStates.lookup_user_id, F.text)
async def admin_lookup_input(message: Message, state: FSMContext, bot: Bot) -> None:
    if not await _require_admin_message(message):
        await state.clear()
        return
    chat_id = _parse_telegram_id(message.text)
    if chat_id is None:
        await message.answer("Надішліть коректний числовий Telegram ID або /cancel.")
        return
    await state.clear()
    detail = await _admin_user_detail(bot, chat_id)
    if detail is None:
        await message.answer(
            "Користувача з таким ID не знайдено.",
            reply_markup=get_admin_keyboard(),
        )
        return
    text, keyboard = detail
    await message.answer(text, parse_mode="HTML", reply_markup=keyboard)


@router.message(AdminStates.broadcast_user_id, F.text)
async def admin_broadcast_user_input(
    message: Message,
    state: FSMContext,
) -> None:
    if not await _require_admin_message(message):
        await state.clear()
        return
    chat_id = _parse_telegram_id(message.text)
    if chat_id is None:
        await message.answer("Надішліть коректний числовий Telegram ID або /cancel.")
        return
    user = await _get_user(chat_id)
    if user is None:
        await message.answer("Користувача з таким ID не знайдено. Введіть інший ID або /cancel.")
        return
    await state.update_data(target_type="user", target_chat_id=chat_id)
    await state.set_state(AdminStates.broadcast_text)
    await message.answer(
        f"Введіть текст повідомлення для користувача <code>{chat_id}</code>.",
        parse_mode="HTML",
        reply_markup=_admin_cancel_keyboard(),
    )


@router.message(AdminStates.broadcast_text, F.text)
async def admin_broadcast_text_input(message: Message, state: FSMContext) -> None:
    if not await _require_admin_message(message):
        await state.clear()
        return
    content = (message.text or "").strip()
    if not content:
        await message.answer("Текст порожній. Введіть повідомлення або /cancel.")
        return
    if len(content) > 3000:
        await message.answer("Максимальна довжина повідомлення — 3000 символів. Скоротіть текст.")
        return

    data = await state.get_data()
    target_type = data.get("target_type")
    chat_id = data.get("target_chat_id")
    if target_type == "all":
        async with db.async_session() as session:
            recipient_count = await session.scalar(
                select(func.count()).select_from(User).where(User.is_active.is_(True))
            ) or 0
        target_label = f"усім активним користувачам ({recipient_count})"
    elif target_type == "user" and isinstance(chat_id, int):
        user = await _get_user(chat_id)
        if user is None:
            await state.clear()
            await message.answer(
                "Одержувача більше не знайдено.",
                reply_markup=get_admin_keyboard(),
            )
            return
        recipient_count = 1
        target_label = f"користувачу {chat_id}"
    else:
        await state.clear()
        await message.answer("Некоректна ціль розсилки.", reply_markup=get_admin_keyboard())
        return

    await state.update_data(content=content)
    await state.set_state(AdminStates.broadcast_confirm)
    await message.answer(
        f"👁 <b>Попередній перегляд</b>\nОдержувач: {target_label}\n"
        f"Кількість: {recipient_count}\n\n{_admin_message_text(content)}\n\n"
        "Підтвердити відправку?",
        parse_mode="HTML",
        reply_markup=_admin_broadcast_confirm_keyboard(),
    )


@router.errors()
async def on_update_error(event: ErrorEvent) -> None:
    logger.exception("Update handling failed", exc_info=event.exception)
    update = event.update
    if isinstance(update, Message):
        await update.answer("⚠️ Сталася помилка. Спробуйте ще раз або /help.")
    elif isinstance(update, CallbackQuery) and isinstance(update.message, Message):
        await update.message.answer("⚠️ Сталася помилка. Спробуйте ще раз або /help.")
