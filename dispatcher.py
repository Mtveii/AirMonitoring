import asyncio
import hashlib
import html
import logging
import math
from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime, timedelta

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from sqlalchemy import delete, or_, select

import database as db
from config import settings
from database import AlertCooldown, SeenAlert, User, as_utc, utcnow
from levels import LEVEL_4_RADIUS_METERS, LEVEL_5_RADIUS_METERS
from regions import normalize_oblast
from sources import ThreatEvent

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


async def send_admin_message(bot: Bot, chat_ids: Iterable[int], text: str) -> tuple[int, int]:
    sent = 0
    failed = 0
    for chat_id in chat_ids:
        if await _send_one(bot, chat_id, text):
            sent += 1
        else:
            failed += 1
    return sent, failed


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
    async with db.async_session() as session:
        result = await session.execute(
            select(User.chat_id).where(
                User.oblast == oblast,
                User.alert_level <= min_level,
                User.is_active.is_(True),
            )
        )
        messages = {row.chat_id: message_text for row in result.all()}
    return await _deliver_messages(bot, messages, key, digest, oblast)


async def send_proximity_alert_to_users(bot: Bot, event: ThreatEvent) -> int:
    latitude = event.latitude
    longitude = event.longitude
    accuracy = event.location_accuracy_meters
    if (
        latitude is None
        or longitude is None
        or accuracy is None
        or not all(math.isfinite(value) for value in (latitude, longitude, accuracy))
        or not -90 <= latitude <= 90
        or not -180 <= longitude <= 180
        or not 0 <= accuracy <= 100
    ):
        return 0

    now = utcnow()
    async with db.async_session() as session:
        result = await session.execute(
            select(
                User.chat_id,
                User.alert_level,
                User.latitude,
                User.longitude,
                User.location_accuracy_meters,
            ).where(
                User.is_active.is_(True),
                User.proximity_enabled.is_(True),
                User.latitude.is_not(None),
                User.longitude.is_not(None),
                User.location_accuracy_meters.is_not(None),
                or_(User.location_live_until.is_(None), User.location_live_until > now),
            )
        )
        users = result.all()

    digest_input = f"{event.source}|{event.episode}"
    digest = hashlib.sha256(digest_input.encode("utf-8")).hexdigest()[:24]
    messages_by_level: dict[int, dict[int, str]] = defaultdict(dict)
    for user in users:
        user_latitude = user.latitude
        user_longitude = user.longitude
        user_accuracy = user.location_accuracy_meters
        if (
            user_latitude is None
            or user_longitude is None
            or user_accuracy is None
            or not math.isfinite(user_latitude)
            or not math.isfinite(user_longitude)
            or not math.isfinite(user_accuracy)
            or user_accuracy < 0
        ):
            continue

        distance = _distance_meters(latitude, longitude, user_latitude, user_longitude)
        conservative_distance = distance + accuracy + user_accuracy
        if conservative_distance <= LEVEL_5_RADIUS_METERS:
            proximity_level = 5
        elif conservative_distance <= LEVEL_4_RADIUS_METERS:
            proximity_level = 4
        else:
            continue
        if user.alert_level > proximity_level:
            continue

        distance_text = f"{round(distance)} м"
        uncertainty_text = f"Похибка вашої точки: до {round(user_accuracy)} м."
        messages_by_level[proximity_level][user.chat_id] = (
            f"{'🔴' if proximity_level == 5 else '🟠'} "
            f"<b>Рівень {proximity_level}: загроза поблизу</b>\n\n"
            f"📍 Регіон: <b>{html.escape(event.oblast)}</b>\n"
            f"📏 Відстань до точки події: близько {distance_text}.\n"
            f"Похибка координат події: до {round(accuracy)} м. {uncertainty_text}\n"
            f"📡 Джерело: {html.escape(event.source_label)}\n"
            f"ℹ️ {html.escape(event.details)}\n\n"
            "Це додаткове сповіщення; можливі затримки та помилки. "
            "Перевіряйте офіційний застосунок «Повітряна тривога»."
        )
    delivered = 0
    for level, messages in messages_by_level.items():
        delivered += await _deliver_messages(
            bot,
            messages,
            f"proximity:{digest}:{level}",
            f"{digest}:{level}",
            "proximity",
        )
    return delivered


def _distance_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    earth_radius_meters = 6_371_008.8
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)
    haversine = (
        math.sin(delta_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2) ** 2
    )
    return earth_radius_meters * 2 * math.atan2(
        math.sqrt(haversine), math.sqrt(1 - haversine)
    )


async def _deliver_messages(
    bot: Bot,
    messages: dict[int, str],
    alert_key: str,
    fingerprint: str,
    target: str,
) -> int:
    if not messages:
        return 0
    fp_key = f"fp:{fingerprint}"
    chat_ids = list(messages)
    async with db.async_session() as session:
        cooldown_rows = await session.execute(
            select(AlertCooldown.chat_id, AlertCooldown.alert_key, AlertCooldown.sent_at).where(
                AlertCooldown.alert_key.in_([alert_key, fp_key]),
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
        if not recently_sent(by_key[alert_key], chat_id, settings.ALERT_COOLDOWN_SECONDS)
        and not recently_sent(by_key[fp_key], chat_id, settings.ALERT_TEXT_DEDUP_SECONDS)
    ]
    if not recipients:
        return 0

    outcomes = await asyncio.gather(
        *(_send_one(bot, chat_id, messages[chat_id]) for chat_id in recipients)
    )
    delivered = [chat_id for chat_id, ok in zip(recipients, outcomes, strict=True) if ok]
    if delivered:
        await _save_cooldowns(delivered, [alert_key, fp_key])
    logger.info(
        "Alert %s: %s/%s delivered to %s",
        alert_key,
        len(delivered),
        len(recipients),
        target,
    )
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
