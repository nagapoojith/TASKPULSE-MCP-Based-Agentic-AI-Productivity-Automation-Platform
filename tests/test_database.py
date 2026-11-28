import pytest

from database.time_utils import IST, convert_to_ist


def test_convert_to_ist_naive_string():
    dt = convert_to_ist("2026-11-28 18:00")
    assert dt.tzinfo == IST
    assert dt.year == 2026 and dt.month == 11 and dt.day == 28
    assert dt.hour == 18 and dt.minute == 0


def test_convert_to_ist_from_utc_z():
    dt = convert_to_ist("2026-11-28T12:30:00Z")
    assert dt.tzinfo == IST
    assert dt.hour == 18 and dt.minute == 0


def test_convert_to_ist_with_ist_suffix():
    dt = convert_to_ist("2026-11-28 09:15 IST")
    assert dt.tzinfo == IST
    assert dt.hour == 9 and dt.minute == 15


def test_convert_to_ist_rejects_invalid():
    with pytest.raises(ValueError, match="YYYY-MM-DD HH:MM"):
        convert_to_ist("tomorrow evening")
    with pytest.raises(ValueError, match="YYYY-MM-DD HH:MM"):
        convert_to_ist("   ")
