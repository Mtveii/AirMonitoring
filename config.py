import os
from pydantic_settings import BaseSettings
from dotenv import load_dotenv

load_dotenv()

class Settings(BaseSettings):
    BOT_TOKEN: str = os.getenv("BOT_TOKEN", "YOUR_BOT_TOKEN")
    API_ID: int = int(os.getenv("API_ID", "123456"))
    API_HASH: str = os.getenv("API_HASH", "YOUR_API_HASH")
    DATABASE_URL: str = os.getenv("DATABASE_URL", "postgresql+asyncpg://postgres:postgres@localhost:5432/air_monitoring")
    ALERTS_API_TOKEN: str = os.getenv("ALERTS_API_TOKEN", "YOUR_ALERTS_API_TOKEN")
    
    class Config:
        env_file = ".env"
        extra = "ignore"

settings = Settings()
