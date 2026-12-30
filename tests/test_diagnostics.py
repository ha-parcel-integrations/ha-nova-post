"""Tests for Nova Post diagnostics."""

import json
from unittest.mock import MagicMock

from custom_components.nova_post.diagnostics import async_get_config_entry_diagnostics
from tests.account.payloads import hop, item, row, shipment
from tests.sessions import account_entry, account_session, setup_account


async def test_diagnostics_redacts_and_counts(hass):
    """Diagnostics get pasted into public issues — nothing identifying may survive."""
    entry = MagicMock()
    entry.options = {"parcels": [{"tracking_code": "20450000000001"}]}
    entry.runtime_data.coordinator.data = [
        {
            "barcode": "20450000000001",
            "sender": None,
            "receiver": None,
            "contents": "Running shoes",
            "status": "out_for_delivery",
            "pickup_point": "Example Branch 1",
            "raw": {
                "number": "20450000000001",
                "sender": {"country_code": "CN", "latitude": 22.7, "longitude": 113.5},
                "recipient": {"country_code": "MD", "settlement": "Chișinău"},
                "tracking": [
                    {
                        "number": "20450000000001",
                        "code": "5",
                        "event_name": "In transit",
                        "division_name": "Example Branch 1",
                        "settlement_name": "Example City B",
                        "post_code": "MD-2069",
                        "division_coordinates": {"latitude": 47.0, "longitude": 28.8},
                    }
                ],
                "alternative_numbers": ["20450000000001", "SHCN8143247690"],
                "parcels": [
                    {
                        "number": "20450000000001",
                        "parcel_description": "example contents",
                        "insurance_cost": 98.62,
                        "insurance_cost_currency_code": "MDL",
                    }
                ],
            },
        }
    ]
    entry.runtime_data.coordinator.delivered = []
    entry.runtime_data.coordinator.delivered_codes = set()

    result = await async_get_config_entry_diagnostics(hass, entry)

    assert result["counts"] == {
        "incoming_active": 1,
        "delivered": 0,
        "skipped_from_fetch": 0,
    }
    # tracking codes and payload PII are redacted, at every nesting level
    assert result["entry_options"]["parcels"][0]["tracking_code"] == "**REDACTED**"
    assert result["incoming"][0]["contents"] == "**REDACTED**"
    assert result["incoming"][0]["barcode"] == "**REDACTED**"
    assert result["incoming"][0]["pickup_point"] == "**REDACTED**"
    raw = result["incoming"][0]["raw"]
    assert raw["number"] == "**REDACTED**"
    # sender/recipient are redacted as whole blocks — they carry GPS
    # coordinates, which is narrower than any address.
    assert raw["sender"] == "**REDACTED**"
    assert raw["recipient"] == "**REDACTED**"
    assert raw["alternative_numbers"] == "**REDACTED**"
    hop = raw["tracking"][0]
    assert hop["number"] == "**REDACTED**"
    assert hop["division_name"] == "**REDACTED**"
    assert hop["settlement_name"] == "**REDACTED**"
    assert hop["post_code"] == "**REDACTED**"
    assert hop["division_coordinates"] == "**REDACTED**"
    parcel = raw["parcels"][0]
    assert parcel["number"] == "**REDACTED**"
    assert parcel["parcel_description"] == "**REDACTED**"
    assert parcel["insurance_cost"] == "**REDACTED**"
    assert parcel["insurance_cost_currency_code"] == "**REDACTED**"
    # non-identifying fields survive, or the diagnostics would be useless
    assert result["incoming"][0]["status"] == "out_for_delivery"
    assert hop["code"] == "5"
    assert hop["event_name"] == "In transit"


async def test_account_diagnostics_hide_every_secret_and_personal_value(hass):
    """Checked on the final serialised output, with sentinel values."""
    number = "20450000000321"
    sentinels = {
        "key": "SENTINEL-APIKEY-0123456789abcdef012345",
        "cp": "SENTINEL-COUNTERPARTY",
        "cl": "SENTINEL-CLIENTREF",
        "phone": "SENTINEL-PHONE",
        "name": "SENTINEL-NAME",
        "street": "SENTINEL-STREET",
        "branch": "SENTINEL-BRANCH",
        "city": "SENTINEL-CITY",
        "contents": "SENTINEL-CONTENTS",
        "unknown": "SENTINEL-UNKNOWN-FIELD",
        "status_name": "SENTINEL STATUS NAME",
        "shipment_status": "SENTINEL SHIPMENT STATUS",
        "event": "SENTINEL EVENT TEXT",
        "enum": "SENTINEL ENUM TEXT",
        "out_name": "SENTINEL-OUTGOING-NAME",
    }
    listed = row(
        number,
        CargoDescription=sentinels["contents"],
        CounterpartySenderDescription=sentinels["name"],
        PhoneRecipient=sentinels["phone"],
        RecipientAddress=sentinels["street"],
        BrandNewField=sentinels["unknown"],
        TrackingStatusName=sentinels["status_name"],
        ServiceType=sentinels["enum"],
    )
    sent = row(
        "20450000000322",
        TypeOfDocument="Outgoing",
        CounterpartyRecipientDescription=sentinels["out_name"],
        CargoType=sentinels["enum"],
    )
    created = shipment(
        number,
        sender={"name": sentinels["name"], "phone": sentinels["phone"]},
        recipient={"address": sentinels["street"]},
        status=sentinels["shipment_status"],
    )
    details = item(
        number,
        recipientName=sentinels["name"],
        history=[
            hop(
                "5",
                "2026-12-29T08:00:00Z",
                divisionName=sentinels["branch"],
                settlementName=sentinels["city"],
                event=sentinels["event"],
            )
        ],
    )
    details["parcels"][0]["parcelDescription"] = sentinels["contents"]
    entry = account_entry(
        key=sentinels["key"],
        counterparty_ref=sentinels["cp"],
        client_id=sentinels["cl"],
        include_history=True,
    )
    await setup_account(
        hass,
        account_session(
            incoming=[listed],
            outgoing=[sent],
            shipments_out=[created],
            tracking={number: details},
        ),
        entry,
    )

    result = await async_get_config_entry_diagnostics(hass, entry)
    text = json.dumps(result, default=str)

    for value in (*sentinels.values(), number):
        assert value not in text, value
    # The title carries the id's last 4 characters ("ARTY"): not shown either.
    assert entry.title.endswith("(ARTY)")
    assert "ARTY" not in text and entry.title not in text
    assert result["counts"]["incoming_active"] == 1
    assert result["sources"]["incoming"]["state"] == "ok"
    assert set(result) >= {"outgoing", "delivered_outgoing", "payloads"}
    # An unknown field keeps its name, never its value.
    assert result["payloads"]["incoming"][0]["BrandNewField"] == "**REDACTED**"
    # Codes and dates stay readable for debugging the mapping.
    assert result["payloads"]["incoming"][0]["TrackingStatusCode"] == "5"
    assert result["payloads"]["tracking"][0]["currentStatus"]["statusCode"] == 5
    assert result["payloads"]["incoming"][0]["TrackingStatusName"] == "**REDACTED**"
    assert result["counts"]["outgoing_active"] == 1
    # The canonical status text stays.
    assert result["incoming"][0]["raw_status"] == "In transit"
    assert result["last_attempt"]["ok"] is True
    # Which API the account uses is shown, not personal.
    assert result["region"] == "ukraine"
    assert result["entry_data"]["region"] == "ukraine"
