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
