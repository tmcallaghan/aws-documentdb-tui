from datetime import datetime, timedelta, timezone

from src.utils import format_datetime, format_gb, format_number, truncate


def test_truncate_short_string():
    assert truncate("hello", 10) == "hello"


def test_truncate_exact_length():
    assert truncate("hello", 5) == "hello"


def test_truncate_long_string():
    assert truncate("hello world", 8) == "hello..."


def test_truncate_very_small_maxlen():
    assert truncate("hello", 2) == "he"


def test_truncate_maxlen_three():
    assert truncate("hello", 3) == "hel"


def test_format_number():
    assert format_number(None) == "—"
    assert format_number(1234.56) == "1,234.6"
    assert format_number(1234.56, 0) == "1,235"


def test_format_gb():
    assert format_gb(None) == "—"
    assert format_gb(7022.4 * 1024 ** 3) == "7,022.4"


def test_format_datetime_converts_to_utc():
    assert format_datetime(None) == "—"
    est = timezone(timedelta(hours=-5))
    assert format_datetime(datetime(2026, 7, 10, 10, 13, 3, 475000, tzinfo=est)) == (
        "2026-07-10 15:13:03 UTC"
    )
