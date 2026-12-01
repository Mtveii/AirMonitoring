import asyncio
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncAttrs
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy import String, Integer, BigInteger, Float, DateTime, func
from config import settings

engine = create_async_engine(settings.DATABASE_URL, echo=False, future=True)
async_session = async_sessionmaker(engine, expire_on_commit=False)

class Base(AsyncAttrs, DeclarativeBase):
    pass

class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True) # Telegram User ID
    chat_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    oblast: Mapped[str] = mapped_column(String(100), nullable=True)
    hromada: Mapped[str] = mapped_column(String(150), nullable=True, index=True)
    alert_level: Mapped[int] = mapped_column(Integer, default=1) # 1: Oblast wide, 2: Directional, 3: Direct threat
    created_at: Mapped[DateTime] = mapped_column(DateTime(timezone=True), server_default=func.now())

async def init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
