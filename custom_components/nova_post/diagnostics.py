"""Diagnostics support for the Nova Post parcel tracker integration."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.components.diagnostics import REDACTED, async_redact_data
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant

from . import NovaPostConfigEntry
from .account.coordinator import NovaPostAccountCoordinator
from .account.parcels import (
    RAW_ROW_FIELDS,
    RAW_SHIPMENT_FIELDS,
    RAW_STATUS_FIELDS,
    safe_bool,
    safe_code,
    safe_date,
    safe_enum,
    safe_number,
)
from .const import CONF_CLIENT_ID, CONF_COUNTERPARTY_REF

# Diagnostics are pasted into public issues, so redact anything that
# identifies a person, an address or a specific parcel. Over-redacting is
# cheap; under-redacting leaks a user's home address into a GitHub thread.
#
# **2026-08-13: rewritten for the ``/site/v.1.0/`` REST payload** (see
# parcels.py) — the old JSON-RPC field names (``Number``,
# ``WarehouseRecipient``, ``CitySender``, …) no longer appear on the wire.
#
# The real capture on file carries no person name, phone or street address at
# all (confirmed: "Every string field above is either a code, a country/
# settlement/branch name or a shipment identifier"), which is a lower bar than
# the old surface — but *location* is still identifying, and this surface adds
# something the old one never had: **GPS coordinates**, per tracking hop
# (``division_coordinates``) and per party (``latitude``/``longitude`` inside
# ``sender``/``recipient``). That is narrower than any address the old surface
# ever redacted, so ``sender``/``recipient`` are redacted as **whole blocks**
# (the leaves we do not know the names of are exactly the ones a per-leaf list
# would miss), and every location-shaped leaf inside ``tracking[]`` is
# redacted individually: ``settlement_name``, ``division_name``,
# ``settlement_external_id``, ``post_code`` and ``division_coordinates``.
#
# ``number``/``parcel_number`` echo the tracking code (barcode) at every
# level — top-level, each ``tracking[]`` hop, each ``parcels[]`` entry and
# each ``alternativeNumbersGW``/``alternativeNumbersGWNew`` entry — redacted
# everywhere the key appears, same as the canonical ``barcode``.
# ``alternative_numbers`` is the same identifier in other formats, redacted
# whole. ``parcel_description`` is free text about the shipment's contents;
# ``insurance_cost``/``insurance_cost_currency_code`` are the declared value —
# financial, like every other carrier's declared-value field.
#
# ``country_code`` is deliberately **not** redacted: alone, on a tracking hop
# ("customs terminal in this country"), it is not specific enough to locate a
# person and is genuinely useful for debugging the status mapping.
TO_REDACT = {
    # canonical fields we publish ourselves
    "tracking_code",
    "barcode",
    "sender",
    "receiver",
    "contents",
    "pickup_point",
    "url",
    # Nova Post /site/v.1.0/ payload fields (see parcels.py)
    "number",
    "parcel_number",
    "recipient",
    "alternative_numbers",
    "settlement_name",
    "settlement_external_id",
    "division_name",
    "division_coordinates",
    "post_code",
    "parcel_description",
    "insurance_cost",
    "insurance_cost_currency_code",
}


def _redact(data: Any) -> Any:
    """Apply the exact-key redaction pass."""
    return async_redact_data(data, TO_REDACT)


# Account entries: the published parcels get the canonical list above plus the
# account's own data. Their ``raw`` is an allowlist of codes, dates and enums
# already (see account/parcels.py), so nothing personal is in it to begin with.
ACCOUNT_TO_REDACT = TO_REDACT | {
    # history entries carry the carrier's event text, which can name a branch
    "history",
    CONF_API_KEY,
    CONF_COUNTERPARTY_REF,
    CONF_CLIENT_ID,
}

# The stored account payloads are not redacted by name but shown by an
# allowlist: none of their rows has been seen for a real parcel, so a field we
# do not know could hold anything. A key in neither table below keeps its name
# and loses its value; a known structural key is walked with the same rule. A
# known field keeps its value only when it passes that field's own check —
# codes, dates, short enumerations, sizes and flags; never a number, name,
# phone, e-mail, address, ref, cost or free text (status names included).
PAYLOAD_VALUE_FIELDS: dict[str, Callable[[Any], bool]] = {
    # what ``raw`` publishes already
    **RAW_ROW_FIELDS,
    **RAW_SHIPMENT_FIELDS,
    **RAW_STATUS_FIELDS,
    # by-phone list rows (Ukrainian API)
    "PayerType": safe_enum,
    "PaymentMethod": safe_enum,
    # /shipments items (international API)
    "deletedAt": safe_date,
    "tracking_status_code": safe_code,
    # /shipments/tracking items
    "date": safe_date,
    "event": safe_enum,
    "eventStatus": safe_enum,
    "countryCode": safe_enum,
    "code": safe_code,
    "hideSettlement": safe_bool,
    "length": safe_number,
    "width": safe_number,
    "height": safe_number,
    "actualWeight": safe_number,
    "volumetricWeight": safe_number,
}
PAYLOAD_STRUCTURE_FIELDS = frozenset(
    {
        "onlineTracking",
        "currentStatus",
        "detailsTracking",
        "historyOnlineTracking",
        "parcels",
    }
)


def _redact_payload(data: Any) -> Any:
    """Keep checked allowlisted values and structure; redact every other value."""
    if isinstance(data, list):
        return [_redact_payload(item) for item in data]
    if not isinstance(data, dict):
        return REDACTED
    redacted: dict[str, Any] = {}
    for key, value in data.items():
        check = PAYLOAD_VALUE_FIELDS.get(key)
        if key in PAYLOAD_STRUCTURE_FIELDS and isinstance(value, (dict, list)):
            redacted[key] = _redact_payload(value)
        elif check is not None and (value is None or check(value)):
            redacted[key] = value
        else:
            redacted[key] = REDACTED
    return redacted


def _account_diagnostics(
    entry: NovaPostConfigEntry, coordinator: NovaPostAccountCoordinator
) -> dict[str, Any]:
    """Return an account entry's diagnostics: no key, no ids, nothing personal."""

    def redact(data: Any) -> Any:
        return async_redact_data(data, ACCOUNT_TO_REDACT)

    return {
        # Which Nova Post API the account uses; not personal.
        "region": coordinator.region,
        "entry_data": redact(dict(entry.data)),
        "entry_options": redact(dict(entry.options)),
        "polling": {
            "current_tier_minutes": coordinator.current_tier_minutes,
            "update_interval_seconds": (
                coordinator.update_interval.total_seconds()
                if coordinator.update_interval
                else None
            ),
        },
        "last_attempt": coordinator.last_attempt,
        "sources": coordinator.source_status,
        "counts": {
            "incoming_active": len(coordinator.data or []),
            "delivered": len(coordinator.delivered or []),
            "outgoing_active": len(coordinator.outgoing or []),
            "outgoing_delivered": len(coordinator.delivered_outgoing or []),
        },
        "incoming": redact(coordinator.data or []),
        "delivered": redact(coordinator.delivered or []),
        "outgoing": redact(coordinator.outgoing or []),
        "delivered_outgoing": redact(coordinator.delivered_outgoing or []),
        "payloads": {
            source: _redact_payload(rows)
            for source, rows in coordinator.payloads.items()
        },
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: NovaPostConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a Nova Post config entry."""
    coordinator = entry.runtime_data.coordinator
    if isinstance(coordinator, NovaPostAccountCoordinator):
        return _account_diagnostics(entry, coordinator)

    return {
        "entry_options": _redact(dict(entry.options)),
        "polling": {
            "current_tier_minutes": coordinator.current_tier_minutes,
            "update_interval_seconds": (
                coordinator.update_interval.total_seconds()
                if coordinator.update_interval
                else None
            ),
        },
        "counts": {
            "incoming_active": len(coordinator.data or []),
            "delivered": len(coordinator.delivered or []),
            "skipped_from_fetch": len(coordinator.delivered_codes),
        },
        "incoming": _redact(coordinator.data or []),
        "delivered": _redact(coordinator.delivered or []),
    }
