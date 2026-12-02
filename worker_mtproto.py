import asyncio
import logging
import re
from datetime import datetime, timezone

from aiogram import Bot

from config import settings
from sources import ThreatEvent

logger = logging.getLogger(__name__)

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
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    is_critical = bool(_CRITICAL.search(text))
    await queue.put(
        ThreatEvent(
            source=f"@{username}",
            oblast=oblast,
            level=3 if is_critical else 2,
            title="Пряма загроза" if is_critical else "Оперативний вектор",
            details=text[:180],
            episode=f"tg:{username}:{message_id}:{stamp}",
        )
    )


async def start_mtproto_worker(bot: Bot, queue: asyncio.Queue[ThreatEvent]) -> None:
    if not settings.mtproto_enabled:
        logger.warning("MTProto API_ID/API_HASH not configured; worker disabled")
        return
    try:
        from telethon import TelegramClient, events
    except ImportError:
        logger.error("telethon is not installed; MTProto worker disabled")
        return

    client = TelegramClient("air_monitoring_session", settings.API_ID, settings.API_HASH)

    @client.on(events.NewMessage(chats=settings.monitored_channels))
    async def on_new_message(event: object) -> None:
        try:
            await handle_message(event, queue)
        except Exception:
            logger.exception("Failed to process MTProto message")

    try:
        if settings.MTPROTO_PHONE:
            await client.start(phone=settings.MTPROTO_PHONE)
        else:
            await client.start(bot_token=bot.token)
        logger.info("MTProto worker started (channels: %s)", settings.monitored_channels)
        await client.run_until_disconnected()
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("MTProto worker error")
    finally:
        await client.disconnect()
