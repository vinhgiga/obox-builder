"""Default localized date and time display formats."""

from datetime import date, datetime, time, tzinfo

_MONTHS_SHORT = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


def _format_date(value: date, vietnamese: bool) -> str:
    if vietnamese:
        return f"{value.day:02} Thg{value.month:02}, {value.year}"
    return f"{_MONTHS_SHORT[value.month - 1]} {value.day:02}, {value.year}"


def _format_time(value: time) -> str:
    return f"{value.hour:02}:{value.minute:02}"


def format_temporal_value(
    value: date | datetime | time,
    language: str,
    timezone: tzinfo,
    *,
    use_tz: bool = True,
) -> str:
    """Format temporal values for the supported English and Vietnamese locales."""
    vietnamese = language == "vi"
    if isinstance(value, datetime):
        if use_tz and value.utcoffset() is not None:
            value = value.astimezone(timezone)
        return f"{_format_date(value, vietnamese)} {_format_time(value.time())}"
    if isinstance(value, date):
        return _format_date(value, vietnamese)
    return _format_time(value)
