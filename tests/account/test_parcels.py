"""Tests for the account mapping: times, directions and the canonical parcel."""

from datetime import UTC, date, datetime

import pytest

from custom_components.nova_post.account.parcels import (
    INCOMING,
    OUTGOING,
    SHIPMENTS_IN,
    SHIPMENTS_OUT,
    Listing,
    build_history,
    check_source_rows,
    check_tracking_item,
    created_within,
    merge_listings,
    normalize_parcel,
    parse_kyiv,
    parse_utc,
    parse_utc_or_date,
    resolve_directions,
    row_number,
    safe_bool,
    safe_code,
    safe_date,
    safe_enum,
    safe_number,
)
from custom_components.nova_post.const import CARRIER_TZ, ParcelStatus
from tests.account.payloads import IN_A, IN_B, OUT_A, OUT_B, hop, item, row, shipment
from tests.test_contract import CANONICAL_KEYS

# ---------------------------------------------------------------------------
# Times
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    ["2026-12-29 10:00:00", "29.12.2026 10:00:00", "29-12-2026 10:00:00"],
)
def test_parse_kyiv_reads_every_wall_clock_format(text):
    parsed = parse_kyiv(text)
    assert parsed == datetime(2026, 12, 29, 10, 0, tzinfo=CARRIER_TZ)
    # Kyiv is UTC+2 in winter.
    assert parsed.astimezone(UTC).hour == 8


def test_parse_kyiv_keeps_summer_time():
    assert parse_kyiv("2026-07-01 10:00:00").astimezone(UTC).hour == 7


@pytest.mark.parametrize("text", ["2026-12-31", "31.12.2026"])
def test_parse_kyiv_keeps_a_bare_date(text):
    assert parse_kyiv(text) == date(2026, 12, 31)


@pytest.mark.parametrize("value", [None, "", "0001-01-01 00:00:00", "soon", 5])
def test_parse_kyiv_empty_values(value):
    assert parse_kyiv(value) is None


def test_parse_utc():
    assert parse_utc("2026-12-29T12:00:00Z") == datetime(2026, 12, 29, 12, tzinfo=UTC)
    assert parse_utc("2026-12-29T12:00:00") == datetime(2026, 12, 29, 12, tzinfo=UTC)
    assert parse_utc("0001-01-01T00:00:00Z") is None
    assert parse_utc("garbage") is None
    assert parse_utc(None) is None


def test_created_within_the_window():
    since = datetime(2026, 7, 1, tzinfo=UTC)
    assert created_within(shipment(OUT_A), since)
    assert not created_within(shipment(OUT_A, createdAt="2026-01-01T00:00:00Z"), since)
    # falls back to dateTime, and keeps an item with no readable date
    assert created_within(shipment(OUT_A, createdAt=None), since)
    assert created_within(shipment(OUT_A, createdAt=None, dateTime=None), since)


# ---------------------------------------------------------------------------
# Lists and directions
# ---------------------------------------------------------------------------


def test_row_number_reads_both_shapes():
    assert row_number({"Number": " 1 "}) == "1"
    assert row_number({"number": 2}) == "2"
    assert row_number({"number": True}) is None
    assert row_number({"Number": ""}) is None
    assert row_number({}) is None


def test_merge_listings_groups_by_number():
    created = shipment(OUT_A)
    received = shipment(OUT_A, "9")
    listings = merge_listings(
        {
            INCOMING: {IN_A: row(IN_A)},
            OUTGOING: {IN_A: row(IN_A), OUT_A: row(OUT_A)},
            SHIPMENTS_IN: {OUT_A: received},
            SHIPMENTS_OUT: {OUT_A: created},
        }
    )
    assert set(listings) == {IN_A, OUT_A}
    assert set(listings[IN_A].rows) == {INCOMING, OUTGOING}
    assert set(listings[OUT_A].rows) == {OUTGOING, SHIPMENTS_IN, SHIPMENTS_OUT}
    assert listings[OUT_A].by_phone == [listings[OUT_A].rows[OUTGOING]]
    # Both international items are kept apart; the incoming one leads.
    assert listings[OUT_A].rows[SHIPMENTS_OUT] is created
    assert listings[OUT_A].shipment is received


def _directions(incoming=(), outgoing=(), shipments_in=(), shipments_out=()):
    return resolve_directions(
        merge_listings(
            {
                source: {row_number(entry): entry for entry in rows}
                for source, rows in (
                    (INCOMING, incoming),
                    (OUTGOING, outgoing),
                    (SHIPMENTS_IN, shipments_in),
                    (SHIPMENTS_OUT, shipments_out),
                )
            }
        )
    )


def test_the_international_lists_count_like_the_by_phone_ones():
    """An account outside Ukraine has only these two lists."""
    assert _directions(
        shipments_in=[shipment(IN_A), shipment(IN_B)],
        shipments_out=[shipment(OUT_A), shipment(IN_B)],
    ) == {IN_A: INCOMING, IN_B: INCOMING, OUT_A: OUTGOING}
    # International incoming beside a by-phone outgoing row: listed in both,
    # so incoming, as with the two by-phone lists.
    assert _directions(outgoing=[row(IN_A)], shipments_in=[shipment(IN_A)]) == {
        IN_A: INCOMING
    }
    # A by-phone row typed Outgoing still wins.
    typed = row(OUT_A, TypeOfDocument="Outgoing")
    assert _directions(incoming=[typed], shipments_in=[shipment(OUT_A)]) == {
        OUT_A: OUTGOING
    }


def test_lists_decide_unlinked_numbers():
    assert _directions(
        incoming=[row(IN_A), row(IN_B), row(OUT_A, TypeOfDocument="Outgoing")],
        outgoing=[row(IN_B, TypeOfDocument="Outgoing")],
        shipments_out=[shipment("777")],
    ) == {IN_A: INCOMING, IN_B: OUTGOING, OUT_A: OUTGOING, "777": OUTGOING}


def test_a_row_typed_outgoing_is_outgoing_wherever_else_it_is_listed():
    typed = row(OUT_A, TypeOfDocument="Outgoing")
    assert _directions(incoming=[typed], shipments_out=[shipment(OUT_A)]) == {
        OUT_A: OUTGOING
    }
    # Listed in both lists and typed Incoming: incoming wins.
    assert _directions(incoming=[row(IN_A)], outgoing=[row(IN_A)]) == {IN_A: INCOMING}


@pytest.mark.parametrize("value", [{"Outgoing": 1}, ["Outgoing"], None, 7])
def test_an_odd_type_of_document_never_breaks_the_directions(value):
    assert _directions(incoming=[row(IN_A, TypeOfDocument=value)]) == {IN_A: INCOMING}
    assert _directions(outgoing=[row(OUT_A, TypeOfDocument=value)]) == {OUT_A: OUTGOING}


def test_a_redirect_supersedes_its_predecessor_and_keeps_its_direction():
    """A redirect of an incoming parcel stays incoming, though the account ordered it."""
    old = row(IN_A, LinkedEWs=[{"Number": IN_B}])
    new = row(IN_B, OwnerDocumentType="Redirecting", TypeOfDocument="Outgoing")
    assert _directions(incoming=[old], outgoing=[new]) == {IN_B: INCOMING}


def test_a_chain_of_redirects_keeps_the_first_direction():
    first = row(IN_A, LinkedEWs=[{"Number": IN_B}])
    second = row(IN_B, OwnerDocumentType="Redirecting", LinkedEWs=[{"Number": "3"}])
    third = row("3", OwnerDocumentType="Redirecting")
    assert _directions(incoming=[first], outgoing=[second, third]) == {"3": INCOMING}


def test_a_return_reverses_the_direction():
    sent = row(OUT_A, LinkedEWs=[{"Number": "9"}])
    back = row("9", OwnerDocumentType="CargoReturn")
    assert _directions(outgoing=[sent], incoming=[back]) == {"9": INCOMING}
    received = row(IN_A, LinkedEWs=[{"Number": "8"}])
    returned = row("8", OwnerDocumentType="CargoReturn")
    assert _directions(incoming=[received], outgoing=[returned]) == {"8": OUTGOING}


def test_the_first_redirect_or_return_warns_once_without_numbers(caplog):
    _directions(incoming=[row(IN_A)], outgoing=[row(OUT_A)])
    assert caplog.text == ""

    sent = row(OUT_A, LinkedEWs=[{"Number": IN_B}])
    back = row(IN_B, OwnerDocumentType="CargoReturn")
    odd = row(IN_A, OwnerDocumentType="Free text 380000000000")
    for _ in range(2):
        _directions(outgoing=[sent], incoming=[back, odd])
    assert caplog.text.count("services=CargoReturn\n") == 1
    for value in (OUT_A, IN_B, "380000000000"):
        assert value not in caplog.text


def test_a_cancelled_or_missing_successor_keeps_the_parcel():
    old = row(IN_A, LinkedEWs=[{"Number": IN_B}, {"Number": "not-listed"}, "junk"])
    cancelled = row(IN_B, "2", OwnerDocumentType="Redirecting")
    assert _directions(incoming=[old, cancelled]) == {IN_A: INCOMING, IN_B: INCOMING}


def test_a_cycle_keeps_both_parcels():
    first = row(IN_A, LinkedEWs=[{"Number": IN_B}], OwnerDocumentType="Redirecting")
    second = row(IN_B, LinkedEWs=[{"Number": IN_A}], OwnerDocumentType="Redirecting")
    assert _directions(incoming=[first, second]) == {IN_A: INCOMING, IN_B: INCOMING}


def test_a_self_link_is_ignored():
    looped = row(IN_A, LinkedEWs=[{"Number": IN_A}])
    assert _directions(incoming=[looped]) == {IN_A: INCOMING}


# ---------------------------------------------------------------------------
# One parcel
# ---------------------------------------------------------------------------


def _listing(**sources) -> Listing:
    """Build a listing from ``incoming=``, ``outgoing=``, ``shipment_in/out=``."""
    names = {"shipment_in": SHIPMENTS_IN, "shipment_out": SHIPMENTS_OUT}
    rows = {names.get(name, name): entry for name, entry in sources.items()}
    return Listing(row_number(next(iter(rows.values()))), rows)


@pytest.mark.parametrize(
    ("document_status", "expected"),
    [
        ("Draft", ParcelStatus.REGISTERED),
        ("ReadyToShip", ParcelStatus.REGISTERED),
        ("Accepted", ParcelStatus.IN_TRANSIT),
        ("Returned", ParcelStatus.RETURNING),
        ("Utilized", ParcelStatus.PROBLEM),
        ("Deleted", ParcelStatus.PROBLEM),
    ],
)
def test_an_unscanned_shipment_reads_its_document_status(
    document_status, expected, caplog
):
    entry = shipment(IN_A, status=document_status, onlineTracking=[])
    parcel = normalize_parcel(_listing(shipment_in=entry), None)
    assert parcel["status"] is expected
    assert parcel["raw_status"] == document_status
    # Back at the sender is finished; nothing else here is.
    assert parcel["delivered"] is (document_status == "Returned")
    assert "trackingStatusCode" not in parcel["raw"]["shipment"]
    assert caplog.text == ""


@pytest.mark.parametrize(
    ("document_status", "logged"),
    [
        ("Issued", "document_status=Issued "),
        ("Brand_new", "document_status=Brand_new "),
        ("Call 380000000000", "document_status=<not an identifier> "),
    ],
)
def test_an_unsettled_document_status_is_unknown_and_warns_once(
    document_status, logged, caplog
):
    entry = shipment(IN_A, status=document_status, onlineTracking=[])
    for _ in range(2):
        parcel = normalize_parcel(_listing(shipment_in=entry), None)
    assert parcel["status"] is ParcelStatus.UNKNOWN
    assert parcel["raw_status"] == document_status
    assert parcel["delivered"] is False
    assert caplog.text.count(logged) == 1
    assert "issues/new" in caplog.text
    assert "380000000000" not in caplog.text


def test_a_document_status_that_is_not_used_does_not_warn(caplog):
    entry = shipment(IN_A, status="Issued", onlineTracking=[])
    parcel = normalize_parcel(_listing(shipment_in=entry), item(IN_A, 9))
    assert parcel["status"] is ParcelStatus.DELIVERED
    assert "document_status" not in caplog.text


def test_raw_status_comes_from_the_same_source_as_the_status():
    entry = shipment(IN_A, "7", status="ReadyToShip")
    parcel = normalize_parcel(_listing(shipment_in=entry), None)
    assert parcel["status"] is ParcelStatus.AT_PICKUP_POINT
    assert parcel["raw_status"] == "7"


def test_a_shipment_without_details_is_dated_by_its_tracking_update():
    tracking = {
        "tracking_status_code": 9,
        "tracking_update_date": "2026-12-29T12:00:00Z",
    }
    entry = shipment(IN_A, onlineTracking=tracking)
    parcel = normalize_parcel(_listing(shipment_in=entry), None)
    assert parcel["delivered_at"] == "2026-12-29T12:00:00+00:00"
    assert parcel["raw"]["shipment"]["trackingStatusCode"] == "9"


def test_delivered_at_ignores_the_receipt_of_a_related_waybill():
    history = [
        hop("9", "2026-12-28T12:00:00Z", number=IN_A),
        hop("9", "2026-12-30T12:00:00Z", number=IN_B),
    ]
    parcel = normalize_parcel(
        _listing(shipment_in=shipment(IN_A, "9")), item(IN_A, 9, history=history)
    )
    assert parcel["delivered_at"] == "2026-12-28T12:00:00+00:00"


def test_normalize_publishes_exactly_the_canonical_keys():
    parcel = normalize_parcel(_listing(incoming=row(IN_A)), item(IN_A))
    assert list(parcel) == CANONICAL_KEYS


def test_normalize_in_transit_parcel(caplog):
    parcel = normalize_parcel(
        _listing(incoming=row(IN_A)), item(IN_A), include_history=True
    )
    assert parcel["carrier"] == "Nova Post"
    assert parcel["barcode"] == IN_A
    assert parcel["status"] is ParcelStatus.IN_TRANSIT
    assert parcel["raw_status"] == "In transit"
    assert parcel["delivered"] is False
    assert parcel["delivered_at"] is None
    assert parcel["sender"] == "Example Shop LLC"
    # The private-person placeholder is no name: the tracking recipient fills in.
    assert parcel["receiver"] == "Example Person"
    assert parcel["contents"] == "Books"
    assert parcel["planned_from"].startswith("2026-12-31T10:00:00")
    assert parcel["pickup"] is True  # deliveryType Division
    assert parcel["pickup_point"] is None  # never reached one yet
    assert parcel["url"] == f"https://novapost.com/en-pl/tracking/{IN_A}"
    assert parcel["weight"] == 0.36
    assert parcel["dimensions"]["text"] == "24 x 17 x 2 cm"
    assert parcel["history"] == []
    # one-shot heads-up for the inferred units
    assert "kilograms" in caplog.text


def test_raw_is_an_allowlist():
    parcel = normalize_parcel(
        _listing(incoming=row(IN_A), shipment_in=shipment(IN_A)), item(IN_A)
    )
    raw = parcel["raw"]
    assert set(raw) == {"list", "shipment", "tracking"}
    flat = repr(raw)
    for secret in ("380000000000", "Example street", "Example Shop", "Example Person"):
        assert secret not in flat
    assert raw["shipment"]["trackingStatusCode"] == "5"
    assert raw["tracking"]["statusCode"] == 5


def test_history_skips_future_stops_and_sorts_oldest_first():
    details = item(
        IN_A,
        history=[
            hop("5", "2026-12-29T08:00:00Z"),
            hop("1", "2026-12-28T08:00:00Z"),
            hop("5", None),
            "junk",
        ],
        details=[hop("7", "2027-01-02T08:00:00Z")],  # a stop still ahead
    )
    parcel = normalize_parcel(
        _listing(incoming=row(IN_A)), details, include_history=True
    )
    assert [h["status"] for h in parcel["history"]] == [
        ParcelStatus.REGISTERED,
        ParcelStatus.IN_TRANSIT,
    ]
    assert parcel["history"][0]["raw_status"] == "Event 1"


def test_history_keeps_unmapped_codes_as_none_and_is_capped():
    hops = [hop("4242", f"2026-12-{day:02d}T08:00:00Z") for day in range(1, 26)]
    history = build_history(hops)
    assert len(history) == 20
    assert history[-1]["status"] is None
    assert history[-1]["timestamp"] == "2026-12-25T08:00:00+00:00"


def test_a_newer_list_status_beats_the_tracking_details():
    listed = row(IN_A, "7", name="Arrived", updated="2026-12-29 16:00:00")
    details = item(IN_A, 5, status_date="2026-12-29T12:00:00Z")
    parcel = normalize_parcel(_listing(incoming=listed), details)
    # Kyiv 16:00 is 14:00 UTC, newer than 12:00 UTC.
    assert parcel["status"] is ParcelStatus.AT_PICKUP_POINT
    assert parcel["raw_status"] == "Arrived"
    assert parcel["planned_from"] is None


def test_an_older_list_status_loses_even_when_its_wall_clock_looks_later():
    # Kyiv 13:00 is 11:00 UTC: older than the 12:00 UTC details.
    listed = row(IN_A, "7", name="Arrived", updated="2026-12-29 13:00:00")
    parcel = normalize_parcel(_listing(incoming=listed), item(IN_A, 5))
    assert parcel["status"] is ParcelStatus.IN_TRANSIT
    assert parcel["raw_status"] == "In transit"


def test_without_details_the_lists_decide():
    parcel = normalize_parcel(_listing(shipment_out=shipment(OUT_A, "1")), None)
    assert parcel["status"] is ParcelStatus.REGISTERED
    assert parcel["raw_status"] == "1"  # the code: the item's text is no status of it
    assert parcel["sender"] == "Example Sender"
    assert parcel["receiver"] == "Example Recipient"
    assert parcel["planned_from"].startswith("2026-12-31T")
    assert parcel["weight"] is None
    assert parcel["pickup"] is False


def test_a_listing_with_no_status_at_all_is_unknown():
    bare = {"number": OUT_A, "sender": {"companyName": "Example Co"}, "recipient": "x"}
    parcel = normalize_parcel(_listing(shipment_out=bare), None)
    assert parcel["status"] is ParcelStatus.UNKNOWN
    assert parcel["raw_status"] is None
    assert parcel["sender"] == "Example Co"
    assert parcel["receiver"] is None
    assert parcel["planned_from"] is None


def test_an_unmapped_code_falls_back_to_the_newest_mapped_hop():
    details = item(
        IN_A,
        4242,
        history=[hop("999", "2026-12-29T08:00:00Z"), hop("5", "2026-12-28T08:00:00Z")],
    )
    parcel = normalize_parcel(_listing(incoming=row(IN_A, "")), details)
    assert parcel["status"] is ParcelStatus.IN_TRANSIT


def test_the_list_scheduled_date_is_a_kyiv_wall_clock():
    details = item(IN_A, scheduledDate=None)
    listed = row(IN_A, ScheduledDeliveryDate="2026-12-31 14:00:00")
    parcel = normalize_parcel(_listing(incoming=listed), details)
    assert parcel["planned_from"] == "2026-12-31T14:00:00+02:00"
    assert parcel["planned_to"] == "2026-12-31T23:59:59+02:00"


def test_adjusted_date_wins_over_scheduled():
    details = item(IN_A, adjustedDate="2027-01-02T09:00:00Z")
    parcel = normalize_parcel(_listing(incoming=row(IN_A)), details)
    assert parcel["planned_from"].startswith("2027-01-02T09:00:00")


def test_delivered_at_prefers_the_list_receipt_time(caplog):
    listed = row(
        IN_A,
        "9",
        ReceivingDateTime="2026-12-29 18:30:00",
        updated="2026-12-29 18:30:00",
    )
    parcel = normalize_parcel(_listing(incoming=listed), None)
    assert parcel["delivered"] is True
    assert parcel["delivered_at"] == "2026-12-29T18:30:00+02:00"
    assert parcel["planned_from"] is None
    assert "Received" not in caplog.text


def test_delivered_at_falls_back_to_the_received_hop(caplog):
    details = item(
        IN_A,
        9,
        history=[hop("7", "2026-12-29T08:00:00Z"), hop("9", "2026-12-29T15:00:00Z")],
    )
    parcel = normalize_parcel(_listing(incoming=row(IN_A, "9")), details)
    assert parcel["delivered_at"] == "2026-12-29T15:00:00+00:00"
    assert "'Received' bucket" in caplog.text
    # collected at a pickup point: the flag sticks and names the point
    assert parcel["pickup"] is True
    assert parcel["pickup_point"] == "Example branch 1"


def test_delivered_at_falls_back_to_the_status_date():
    details = item(IN_A, 10, status_date="2026-12-29T15:00:00Z")
    parcel = normalize_parcel(_listing(incoming=row(IN_A, "")), details)
    assert parcel["delivered_at"] == "2026-12-29T15:00:00+00:00"


def test_delivered_at_is_none_when_nothing_says_when():
    details = item(IN_A, 10, status_date=None)
    details["historyOnlineTracking"] = [hop("9", None)]
    parcel = normalize_parcel(_listing(incoming=row(IN_A, "")), details)
    assert parcel["delivered"] is True
    assert parcel["delivered_at"] is None


def test_a_non_delivered_status_never_has_delivered_at():
    listed = row(IN_A, "5", ReceivingDateTime="2026-12-29 18:30:00")
    assert normalize_parcel(_listing(incoming=listed), None)["delivered_at"] is None


def test_an_unknown_delivery_type_warns_once_and_is_not_pickup(caplog):
    details = item(IN_A, deliveryType="Courier")
    normalize_parcel(_listing(incoming=row(IN_A)), details)
    normalize_parcel(_listing(incoming=row(IN_A)), details)
    assert caplog.text.count("deliveryType=Courier") == 1
    assert normalize_parcel(_listing(incoming=row(IN_A)), details)["pickup"] is False


def test_pickup_does_not_depend_on_the_history_option():
    details = item(IN_A, deliveryType="", history=[hop("7", "2026-12-29T08:00:00Z")])
    parcel = normalize_parcel(_listing(incoming=row(IN_A, "7")), details)
    assert parcel["history"] is None
    assert parcel["pickup"] is True
    assert parcel["pickup_point"] == "Example branch 1"


def test_weight_and_size_need_every_value():
    details = item(IN_A)
    details["parcels"] = [{"actualWeight": "x", "length": 0}, "junk"]
    parcel = normalize_parcel(_listing(incoming=row(IN_A)), details)
    assert parcel["weight"] is None
    assert parcel["dimensions"] is None
    details["parcels"] = [
        {"actualWeight": 1.5, "length": 10.5, "width": 10, "height": True},
        {"actualWeight": 0.5},
    ]
    parcel = normalize_parcel(_listing(incoming=row(IN_A)), details)
    assert parcel["weight"] == 2.0
    assert parcel["dimensions"] is None


def test_contents_fall_back_to_the_parcel_description():
    listed = row(IN_A, CargoDescription="")
    parcel = normalize_parcel(_listing(incoming=listed), item(IN_A))
    assert parcel["contents"] == "Books"
    details = item(IN_A)
    details["parcels"] = "x"
    assert normalize_parcel(_listing(incoming=listed), details)["contents"] is None


def test_unknown_tracking_keys_warn_once_with_key_names_only(caplog):
    details = {**item(IN_A), "brandNewField": "SECRET-VALUE", "a b!": 1}
    check_tracking_item(details)
    check_tracking_item(details)
    assert caplog.text.count("brandNewField") == 1
    assert "<1 other>" in caplog.text
    assert "SECRET-VALUE" not in caplog.text
    # The mapping itself logs nothing about shapes.
    caplog.clear()
    normalize_parcel(_listing(incoming=row(IN_A)), item(IN_A))
    assert "brandNewField" not in caplog.text
    assert "list=" not in caplog.text


def test_the_first_real_parcel_of_a_list_warns_once_with_keys_only(caplog):
    check_source_rows("incoming", [])
    check_source_rows("incoming", ["junk"])
    assert caplog.text == ""

    for _ in range(2):
        check_source_rows("incoming", [row(IN_A), row(IN_B)])
        check_source_rows("shipments_incoming", [shipment(IN_A)])
    assert caplog.text.count("list=incoming keys=") == 1
    assert caplog.text.count("list=shipments_incoming keys=") == 1
    assert "TrackingStatusCode" in caplog.text
    assert "onlineTracking=tracking_status_code" in caplog.text
    for value in ("380000000", "Example", "Books", IN_A):
        assert value not in caplog.text


def test_a_row_without_its_status_field_warns_once_with_keys_only(caplog):
    # A status that is simply empty is not a missing one.
    check_source_rows("incoming", ["junk", row(IN_A), row(IN_B, None)])
    check_source_rows("shipments_incoming", [shipment(IN_A)])
    assert "missing=" not in caplog.text

    odd_row, odd_shipment = row(IN_A), shipment(IN_A)
    del odd_row["TrackingStatusCode"], odd_shipment["onlineTracking"]
    for _ in range(2):
        check_source_rows("incoming", [row(IN_B), odd_row])
        check_source_rows("shipments_incoming", [odd_shipment])
    assert caplog.text.count("list=incoming missing=TrackingStatusCode") == 1
    assert caplog.text.count("list=shipments_incoming missing=onlineTracking") == 1
    for value in ("380000000000", "Example street", IN_A):
        assert value not in caplog.text


# ---------------------------------------------------------------------------
# Newest status, returns and dates
# ---------------------------------------------------------------------------


def test_a_return_with_its_predecessor_missing_is_incoming():
    back = row("9", OwnerDocumentType="CargoReturn", TypeOfDocument="Outgoing")
    assert _directions(outgoing=[back]) == {"9": INCOMING}


def test_a_return_cycle_is_incoming():
    a = row("1", OwnerDocumentType="CargoReturn", LinkedEWs=[{"Number": "2"}])
    b = row("2", OwnerDocumentType="CargoReturn", LinkedEWs=[{"Number": "3"}])
    c = row("3", OwnerDocumentType="CargoReturn", LinkedEWs=[{"Number": "1"}])
    assert _directions(outgoing=[a, b, c]) == {
        "1": INCOMING,
        "2": INCOMING,
        "3": INCOMING,
    }


def test_two_predecessors_leave_a_successor_unresolved():
    first = row(OUT_A, LinkedEWs=[{"Number": "9"}], TypeOfDocument="Outgoing")
    second = row(OUT_B, LinkedEWs=[{"Number": "9"}], TypeOfDocument="Outgoing")
    back = row("9", OwnerDocumentType="CargoReturn")
    assert _directions(outgoing=[first, second, back]) == {"9": INCOMING}


def test_a_successor_only_in_shipments_inherits_its_predecessors_direction():
    old = row(IN_A, LinkedEWs=[{"Number": IN_B}])
    assert _directions(incoming=[old], shipments_out=[shipment(IN_B)]) == {
        IN_B: INCOMING
    }


def test_linked_numbers_are_parsed_like_listed_ones():
    old = row(IN_A, LinkedEWs=[int(IN_B), {"Number": f" {IN_B} "}, {"number": None}])
    new = row(IN_B, OwnerDocumentType="Redirecting")
    assert _directions(incoming=[old], outgoing=[new]) == {IN_B: INCOMING}


def test_a_long_chain_resolves_without_recursion():
    numbers = [f"7{index:05d}" for index in range(1002)]
    rows = [
        row(numbers[0], TypeOfDocument="Outgoing", LinkedEWs=[{"Number": numbers[1]}])
    ]
    rows += [
        row(
            number,
            OwnerDocumentType="Redirecting",
            LinkedEWs=[{"Number": numbers[index + 2]}]
            if index + 2 < len(numbers)
            else [],
        )
        for index, number in enumerate(numbers[1:])
    ]
    assert _directions(outgoing=rows) == {numbers[-1]: OUTGOING}


def test_a_carrier_return_is_returning_until_back_at_the_sender():
    back = row("9", "5", OwnerDocumentType="CargoReturn")
    parcel = normalize_parcel(_listing(incoming=back), None)
    assert parcel["status"] is ParcelStatus.RETURNING
    assert parcel["delivered"] is False
    assert parcel["planned_from"] is None

    received = row(
        "9",
        "9",
        OwnerDocumentType="CargoReturn",
        ReceivingDateTime="2026-12-29 18:30:00",
    )
    parcel = normalize_parcel(_listing(incoming=received), None)
    # PARCEL_CONTRACT: delivered when RETURNING and back at the sender.
    assert parcel["status"] is ParcelStatus.RETURNING
    assert parcel["delivered"] is True
    assert parcel["delivered_at"] == "2026-12-29T18:30:00+02:00"


def test_a_carrier_return_with_a_problem_keeps_it():
    stuck = row("9", "105", OwnerDocumentType="CargoReturn")
    assert normalize_parcel(_listing(outgoing=stuck), None)["status"] is (
        ParcelStatus.PROBLEM
    )


def test_the_newer_of_two_list_rows_wins():
    older = row(IN_A, "5", name="On the way", updated="2026-12-28 10:00:00")
    newer = row(
        IN_A,
        "9",
        name="Received",
        updated="2026-12-29 10:00:00",
        ReceivingDateTime="2026-12-29 10:00:00",
    )
    parcel = normalize_parcel(_listing(incoming=older, outgoing=newer), None)
    assert parcel["status"] is ParcelStatus.DELIVERED
    assert parcel["raw_status"] == "Received"
    # A row without a time never beats one with it; a tie keeps incoming.
    untimed = row(IN_A, "9", updated="")
    parcel = normalize_parcel(_listing(incoming=older, outgoing=untimed), None)
    assert parcel["status"] is ParcelStatus.IN_TRANSIT


def test_a_date_only_estimate_covers_the_whole_day():
    details = item(IN_A, scheduledDate="2026-12-31")
    parcel = normalize_parcel(_listing(incoming=row(IN_A)), details)
    assert parcel["planned_from"].startswith("2026-12-31T00:00:00")
    assert parcel["planned_to"].startswith("2026-12-31T23:59:59")
    only = shipment(OUT_A, scheduledDeliveryDate="2027-01-02")
    parcel = normalize_parcel(_listing(shipment_out=only), None)
    assert parcel["planned_from"].startswith("2027-01-02T00:00:00")
    assert parse_utc_or_date("2027-13-02") is None


def test_raw_keeps_no_free_text():
    listed = row(
        IN_A,
        name="SENTINEL-STATUS-NAME",
        CargoType="Parcel",
        ServiceType="Has spaces SENTINEL",
        DateTime="SENTINEL-DATE",
        TrackingStatusCode="5",
    )
    created = shipment(IN_A, status="SENTINEL-SHIPMENT-STATUS", createdAt="x" * 50)
    details = item(
        IN_A, status="SENTINEL-TRACKING-STATUS", deliveryCountry="SENTINEL TEXT"
    )
    raw = normalize_parcel(_listing(incoming=listed, shipment_out=created), details)[
        "raw"
    ]
    assert "SENTINEL" not in repr(raw)
    assert raw["list"]["CargoType"] == "Parcel"
    assert raw["list"]["TrackingStatusCode"] == "5"
    assert "createdAt" not in raw["shipment"]
    assert raw["tracking"]["deliveryType"] == "Division"


def test_safe_value_checks():
    assert safe_code(5) and safe_code("106") and not safe_code("5a")
    assert not safe_code(True) and not safe_code(10_000_000)
    assert safe_date("2026-12-29 10:00:00") and safe_date("2026-12-29T10:00:00Z")
    assert safe_date("0001-01-01 00:00:00") and not safe_date("tomorrow")
    assert not safe_date(5)
    assert safe_enum("CargoReturn") and not safe_enum("two words")
    assert safe_number(1.5) and safe_number("2") and not safe_number("nan")
    assert not safe_number(True) and not safe_number("x") and not safe_number(None)
    assert not safe_number(float("inf"))
    assert safe_bool(False) and not safe_bool(0)


def test_status_codes_must_be_digits():
    listed = row(IN_A, "SENTINEL")
    parcel = normalize_parcel(_listing(incoming=listed), None)
    assert parcel["status"] is ParcelStatus.UNKNOWN


def test_contents_join_every_seat():
    details = item(IN_A)
    details["parcels"] = [
        {"parcelDescription": "Books"},
        {"parcelDescription": "Lamp"},
        {"parcelDescription": "Books"},
    ]
    parcel = normalize_parcel(
        _listing(incoming=row(IN_A, CargoDescription="")), details
    )
    assert parcel["contents"] == "Books; Lamp"


def test_an_unknown_delivery_type_that_is_text_is_not_logged(caplog):
    details = item(IN_A, deliveryType="SENTINEL free text")
    normalize_parcel(_listing(incoming=row(IN_A)), details)
    assert "SENTINEL" not in caplog.text
    assert "<not an identifier>" in caplog.text
