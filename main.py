import asyncio
import sys
from aiogram import Bot, Dispatcher
from config import settings
from database import init_db
from bot import router
from worker_api import alerts_api_poller
from worker_mtproto import start_mtproto_worker
from loguru import logger

async def main():
    logger.info("Initializing Database...")
    await init_db()
    
    logger.info("Starting Telegram Bot...")
    bot = Bot(token=settings.BOT_TOKEN)
    dp = Dispatcher()
    dp.include_router(router)
    
    # Run background workers and bot polling concurrently
    await asyncio.gather(
        dp.start_polling(bot),
        alerts_api_poller(bot),
        start_mtproto_worker(bot)
    )

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Bot stopped by user.")
