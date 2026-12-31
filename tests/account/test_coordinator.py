"""Tests for the account coordinator: sources, directions, events and failures."""

from datetime import datetime, timedelta
import logging
from unittest.mock import patch

from homeassistant.const import CONF_API_KEY
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nova_post.account.client import NovaPostAccountApiClient
from custom_components.nova_post.account.coordinator import NovaPostAccountCoordinator
from custom_components.nova_post.const import (
    CARRIER_TZ,
    CONF_CLIENT_ID,
    CONF_COUNTERPARTY_REF,
    CONF_DELIVERED_FILTER_AMOUNT,
    CONF_DELIVERED_FILTER_TYPE,
    CONF_INCLUDE_HISTORY,
    CONF_REGION,
    DOMAIN,
    REGION_INTERNATIONAL,
    REGION_UKRAINE,
    ParcelStatus,
)
from tests.account.payloads import IN_A, IN_B, OUT_A, OUT_B, hop, item, row, shipment
from tests.sessions import (
    AUTH,
    INCOMING,
    OUTGOING,
    SHIPMENTS_IN,
    SHIPMENTS_OUT,
    TRACKING,
    FakeSession,
    account_session,
    foreign_account_session,
    shipments_page,
    tracking_answer,
    ukraine_page,
    ukraine_refused,
)

KEY = "SENTINEL-KEY-0123456789abcdef0123456789"
NOW = datetime(2026, 12, 30, 12, 0, tzinfo=CARRIER_TZ)


@pytest.fixture(autouse=True)
def fixed_now():
    with patch(
        "custom_components.nova_post.account.coordinator.dt_util.now",
        return_value=NOW,
    ):
        yield


def _entry(region: str = REGION_UKRAINE, **options) -> MockConfigEntry:
    data = {CONF_API_KEY: KEY, CONF_REGION: region, CONF_CLIENT_ID: "ref_cl-1"}
    if region == REGION_UKRAINE:
        data[CONF_COUNTERPARTY_REF] = "cp-1"
    return MockConfigEntry(
        domain=DOMAIN,
        title="Nova Post account",
        data=data,
        options={
            CONF_DELIVERED_FILTER_TYPE: "parcels",
            CONF_DELIVERED_FILTER_AMOUNT: 100,
            **options,
        },
        unique_id="counterparty_cp-1" if region == REGION_UKRAINE else "ref_cl-1",
    )


def _coordinator(
    hass, session: FakeSession, region: str = REGION_UKRAINE, **options
) -> NovaPostAccountCoordinator:
    entry = _entry(region, **options)
    entry.add_to_hass(hass)
    client = NovaPostAccountApiClient(session, KEY)  # type: ignore[arg-type]
    return NovaPostAccountCoordinator(hass, client, entry)


async def _poll(coordinator: NovaPostAccountCoordinator) -> list[dict]:
    coordinator.data = await coordinator._async_update_data()
    return coordinator.data


def _events(hass, *names: str) -> list:
    captured: list = []
    for name in names:
        hass.bus.async_listen(f"{DOMAIN}_{name}", captured.append)
    return captured


ALL_EVENTS = (
    "parcel_registered",
    "parcel_status_changed",
    "parcel_delivered",
    "parcel_delivery_time_changed",
    "outgoing_parcel_status_changed",
    "outgoing_parcel_delivered",
)


def _barcodes(parcels: list[dict]) -> list[str]:
    return [p["barcode"] for p in parcels]


# ---------------------------------------------------------------------------
# A good poll
# ---------------------------------------------------------------------------


async def test_first_poll_splits_both_directions_silently(hass):
    session = account_session(
        incoming=[row(IN_A), row(IN_B, "9", ReceivingDateTime="2026-12-29 10:00:00")],
        outgoing=[row(OUT_A)],
        shipments_out=[shipment(OUT_B, "10")],
        tracking={IN_A: item(IN_A)},
    )
    coordinator = _coordinator(hass, session)
    events = _events(hass, *ALL_EVENTS)

    data = await _poll(coordinator)
    await hass.async_block_till_done()

    assert _barcodes(data) == [IN_A]
    assert _barcodes(coordinator.delivered) == [IN_B]
    assert _barcodes(coordinator.outgoing) == [OUT_A]
    assert _barcodes(coordinator.delivered_outgoing) == [OUT_B]
    assert coordinator.known_codes == {IN_A, IN_B, OUT_A, OUT_B}
    assert events == []  # the first poll is the baseline
    assert coordinator.last_success_time is not None
    assert {k: v["state"] for k, v in coordinator.source_status.items()} == {
        "incoming": "ok",
        "outgoing": "ok",
        "shipments_incoming": "ok",
        "shipments_outgoing": "ok",
        "tracking": "ok",
    }
    assert set(coordinator.payloads) == {
        "incoming",
        "outgoing",
        "shipments_incoming",
        "shipments_outgoing",
        "tracking",
    }
    # Polling never stops for an account: new parcels appear by themselves.
    assert coordinator.update_interval is not None


async def test_an_empty_account_keeps_polling(hass):
    coordinator = _coordinator(hass, account_session())
    assert await _poll(coordinator) == []
    assert coordinator.current_tier_minutes is not None
    assert coordinator.update_interval is not None


async def test_status_changes_fire_events_for_both_directions(hass):
    session = account_session(
        incoming=[row(IN_A, "4")], outgoing=[row(OUT_A, "4"), row(OUT_B, "4")]
    )
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)
    events = _events(hass, *ALL_EVENTS)

    session.set(
        INCOMING,
        ukraine_page([row(IN_A, "101"), row(IN_B, "4"), row("20450000000103", "9")]),
    )
    session.set(OUTGOING, ukraine_page([row(OUT_A, "7"), row(OUT_B, "9")]))
    await _poll(coordinator)
    await hass.async_block_till_done()

    fired = {
        (e.event_type.removeprefix(f"{DOMAIN}_"), e.data["barcode"]) for e in events
    }
    assert fired == {
        ("parcel_status_changed", IN_A),
        ("parcel_registered", IN_B),
        ("outgoing_parcel_status_changed", OUT_A),
        ("outgoing_parcel_delivered", OUT_B),
    }
    assert coordinator.data[0]["url"].startswith("https://novaposhta.ua/tracking/")
    changed = next(e for e in events if e.data["barcode"] == OUT_A)
    assert changed.data["old_status"] == ParcelStatus.IN_TRANSIT
    assert changed.data["new_status"] == ParcelStatus.AT_PICKUP_POINT
    assert "device_id" in changed.data


async def test_a_direction_only_change_is_silent(hass):
    session = account_session(outgoing=[row(IN_A, "4")])
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)
    assert _barcodes(coordinator.outgoing) == [IN_A]
    events = _events(hass, *ALL_EVENTS)

    # Now also in the incoming list: incoming wins, and that is not news.
    session.set(INCOMING, ukraine_page([row(IN_A, "5")]))
    await _poll(coordinator)
    await hass.async_block_till_done()
    assert _barcodes(coordinator.data) == [IN_A]
    assert coordinator.outgoing == []
    assert events == []


async def test_a_redirect_replaces_its_predecessor(hass):
    session = account_session(incoming=[row(IN_A, "5")])
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)

    session.set(
        INCOMING,
        ukraine_page([row(IN_A, "5", LinkedEWs=[{"Number": IN_B}])]),
    )
    session.set(
        OUTGOING,
        ukraine_page(
            [row(IN_B, "4", OwnerDocumentType="Redirecting", TypeOfDocument="Outgoing")]
        ),
    )
    await _poll(coordinator)
    assert _barcodes(coordinator.data) == [IN_B]
    assert coordinator.outgoing == []


async def test_deleted_and_old_shipments_are_left_out(hass):
    session = account_session(
        shipments_out=[
            shipment(OUT_A, deletedAt="2026-12-29T00:00:00Z"),
            shipment(OUT_B, createdAt="2026-01-01T00:00:00Z", dateTime=None),
        ]
    )
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)
    assert coordinator.outgoing == []
    assert coordinator.known_codes == frozenset()


async def test_a_waybill_deleted_by_status_is_left_out(hass):
    """The by-phone lists have no ``deletedAt``: code 2 says it."""
    unscanned = shipment(OUT_B, status="Deleted", onlineTracking=[])
    session = account_session(
        incoming=[row(IN_A), row(IN_B)],
        outgoing=[row(OUT_A, "2")],
        shipments_out=[unscanned],
    )
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)
    assert sorted(_barcodes(coordinator.data)) == [IN_A, IN_B]
    assert coordinator.outgoing == []

    events = _events(hass, *ALL_EVENTS)
    session.set(INCOMING, ukraine_page([row(IN_A), row(IN_B, "2")]))
    await _poll(coordinator)
    await hass.async_block_till_done()
    assert _barcodes(coordinator.data) == [IN_A]
    assert events == []


async def test_a_deleted_waybill_still_gives_its_successor_a_direction(hass):
    session = account_session(
        outgoing=[
            row(OUT_A, "2", LinkedEWs=[{"Number": OUT_B}]),
            row(OUT_B, OwnerDocumentType="Redirecting"),
        ]
    )
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)
    assert coordinator.data == []
    assert _barcodes(coordinator.outgoing) == [OUT_B]


async def test_history_follows_the_option(hass):
    details = item(IN_A, history=[hop("5", "2026-12-29T08:00:00Z")])
    session = account_session(incoming=[row(IN_A)], tracking={IN_A: details})
    coordinator = _coordinator(hass, session, **{CONF_INCLUDE_HISTORY: True})
    data = await _poll(coordinator)
    assert len(data[0]["history"]) == 1


# ---------------------------------------------------------------------------
# Enrichment
# ---------------------------------------------------------------------------


async def test_tracking_is_asked_in_batches_of_twenty(hass):
    numbers = [f"204500000{index:05d}" for index in range(45)]
    session = account_session(incoming=[row(n) for n in numbers])
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)
    assert [len(c.params) for c in session.calls(TRACKING)] == [20, 20, 5]


async def test_a_delivered_parcel_is_asked_once_more_then_left_alone(hass):
    session = account_session(incoming=[row(IN_A, "5")], tracking={IN_A: item(IN_A)})
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)

    session.set(INCOMING, ukraine_page([row(IN_A, "9", updated="2026-12-30 09:00:00")]))
    session.set(
        TRACKING,
        tracking_answer({IN_A: item(IN_A, 9, status_date="2026-12-30T08:00:00Z")}),
    )
    await _poll(coordinator)
    assert _barcodes(coordinator.delivered) == [IN_A]
    asked = len(session.calls(TRACKING))

    await _poll(coordinator)
    assert len(session.calls(TRACKING)) == asked
    # The kept details still shape the parcel.
    assert coordinator.delivered[0]["weight"] == 0.36


async def test_a_failed_last_fetch_is_retried(hass, caplog):
    session = account_session(incoming=[row(IN_A, "5")], tracking={IN_A: item(IN_A)})
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)

    session.set(INCOMING, ukraine_page([row(IN_A, "9", updated="2026-12-30 09:00:00")]))
    session.set(TRACKING, (502, None))
    await _poll(coordinator)
    assert coordinator.source_status["tracking"]["state"] == "failed"
    assert "tracking details unavailable" in caplog.text
    # The cached details are kept meanwhile.
    assert coordinator.delivered[0]["weight"] == 0.36

    session.set(TRACKING, tracking_answer({IN_A: item(IN_A, 9)}))
    before = len(session.calls(TRACKING))
    await _poll(coordinator)
    assert len(session.calls(TRACKING)) == before + 1
    assert coordinator.source_status["tracking"]["state"] == "ok"


async def test_details_of_a_parcel_gone_from_the_lists_are_pruned(hass):
    session = account_session(incoming=[row(IN_A)], tracking={IN_A: item(IN_A)})
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)
    assert coordinator.payloads["tracking"]
    session.set(INCOMING, ukraine_page([]))
    await _poll(coordinator)
    assert coordinator.payloads["tracking"] == []
    assert coordinator.data == []


# ---------------------------------------------------------------------------
# Partial data
# ---------------------------------------------------------------------------


async def test_the_incoming_list_is_required(hass):
    session = account_session(incoming=[row(IN_A)])
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)

    session.set(INCOMING, (500, None))
    with pytest.raises(UpdateFailed):
        await _poll(coordinator)
    # nothing published
    assert _barcodes(coordinator.data) == [IN_A]


async def test_a_failed_optional_list_keeps_its_rows_and_warns_once(hass, caplog):
    session = account_session(outgoing=[row(OUT_A)], shipments_out=[shipment(OUT_B)])
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)

    session.set(OUTGOING, (500, None))
    session.set(SHIPMENTS_OUT, (500, None))
    await _poll(coordinator)
    await _poll(coordinator)
    assert sorted(_barcodes(coordinator.outgoing)) == [OUT_A, OUT_B]
    assert coordinator.source_status["outgoing"]["state"] == "failed"
    assert coordinator.source_status["shipments_outgoing"]["state"] == "failed"
    assert caplog.text.count("Nova Post outgoing list unavailable") == 1
    assert caplog.text.count("Nova Post shipments_outgoing list unavailable") == 1

    caplog.clear()
    session.set(OUTGOING, ukraine_page([row(OUT_A)]))
    await _poll(coordinator)
    assert "outgoing list is answering again" in caplog.text


async def test_a_recovered_source_is_a_silent_baseline(hass):
    session = account_session(incoming=[row(IN_A)])
    session.set(OUTGOING, (500, None))
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)
    await _poll(coordinator)
    events = _events(hass, *ALL_EVENTS)

    # The outgoing list answers for the first time: what only it has is old
    # news, but a brand-new parcel the healthy incoming list has too is news.
    session.set(
        OUTGOING, ukraine_page([row(OUT_A), row(IN_B, TypeOfDocument="Incoming")])
    )
    session.set(INCOMING, ukraine_page([row(IN_A), row(IN_B)]))
    await _poll(coordinator)
    await hass.async_block_till_done()
    assert [(e.event_type, e.data["barcode"]) for e in events] == [
        (f"{DOMAIN}_parcel_registered", IN_B)
    ]
    assert _barcodes(coordinator.outgoing) == [OUT_A]
    events.clear()

    # From then on it is news again.
    session.set(OUTGOING, ukraine_page([row(OUT_A, "7")]))
    session.set(INCOMING, ukraine_page([row(IN_A)]))
    await _poll(coordinator)
    await hass.async_block_till_done()
    assert [e.data["barcode"] for e in events] == [OUT_A]


async def test_a_list_cut_at_the_page_cap_drops_nothing(hass, caplog):
    session = account_session(incoming=[row(IN_A), row(IN_B)])
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)

    session.set(INCOMING, ukraine_page([row(IN_B)], total=10_000))
    await _poll(coordinator)
    assert sorted(_barcodes(coordinator.data)) == [IN_A, IN_B]
    assert coordinator.source_status["incoming"]["state"] == "incomplete"
    assert "more than 5 pages" in caplog.text

    # A complete answer is the only one that removes a parcel.
    session.set(INCOMING, ukraine_page([row(IN_B)]))
    await _poll(coordinator)
    assert _barcodes(coordinator.data) == [IN_B]


# ---------------------------------------------------------------------------
# A key the Ukrainian API refuses
# ---------------------------------------------------------------------------


async def test_a_ukrainian_key_refused_at_runtime_falls_back_to_the_international_lists(
    hass, caplog
):
    session = foreign_account_session(
        shipments_in=[shipment(IN_A)], shipments_out=[shipment(OUT_A)]
    )
    coordinator = _coordinator(hass, session)
    events = _events(hass, *ALL_EVENTS)
    await _poll(coordinator)
    await _poll(coordinator)
    assert _barcodes(coordinator.data) == [IN_A]
    assert _barcodes(coordinator.outgoing) == [OUT_A]
    assert session.calls(OUTGOING) == []
    status = coordinator.source_status
    assert status["incoming"]["state"] == "unsupported"
    assert status["outgoing"]["state"] == "unsupported"
    assert status["shipments_incoming"]["state"] == "ok"
    assert status["shipments_outgoing"]["state"] == "ok"
    # One warning per by-phone list, however many polls.
    assert caplog.text.count("does not open the Ukrainian API") == 2
    # The key itself was checked each time the Ukrainian API refused it.
    assert len(session.calls(AUTH)) >= 2
    # /shipments is never asked unfiltered.
    assert session.calls(SHIPMENTS_IN) and session.calls(SHIPMENTS_OUT)

    # A new incoming parcel there is news like anywhere else.
    session.set(SHIPMENTS_IN, shipments_page([shipment(IN_A), shipment(IN_B)]))
    await _poll(coordinator)
    await hass.async_block_till_done()
    assert [(e.event_type, e.data["barcode"]) for e in events] == [
        (f"{DOMAIN}_parcel_registered", IN_B)
    ]

    # The outgoing one stays optional: its failure keeps its rows.
    session.set(SHIPMENTS_OUT, (500, None))
    await _poll(coordinator)
    assert _barcodes(coordinator.outgoing) == [OUT_A]

    # The incoming one is now the required source: its failure fails the poll.
    session.set(SHIPMENTS_IN, (500, None))
    with pytest.raises(UpdateFailed):
        await _poll(coordinator)
    assert coordinator.source_status["shipments_incoming"]["state"] == "failed"


# ---------------------------------------------------------------------------
# An international account: the international API only
# ---------------------------------------------------------------------------


async def test_an_international_account_reads_only_the_international_lists(hass):
    session = account_session(
        incoming=[row(IN_B)],  # would be read by a Ukrainian account
        shipments_in=[shipment(IN_A)],
        shipments_out=[shipment(OUT_A)],
        tracking={IN_A: item(IN_A)},
    )
    coordinator = _coordinator(hass, session, REGION_INTERNATIONAL)
    events = _events(hass, *ALL_EVENTS)
    await _poll(coordinator)
    assert _barcodes(coordinator.data) == [IN_A]
    assert _barcodes(coordinator.outgoing) == [OUT_A]
    # Never a request to the Ukrainian API, not even a refusal check.
    assert {r.url.split("/")[2] for r in session.requests} == {"api.novapost.com"}
    assert coordinator.region == REGION_INTERNATIONAL
    links = [p["url"] for p in [*coordinator.data, *coordinator.outgoing]]
    assert links
    assert all(url.startswith("https://novapost.com/en-pl/tracking/") for url in links)
    assert set(coordinator.source_status) == {
        "shipments_incoming",
        "shipments_outgoing",
        "tracking",
    }
    assert set(coordinator.payloads) == {
        "shipments_incoming",
        "shipments_outgoing",
        "tracking",
    }

    # A new parcel is news there too.
    session.set(SHIPMENTS_IN, shipments_page([shipment(IN_A), shipment(IN_B)]))
    await _poll(coordinator)
    await hass.async_block_till_done()
    assert [(e.event_type, e.data["barcode"]) for e in events] == [
        (f"{DOMAIN}_parcel_registered", IN_B)
    ]


async def test_an_international_account_requires_the_incoming_list_only(hass, caplog):
    session = account_session(
        shipments_in=[shipment(IN_A)], shipments_out=[shipment(OUT_A)]
    )
    coordinator = _coordinator(hass, session, REGION_INTERNATIONAL)
    await _poll(coordinator)

    # Outgoing is optional: its failure keeps its rows.
    session.set(SHIPMENTS_OUT, (500, None))
    await _poll(coordinator)
    assert _barcodes(coordinator.outgoing) == [OUT_A]
    assert coordinator.source_status["shipments_outgoing"]["state"] == "failed"
    session.set(SHIPMENTS_OUT, FILTER_REFUSED)
    await _poll(coordinator)
    assert coordinator.source_status["shipments_outgoing"]["state"] == "unsupported"

    # Incoming is required: its failure fails the poll, with a fixed text.
    session.set(SHIPMENTS_IN, (500, None))
    with pytest.raises(UpdateFailed) as err:
        await _poll(coordinator)
    assert str(err.value) == "Nova Post shipments_incoming list unavailable: HTTP 500"
    session.set(SHIPMENTS_IN, FILTER_REFUSED)
    with pytest.raises(UpdateFailed) as err:
        await _poll(coordinator)
    assert str(err.value) == (
        "Nova Post shipments_incoming list unavailable: types filter refused"
    )
    assert _barcodes(coordinator.data) == [IN_A]
    assert {r.url.split("/")[2] for r in session.requests} == {"api.novapost.com"}


async def test_a_ukrainian_account_requires_the_by_phone_incoming_list(hass):
    session = account_session(incoming=[row(IN_A)], shipments_in=[shipment(IN_B)])
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)
    # The international incoming list answering does not save the poll.
    session.set(INCOMING, (500, None))
    with pytest.raises(UpdateFailed):
        await _poll(coordinator)
    # Its own failure does not fail it while the by-phone one answers.
    session.set(INCOMING, ukraine_page([row(IN_A)]))
    session.set(SHIPMENTS_IN, FILTER_REFUSED)
    await _poll(coordinator)
    assert coordinator.source_status["shipments_incoming"]["state"] == "unsupported"


async def test_the_international_incoming_list_is_optional_beside_the_by_phone_one(
    hass, caplog
):
    session = account_session(incoming=[row(IN_A)], shipments_in=[shipment(IN_B)])
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)
    assert sorted(_barcodes(coordinator.data)) == [IN_A, IN_B]

    session.set(SHIPMENTS_IN, (500, None))
    await _poll(coordinator)
    assert sorted(_barcodes(coordinator.data)) == [IN_A, IN_B]
    assert coordinator.source_status["shipments_incoming"]["state"] == "failed"
    assert caplog.text.count("shipments_incoming list unavailable") == 1


FILTER_REFUSED = (422, {"errors": {"types": "The selected types is invalid."}})


async def test_a_refused_filter_makes_an_optional_list_unsupported(hass, caplog):
    session = account_session(
        incoming=[row(IN_A)],
        shipments_in=[shipment(IN_B)],
        shipments_out=[shipment(OUT_A)],
    )
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)

    session.set(SHIPMENTS_IN, FILTER_REFUSED)
    session.set(SHIPMENTS_OUT, FILTER_REFUSED)
    await _poll(coordinator)
    await _poll(coordinator)
    status = coordinator.source_status
    assert status["shipments_incoming"]["state"] == "unsupported"
    assert status["shipments_outgoing"]["state"] == "unsupported"
    # Not a reauth, and what the lists said before stays.
    assert sorted(_barcodes(coordinator.data)) == [IN_A, IN_B]
    assert _barcodes(coordinator.outgoing) == [OUT_A]
    assert caplog.text.count("shipments_incoming list no longer accepts") == 1
    assert caplog.text.count("shipments_outgoing list no longer accepts") == 1

    # Once the filter works again, a new refusal warns again.
    session.set(SHIPMENTS_IN, shipments_page([shipment(IN_B)]))
    await _poll(coordinator)
    assert coordinator.source_status["shipments_incoming"]["state"] == "ok"
    session.set(SHIPMENTS_IN, FILTER_REFUSED)
    await _poll(coordinator)
    assert caplog.text.count("shipments_incoming list no longer accepts") == 2


async def test_a_refused_filter_on_the_required_list_fails_the_poll(hass):
    session = foreign_account_session(shipments_out=[shipment(OUT_A)])
    session.set(SHIPMENTS_IN, FILTER_REFUSED)
    coordinator = _coordinator(hass, session)
    with pytest.raises(UpdateFailed, match="shipments_incoming list unavailable"):
        await _poll(coordinator)
    assert coordinator.source_status["shipments_incoming"]["state"] == "unsupported"

    # Without the required list nothing was published; the other works.
    session.set(SHIPMENTS_IN, shipments_page([]))
    session.set(SHIPMENTS_OUT, FILTER_REFUSED)
    await _poll(coordinator)
    assert coordinator.source_status["shipments_outgoing"]["state"] == "unsupported"
    # Never opened: no rows at all.
    assert coordinator.source_status["shipments_outgoing"]["rows"] is None


async def test_an_empty_403_from_the_authorization_is_no_reauth(hass):
    """Live, a valid key can get it; only a body that refuses the key asks again."""
    session = account_session(shipments_in=[shipment(IN_A)])
    session.set(AUTH, (403, {"errors": {"errorMessage": []}}))
    coordinator = _coordinator(hass, session, REGION_INTERNATIONAL)
    with pytest.raises(UpdateFailed):
        await _poll(coordinator)
    # On a Ukrainian account the international lists are optional: the poll
    # goes on, the key is not questioned.
    ukrainian = _coordinator(hass, account_session(incoming=[row(IN_A)]))
    ukrainian._account._session.set(AUTH, (403, {"errors": {"errorMessage": []}}))
    assert _barcodes(await _poll(ukrainian)) == [IN_A]

    session.set(AUTH, (403, {"errors": {"errorMessage": "API key revoked"}}))
    with pytest.raises(ConfigEntryAuthFailed):
        await _poll(coordinator)


async def test_ukraine_refused_and_international_refused_is_a_reauth(hass):
    session = account_session()
    session.set(INCOMING, ukraine_refused())
    session.set(AUTH, (422, {"errors": {"errorMessage": "API key expired"}}))
    coordinator = _coordinator(hass, session)
    with pytest.raises(ConfigEntryAuthFailed):
        await _poll(coordinator)


async def test_ukraine_refused_and_international_down_is_an_ordinary_failure(hass):
    session = account_session()
    session.set(INCOMING, ukraine_refused())
    session.set(AUTH, (503, None))
    coordinator = _coordinator(hass, session)
    with pytest.raises(UpdateFailed):
        await _poll(coordinator)


# ---------------------------------------------------------------------------
# Fatal errors from any stage
# ---------------------------------------------------------------------------


async def test_a_refused_key_while_tracking_fails_the_poll(hass):
    session = account_session(incoming=[row(IN_A)])
    session.set(AUTH, (401, None))
    coordinator = _coordinator(hass, session)
    with pytest.raises(ConfigEntryAuthFailed):
        await _poll(coordinator)


@pytest.mark.parametrize("route", [OUTGOING, SHIPMENTS_IN, SHIPMENTS_OUT, TRACKING])
async def test_a_429_anywhere_fails_the_poll_with_retry_after(hass, route):
    session = account_session(incoming=[row(IN_A)])
    session.set(route, (429, None, {"Retry-After": "90"}))
    coordinator = _coordinator(hass, session)
    with pytest.raises(UpdateFailed) as err:
        await _poll(coordinator)
    assert err.value.retry_after == 90


async def test_a_429_without_retry_after_backs_off_and_resets(hass):
    session = account_session()
    session.set(INCOMING, (429, None))
    coordinator = _coordinator(hass, session)
    waits = []
    for _ in range(3):
        with pytest.raises(UpdateFailed) as err:
            await _poll(coordinator)
        waits.append(err.value.retry_after)
    assert waits == [120, 240, 480]

    session.set(INCOMING, ukraine_page([]))
    await _poll(coordinator)
    session.set(INCOMING, (429, None))
    with pytest.raises(UpdateFailed) as err:
        await _poll(coordinator)
    assert err.value.retry_after == 120


async def test_failures_never_log_the_key(hass, caplog):
    caplog.set_level(logging.DEBUG)
    echoed = f"https://api.example/?apiKey={KEY}"
    session = account_session(incoming=[row(IN_A)])
    session.set(TRACKING, (500, {"errors": {"errorMessage": echoed}}))
    session.set(
        OUTGOING,
        (200, {"success": False, "errors": [echoed], "errorCodes": [echoed, 42]}),
    )
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)
    session.set(INCOMING, (500, None))
    with pytest.raises(UpdateFailed) as err:
        await _poll(coordinator)
    assert KEY not in caplog.text
    assert KEY not in str(err.value)
    # No request URL of either API (the issue link is fine).
    assert "api.nov" not in caplog.text


# ---------------------------------------------------------------------------
# Contents
# ---------------------------------------------------------------------------


async def test_reapply_contents_covers_every_list_and_restores_the_carrier_text(hass):
    session = account_session(
        incoming=[row(IN_A), row(IN_B, "9", ReceivingDateTime="2026-12-29 10:00:00")],
        outgoing=[row(OUT_A), row(OUT_B, "9", ReceivingDateTime="2026-12-29 10:00:00")],
    )
    coordinator = _coordinator(hass, session)
    await coordinator.contents_store.async_load()
    await _poll(coordinator)
    store = coordinator.contents_store

    for code in (IN_A, IN_B, OUT_A, OUT_B):
        store.async_set(code, f"mine {code}")
    coordinator.async_reapply_contents()
    for parcels in (
        coordinator.data,
        coordinator.delivered,
        coordinator.outgoing,
        coordinator.delivered_outgoing,
    ):
        assert parcels[0]["contents"] == f"mine {parcels[0]['barcode']}"

    store.async_set(OUT_A, None)
    coordinator.async_reapply_contents()
    assert coordinator.outgoing[0]["contents"] == "Books"


# ---------------------------------------------------------------------------
# Incomplete and refused lists, and what counts as news
# ---------------------------------------------------------------------------


async def test_a_row_without_a_number_makes_its_list_incomplete(hass, caplog):
    session = account_session(incoming=[row(IN_A), row(IN_B)])
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)

    session.set(INCOMING, ukraine_page([row(IN_B), {"Number": ""}, "junk"]))
    await _poll(coordinator)
    await _poll(coordinator)
    assert sorted(_barcodes(coordinator.data)) == [IN_A, IN_B]
    assert coordinator.source_status["incoming"]["state"] == "incomplete"
    assert caplog.text.count("2 row(s) without a usable number") == 1


async def test_the_cap_warning_repeats_only_after_a_complete_list(hass, caplog):
    session = account_session(incoming=[row(IN_A)])
    session.set(INCOMING, ukraine_page([row(IN_A)], total=10_000))
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)
    await _poll(coordinator)
    assert caplog.text.count("more than 5 pages") == 1
    session.set(INCOMING, ukraine_page([row(IN_A)]))
    await _poll(coordinator)
    session.set(INCOMING, ukraine_page([row(IN_A)], total=10_000))
    await _poll(coordinator)
    assert caplog.text.count("more than 5 pages") == 2


async def test_a_malformed_later_page_after_a_good_poll_keeps_every_parcel(hass):
    session = account_session(incoming=[row(IN_A), row(IN_B)])
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)
    session.set(
        INCOMING, [ukraine_page([row(IN_A)], total=150), ukraine_page([], total=150)]
    )
    with pytest.raises(UpdateFailed):
        await _poll(coordinator)
    assert sorted(_barcodes(coordinator.data)) == [IN_A, IN_B]
    assert coordinator.source_status["incoming"]["state"] == "failed"
    assert coordinator.last_attempt["ok"] is False


async def test_a_refusal_after_the_key_worked_keeps_the_by_phone_rows(hass):
    session = account_session(incoming=[row(IN_A)], outgoing=[row(OUT_A)])
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)

    session.set(INCOMING, ukraine_refused())
    await _poll(coordinator)
    assert _barcodes(coordinator.data) == [IN_A]
    assert _barcodes(coordinator.outgoing) == [OUT_A]
    assert coordinator.source_status["incoming"]["state"] == "refused"
    assert coordinator.source_status["outgoing"]["state"] == "refused"
    # The international API judged the key.
    assert session.calls(AUTH)


async def test_a_refusal_on_the_outgoing_list_checks_the_key(hass):
    session = account_session(incoming=[row(IN_A)], outgoing=[row(OUT_A)])
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)
    before = len(session.calls(AUTH))

    session.set(OUTGOING, ukraine_refused())
    await _poll(coordinator)
    assert len(session.calls(AUTH)) == before + 1
    assert coordinator.source_status["outgoing"]["state"] == "refused"
    assert _barcodes(coordinator.outgoing) == [OUT_A]

    session.set(AUTH, (422, {"errors": {"errorMessage": "API key expired"}}))
    with pytest.raises(ConfigEntryAuthFailed):
        await _poll(coordinator)


async def test_each_refused_by_phone_list_warns_once_until_it_answers(hass, caplog):
    session = account_session(incoming=[row(IN_A)], outgoing=[row(OUT_A)])
    session.set(OUTGOING, ukraine_refused())
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)
    await _poll(coordinator)
    incoming_text = "Ukrainian API's incoming list"
    outgoing_text = "Ukrainian API's outgoing list"
    assert caplog.text.count(outgoing_text) == 1
    assert incoming_text not in caplog.text
    assert _barcodes(coordinator.data) == [IN_A]

    # The incoming list refused later still warns.
    session.set(INCOMING, ukraine_refused())
    await _poll(coordinator)
    await _poll(coordinator)
    assert caplog.text.count(incoming_text) == 1
    assert caplog.text.count(outgoing_text) == 1

    # Its recovery is logged, and a new refusal is news again.
    session.set(INCOMING, ukraine_page([row(IN_A)]))
    caplog.set_level(logging.INFO)
    await _poll(coordinator)
    assert "incoming list is answering again" in caplog.text
    assert "outgoing list is answering again" not in caplog.text
    session.set(INCOMING, ukraine_refused())
    await _poll(coordinator)
    assert caplog.text.count(incoming_text) == 2
    assert caplog.text.count(outgoing_text) == 1


async def test_a_failing_international_list_still_ages_and_deletes(hass):
    """Kept rows leave the window too, and a cut list can still delete one."""
    session = account_session(
        incoming=[row(IN_A)], shipments_out=[shipment(OUT_A), shipment(OUT_B)]
    )
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)
    assert sorted(_barcodes(coordinator.outgoing)) == [OUT_A, OUT_B]

    # Cut at the cap, so nothing is dropped, except what it says is deleted.
    deleted = shipment(OUT_A, deletedAt="2026-12-30T00:00:00Z")
    session.set(SHIPMENTS_OUT, shipments_page([deleted], last_page=100))
    await _poll(coordinator)
    assert _barcodes(coordinator.outgoing) == [OUT_B]

    session.set(SHIPMENTS_OUT, (500, None))
    with patch(
        "custom_components.nova_post.account.coordinator.dt_util.now",
        return_value=NOW + timedelta(days=200),
    ):
        await _poll(coordinator)
    assert coordinator.outgoing == []


async def test_a_delivery_during_an_outage_is_still_news(hass):
    session = account_session(outgoing=[row(OUT_A, "5")])
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)
    events = _events(hass, *ALL_EVENTS)

    session.set(OUTGOING, (500, None))
    await _poll(coordinator)
    session.set(OUTGOING, ukraine_page([row(OUT_A, "9")]))
    await _poll(coordinator)
    await hass.async_block_till_done()
    assert [e.event_type for e in events] == [f"{DOMAIN}_outgoing_parcel_delivered"]


async def test_first_details_after_a_failed_baseline_fetch_are_silent(hass):
    """A stale list row plus failed tracking at start must not fake a delivery."""
    session = account_session(incoming=[row(IN_A, "5")])
    session.set(TRACKING, (502, None))
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)
    events = _events(hass, *ALL_EVENTS)

    session.set(
        TRACKING,
        tracking_answer({IN_A: item(IN_A, 9, status_date="2026-12-30T08:00:00Z")}),
    )
    await _poll(coordinator)
    await hass.async_block_till_done()
    assert events == []
    assert _barcodes(coordinator.delivered) == [IN_A]

    # From then on it is news again.
    session.set(INCOMING, ukraine_page([row(IN_A, "5"), row(IN_B, "5")]))
    session.set(
        TRACKING,
        tracking_answer({IN_B: item(IN_B, 7, status_date="2026-12-30T09:00:00Z")}),
    )
    await _poll(coordinator)
    await hass.async_block_till_done()
    assert {e.event_type for e in events} == {f"{DOMAIN}_parcel_registered"}


async def test_a_tracking_failure_after_the_baseline_is_not_silenced(hass):
    session = account_session(incoming=[row(IN_A, "5")], tracking={IN_A: item(IN_A)})
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)
    events = _events(hass, *ALL_EVENTS)
    session.set(TRACKING, (502, None))
    await _poll(coordinator)
    session.set(
        TRACKING,
        tracking_answer({IN_A: item(IN_A, 9, status_date="2026-12-30T08:00:00Z")}),
    )
    await _poll(coordinator)
    await hass.async_block_till_done()
    assert [e.event_type for e in events] == [f"{DOMAIN}_parcel_delivered"]


async def test_a_direction_change_with_a_status_change_fires_the_new_direction(hass):
    session = account_session(outgoing=[row(IN_A, "4")])
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)
    events = _events(hass, *ALL_EVENTS)

    session.set(INCOMING, ukraine_page([row(IN_A, "7", updated="2026-12-30 09:00:00")]))
    await _poll(coordinator)
    await hass.async_block_till_done()
    assert len(events) == 1
    assert events[0].event_type == f"{DOMAIN}_parcel_status_changed"
    assert events[0].data["old_status"] == ParcelStatus.IN_TRANSIT

    # And back to outgoing with a new status: the outgoing event.
    session.set(INCOMING, ukraine_page([]))
    session.set(OUTGOING, ukraine_page([row(IN_A, "9", updated="2026-12-30 10:00:00")]))
    await _poll(coordinator)
    await hass.async_block_till_done()
    assert events[-1].event_type == f"{DOMAIN}_outgoing_parcel_delivered"


async def test_a_number_the_tracking_route_does_not_know_is_asked_again(hass):
    session = account_session(
        incoming=[row(IN_A, "9", ReceivingDateTime="2026-12-29 10:00:00")]
    )
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)
    await _poll(coordinator)
    # Two 404s: never final, so asked every time.
    assert len(session.calls(TRACKING)) == 2

    session.set(TRACKING, tracking_answer({IN_A: item(IN_A, 9)}))
    await _poll(coordinator)
    await _poll(coordinator)
    assert len(session.calls(TRACKING)) == 3
    assert coordinator.delivered[0]["weight"] == 0.36


async def test_a_carrier_return_back_at_the_sender_fires_no_delivery(hass):
    session = account_session(
        outgoing=[
            row(OUT_A, "5", LinkedEWs=[{"Number": "9"}], TypeOfDocument="Outgoing")
        ]
    )
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)
    events = _events(hass, *ALL_EVENTS)

    back = row("9", "5", OwnerDocumentType="CargoReturn")
    sent = row(OUT_A, "5", LinkedEWs=[{"Number": "9"}], TypeOfDocument="Outgoing")
    session.set(OUTGOING, ukraine_page([sent]))
    session.set(INCOMING, ukraine_page([back]))
    await _poll(coordinator)
    assert coordinator.data[0]["status"] is ParcelStatus.RETURNING

    session.set(
        INCOMING,
        ukraine_page(
            [
                row(
                    "9",
                    "9",
                    OwnerDocumentType="CargoReturn",
                    ReceivingDateTime="2026-12-30 10:00:00",
                    updated="2026-12-30 10:00:00",
                )
            ]
        ),
    )
    await _poll(coordinator)
    await hass.async_block_till_done()
    returned = coordinator.delivered[0]
    assert returned["status"] is ParcelStatus.RETURNING
    assert returned["delivered"] is True
    assert not any(e.event_type.endswith("_delivered") for e in events)


async def test_account_events_carry_no_free_text(hass):
    session = account_session(outgoing=[row(OUT_A, "5")], incoming=[row(IN_A, "5")])
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)
    events = _events(hass, *ALL_EVENTS)
    sentinel = "SENTINEL-PERSONAL-TEXT"
    session.set(
        OUTGOING,
        ukraine_page(
            [row(OUT_A, "7", name="x", ServiceType=sentinel, CargoType=f"{sentinel} y")]
        ),
    )
    session.set(
        TRACKING,
        tracking_answer({IN_A: item(IN_A, 7, deliveryCountry=f"{sentinel} z")}),
    )
    await _poll(coordinator)
    await hass.async_block_till_done()
    assert len(events) == 2
    for event in events:
        assert sentinel not in repr(event.data["raw"])


async def test_a_failure_at_midnight_retries_at_the_daytime_cadence(hass):
    session = account_session(outgoing=[row(OUT_A, "5")])
    coordinator = _coordinator(hass, session)
    await _poll(coordinator)
    session.set(INCOMING, (500, None))
    midnight = datetime(2026, 12, 31, 0, 0, 2, tzinfo=CARRIER_TZ)
    with (
        patch(
            "custom_components.nova_post.account.coordinator.dt_util.now",
            return_value=midnight,
        ),
        pytest.raises(UpdateFailed),
    ):
        await _poll(coordinator)
    assert coordinator.update_interval is not None
    assert coordinator.update_interval.total_seconds() < 3600
    attempt = coordinator.last_attempt
    assert attempt["ok"] is False
    assert attempt["error"].startswith("UpdateFailed: Nova Post incoming list")
    # The outgoing parcel and its baseline are untouched.
    assert _barcodes(coordinator.outgoing) == [OUT_A]


async def test_an_unexpected_error_is_recorded_by_type_only(hass):
    session = account_session()
    coordinator = _coordinator(hass, session)
    with (
        patch.object(coordinator, "_async_poll", side_effect=ValueError(KEY)),
        pytest.raises(ValueError),
    ):
        await coordinator._async_update_data()
    assert coordinator.last_attempt["error"] == "ValueError"
