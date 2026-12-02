import asyncio
import logging
import signal
from collections.abc import Coroutine
from typing import Any

from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand

from bot import BOT_COMMANDS, router
from config import settings
from database import dispose_engine, init_db
from http_client import close_http_session
from logging_config import configure_logging
from sources import ThreatEvent
from worker_api import alerts_api_poller
from worker_mtproto import start_mtproto_worker

logger = logging.getLogger(__name__)


async def _run_concurrently(
    stop_event: asyncio.Event, *coroutines: Coroutine[Any, Any, Any]
) -> None:
    tasks: list[asyncio.Task[Any]] = [asyncio.create_task(coro) for coro in coroutines]
    watcher = asyncio.create_task(stop_event.wait())
    remaining = set(tasks) | {watcher}
    try:
        while remaining:
            done, remaining = await asyncio.wait(remaining, return_when=asyncio.FIRST_COMPLETED)
            if watcher in done:
                logger.info("Shutdown requested")
                break
            for task in done:
                error = task.exception()
                if error is not None:
                    logger.error("Background task failed: %s", task.get_coro(), exc_info=error)
                    break
            else:
                continue
            break
    except asyncio.CancelledError:
        raise
    finally:
        for task in remaining:
            task.cancel()
        for task in tasks:
            if not task.done():
                task.cancel()
        watcher.cancel()
        await asyncio.gather(*tasks, watcher, return_exceptions=True)


async def main() -> None:
    configure_logging()
    if settings.AUTO_CREATE_DB:
        logger.info("Creating tables from metadata (dev mode)")
        await init_db()
    else:
        logger.info("Schema is managed by Alembic")

    bot = Bot(token=settings.BOT_TOKEN)
    dp = Dispatcher()
    dp.include_router(router)
    await bot.set_my_commands([BotCommand(command=c, description=d) for c, d in BOT_COMMANDS])

    event_queue: asyncio.Queue[ThreatEvent] = asyncio.Queue()
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_event.set)

    try:
        logger.info("Starting bot and background workers")
        await _run_concurrently(
            stop_event,
            dp.start_polling(
                bot,
                allowed_updates=dp.resolve_used_update_types(),
                handle_signals=False,
            ),
            alerts_api_poller(bot, event_queue),
            start_mtproto_worker(bot, event_queue),
        )
    finally:
        await close_http_session()
        await dispose_engine()
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Bot stopped")
