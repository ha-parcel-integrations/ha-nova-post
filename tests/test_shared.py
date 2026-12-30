"""Tests for the helpers the hub and the accounts share."""

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from custom_components.nova_post.const import ParcelStatus
from custom_components.nova_post.shared import (
    MID_INTERVAL_MINUTES,
    _hottest_tier_minutes,
    planned_window,
)

KYIV = ZoneInfo("Europe/Kyiv")


def test_planned_window_reads_dates_and_datetimes():
    assert planned_window(date(2026, 12, 31), None, zone=KYIV) == (
        "2026-12-31T00:00:00+02:00",
        "2026-12-31T23:59:59+02:00",
    )
    naive = datetime(2026, 12, 31, 14, 0)
    assert planned_window(naive, None, zone=KYIV) == (
        "2026-12-31T14:00:00+02:00",
        "2026-12-31T23:59:59+02:00",
    )
    assert planned_window("2026-12-31", None, zone=KYIV)[0] == (
        "2026-12-31T00:00:00+02:00"
    )


def test_planned_window_drops_unreadable_values():
    assert planned_window("soon", 5, zone=KYIV) == (None, None)
    assert planned_window("2026-13-45", None, zone=KYIV) == (None, None)


def test_planned_window_two_ends():
    start = datetime(2026, 12, 31, 10, tzinfo=UTC)
    end = datetime(2026, 12, 31, 12, tzinfo=UTC)
    # reversed ends are swapped
    assert planned_window(end, start, zone=UTC) == (
        "2026-12-31T10:00:00+00:00",
        "2026-12-31T12:00:00+00:00",
    )
    # equal ends are one moment
    assert planned_window(start, start, zone=UTC) == (
        "2026-12-31T10:00:00+00:00",
        "2026-12-31T23:59:59+00:00",
    )
    # a date as the last end runs to that day's end
    assert planned_window(start, date(2027, 1, 2), zone=UTC)[1] == (
        "2027-01-02T23:59:59+00:00"
    )


def test_an_account_never_stops_polling():
    now = datetime(2026, 12, 30, 12, tzinfo=UTC)
    assert _hottest_tier_minutes([], now) is None
    assert _hottest_tier_minutes([], now, stop_when_empty=False) == MID_INTERVAL_MINUTES
    parcel = {"status": ParcelStatus.IN_TRANSIT, "planned_from": None}
    assert _hottest_tier_minutes([parcel], now) == MID_INTERVAL_MINUTES
