"""Initial schema

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-02

"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "0001_initial"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("chat_id", sa.BigInteger(), nullable=False),
        sa.Column("oblast", sa.String(length=100), nullable=True),
        sa.Column("hromada", sa.String(length=150), nullable=True),
        sa.Column("alert_level", sa.Integer(), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("chat_id"),
    )
    op.create_index(
        "ix_users_targeting", "users", ["oblast", "alert_level", "is_active"], unique=False
    )
    op.create_table(
        "seen_alerts",
        sa.Column("alert_key", sa.String(length=200), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("alert_key"),
    )
    op.create_table(
        "alert_cooldowns",
        sa.Column("chat_id", sa.BigInteger(), nullable=False),
        sa.Column("alert_key", sa.String(length=200), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("chat_id", "alert_key"),
    )


def downgrade() -> None:
    op.drop_table("alert_cooldowns")
    op.drop_table("seen_alerts")
    op.drop_index("ix_users_targeting", table_name="users")
    op.drop_table("users")
