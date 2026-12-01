import asyncio
import re
from aiogram import Bot
from telethon import TelegramClient, events
from config import settings
from dispatcher import send_alert_to_users
from loguru import logger

# Channels to monitor (e.g. official Air Force or reliable monitoring channels)
MONITORED_CHANNELS = ["kpszsu"] # Add usernames or channel IDs

async def start_mtproto_worker(bot: Bot):
    if not settings.API_ID or settings.API_ID == 123456 or not settings.API_HASH or settings.API_HASH == "YOUR_API_HASH":
        logger.warning("MTProto API_ID or API_HASH not configured. MTProto worker disabled.")
        return

    client = TelegramClient("air_monitoring_session", settings.API_ID, settings.API_HASH)
    
    @client.on(events.NewMessage(chats=MONITORED_CHANNELS))
    async def handle_new_message(event):
        text = event.message.message
        if not text:
            return
            
        text_lower = text.lower()
        
        # Basic keyword filtering for threats
        is_threat = any(keyword in text_lower for keyword in ["курс", "напрямк", "шахед", "бпла", "ракета", "балістик", "сках", "каб"])
        if not is_threat:
            return
            
        logger.info(f"Captured operational message: {text[:100]}...")
        
        # Simple heuristic to guess oblast or direction mentioned in text
        oblasts_list = [
            "миколаївськ", "одеськ", "херсонськ", "запорізьк", "дніпропетровськ", 
            "харківськ", "сумськ", "полтавськ", "черкаськ", "кіровоградськ", 
            "київськ", "вінницьк", "чернігівськ", "житомирськ", "рівненськ", 
            "волинськ", "львівськ", "тернопільськ", "івано-франківськ", "чернівецьк", 
            "закарпатськ", "хмельницьк"
        ]
        
        matched_oblast = None
        for obl in oblasts_list:
            if obl in text_lower:
                # Capitalize and format properly
                matched_oblast = obl.capitalize() + " область"
                break
                
        if matched_oblast:
            # Determine alert level based on keywords
            min_level = 3 if any(kw in text_lower for kw in ["балістик", "швидкісна", "в укриття", "прямо в"]) else 2
            
            alert_prefix = "🔴 **ПРЯМА ЗАГРОЗА / БАЛІСТИКА**" if min_level == 3 else "🟡 **ОПЕРАТИВНИЙ ВЕКТОР ЗАГРОЗИ**"
            
            alert_text = (
                f"{alert_prefix}\n\n"
                f"💬 **Повідомлення моніторингу:**\n{text}\n\n"
                f"⚠️ Зверніть увагу на сигнал тривоги!"
            )
            
            await send_alert_to_users(bot, matched_oblast, alert_text, min_level=min_level)

    try:
        await client.start()
        logger.info("MTProto Userbot started successfully.")
        await client.run_until_disconnected()
    except Exception as e:
        logger.error(f"MTProto worker error: {e}")
