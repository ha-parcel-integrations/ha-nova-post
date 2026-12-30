"""Made-up account rows and tracking items, shaped like the live answers.

No value here belongs to a real parcel or person.
"""

from __future__ import annotations

from typing import Any

IN_A = "20450000000101"
IN_B = "20450000000102"
OUT_A = "20450000000201"
OUT_B = "20450000000202"
FOREIGN = "20450000000999"


def row(
    number: str,
    code: str = "5",
    *,
    name: str = "Відправлення прямує до міста одержувача",
    updated: str = "2026-12-29 10:00:00",
    **extra: Any,
) -> dict:
    """A by-phone list row (both lists share this shape)."""
    base = {
        "Number": number,
        "TrackingStatusCode": code,
        "TrackingStatusName": name,
        "TrackingUpdateDate": updated,
        "ScheduledDeliveryDate": "2026-12-31 00:00:00",
        "DateTime": "2026-12-28 09:00:00",
        "ReceivingDateTime": "0001-01-01 00:00:00",
        "CargoDescription": "Books",
        "CounterpartySenderDescription": "Example Shop LLC",
        "CounterpartyRecipientDescription": "Приватна особа",
        "TypeOfDocument": "Incoming",
        "OwnerDocumentType": "",
        "LinkedEWs": [],
        "PhoneRecipient": "380000000000",
        "RecipientAddress": "Example street 1",
    }
    base.update(extra)
    return base


def shipment(number: str, code: str = "5", **extra: Any) -> dict:
    """A ``/shipments`` item, of either direction (both share one shape)."""
    base = {
        "number": number,
        "status": "In transit",
        "createdAt": "2026-12-28T07:00:00Z",
        "dateTime": "2026-12-28T07:00:00Z",
        "scheduledDeliveryDate": "2026-12-31T00:00:00Z",
        "deletedAt": None,
        "sender": {"name": "Example Sender", "phone": "380000000001"},
        "recipient": {"name": "Example Recipient", "phone": "380000000002"},
        "onlineTracking": {"tracking_status_code": code},
    }
    base.update(extra)
    return base


def hop(code: str, date: str, **extra: Any) -> dict:
    base = {
        "number": "",
        "date": date,
        "event": "event",
        "eventStatus": "",
        "countryCode": "UA",
        "code": code,
        "parcelNumber": "",
        "postCode": "00000",
        "divisionName": "Example branch 1",
        "settlementName": "Example city",
        "settlementExternalId": "x-1",
        "eventName": f"Event {code}",
        "hideSettlement": False,
    }
    base.update(extra)
    return base


def item(
    number: str,
    code: int = 5,
    *,
    status: str = "In transit",
    status_date: str = "2026-12-29T12:00:00Z",
    history: list[dict] | None = None,
    details: list[dict] | None = None,
    **current: Any,
) -> dict:
    """A ``/shipments/tracking`` item."""
    status_block = {
        "number": number,
        "createdDate": "2026-12-28T07:00:00Z",
        "scheduledDate": "2026-12-31T10:00:00Z",
        "scheduledDateOriginal": "2026-12-31T10:00:00Z",
        "adjustedDate": None,
        "closingDate": None,
        "statusCode": code,
        "statusDate": status_date,
        "deliveryType": "Division",
        "deliveryCountry": "UA",
        "recipientName": "Example Person",
        "status": status,
    }
    status_block.update(current)
    return {
        "currentStatus": status_block,
        "detailsTracking": details or [],
        "historyOnlineTracking": history or [],
        "parcels": [
            {
                "length": 24,
                "width": 17,
                "height": 2,
                "actualWeight": 0.36,
                "volumetricWeight": 0.2,
                "parcelDescription": "Books",
                "insuranceCost": 200,
            }
        ],
        "alternativeNumbers": [],
        "alternativeNumbersGW": [],
        "alternativeNumbersGWNew": [],
        "deliveryInfo": {},
        "parcelsDetailsTracking": [],
        "parcelsHistoryOnlineTracking": [],
    }
