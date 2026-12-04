import asyncio
import hashlib
import html
import logging
import re
from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime, timezone

from aiogram import Bot

from config import settings
from dispatcher import cleanup_old_state, send_alert_to_users, send_proximity_alert_to_users
from sources import ThreatEvent, fetch_all

logger = logging.getLogger(__name__)

_TS = re.compile(r"(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})")
_HEADERS = {
    1: "ℹ️ <b>НЕПІДТВЕРДЖЕНЕ ПОВІДОМЛЕННЯ</b>",
    2: "🟡 <b>ТРИВОГА В ОБЛАСТІ ЗА ДАНИМИ ДЖЕРЕЛ</b>",
    3: "⚠️ <b>ТЕРМІНОВЕ ПОВІДОМЛЕННЯ — НЕ ПІДТВЕРДЖЕНО</b>",
}


def group_events(events: Iterable[ThreatEvent]) -> dict[tuple[str, int], list[ThreatEvent]]:
    groups: dict[tuple[str, int], list[ThreatEvent]] = defaultdict(list)
    for event in events:
        groups[(event.oblast, event.level)].append(event)
    return dict(groups)


def episode_bucket(events: list[ThreatEvent]) -> str:
    if events and all(event.episode.startswith("tg:") for event in events):
        episodes = "\n".join(sorted(event.episode for event in events))
        digest = hashlib.sha256(episodes.encode("utf-8")).hexdigest()[:24]
        return f"tg:{digest}"

    stamps: list[tuple[int, int, int, int, int]] = []
    for event in events:
        match = _TS.search(event.episode)
        if match:
            year, month, day, hour, minute = (int(part) for part in match.groups())
            stamps.append((year, month, day, hour, minute))
    if not stamps:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M")
    year, month, day, hour, minute = min(stamps)
    return f"{year:04d}-{month:02d}-{day:02d}T{hour:02d}:{minute // 5 * 5:02d}"


def format_message(oblast: str, level: int, events: list[ThreatEvent]) -> str:
    sources = sorted({event.source_label for event in events})
    details = sorted({event.details for event in events})[:3]
    lines = [
        _HEADERS[level],
        "",
        f"📍 Регіон: <b>{html.escape(oblast)}</b>",
        f"🕒 Повідомлення сформовано: {datetime.now(timezone.utc):%Y-%m-%d %H:%M UTC}",
        f"📡 Джерела: {html.escape(', '.join(sources))}",
    ]
    if details:
        lines.append("ℹ️ " + html.escape("; ".join(details)))
    lines.extend(
        [
            "",
            "⚠️ Це додаткове повідомлення з відкритих джерел; можливі затримки та помилки.",
            "Бот не надсилає повідомлень про відбій.",
            "Перевіряйте офіційний застосунок «Повітряна тривога».",
        ]
    )
    return "\n".join(lines)


async def process_events(bot: Bot, events: list[ThreatEvent]) -> int:
    sent = 0
    for (oblast, level), group in group_events(events).items():
        if level not in _HEADERS:
            logger.warning("Unsupported alert level %s for %s; skipping", level, oblast)
            continue
        key = f"group:{oblast}:{level}:{episode_bucket(group)}"
        text = format_message(oblast, level, group)
        delivered = await send_alert_to_users(
            bot,
            oblast,
            text,
            min_level=level,
            alert_key=key,
            fingerprint=f"{oblast}|{level}|{episode_bucket(group)}",
        )
        sent += delivered
    for event in events:
        sent += await send_proximity_alert_to_users(bot, event)
    return sent


async def collect_queued_events(
    queue: asyncio.Queue[ThreatEvent],
    first_timeout: float,
    aggregation_window: float,
) -> list[ThreatEvent]:
    try:
        first = await asyncio.wait_for(queue.get(), timeout=first_timeout)
    except TimeoutError:
        return []

    events = [first]
    deadline = asyncio.get_running_loop().time() + max(0, aggregation_window)
    while True:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return events
        try:
            events.append(await asyncio.wait_for(queue.get(), timeout=remaining))
        except TimeoutError:
            return events


async def alerts_api_poller(bot: Bot, queue: asyncio.Queue[ThreatEvent]) -> None:
    cleanup_every = max(1, 3600 // settings.API_POLL_INTERVAL)
    aggregation_window = settings.aggregation_window_seconds
    if aggregation_window != settings.AGGREGATION_WINDOW_SECONDS:
        logger.warning(
            "AGGREGATION_WINDOW_SECONDS=%s exceeds the 30-second limit; capping it",
            settings.AGGREGATION_WINDOW_SECONDS,
        )
    polls = 0
    last_fetch = 0.0

    while True:
        try:
            events = await collect_queued_events(
                queue,
                first_timeout=settings.API_POLL_INTERVAL,
                aggregation_window=aggregation_window,
            )

            now = asyncio.get_running_loop().time()
            if now - last_fetch >= settings.API_POLL_INTERVAL or not events:
                events.extend(await fetch_all())
                last_fetch = now

            await process_events(bot, events)
            polls += 1
            if polls >= cleanup_every:
                await cleanup_old_state()
                polls = 0
        except Exception:
            logger.exception("Error in alerts_api_poller")
