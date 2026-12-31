"""Tests for the pure parcel-mapping helpers.

These need no Home Assistant instance — the whole point of keeping
``parcels.py`` free of I/O is that the carrier-specific mapping (the part you
rewrite per carrier) can be tested as plain functions.
"""

from datetime import datetime

from custom_components.nova_post.const import (
    CAPABILITIES,
    KNOWN_CAPABILITIES,
    PENDING_CAPABILITIES,
    ParcelStatus,
)
from custom_components.nova_post.shared import parse_iso
from custom_components.nova_post.tracking.parcels import (
    check_payload_shape,
    normalize_parcel,
)
from tests.payloads import (
    ACTIVE_CODE,
    DELIVERED_CODE,
    PICKUP_CODE,
    at_branch_sample,
    at_locker_sample,
    deleted_sample,
    delivered_sample,
    geo_parties_sample,
    in_transit_sample,
    populated_sample,
    problem_sample,
    registered_sample,
    returning_sample,
    schema_drift_sample,
)

# ---------------------------------------------------------------------------
# check_payload_shape — self-reporting
# ---------------------------------------------------------------------------


def test_check_payload_shape_silent_on_known_shape():
    check_payload_shape(in_transit_sample())
    check_payload_shape(populated_sample())


def test_check_payload_shape_skips_pending_placeholder(caplog):
    """The coordinator's ``{"number": code}`` placeholder has no ``tracking``
    key and must never be treated as a real response."""
    check_payload_shape({"number": ACTIVE_CODE})
    assert caplog.text == ""


def test_check_payload_shape_warns_on_schema_drift(caplog):
    check_payload_shape(schema_drift_sample())
    assert "someNewField" in caplog.text


def test_check_payload_shape_schema_drift_warns_only_once(caplog):
    check_payload_shape(schema_drift_sample())
    check_payload_shape(schema_drift_sample())
    assert caplog.text.count("someNewField") == 1


# ---------------------------------------------------------------------------
# normalize_parcel — the canonical contract
# ---------------------------------------------------------------------------

CANONICAL_KEYS = [
    "carrier",
    "barcode",
    "sender",
    "receiver",
    "contents",
    "status",
    "raw_status",
    "delivered",
    "delivered_at",
    "planned_from",
    "planned_to",
    "pickup",
    "pickup_point",
    "url",
    "weight",
    "dimensions",
    "history",
    "raw",
]


def test_normalize_publishes_exactly_the_canonical_keys():
    """The aggregator and cross-carrier dashboards depend on this key set."""
    assert list(normalize_parcel(delivered_sample())) == CANONICAL_KEYS


def test_normalize_delivered_parcel(caplog):
    parcel = normalize_parcel(delivered_sample())
    assert parcel["carrier"] == "Nova Post"
    assert parcel["barcode"] == DELIVERED_CODE
    assert parcel["status"] == ParcelStatus.DELIVERED
    assert parcel["raw_status"] == "Received at branch 5"
    assert parcel["delivered"] is True
    # Inferred from the newest "Received"-bucket hop — see _delivered_at.
    assert parcel["delivered_at"] == "2026-04-24T07:50:52.243000Z"
    assert parcel["planned_from"] is None
    assert parcel["planned_to"] is None
    # No name field on this surface at all.
    assert parcel["sender"] is None
    assert parcel["receiver"] is None
    assert parcel["contents"] is None
    # Always constructible once a barcode exists.
    assert parcel["url"] == f"https://novapost.com/en-pl/tracking/{DELIVERED_CODE}"
    assert parcel["weight"] is None
    assert parcel["dimensions"] is None
    assert parcel["history"] is None  # include_history=False by default
    assert "delivered" in caplog.text.lower()  # delivered_at-inferred self-report


def test_normalize_delivered_at_inferred_warning_fires_once(caplog):
    normalize_parcel(delivered_sample())
    normalize_parcel(delivered_sample())
    assert caplog.text.count("inferred") == 1


def test_normalize_in_transit_parcel():
    parcel = normalize_parcel(in_transit_sample())
    assert parcel["barcode"] == ACTIVE_CODE
    assert parcel["status"] == ParcelStatus.IN_TRANSIT
    assert parcel["delivered"] is False
    assert parcel["pickup"] is False
    assert parcel["delivered_at"] is None


def test_normalize_registered_parcel():
    parcel = normalize_parcel(registered_sample())
    assert parcel["status"] == ParcelStatus.REGISTERED
    assert parcel["raw_status"] == "Ready to send"


def test_normalize_branch_pickup_parcel():
    """code 7 — arrived at a branch."""
    parcel = normalize_parcel(at_branch_sample())
    assert parcel["status"] == ParcelStatus.AT_PICKUP_POINT
    assert parcel["pickup"] is True
    assert parcel["pickup_point"] == "Example Branch 1"
    assert parcel["barcode"] == PICKUP_CODE


def test_normalize_locker_pickup_parcel():
    """code 8 — arrived at a locker. Distinct source code from 7 (branch),
    same canonical bucket."""
    parcel = normalize_parcel(at_locker_sample())
    assert parcel["status"] == ParcelStatus.AT_PICKUP_POINT
    assert parcel["pickup"] is True
    assert parcel["pickup_point"] == "Example Locker 1"


def test_normalize_problem_parcel():
    parcel = normalize_parcel(problem_sample())
    assert parcel["status"] == ParcelStatus.PROBLEM


def test_normalize_returning_parcel():
    parcel = normalize_parcel(returning_sample())
    assert parcel["status"] == ParcelStatus.RETURNING


def test_normalize_deleted_status_maps_to_problem():
    """code 2 — resolved 2026-08-10 (see nova-post.md UPDATE 2026-08-10)."""
    parcel = normalize_parcel(deleted_sample())
    assert parcel["status"] == ParcelStatus.PROBLEM


def test_normalize_pending_placeholder():
    """A tracked-but-not-yet-fetched code still yields a full parcel dict,
    including a constructible url — the tracking page takes any string."""
    parcel = normalize_parcel({"number": "20450000000009"})
    assert parcel["barcode"] == "20450000000009"
    assert parcel["status"] == ParcelStatus.UNKNOWN
    assert parcel["delivered"] is False
    assert parcel["raw_status"] is None
    assert parcel["weight"] is None
    assert parcel["history"] is None
    assert parcel["url"] == "https://novapost.com/en-pl/tracking/20450000000009"


def test_normalize_sender_receiver_never_publish_geography():
    """The party blocks hold only geography, which the contract forbids."""
    parcel = normalize_parcel(geo_parties_sample())
    assert parcel["sender"] is None
    assert parcel["receiver"] is None


def test_normalize_sender_receiver_absent_is_none():
    parcel = normalize_parcel(in_transit_sample())
    assert parcel["sender"] is None
    assert parcel["receiver"] is None


def test_normalize_weight_parses_total_weight():
    parcel = normalize_parcel(populated_sample())
    assert parcel["weight"] == 0.36


def test_normalize_weight_none_when_unparseable():
    raw = populated_sample()
    raw["total_weight"] = "not-a-number"
    assert normalize_parcel(raw)["weight"] is None


def test_normalize_dimensions_from_first_parcel():
    parcel = normalize_parcel(populated_sample())
    assert parcel["dimensions"] == {
        "length": 24,
        "width": 17,
        "height": 2,
        "text": "24 x 17 x 2 cm",
    }


def test_normalize_dimensions_none_when_parcels_empty():
    assert normalize_parcel(in_transit_sample())["dimensions"] is None


def test_normalize_planned_window_is_the_moment_to_end_of_day():
    """One estimated moment means "from then, during that day"."""
    sample = populated_sample()
    sample["tracking"] = sample["tracking"][:1]
    parcel = normalize_parcel(sample)
    assert parcel["planned_from"] == "2026-04-24T07:24:00.000000Z"
    end = datetime.fromisoformat(parcel["planned_to"])
    assert (end.hour, end.minute, end.second) == (23, 59, 59)
    assert end.date() == parse_iso(parcel["planned_from"]).astimezone(end.tzinfo).date()


def test_normalize_planned_is_empty_once_delivered():
    parcel = normalize_parcel(populated_sample())
    assert parcel["status"] is ParcelStatus.DELIVERED
    assert parcel["planned_from"] is None
    assert parcel["planned_to"] is None


def test_normalize_history_disabled_by_default():
    assert normalize_parcel(populated_sample())["history"] is None


def test_normalize_history_when_included():
    parcel = normalize_parcel(populated_sample(), include_history=True)
    history = parcel["history"]
    assert len(history) == 2
    assert history[0]["timestamp"] == "2026-04-18T02:17:54.178824Z"
    assert history[0]["status"] == ParcelStatus.IN_TRANSIT  # code 6
    assert history[1]["status"] == ParcelStatus.DELIVERED  # code 9
    assert history[1]["raw_status"] == "Received at branch 5"


def test_normalize_history_caps_at_max_events():
    raw = populated_sample()
    raw["tracking"] = [
        {
            "number": ACTIVE_CODE,
            "date": f"2026-04-{i:02d}T00:00:00Z",
            "event": "GenericEvent",
            "event_status": "passed",
            "country_code": "UA",
            "code": "5",
            "parcel_number": ACTIVE_CODE,
            "post_code": "",
            "division_name": "",
            "settlement_name": "",
            "settlement_external_id": "",
            "event_name": "In transit",
            "division_coordinates": {"latitude": 0.0, "longitude": 0.0},
        }
        for i in range(1, 26)
    ]
    parcel = normalize_parcel(raw, include_history=True)
    assert len(parcel["history"]) == 20
    assert parcel["history"][-1]["timestamp"] == "2026-04-25T00:00:00Z"


def test_normalize_keeps_raw_payload():
    raw = in_transit_sample()
    assert normalize_parcel(raw)["raw"] is raw


def test_capabilities_are_known_values():
    """A typo here would silently misreport this carrier on the docs site."""
    assert CAPABILITIES <= KNOWN_CAPABILITIES


def test_pending_capabilities_are_known_values():
    assert PENDING_CAPABILITIES <= KNOWN_CAPABILITIES


def test_capabilities_reflect_the_rest_surface():
    assert {
        "weight",
        "dimensions",
        "delivery_window",
        "url",
        "history",
    } == CAPABILITIES
    # The flat pending set is every variant's pending set minus what any
    # variant already confirms; ``contents`` is still a guess on accounts.
    assert {"pickup_point", "contents"} == PENDING_CAPABILITIES
    assert not CAPABILITIES & PENDING_CAPABILITIES
