import asyncio
import html
import logging
import re
from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime, timezone

from aiogram import Bot

from config import settings
from dispatcher import cleanup_old_state, is_seen, mark_seen, send_alert_to_users
from sources import ThreatEvent, fetch_all

logger = logging.getLogger(__name__)

_TS = re.compile(r"(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})")
_HEADERS = {
    1: "🚨 <b>ТРИВОГА В ОБЛАСТІ</b>",
    2: "🟡 <b>ОПЕРАТИВНИЙ ВЕКТОР ЗАГРОЗИ</b>",
    3: "🔴 <b>ПРЯМА ЗАГРОЗА / БАЛІСТИКА</b>",
}


def group_events(events: Iterable[ThreatEvent]) -> dict[tuple[str, int], list[ThreatEvent]]:
    groups: dict[tuple[str, int], list[ThreatEvent]] = defaultdict(list)
    for event in events:
        groups[(event.oblast, event.level)].append(event)
    return dict(groups)


def episode_bucket(events: list[ThreatEvent]) -> str:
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
        f"📡 Джерела: {html.escape(', '.join(sources))}",
    ]
    if details:
        lines.append("ℹ️ " + html.escape("; ".join(details)))
    lines.extend(["", "⚠️ Перевіряйте офіційний застосунок «Повітряна тривога»."])
    return "\n".join(lines)


async def process_events(bot: Bot, events: list[ThreatEvent]) -> int:
    sent = 0
    for (oblast, level), group in group_events(events).items():
        key = f"group:{oblast}:{level}:{episode_bucket(group)}"
        if await is_seen(key):
            continue
        text = format_message(oblast, level, group)
        sent += await send_alert_to_users(
            bot,
            oblast,
            text,
            min_level=level,
            alert_key=key,
            fingerprint=f"{oblast}|{level}",
        )
        await mark_seen(key)
    return sent


async def alerts_api_poller(bot: Bot, queue: asyncio.Queue[ThreatEvent]) -> None:
    cleanup_every = max(1, 3600 // settings.API_POLL_INTERVAL)
    polls = 0
    last_fetch = 0.0

    while True:
        try:
            events: list[ThreatEvent] = []
            try:
                events.append(
                    await asyncio.wait_for(queue.get(), timeout=settings.API_POLL_INTERVAL)
                )
                while not queue.empty():
                    events.append(queue.get_nowait())
            except TimeoutError:
                pass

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
