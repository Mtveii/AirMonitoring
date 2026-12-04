import asyncio
import logging
import re
from datetime import datetime, timezone

from aiogram import Bot

from config import settings
from sources import ThreatEvent

logger = logging.getLogger(__name__)

_mtproto_state = "ще не запущено"
_mtproto_last_connected: datetime | None = None


def get_mtproto_health() -> tuple[str, datetime | None]:
    if not settings.mtproto_enabled:
        return "вимкнено", None
    return _mtproto_state, _mtproto_last_connected


_THREAT = re.compile(
    r"\b(курс\w*|напрямк\w*|шахед\w*|бпла|ракет\w*|балістик\w*|керован\w*|крилат\w*)\b",
    re.IGNORECASE,
)
_CRITICAL = re.compile(
    r"\b(балістик\w*|швидкісн\w*|прямо\s+в|в\s+укриття|у\s+укриття)\b",
    re.IGNORECASE,
)


async def handle_message(event: object, queue: asyncio.Queue[ThreatEvent]) -> None:
    message = getattr(event, "message", None)
    text = getattr(message, "message", None)
    if not text or not _THREAT.search(text):
        return

    from regions import find_oblast_in_text

    oblast = find_oblast_in_text(text)
    if oblast is None:
        return

    chat = getattr(event, "chat", None)
    username = getattr(chat, "username", None) or str(getattr(event, "chat_id", "tg"))
    message_id = getattr(message, "id", None)
    media = getattr(message, "media", None)
    geo = getattr(message, "geo", None) or getattr(media, "geo", None)
    latitude = getattr(geo, "lat", None)
    longitude = getattr(geo, "long", None)
    accuracy = getattr(geo, "accuracy_radius", None)

    is_critical = bool(_CRITICAL.search(text))
    await queue.put(
        ThreatEvent(
            source=f"@{username}",
            oblast=oblast,
            level=3 if is_critical else 1,
            title=(
                "Термінове повідомлення каналу, не підтверджене"
                if is_critical
                else "Непідтверджене повідомлення каналу"
            ),
            details=text[:180],
            episode=f"tg:{username}:{message_id}",
            latitude=latitude,
            longitude=longitude,
            location_accuracy_meters=accuracy,
        )
    )


async def start_mtproto_worker(bot: Bot, queue: asyncio.Queue[ThreatEvent]) -> None:
    global _mtproto_state, _mtproto_last_connected

    if not settings.mtproto_enabled:
        _mtproto_state = "вимкнено"
        logger.warning("MTProto API_ID/API_HASH not configured; worker disabled")
        return
    try:
        from telethon import TelegramClient, events
    except ImportError:
        _mtproto_state = "помилка: telethon не встановлено"
        logger.error("telethon is not installed; MTProto worker disabled")
        return

    client = TelegramClient("air_monitoring_session", settings.API_ID, settings.API_HASH)
    _mtproto_state = "підключення"

    @client.on(events.NewMessage(chats=settings.monitored_channels))
    async def on_new_message(event: object) -> None:
        try:
            await handle_message(event, queue)
        except Exception:
            logger.exception("Failed to process MTProto message")

    @client.on(events.MessageEdited(chats=settings.monitored_channels))
    async def on_edited_message(event: object) -> None:
        try:
            await handle_message(event, queue)
        except Exception:
            logger.exception("Failed to process edited MTProto message")

    retry_delay = 1
    try:
        while True:
            try:
                _mtproto_state = "підключення"
                if settings.MTPROTO_PHONE:
                    await client.start(phone=settings.MTPROTO_PHONE)
                else:
                    await client.start(bot_token=bot.token)
                _mtproto_state = "підключено"
                _mtproto_last_connected = datetime.now(timezone.utc)
                logger.info("MTProto worker started (channels: %s)", settings.monitored_channels)
                await client.run_until_disconnected()
                _mtproto_state = "перепідключення"
                logger.warning("MTProto worker disconnected; reconnecting")
            except asyncio.CancelledError:
                raise
            except Exception:
                _mtproto_state = "перепідключення"
                logger.exception("MTProto worker error; retrying in %s seconds", retry_delay)
            await asyncio.sleep(retry_delay)
            retry_delay = min(retry_delay * 2, 60)
    finally:
        _mtproto_state = "зупинено"
        await client.disconnect()
