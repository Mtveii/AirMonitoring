"""Add opt-in user location for proximity alerts

Revision ID: 0002_user_proximity
Revises: 0001_initial
Create Date: 2026-12-03

"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "0002_user_proximity"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("proximity_enabled", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column("users", sa.Column("latitude", sa.Float(), nullable=True))
    op.add_column("users", sa.Column("longitude", sa.Float(), nullable=True))
    op.add_column("users", sa.Column("location_accuracy_meters", sa.Float(), nullable=True))
    op.add_column(
        "users",
        sa.Column("location_updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column("location_live_until", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_users_proximity",
        "users",
        ["is_active", "proximity_enabled", "alert_level"],
        unique=False,
    )
    op.create_check_constraint(
        "ck_users_location_pair",
        "users",
        "(latitude IS NULL) = (longitude IS NULL)",
    )
    op.create_check_constraint(
        "ck_users_latitude_range",
        "users",
        "latitude IS NULL OR latitude BETWEEN -90 AND 90",
    )
    op.create_check_constraint(
        "ck_users_longitude_range",
        "users",
        "longitude IS NULL OR longitude BETWEEN -180 AND 180",
    )
    op.create_check_constraint(
        "ck_users_location_accuracy_nonnegative",
        "users",
        "location_accuracy_meters IS NULL OR location_accuracy_meters >= 0",
    )
    op.create_check_constraint(
        "ck_users_location_metadata_requires_point",
        "users",
        "latitude IS NOT NULL OR (location_accuracy_meters IS NULL "
        "AND location_updated_at IS NULL AND location_live_until IS NULL)",
    )
    op.create_check_constraint(
        "ck_users_location_requires_consent",
        "users",
        "proximity_enabled OR latitude IS NULL",
    )


def downgrade() -> None:
    op.drop_constraint("ck_users_location_requires_consent", "users", type_="check")
    op.drop_constraint("ck_users_location_metadata_requires_point", "users", type_="check")
    op.drop_constraint("ck_users_location_accuracy_nonnegative", "users", type_="check")
    op.drop_constraint("ck_users_longitude_range", "users", type_="check")
    op.drop_constraint("ck_users_latitude_range", "users", type_="check")
    op.drop_constraint("ck_users_location_pair", "users", type_="check")
    op.drop_index("ix_users_proximity", table_name="users")
    op.drop_column("users", "location_live_until")
    op.drop_column("users", "location_updated_at")
    op.drop_column("users", "location_accuracy_meters")
    op.drop_column("users", "longitude")
    op.drop_column("users", "latitude")
    op.drop_column("users", "proximity_enabled")
