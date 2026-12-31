"""Account parcels: which list a waybill belongs to, and its canonical shape.

Pure functions only — no I/O and no Home Assistant objects — so the account
mapping is testable without Home Assistant, like the hub's.

Four lists describe an account's parcels:

* ``incoming`` — the Ukrainian API's ``getIncomingDocumentsByPhone`` rows,
* ``outgoing`` — its ``getOutgoingDocumentsByPhone`` rows (same shape),
* ``shipments_incoming`` / ``shipments_outgoing`` — the international API's
  ``/shipments`` items asked with ``types[]=incoming`` / ``outgoing``
  (camelCase, another shape). An account outside Ukraine has only these two.

Details for a number come from the international ``/shipments/tracking``
route, whose item shape was seen live. No list row has been seen for a real
parcel yet: each list's first one warns once (key names only).

The waybill-chain rules in :func:`resolve_directions` — which waybill a
redirect or a return supersedes, and which way the new one travels — and the
date formats in :func:`parse_kyiv` are third-party work, credited in
THIRD_PARTY_NOTICES.md.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, tzinfo
import logging
import math
import re
from typing import Any

from homeassistant.util import dt as dt_util

from ..const import CARRIER_TZ, HISTORY_MAX_EVENTS, TRACKING_URL_TEMPLATE, ParcelStatus
from ..contents import clean_contents, join_contents
from ..shared import (
    _RECEIVED_CODES,
    _STATUS_MAP,
    NEW_ISSUE_URL,
    is_pickup,
    map_parcel_status,
    planned_for_status,
    planned_window,
)

_LOGGER = logging.getLogger(__name__)

# The two directions, which are also the names of the by-phone lists.
INCOMING = "incoming"
OUTGOING = "outgoing"
# The international lists, one per direction.
SHIPMENTS_IN = "shipments_incoming"
SHIPMENTS_OUT = "shipments_outgoing"
LIST_SOURCES = (INCOMING, OUTGOING, SHIPMENTS_IN, SHIPMENTS_OUT)

# A waybill that no longer exists: 2 deleted, 3 not found. It supersedes
# nothing, so a cancelled redirect leaves the waybill it was meant to continue.
DELETED_CODE = "2"
GONE_CODES = frozenset({DELETED_CODE, "3"})
# The service a successor waybill was made for that sends the parcel back.
_RETURN_OWNER_TYPE = "CargoReturn"
# A ``/shipments`` item has no tracking code until it is first scanned; its
# documented document status then stands in, as the code that means the same.
# ``Issued`` is left out on purpose: the docs call it both "ready for shipping"
# and received (9/10/11/106), so it warns like a value nobody documented.
_DOCUMENT_RETURNED = "Returned"  # back at the sender
_DOCUMENT_STATUS_CODES = {
    "Draft": "1",
    "ReadyToShip": "1",
    "Deleted": DELETED_CODE,
    "Accepted": "4",
    _DOCUMENT_RETURNED: "102",
    "Utilized": "105",
}
# The by-phone lists name a private person this way instead of a name.
_PRIVATE_PERSON = frozenset({"приватна особа", "частное лицо"})
# The stages of a return waybill that read as ``returning``; its receipt is
# the parcel back at the sender.
_RETURN_STAGES = frozenset(
    {
        ParcelStatus.REGISTERED,
        ParcelStatus.IN_TRANSIT,
        ParcelStatus.OUT_FOR_DELIVERY,
        ParcelStatus.AT_PICKUP_POINT,
        ParcelStatus.DELIVERED,
    }
)
# The one ``deliveryType`` seen live; it means a branch or locker delivery.
_PICKUP_DELIVERY_TYPES = frozenset({"Division"})

# The top-level keys of a ``/shipments/tracking`` item as seen live on
# 2026-12-30. A key outside this set is drift worth hearing about.
_KNOWN_TRACKING_FIELDS = frozenset(
    {
        "currentStatus",
        "detailsTracking",
        "historyOnlineTracking",
        "parcels",
        "alternativeNumbers",
        "alternativeNumbersGW",
        "alternativeNumbersGWNew",
        "deliveryInfo",
        "parcelsDetailsTracking",
        "parcelsHistoryOnlineTracking",
    }
)

# ---------------------------------------------------------------------------
# Safe values: what may leave this module in ``raw``, diagnostics or a log
# ---------------------------------------------------------------------------

_ENUM_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,39}")
_KEY_RE = re.compile(r"[A-Za-z0-9_]{1,40}")


def safe_code(value: Any) -> bool:
    """A status code: a small whole number, or up to six digits."""
    if isinstance(value, int) and not isinstance(value, bool):
        return 0 <= value <= 999_999
    return isinstance(value, str) and value.isdigit() and len(value) <= 6


def safe_date(value: Any) -> bool:
    """A date or time either API writes, nothing longer or looser."""
    if not isinstance(value, str) or len(value) > 40:
        return False
    return (
        value.startswith("0001-01-01")
        or parse_kyiv(value) is not None
        or parse_utc(value) is not None
    )


def safe_enum(value: Any) -> bool:
    """A short identifier such as ``Division`` or ``CargoReturn`` — not free text."""
    return isinstance(value, str) and _ENUM_RE.fullmatch(value) is not None


def safe_number(value: Any) -> bool:
    """A finite size or weight."""
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return math.isfinite(value)
    if isinstance(value, str) and len(value) <= 12:
        try:
            return math.isfinite(float(value))
        except ValueError:
            return False
    return False


def safe_bool(value: Any) -> bool:
    """A flag."""
    return isinstance(value, bool)


# Fields copied into the public ``raw`` attribute, each with the check its
# value must pass. An allowlist: the account lists carry phones, addresses,
# names, costs, refs and free text (status names), none of which belong in a
# state attribute or an event. Only codes, dates and short enumerations pass.
RAW_ROW_FIELDS: dict[str, Callable[[Any], bool]] = {
    "TrackingStatusCode": safe_code,
    "TrackingUpdateDate": safe_date,
    "ScheduledDeliveryDate": safe_date,
    "DateTime": safe_date,
    "ReceivingDateTime": safe_date,
    "TypeOfDocument": safe_enum,
    "OwnerDocumentType": safe_enum,
    "CargoType": safe_enum,
    "ServiceType": safe_enum,
}
RAW_SHIPMENT_FIELDS: dict[str, Callable[[Any], bool]] = {
    "createdAt": safe_date,
    "dateTime": safe_date,
    "scheduledDeliveryDate": safe_date,
}
RAW_STATUS_FIELDS: dict[str, Callable[[Any], bool]] = {
    "statusCode": safe_code,
    "statusDate": safe_date,
    "createdDate": safe_date,
    "scheduledDate": safe_date,
    "scheduledDateOriginal": safe_date,
    "adjustedDate": safe_date,
    "closingDate": safe_date,
    "deliveryType": safe_enum,
    "deliveryCountry": safe_enum,
}


def _key_names(keys: Iterable[Any]) -> str:
    """Return key names for a log line; anything that is not a plain name is counted."""
    names = sorted(str(key) for key in keys if _KEY_RE.fullmatch(str(key)))
    others = sum(1 for key in keys if not _KEY_RE.fullmatch(str(key)))
    if others:
        names.append(f"<{others} other>")
    return ", ".join(names)


# One-shot warnings, reset by the tests.
_first_rows_logged: set[str] = set()
_missing_status_logged: set[str] = set()
_document_statuses_logged: set[str] = set()
_chain_logged = False
_unknown_delivery_types_logged: set[str] = set()
_tracking_drift_logged = False
_units_logged = False
_delivered_at_inferred_logged = False


def _warn_tracking_drift(fields: list[str]) -> None:
    """Log once when a tracking item carries a top-level key we never saw."""
    global _tracking_drift_logged  # noqa: PLW0603 - one-shot warning flag, reset by tests
    if _tracking_drift_logged:
        return
    _tracking_drift_logged = True
    _LOGGER.warning(
        "Nova Post tracking details carry field(s) not in this integration's "
        "known shape (%s). Please help us map them by opening an issue and "
        "pasting this line: %s",
        ", ".join(fields),
        NEW_ISSUE_URL,
    )


def _warn_unmapped_document_status(value: str) -> None:
    """Log once per value a document status that has no confirmed meaning.

    Only a short identifier is printed; anything else could be free text.
    """
    shown = value if safe_enum(value) else "<not an identifier>"
    if shown in _document_statuses_logged:
        return
    _document_statuses_logged.add(shown)
    _LOGGER.warning(
        "Unrecognised Nova Post document status — help us map it. Open an issue, "
        "say what really happened to the parcel and paste this line: %s\n"
        "  document_status=%s → reported as 'unknown'",
        NEW_ISSUE_URL,
        shown,
    )


def _warn_unconfirmed_chain(owners: Iterable[str | None]) -> None:
    """Log once that a redirect or return was resolved by unconfirmed rules."""
    global _chain_logged  # noqa: PLW0603 - one-shot warning flag, reset by tests
    if _chain_logged:
        return
    _chain_logged = True
    services = sorted({owner for owner in owners if owner and safe_enum(owner)})
    _LOGGER.warning(
        "Nova Post redirected or returned one of this account's parcels. How "
        "that is read has not been confirmed with a real parcel yet: please "
        "check its direction and status, and if they look wrong, open an issue "
        "and paste this line: %s\n  services=%s",
        NEW_ISSUE_URL,
        ", ".join(services) or "none",
    )


def _warn_unknown_delivery_type(value: str) -> None:
    """Log once per value a ``deliveryType`` other than the one seen live.

    Only a short identifier is printed; anything else could be free text.
    """
    shown = value if safe_enum(value) else "<not an identifier>"
    if shown in _unknown_delivery_types_logged:
        return
    _unknown_delivery_types_logged.add(shown)
    _LOGGER.warning(
        "Unrecognised Nova Post delivery type — help us map it. Open an issue "
        "and paste this line: %s\n  deliveryType=%s → not read as a pickup point",
        NEW_ISSUE_URL,
        shown,
    )


def _warn_units_inferred() -> None:
    """Log once that weight and size units are inferred, not documented."""
    global _units_logged  # noqa: PLW0603 - one-shot warning flag, reset by tests
    if _units_logged:
        return
    _units_logged = True
    _LOGGER.warning(
        "Nova Post account parcels report weight and size in units the "
        "documentation gives as grams and millimetres, while every value seen "
        "so far only makes sense as kilograms and centimetres, which is how "
        "they are read. If a parcel's weight or size looks wrong, please open "
        "an issue: %s",
        NEW_ISSUE_URL,
    )


def _warn_delivered_at_inferred() -> None:
    """Log once that ``delivered_at`` came from a tracking event, not a field."""
    global _delivered_at_inferred_logged  # noqa: PLW0603 - one-shot warning flag, reset by tests
    if _delivered_at_inferred_logged:
        return
    _delivered_at_inferred_logged = True
    _LOGGER.warning(
        "Nova Post marked an account parcel delivered without a receipt time; "
        "'delivered_at' is taken from the newest tracking event in the "
        "carrier's 'Received' bucket instead. If it does not match the real "
        "delivery time, please open an issue: %s",
        NEW_ISSUE_URL,
    )


# ---------------------------------------------------------------------------
# Times
# ---------------------------------------------------------------------------

# The formats the Ukrainian API writes its local times in.
_KYIV_FORMATS = ("%Y-%m-%d %H:%M:%S", "%d.%m.%Y %H:%M:%S", "%d-%m-%Y %H:%M:%S")
_KYIV_DATE_FORMATS = ("%Y-%m-%d", "%d.%m.%Y")


def parse_kyiv(value: Any) -> datetime | date | None:
    """Parse a Ukrainian-API time (Kyiv wall clock, no offset).

    A bare date stays a :class:`date`, so a delivery date covers the whole
    day. Empty values and the ``0001-01-01`` placeholder are ``None``.
    """
    if not isinstance(value, str) or not value or value.startswith("0001-01-01"):
        return None
    text = value.strip()
    for time_format in _KYIV_FORMATS:
        try:
            return datetime.strptime(text, time_format).replace(tzinfo=CARRIER_TZ)
        except ValueError:
            continue
    for date_format in _KYIV_DATE_FORMATS:
        try:
            return datetime.strptime(text, date_format).date()
        except ValueError:
            continue
    return None


def parse_utc(value: Any) -> datetime | None:
    """Parse an international-API time (ISO 8601).

    A value without an offset is UTC: Nova Post documents these times as UTC,
    and every one seen live ended in ``Z``.
    """
    if not isinstance(value, str) or not value or value.startswith("0001-01-01"):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def parse_utc_or_date(value: Any) -> datetime | date | None:
    """Like :func:`parse_utc`, but a bare ``YYYY-MM-DD`` stays a :class:`date`.

    A date-only delivery estimate covers the whole local day; read as UTC
    midnight it would become a moment on the wrong day.
    """
    if isinstance(value, str) and len(value) == 10:
        try:
            return date.fromisoformat(value)
        except ValueError:
            return None
    return parse_utc(value)


def _instant(value: datetime | date | None) -> datetime | None:
    """Return a parsed time as a UTC instant; a bare date is its Kyiv midnight."""
    if isinstance(value, datetime):
        return value.astimezone(UTC)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=CARRIER_TZ)
    return None


def _iso(value: datetime | date | None) -> str | None:
    """Return a parsed time as an ISO string with its offset."""
    moment = _instant(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return moment.isoformat() if moment else None


def created_within(row: dict, since: datetime) -> bool:
    """Whether a ``/shipments`` item was created on or after ``since``.

    The international lists are not filtered by date on the server, so the
    180-day window is applied here. An item without a readable date is kept.
    """
    created = parse_utc(row.get("createdAt")) or parse_utc(row.get("dateTime"))
    return created is None or created >= since


# ---------------------------------------------------------------------------
# Lists and directions
# ---------------------------------------------------------------------------


@dataclass
class Listing:
    """Everything the account's lists say about one waybill number."""

    number: str
    rows: dict[str, dict] = field(default_factory=dict)  # by list name

    @property
    def by_phone(self) -> list[dict]:
        """The by-phone rows (both lists share one shape), incoming first."""
        return [self.rows[name] for name in (INCOMING, OUTGOING) if name in self.rows]

    @property
    def shipment(self) -> dict | None:
        """The international item (both lists share one shape), incoming first."""
        return self.rows.get(SHIPMENTS_IN) or self.rows.get(SHIPMENTS_OUT)


def row_number(row: Any) -> str | None:
    """Return a row's waybill number, from either list shape.

    Also reads the items of ``LinkedEWs``, so a linked number and a listed
    one always compare the same way.
    """
    if not isinstance(row, dict):
        return None
    number = row.get("Number", row.get("number"))
    if isinstance(number, int) and not isinstance(number, bool):
        number = str(number)
    return number.strip() or None if isinstance(number, str) else None


def merge_listings(
    rows_by_source: dict[str, dict[str, dict]],
) -> dict[str, Listing]:
    """Group the rows of every list, keyed by list name and number, by number."""
    listings: dict[str, Listing] = {}
    for source, rows in rows_by_source.items():
        for number, row in rows.items():
            listings.setdefault(number, Listing(number)).rows[source] = row
    return listings


def _online_tracking(shipment: dict | None) -> dict:
    """Return a ``/shipments`` item's tracking block (``{}`` before any scan).

    In v.2.0's camelCase names, which ``raw`` publishes: the only reader of
    v.1.0's own ones, so a move to v.2.0 returns the block as it is.
    """
    tracking = shipment.get("onlineTracking") if shipment else None
    if not isinstance(tracking, dict):
        return {}
    return {
        "trackingStatusCode": tracking.get("tracking_status_code"),
        "trackingUpdateDate": tracking.get("tracking_update_date"),
    }


def _shipment_code(shipment: dict | None) -> str | None:
    """Return a ``/shipments`` item's status code, else its document status's."""
    code = _code(_online_tracking(shipment).get("trackingStatusCode"))
    if code is not None or shipment is None:
        return code
    return _DOCUMENT_STATUS_CODES.get(_text(shipment.get("status")) or "")


def list_code(listing: Listing) -> str | None:
    """Return the status code the lists give a number."""
    row = _status_row(listing)
    code = _code(row.get("TrackingStatusCode")) if row else None
    return code if code is not None else _shipment_code(listing.shipment)


def _successors(listing: Listing) -> list[str]:
    """Return the numbers of the waybills that continue this one (``LinkedEWs``)."""
    found: list[str] = []
    for row in listing.by_phone:
        linked = row.get("LinkedEWs")
        for item in linked if isinstance(linked, list) else []:
            number = row_number(item if isinstance(item, dict) else {"Number": item})
            if number and number != listing.number and number not in found:
                found.append(number)
    return found


def _owner(listing: Listing) -> str | None:
    """Return the service a waybill was made for (redirect, return), if any."""
    for row in listing.by_phone:
        owner = row.get("OwnerDocumentType")
        if isinstance(owner, str) and owner.strip():
            return owner.strip()
    return None


def is_carrier_return(listing: Listing) -> bool:
    """Whether the waybill sends a parcel back to its sender (``CargoReturn``)."""
    return _owner(listing) == _RETURN_OWNER_TYPE


def _flip(direction: str) -> str:
    return OUTGOING if direction == INCOMING else INCOMING


def resolve_directions(listings: dict[str, Listing]) -> dict[str, str]:
    """Return ``number -> "incoming" | "outgoing"`` for every waybill still live.

    A redirect or a return makes a new waybill for the same parcel and the old
    one names it in ``LinkedEWs`` (see THIRD_PARTY_NOTICES.md for the source):

    * A waybill is superseded — left out — only when a successor it names is
      listed and not gone (deleted or not found). A cancelled successor, a
      successor that is not listed, and a chain that loops back keep it.
    * Nova Poshta types a successor by who ordered the service, not by where
      the parcel goes, so a successor whose predecessor is listed takes the
      predecessor's direction: a redirect keeps it, a ``CargoReturn`` reverses
      it. A successor seen only in ``/shipments`` (which carries no service
      type) keeps it too.
    * A successor whose predecessor is missing, named by two predecessors or
      part of a loop cannot be resolved and counts as incoming.
    * An original (no service type) is decided by the lists: a by-phone row
      typed ``Outgoing`` is outgoing, wherever else it is listed; otherwise
      a number in an incoming list (by phone or ``/shipments``) is incoming;
      a number only in the outgoing lists is outgoing.

    Iterative and memoised: a long chain cannot exhaust the stack.
    """
    successors = {number: _successors(listing) for number, listing in listings.items()}

    def live(number: str) -> bool:
        listing = listings.get(number)
        return listing is not None and list_code(listing) not in GONE_CODES

    def reaches(start: str, target: str) -> bool:
        """Whether following listed successors from ``start`` gets to ``target``."""
        seen: set[str] = set()
        stack = [start]
        while stack:
            current = stack.pop()
            if current == target:
                return True
            if current in seen:
                continue
            seen.add(current)
            stack.extend(nxt for nxt in successors.get(current, ()) if nxt in listings)
        return False

    superseded = {
        number
        for number, following in successors.items()
        if any(live(nxt) and not reaches(nxt, number) for nxt in following)
    }

    predecessors: dict[str, set[str]] = {}
    for number, following in successors.items():
        for nxt in following:
            if nxt in listings:
                predecessors.setdefault(nxt, set()).add(number)

    def original(listing: Listing) -> str:
        # Compared, never hashed: an unexpected dict or list must not raise.
        if any(row.get("TypeOfDocument") == "Outgoing" for row in listing.by_phone):
            return OUTGOING
        if INCOMING in listing.rows or SHIPMENTS_IN in listing.rows:
            return INCOMING
        return OUTGOING

    directions: dict[str, str] = {}

    def resolve(start: str) -> None:
        chain: list[str] = []
        on_chain: set[str] = set()
        current = start
        while current not in directions:
            if current in on_chain:
                # A loop: nothing on it can be resolved.
                for number in chain:
                    directions[number] = INCOMING
                return
            listing = listings[current]
            previous = predecessors.get(current, set())
            follows = bool(_owner(listing)) or not listing.by_phone
            if follows and len(previous) == 1:
                chain.append(current)
                on_chain.add(current)
                current = next(iter(previous))
                continue
            directions[current] = (
                INCOMING if _owner(listing) or len(previous) > 1 else original(listing)
            )
        for number in reversed(chain):
            inherited = directions[next(iter(predecessors[number]))]
            directions[number] = (
                _flip(inherited) if is_carrier_return(listings[number]) else inherited
            )

    for number in listings:
        resolve(number)
    owners = [_owner(listing) for listing in listings.values()]
    if superseded or any(owners):
        _warn_unconfirmed_chain(owners)
    return {
        number: directions[number] for number in listings if number not in superseded
    }


# ---------------------------------------------------------------------------
# One parcel
# ---------------------------------------------------------------------------


@dataclass
class _Status:
    """One source's word on the current status: code, text and when.

    ``document`` is set when that source is a shipment's document status.
    """

    code: str | None
    text: str | None
    at: datetime | None
    date: datetime | date | None
    document: str | None = None


def _text(value: Any) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _code(value: Any) -> str | None:
    """Return a status code as digits, or ``None`` for anything else."""
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    if isinstance(value, str) and value.strip().isdigit():
        return value.strip()
    return None


def _tracking_status(details: dict | None) -> _Status | None:
    current = details.get("currentStatus") if details else None
    if not isinstance(current, dict):
        return None
    when = parse_utc(current.get("statusDate"))
    return _Status(
        _code(current.get("statusCode")), _text(current.get("status")), when, when
    )


def _row_status(row: dict) -> _Status | None:
    code = _code(row.get("TrackingStatusCode"))
    if code is None:
        return None
    when = parse_kyiv(row.get("TrackingUpdateDate"))
    return _Status(code, _text(row.get("TrackingStatusName")), _instant(when), when)


def _status_row(listing: Listing) -> dict | None:
    """Return the by-phone row with the newest status.

    Both lists can hold the same number; the incoming one is preferred for
    the direction only. A row without a readable time loses to one with it,
    and on a tie the incoming row wins.
    """
    best: tuple[dict, _Status] | None = None
    for row in listing.by_phone:
        status = _row_status(row)
        if status is None:
            continue
        if best is None or (
            status.at is not None and (best[1].at is None or status.at > best[1].at)
        ):
            best = (row, status)
    return best[0] if best else next(iter(listing.by_phone), None)


def _list_status(listing: Listing) -> _Status | None:
    row = _status_row(listing)
    if row is not None and (status := _row_status(row)) is not None:
        return status
    tracking = _online_tracking(listing.shipment)
    # The time's zone is undocumented, so it dates a delivery when nothing
    # better does but never makes this list win over the tracking details.
    when = parse_utc(tracking.get("trackingUpdateDate"))
    if (code := _code(tracking.get("trackingStatusCode"))) is not None:
        # The item's text is its document status, which can lag behind the code.
        return _Status(code, None, None, when)
    document = _text((listing.shipment or {}).get("status"))
    if document is None:
        return None
    return _Status(_DOCUMENT_STATUS_CODES.get(document), document, None, when, document)


def _current_status(listing: Listing, details: dict | None) -> _Status | None:
    """Pick the current status: the tracking details, unless a list is newer.

    Compared as UTC instants; code, text and date always come from the same
    winner. A list without a readable time never beats the details.
    """
    tracked = _tracking_status(details)
    listed = _list_status(listing)
    if tracked is None or tracked.code is None:
        return listed or tracked
    if (
        listed is not None
        and listed.at is not None
        and tracked.at is not None
        and listed.at > tracked.at
    ):
        return listed
    return tracked


def _hops(details: dict | None) -> list[dict]:
    """Return what happened to the parcel, oldest first.

    Only ``historyOnlineTracking``: ``detailsTracking`` also lists the stops
    still ahead, which never belong in the history.
    """
    hops = details.get("historyOnlineTracking") if details else None
    if not isinstance(hops, list):
        return []
    dated = [
        (parse_utc(hop.get("date")), index, hop)
        for index, hop in enumerate(hops)
        if isinstance(hop, dict)
    ]
    dated.sort(key=lambda item: (item[0] or datetime.min.replace(tzinfo=UTC), item[1]))
    return [hop for _, _, hop in dated]


def build_history(
    hops: list[dict], *, max_events: int = HISTORY_MAX_EVENTS
) -> list[dict]:
    """Return the canonical history: ``{timestamp, status, raw_status}`` per hop."""
    entries = []
    for hop in hops:
        moment = parse_utc(hop.get("date"))
        if moment is None:
            continue
        code = _code(hop.get("code"))
        entries.append(
            {
                "timestamp": moment.isoformat(),
                "status": _STATUS_MAP.get(code or ""),
                "raw_status": _text(hop.get("eventName")) or code,
            }
        )
    return entries[-max_events:]


def _status_from_history(hops: list[dict]) -> ParcelStatus | None:
    """Return the newest hop's status that the table maps."""
    for hop in reversed(hops):
        status = _STATUS_MAP.get(_code(hop.get("code")) or "")
        if status is not None and status is not ParcelStatus.UNKNOWN:
            return status
    return None


def _delivered_at(
    listing: Listing, hops: list[dict], current: _Status | None
) -> str | None:
    """Return when the parcel was handed over.

    The list's receipt time first, then the newest "Received" hop, then the
    current status's own date when that status is itself a receipt.
    """
    received = next(
        (
            moment
            for row in listing.by_phone
            if (moment := parse_kyiv(row.get("ReceivingDateTime"))) is not None
        ),
        None,
    )
    if received is not None:
        return _iso(received)
    # The history can hold a related waybill's events (a return's receipt), so
    # the parcel's own come first.
    own = [hop for hop in hops if row_number(hop) == listing.number]
    for hop in [*reversed(own), *reversed(hops)]:
        if _code(hop.get("code")) in _RECEIVED_CODES:
            moment = parse_utc(hop.get("date"))
            if moment is not None:
                _warn_delivered_at_inferred()
                return moment.isoformat()
    if current is not None and current.code in _RECEIVED_CODES:
        return _iso(current.date)
    return None


def _planned(
    listing: Listing, details: dict | None
) -> tuple[datetime | date | None, tzinfo]:
    """Return the expected delivery and the zone its day is counted in.

    The tracking details' adjusted, else scheduled date (UTC; the recipient's
    zone is unknown, so Home Assistant's counts the day), else the by-phone
    list's date (a Kyiv wall clock), else the ``/shipments`` item's.
    """
    current = details.get("currentStatus") if details else None
    if isinstance(current, dict):
        for key in ("adjustedDate", "scheduledDate"):
            moment = parse_utc_or_date(current.get(key))
            if moment is not None:
                return moment, dt_util.get_default_time_zone()
    row = _status_row(listing)
    local = parse_kyiv(row.get("ScheduledDeliveryDate")) if row else None
    if local is not None:
        return local, CARRIER_TZ
    shipment = listing.shipment or {}
    return parse_utc_or_date(shipment.get("scheduledDeliveryDate")), (
        dt_util.get_default_time_zone()
    )


def _name(value: Any) -> str | None:
    """Return a party name, with the private-person placeholder as ``None``."""
    text = clean_contents(value)
    if text is None or text.casefold() in _PRIVATE_PERSON:
        return None
    return text


def _party(block: Any) -> str | None:
    """Return the name of a ``/shipments`` party block: person, else company."""
    if not isinstance(block, dict):
        return None
    return _name(block.get("name")) or _name(block.get("companyName"))


def _parcels(details: dict | None) -> list[dict]:
    parcels = details.get("parcels") if details else None
    return (
        [p for p in parcels if isinstance(p, dict)] if isinstance(parcels, list) else []
    )


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _weight(parcels: list[dict]) -> float | None:
    """Return the actual weight of all seats, in kilograms (see the unit warning)."""
    weights = [_number(parcel.get("actualWeight")) for parcel in parcels]
    if not weights or any(weight is None for weight in weights):
        return None
    _warn_units_inferred()
    return round(sum(weight for weight in weights if weight is not None), 3)


def _side(value: float) -> int | float:
    return int(value) if value.is_integer() else round(value, 1)


def _dimensions(parcels: list[dict]) -> dict | None:
    """Return the first seat's size in centimetres, only when all three sides are known."""
    if not parcels:
        return None
    sides = [_number(parcels[0].get(key)) for key in ("length", "width", "height")]
    if any(side is None for side in sides):
        return None
    length, width, height = (_side(side) for side in sides if side is not None)
    _warn_units_inferred()
    return {
        "length": length,
        "width": width,
        "height": height,
        "text": f"{length} x {width} x {height} cm",
    }


def _route_pickup(details: dict | None) -> bool | None:
    """Read the carrier's route flag: ``Division`` is a branch or locker delivery."""
    current = details.get("currentStatus") if details else None
    value = current.get("deliveryType") if isinstance(current, dict) else None
    if not isinstance(value, str) or not value:
        return None
    if value in _PICKUP_DELIVERY_TYPES:
        return True
    _warn_unknown_delivery_type(value)
    return None


def _pickup_point(hops: list[dict]) -> str | None:
    """Return the division name of the newest hop at a branch or locker."""
    for hop in reversed(hops):
        if (
            _STATUS_MAP.get(_code(hop.get("code")) or "")
            is ParcelStatus.AT_PICKUP_POINT
        ):
            return _text(hop.get("divisionName"))
    return None


def _contents(listing: Listing, parcels: list[dict]) -> str | None:
    """The row's own description, else every seat's description joined."""
    for row in listing.by_phone:
        if text := clean_contents(row.get("CargoDescription")):
            return text
    return join_contents(parcel.get("parcelDescription") for parcel in parcels)


def _project(
    source: dict | None, fields: dict[str, Callable[[Any], bool]]
) -> dict[str, Any]:
    """Return the allowlisted fields whose values pass their own check."""
    if not isinstance(source, dict):
        return {}
    return {
        field: source[field]
        for field, check in fields.items()
        if field in source and check(source[field])
    }


def public_raw(listing: Listing, details: dict | None) -> dict[str, Any]:
    """Return the allowlisted carrier fields published as ``raw``.

    Codes, dates and short enumerations only, each checked — never a phone,
    e-mail, address, name, cost, ref or free text (the carrier's status
    names), which the account lists carry in plenty.
    """
    raw: dict[str, Any] = {}
    if row := _project(_status_row(listing), RAW_ROW_FIELDS):
        raw["list"] = row
    shipment = _project(listing.shipment, RAW_SHIPMENT_FIELDS)
    code = _code(_online_tracking(listing.shipment).get("trackingStatusCode"))
    if code is not None:
        shipment["trackingStatusCode"] = code
    if shipment:
        raw["shipment"] = shipment
    current = details.get("currentStatus") if details else None
    if status := _project(current, RAW_STATUS_FIELDS):
        raw["tracking"] = status
    return raw


def _warn_first_row(source: str, row: dict) -> None:
    """Log once per list the key names of its first real parcel."""
    if source in _first_rows_logged:
        return
    _first_rows_logged.add(source)
    tracking = row.get("onlineTracking")
    _LOGGER.warning(
        "First parcel seen in Nova Post's %s list, whose fields have not been "
        "confirmed with a real parcel yet. Please check that the parcel looks "
        "right in Home Assistant, open an issue saying whether it does and paste "
        "this line (field names only): %s\n  list=%s keys=%s onlineTracking=%s",
        source,
        NEW_ISSUE_URL,
        source,
        _key_names(list(row)),
        _key_names(list(tracking)) if isinstance(tracking, dict) else "none",
    )


def check_source_rows(source: str, rows: Iterable[Any]) -> None:
    """Warn once per list about its first row and one lacking the status field."""
    field_name = (
        "TrackingStatusCode" if source in (INCOMING, OUTGOING) else "onlineTracking"
    )
    for row in rows:
        if not isinstance(row, dict):
            continue
        _warn_first_row(source, row)
        if source in _missing_status_logged:
            return
        if field_name not in row:
            _missing_status_logged.add(source)
            _LOGGER.warning(
                "Nova Post's %s list has a parcel without the status field this "
                "integration reads. Please help us map it by opening an issue and "
                "pasting this line: %s\n  list=%s missing=%s keys=%s",
                source,
                NEW_ISSUE_URL,
                source,
                field_name,
                _key_names(list(row)),
            )
            return


def check_tracking_item(details: dict) -> None:
    """Warn once when a tracking item carries a top-level key never seen live."""
    unknown = [key for key in details if key not in _KNOWN_TRACKING_FIELDS]
    if unknown:
        _warn_tracking_drift([_key_names(unknown)])


def normalize_parcel(
    listing: Listing,
    details: dict | None,
    *,
    include_history: bool = False,
    url_template: str = TRACKING_URL_TEMPLATE,
) -> dict:
    """Return the canonical parcel dict for one account waybill.

    The keys and their order are the suite contract. ``status`` comes from
    :func:`_current_status`; a code the table cannot map falls back to the
    newest history event that maps, else ``unknown``. A ``CargoReturn``
    waybill is ``returning`` until received, and then ``returning`` and
    ``delivered`` (back at the sender). Everything else follows from that
    status in the same pass. Logs nothing about shapes: the coordinator
    checks those where the data comes in.
    """
    number = listing.number
    current = _current_status(listing, details)
    hops = _hops(details)
    code = current.code if current else None
    document = current.document if current else None
    if document and code is None:
        _warn_unmapped_document_status(document)
    status = map_parcel_status(code)
    if status is ParcelStatus.UNKNOWN:
        status = _status_from_history(hops) or ParcelStatus.UNKNOWN
    delivered = status is ParcelStatus.DELIVERED or document == _DOCUMENT_RETURNED
    if is_carrier_return(listing) and status in _RETURN_STAGES:
        # A return waybill carries the parcel back to its sender: it is
        # returning all the way, and its receipt is the parcel back at the
        # sender — finished, but never a delivery (PARCEL_CONTRACT.md).
        status = ParcelStatus.RETURNING

    planned, zone = _planned(listing, details)
    planned_from, planned_to = planned_for_status(
        status, *planned_window(planned, None, zone=zone)
    )
    pickup = is_pickup(
        _route_pickup(details),
        status,
        (_STATUS_MAP.get(_code(hop.get("code")) or "") for hop in hops),
    )
    parcels = _parcels(details)
    row = next(iter(listing.by_phone), {})
    current_block = (details or {}).get("currentStatus")
    recipient_name = (
        _name(current_block.get("recipientName"))
        if isinstance(current_block, dict)
        else None
    )

    return {
        "carrier": "Nova Post",
        "barcode": number,
        "sender": _name(row.get("CounterpartySenderDescription"))
        or _party((listing.shipment or {}).get("sender")),
        "receiver": _name(row.get("CounterpartyRecipientDescription"))
        or _party((listing.shipment or {}).get("recipient"))
        or recipient_name,
        "contents": _contents(listing, parcels),
        "status": status,
        "raw_status": (current.text or current.code) if current else None,
        "delivered": delivered,
        "delivered_at": _delivered_at(listing, hops, current) if delivered else None,
        "planned_from": planned_from,
        "planned_to": planned_to,
        "pickup": pickup,
        "pickup_point": _pickup_point(hops) if pickup else None,
        "url": url_template.format(ttn=number),
        "weight": _weight(parcels),
        "dimensions": _dimensions(parcels),
        "history": build_history(hops) if include_history else None,
        "raw": public_raw(listing, details),
    }
