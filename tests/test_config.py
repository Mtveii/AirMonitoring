import pytest
from pydantic import ValidationError

from config import Settings


@pytest.mark.parametrize(
    "values",
    [
        {"API_POLL_INTERVAL": 0},
        {"AGGREGATION_WINDOW_SECONDS": -1},
        {"ALERT_COOLDOWN_SECONDS": -1},
        {"SEEN_ALERT_TTL_DAYS": 0},
        {"ADMIN_USER_IDS": "not-a-number"},
        {"ADMIN_USER_IDS": "9223372036854775808"},
    ],
)
def test_invalid_runtime_intervals_are_rejected(values: dict[str, int]) -> None:
    with pytest.raises(ValidationError):
        Settings(BOT_TOKEN="test-token", DATABASE_URL="sqlite+aiosqlite://", **values)


def test_aggregation_window_has_a_safe_upper_bound() -> None:
    settings = Settings(
        BOT_TOKEN="test-token",
        DATABASE_URL="sqlite+aiosqlite://",
        AGGREGATION_WINDOW_SECONDS=300,
    )

    assert settings.aggregation_window_seconds == 30


def test_admin_user_ids_are_parsed_from_comma_separated_values() -> None:
    settings = Settings(
        BOT_TOKEN="test-token",
        DATABASE_URL="sqlite+aiosqlite://",
        ADMIN_USER_IDS="123, 456",
    )

    assert settings.admin_user_ids == (123, 456)
