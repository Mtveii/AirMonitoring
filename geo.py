import aiohttp
from loguru import logger

async def reverse_geocode(lat: float, lon: float) -> tuple[str | None, str | None]:
    """
    Reverse geocodes lat/lon to (oblast, hromada/city) using Nominatim API.
    Returns None if lookup fails.
    """
    url = f"https://nominatim.openstreetmap.org/reverse?format=json&lat={lat}&lon={lon}&zoom=10&addressdetails=1"
    headers = {"User-Agent": "AirMonitoringTrackerBot/1.0"}
    
    async with aiohttp.ClientSession() as session:
        try:
            async with session.get(url, headers=headers, timeout=5) as response:
                if response.status == 200:
                    data = await response.json()
                    address = data.get("address", {})
                    
                    # Extract oblast and state/city/town/village/county
                    oblast = address.get("state") or address.get("region")
                    hromada = address.get("city") or address.get("town") or address.get("village") or address.get("county")
                    
                    # Clean up oblast name for matching with alerts.in.ua
                    if oblast:
                        oblast = oblast.replace("область", "").strip() + " область"
                        
                    return oblast, hromada
                else:
                    logger.error(f"Nominatim error status: {response.status}")
        except Exception as e:
            logger.error(f"Reverse geocode exception: {e}")
            
    return None, None
