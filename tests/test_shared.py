"""Tests for the helpers the hub and the accounts share."""

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nova_post.const import (
    CONF_DELIVERED_FILTER_AMOUNT,
    CONF_DELIVERED_FILTER_TYPE,
    DOMAIN,
    HOT_INTERVAL_MINUTES,
    MID_INTERVAL_MINUTES,
    STAGGER_MINUTES,
    ParcelStatus,
)
from custom_components.nova_post.shared import (
    _ANCHOR_SLACK,
    _hottest_tier_minutes,
    _in_quiet_window,
    _next_anchor,
    _next_update_interval,
    _stagger_minutes,
    apply_delivered_filter,
    map_parcel_status,
    parse_iso,
    planned_window,
    sort_parcels_by_ts,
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


# ---------------------------------------------------------------------------
# map_parcel_status
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("70", ParcelStatus.IN_TRANSIT),
        ("80", ParcelStatus.IN_TRANSIT),
        ("81", ParcelStatus.IN_TRANSIT),
        ("1", ParcelStatus.REGISTERED),
        ("2", ParcelStatus.PROBLEM),
        ("3", ParcelStatus.UNKNOWN),
        ("15", ParcelStatus.IN_TRANSIT),
        ("4", ParcelStatus.IN_TRANSIT),
        ("5", ParcelStatus.IN_TRANSIT),
        ("6", ParcelStatus.IN_TRANSIT),
        ("7", ParcelStatus.AT_PICKUP_POINT),
        ("8", ParcelStatus.AT_PICKUP_POINT),
        ("9", ParcelStatus.DELIVERED),
        ("10", ParcelStatus.DELIVERED),
        ("11", ParcelStatus.DELIVERED),
        ("12", ParcelStatus.IN_TRANSIT),
        ("41", ParcelStatus.IN_TRANSIT),
        ("44", ParcelStatus.IN_TRANSIT),
        ("101", ParcelStatus.OUT_FOR_DELIVERY),
        ("102", ParcelStatus.RETURNING),
        ("106", ParcelStatus.DELIVERED),
        ("107", ParcelStatus.AT_PICKUP_POINT),
        ("111", ParcelStatus.PROBLEM),
        ("124", ParcelStatus.PROBLEM),
        ("129", ParcelStatus.RETURNING),
        ("999", ParcelStatus.UNKNOWN),
    ],
)
def test_map_parcel_status_known(code, expected):
    assert map_parcel_status(code) == expected


def test_map_parcel_status_missing_is_unknown():
    assert map_parcel_status(None) == ParcelStatus.UNKNOWN
    assert map_parcel_status("") == ParcelStatus.UNKNOWN


def test_map_parcel_status_unmapped_is_unknown():
    assert map_parcel_status("77777") == ParcelStatus.UNKNOWN


def test_unmapped_status_warns_only_once(caplog):
    assert map_parcel_status("77777") == ParcelStatus.UNKNOWN
    assert map_parcel_status("77777") == ParcelStatus.UNKNOWN
    assert caplog.text.count("code=77777") == 1
    assert "issues/new" in caplog.text


def test_status_2_maps_to_problem_at_pickup_bucket_edge():
    """Codes 7/8 are 'arrived, waiting' — at_pickup_point, not delivered; the
    carrier's own 'Received' bucket (9/10/11/106) is delivered."""
    assert map_parcel_status("7") != ParcelStatus.DELIVERED
    assert map_parcel_status("9") == ParcelStatus.DELIVERED


# ---------------------------------------------------------------------------
# timestamp helpers
# ---------------------------------------------------------------------------


def test_parse_iso_handles_z_naive_and_garbage():
    assert parse_iso("2026-04-29T13:12:42Z").tzinfo is not None
    # A naive value is assumed UTC so mixed lists still sort.
    assert parse_iso("2026-04-29T13:12:42").tzinfo == UTC
    assert parse_iso("not-a-date") is None
    assert parse_iso(None) is None


# ---------------------------------------------------------------------------
# sort_parcels_by_ts
# ---------------------------------------------------------------------------


def test_sort_parcels_ascending_puts_unparseable_last():
    parcels = [
        {"barcode": "a", "planned_from": "2026-05-02T10:00:00Z"},
        {"barcode": "b", "planned_from": None},
        {"barcode": "c", "planned_from": "2026-05-01T10:00:00Z"},
    ]
    ordered = [p["barcode"] for p in sort_parcels_by_ts(parcels, "planned_from")]
    assert ordered == ["c", "a", "b"]


def test_sort_parcels_descending_still_puts_unparseable_last():
    parcels = [
        {"barcode": "a", "delivered_at": "2026-05-02T10:00:00Z"},
        {"barcode": "b", "delivered_at": "nonsense"},
        {"barcode": "c", "delivered_at": "2026-05-01T10:00:00Z"},
    ]
    ordered = [
        p["barcode"]
        for p in sort_parcels_by_ts(parcels, "delivered_at", descending=True)
    ]
    assert ordered == ["a", "c", "b"]


# ---------------------------------------------------------------------------
# apply_delivered_filter
# ---------------------------------------------------------------------------


def _entry(filter_type: str, amount: int) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        options={
            CONF_DELIVERED_FILTER_TYPE: filter_type,
            CONF_DELIVERED_FILTER_AMOUNT: amount,
        },
        unique_id=DOMAIN,
    )


def _delivered_pair() -> list[dict]:
    now = datetime.now(UTC)
    return [
        {"barcode": "RECENT", "delivered_at": (now - timedelta(days=1)).isoformat()},
        {"barcode": "OLD", "delivered_at": (now - timedelta(days=30)).isoformat()},
    ]


def test_delivered_filter_by_days():
    kept = apply_delivered_filter(_delivered_pair(), _entry("days", 7))
    assert [p["barcode"] for p in kept] == ["RECENT"]


def test_delivered_filter_by_count():
    parcels = _delivered_pair()
    assert apply_delivered_filter(parcels, _entry("parcels", 1)) == parcels[:1]


def test_delivered_filter_keeps_unparseable_timestamp():
    """Better to show a parcel with a broken date than to silently drop it."""
    parcels = [{"barcode": "WEIRD", "delivered_at": "nonsense"}]
    assert apply_delivered_filter(parcels, _entry("days", 7)) == parcels


# ---------------------------------------------------------------------------
# dynamic polling
# ---------------------------------------------------------------------------


def test_quiet_window_is_midnight_to_six():
    assert _in_quiet_window(datetime(2026, 1, 1, 0, 0, tzinfo=UTC))
    assert _in_quiet_window(datetime(2026, 1, 1, 5, 59, tzinfo=UTC))
    assert not _in_quiet_window(datetime(2026, 1, 1, 6, 0, tzinfo=UTC))
    assert not _in_quiet_window(datetime(2026, 1, 1, 23, 59, tzinfo=UTC))


def test_next_anchor_before_six_is_six_today():
    now = datetime(2026, 1, 1, 2, 30, tzinfo=UTC)
    assert _next_anchor(now) == datetime(2026, 1, 1, 6, 0, tzinfo=UTC)


def test_next_anchor_after_six_is_midnight_tomorrow():
    now = datetime(2026, 1, 1, 14, 0, tzinfo=UTC)
    assert _next_anchor(now) == datetime(2026, 1, 2, 0, 0, tzinfo=UTC)


def test_stagger_is_stable_and_bounded():
    a = _stagger_minutes("entry-1")
    b = _stagger_minutes("entry-1")
    c = _stagger_minutes("entry-2")
    assert a == b
    assert 0 <= a < STAGGER_MINUTES
    assert 0 <= c < STAGGER_MINUTES


def test_tier_is_none_when_nothing_active():
    assert _hottest_tier_minutes([], datetime(2026, 1, 1, 12, tzinfo=UTC)) is None


def test_tier_is_mid_for_non_hot_statuses():
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    parcels = [
        {"status": "registered", "planned_from": None},
        {"status": "problem", "planned_from": None},
        {"status": "returning", "planned_from": None},
    ]
    assert _hottest_tier_minutes(parcels, now) == MID_INTERVAL_MINUTES


def test_tier_is_hot_when_out_for_delivery_without_planned_from():
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    parcels = [
        {"status": "in_transit", "planned_from": None},
        {"status": "out_for_delivery", "planned_from": None},
    ]
    assert _hottest_tier_minutes(parcels, now) == HOT_INTERVAL_MINUTES


def test_tier_is_hot_within_lookahead_of_planned_from():
    planned = datetime(2026, 1, 1, 13, 0, tzinfo=UTC)
    now = planned - timedelta(minutes=30)  # inside the 1h lookahead
    parcels = [{"status": "out_for_delivery", "planned_from": planned.isoformat()}]
    assert _hottest_tier_minutes(parcels, now) == HOT_INTERVAL_MINUTES


def test_tier_is_mid_before_lookahead_of_planned_from():
    planned = datetime(2026, 1, 1, 13, 0, tzinfo=UTC)
    now = planned - timedelta(hours=3)  # well outside the 1h lookahead
    parcels = [{"status": "out_for_delivery", "planned_from": planned.isoformat()}]
    assert _hottest_tier_minutes(parcels, now) == MID_INTERVAL_MINUTES


def test_next_update_interval_is_none_for_none_tier():
    assert (
        _next_update_interval(datetime(2026, 1, 1, 12, tzinfo=UTC), None, "entry-1")
        is None
    )


def test_daytime_candidate_outside_window_is_tier_plus_stagger():
    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    interval = _next_update_interval(now, MID_INTERVAL_MINUTES, "entry-1")
    stagger = _stagger_minutes("entry-1")
    assert interval == timedelta(minutes=MID_INTERVAL_MINUTES + stagger)


def test_now_inside_quiet_window_jumps_to_next_anchor():
    now = datetime(2026, 1, 1, 1, 0, tzinfo=UTC)  # an anchor poll itself
    interval = _next_update_interval(now, HOT_INTERVAL_MINUTES, "entry-1")
    assert now + interval == datetime(2026, 1, 1, 6, 0, tzinfo=UTC) + _ANCHOR_SLACK


def test_candidate_landing_in_quiet_window_clamps_to_the_midnight_anchor():
    now = datetime(2026, 1, 1, 23, 50, tzinfo=UTC)
    interval = _next_update_interval(now, MID_INTERVAL_MINUTES, "entry-1")
    assert now + interval == datetime(2026, 1, 2, 0, 0, tzinfo=UTC) + _ANCHOR_SLACK
