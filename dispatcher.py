import asyncio
import hashlib
import logging
from collections import defaultdict
from datetime import datetime, timedelta

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from sqlalchemy import delete, select

import database as db
from config import settings
from database import AlertCooldown, SeenAlert, User, as_utc, utcnow
from regions import normalize_oblast

logger = logging.getLogger(__name__)

_send_semaphore = asyncio.Semaphore(5)
_stats = {"sent": 0, "blocked": 0, "failed": 0}


def get_stats() -> dict[str, int]:
    return dict(_stats)


async def is_seen(alert_key: str) -> bool:
    async with db.async_session() as session:
        return await session.get(SeenAlert, alert_key) is not None


async def mark_seen(alert_key: str) -> None:
    async with db.async_session() as session, session.begin():
        if await session.get(SeenAlert, alert_key) is None:
            session.add(SeenAlert(alert_key=alert_key))


async def cleanup_old_state() -> None:
    cutoff = utcnow() - timedelta(days=settings.SEEN_ALERT_TTL_DAYS)
    async with db.async_session() as session, session.begin():
        await session.execute(delete(SeenAlert).where(SeenAlert.first_seen_at < cutoff))
        await session.execute(delete(AlertCooldown).where(AlertCooldown.sent_at < cutoff))


async def _deactivate(chat_id: int) -> None:
    async with db.async_session() as session, session.begin():
        user = await session.get(User, chat_id)
        if user is not None:
            user.is_active = False


async def _send_one(bot: Bot, chat_id: int, text: str) -> bool:
    async with _send_semaphore:
        for attempt in range(3):
            try:
                await bot.send_message(chat_id, text, parse_mode="HTML")
                _stats["sent"] += 1
                return True
            except TelegramRetryAfter as exc:
                if attempt == 2:
                    break
                await asyncio.sleep(exc.retry_after + 1)
            except TelegramForbiddenError:
                await _deactivate(chat_id)
                _stats["blocked"] += 1
                return False
            except TelegramAPIError as exc:
                logger.error("Failed to send to %s: %s", chat_id, exc)
                break
            except Exception:
                logger.exception("Unexpected error sending to %s", chat_id)
                break
    _stats["failed"] += 1
    return False


async def send_alert_to_users(
    bot: Bot,
    target_oblast: str,
    message_text: str,
    min_level: int = 1,
    alert_key: str | None = None,
    fingerprint: str | None = None,
) -> int:
    """Send an alert to active users of an oblast, respecting per-alert cooldowns."""
    oblast = normalize_oblast(target_oblast)
    if oblast is None:
        logger.warning("Unknown oblast in alert: %r", target_oblast)
        return 0

    key = alert_key or f"oblast:{oblast}"
    digest = fingerprint or hashlib.sha256(
        " ".join(message_text.split()).encode("utf-8")
    ).hexdigest()[:24]
    fp_key = f"fp:{digest}"
    async with db.async_session() as session:
        result = await session.execute(
            select(User.chat_id, User.alert_level).where(
                User.oblast == oblast,
                User.alert_level >= min_level,
                User.is_active.is_(True),
            )
        )
        users = result.all()
        if not users:
            return 0

        chat_ids = [row.chat_id for row in users]
        cooldown_rows = await session.execute(
            select(AlertCooldown.chat_id, AlertCooldown.alert_key, AlertCooldown.sent_at).where(
                AlertCooldown.alert_key.in_([key, fp_key]),
                AlertCooldown.chat_id.in_(chat_ids),
            )
        )
        by_key: dict[str, dict[int, datetime]] = defaultdict(dict)
        for row in cooldown_rows.all():
            by_key[row.alert_key][row.chat_id] = as_utc(row.sent_at)

    now = utcnow()

    def recently_sent(mapping: dict[int, datetime], chat_id: int, window: int) -> bool:
        sent_at = mapping.get(chat_id)
        return sent_at is not None and (now - sent_at).total_seconds() < window

    recipients = [
        chat_id
        for chat_id in chat_ids
        if not recently_sent(by_key[key], chat_id, settings.ALERT_COOLDOWN_SECONDS)
        and not recently_sent(by_key[fp_key], chat_id, settings.ALERT_TEXT_DEDUP_SECONDS)
    ]
    if not recipients:
        return 0

    outcomes = await asyncio.gather(
        *(_send_one(bot, chat_id, message_text) for chat_id in recipients)
    )
    delivered = [chat_id for chat_id, ok in zip(recipients, outcomes, strict=True) if ok]
    if delivered:
        await _save_cooldowns(delivered, [key, fp_key])
    logger.info("Alert %s: %s/%s delivered in %s", key, len(delivered), len(recipients), oblast)
    return len(delivered)


async def _save_cooldowns(chat_ids: list[int], keys: list[str]) -> None:
    now = utcnow()
    async with db.async_session() as session, session.begin():
        rows = await session.execute(
            select(AlertCooldown).where(
                AlertCooldown.alert_key.in_(keys),
                AlertCooldown.chat_id.in_(chat_ids),
            )
        )
        existing = {(row.chat_id, row.alert_key): row for row in rows.scalars()}
        for chat_id in chat_ids:
            for key in keys:
                row = existing.get((chat_id, key))
                if row is None:
                    session.add(AlertCooldown(chat_id=chat_id, alert_key=key, sent_at=now))
                else:
                    row.sent_at = now
