from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    false,
    func,
    true,
)
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from config import settings

engine = create_async_engine(settings.DATABASE_URL, echo=False, pool_pre_ping=True)
async_session = async_sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    oblast: Mapped[str | None] = mapped_column(String(100))
    hromada: Mapped[str | None] = mapped_column(String(150))
    alert_level: Mapped[int] = mapped_column(Integer, default=1)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    proximity_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)
    location_accuracy_meters: Mapped[float | None] = mapped_column(Float)
    location_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    location_live_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("ix_users_targeting", "oblast", "alert_level", "is_active"),
        Index("ix_users_proximity", "is_active", "proximity_enabled", "alert_level"),
        CheckConstraint(
            "(latitude IS NULL) = (longitude IS NULL)",
            name="ck_users_location_pair",
        ),
        CheckConstraint(
            "latitude IS NULL OR latitude BETWEEN -90 AND 90",
            name="ck_users_latitude_range",
        ),
        CheckConstraint(
            "longitude IS NULL OR longitude BETWEEN -180 AND 180",
            name="ck_users_longitude_range",
        ),
        CheckConstraint(
            "location_accuracy_meters IS NULL OR location_accuracy_meters >= 0",
            name="ck_users_location_accuracy_nonnegative",
        ),
        CheckConstraint(
            "latitude IS NOT NULL OR (location_accuracy_meters IS NULL "
            "AND location_updated_at IS NULL AND location_live_until IS NULL)",
            name="ck_users_location_metadata_requires_point",
        ),
        CheckConstraint(
            "proximity_enabled OR latitude IS NULL",
            name="ck_users_location_requires_consent",
        ),
    )


class SeenAlert(Base):
    __tablename__ = "seen_alerts"

    alert_key: Mapped[str] = mapped_column(String(200), primary_key=True)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class AlertCooldown(Base):
    __tablename__ = "alert_cooldowns"

    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    alert_key: Mapped[str] = mapped_column(String(200), primary_key=True)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


async def init_db() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def dispose_engine() -> None:
    await engine.dispose()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
