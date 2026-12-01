import asyncio
from aiogram import Bot
from sqlalchemy.future import select
from database import async_session, User
from loguru import logger
import time

# Cooldown dictionary to prevent spamming users with identical alerts: {chat_id: timestamp}
_alert_cooldowns = {}
COOLDOWN_SECONDS = 180 # 3 minutes cooldown for similar alerts

async def send_alert_to_users(bot: Bot, target_oblast: str, message_text: str, min_level: int = 1):
    """
    Sends an alert message to all users in the given oblast matching the min_level requirement.
    """
    async with async_session() as session:
        result = await session.execute(
            select(User).where(User.oblast == target_oblast, User.alert_level >= min_level)
        )
        users = result.scalars().all()
        
        current_time = time.time()
        for user in users:
            # Check cooldown per chat
            last_sent = _alert_cooldowns.get(user.chat_id, 0)
            if current_time - last_sent < COOLDOWN_SECONDS:
                continue
                
            try:
                await bot.send_message(user.chat_id, message_text, parse_mode="Markdown")
                _alert_cooldowns[user.chat_id] = current_time
                await asyncio.sleep(0.05) # Rate limiting prevention
            except Exception as e:
                logger.error(f"Failed to send alert to chat_id {user.chat_id}: {e}")
