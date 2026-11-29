from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

import pytest
from obox.web.dates import format_temporal_value


@pytest.mark.parametrize(
    ("value", "language", "expected"),
    [
        (date(2022, 3, 16), "en", "Mar 16, 2022"),
        (datetime(2022, 3, 16, 22, 26, 52, tzinfo=UTC), "en", "Mar 16, 2022 17:26"),
        (time(0, 0), "en", "00:00"),
        (time(12, 0), "en", "12:00"),
        (time(13, 5, 30), "en", "13:05"),
        (date(2022, 3, 16), "vi", "16 Thg03, 2022"),
        (
            datetime(2022, 3, 16, 22, 26, 52, tzinfo=UTC),
            "vi",
            "16 Thg03, 2022 17:26",
        ),
        (time(13, 5), "vi", "13:05"),
    ],
)
def test_format_temporal_value_defaults(
    value: date | datetime | time, language: str, expected: str
) -> None:
    assert format_temporal_value(value, language, ZoneInfo("America/Chicago")) == expected


def test_format_temporal_value_preserves_datetime_when_timezone_support_is_disabled() -> None:
    value = datetime(2022, 3, 16, 22, 26, tzinfo=UTC)

    assert (
        format_temporal_value(value, "en", ZoneInfo("America/Chicago"), use_tz=False)
        == "Mar 16, 2022 22:26"
    )
