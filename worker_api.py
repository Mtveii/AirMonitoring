import asyncio
import aiohttp
from aiogram import Bot
from config import settings
from dispatcher import send_alert_to_users
from loguru import logger

async def alerts_api_poller(bot: Bot):
    url = f"https://api.alerts.in.ua/v1/alerts/active.json?token={settings.ALERTS_API_TOKEN}"
    headers = {"Authorization": f"Bearer {settings.ALERTS_API_TOKEN}"}
    
    seen_alerts = set()
    
    while True:
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url, headers=headers, timeout=10) as response:
                    if response.status == 200:
                        data = await response.json()
                        alerts = data.get("alerts", [])
                        
                        current_active_ids = set()
                        for alert in alerts:
                            alert_id = alert.get("id")
                            location_title = alert.get("location_title")
                            alert_type = alert.get("alert_type")
                            notes = alert.get("notes", "")
                            
                            current_active_ids.add(alert_id)
                            
                            if alert_id not in seen_alerts and alert_type == "air_raid":
                                text = (
                                    f"🚨 **ОФІЦІЙНА ТРИВОГА**\n\n"
                                    f"📍 Регіон: **{location_title}**\n"
                                    f"ℹ️ {notes or 'Повітряна тривога в області!'}\n\n"
                                    f"⚠️ Будьте в укриттях!"
                                )
                                await send_alert_to_users(bot, location_title, text, min_level=1)
                        
                        seen_alerts = current_active_ids
                    else:
                        logger.warning(f"alerts.in.ua returned status {response.status}")
        except Exception as e:
            logger.error(f"Error in alerts_api_poller: {e}")
            
        await asyncio.sleep(45) # Poll every 45 seconds
