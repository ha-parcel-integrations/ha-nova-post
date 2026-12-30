"""Pure helpers shared by the tracking hub and the account entries.

The status table, the delivery-window and list rules of the parcel contract and
the dynamic-polling arithmetic. Nothing here does I/O or holds Home Assistant
state beyond reading a config entry's options, so both sources map, sort, filter
and schedule exactly the same way.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, date, datetime, time, timedelta, tzinfo
import hashlib
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.util import dt as dt_util

from .const import (
    CONF_DELIVERED_FILTER_AMOUNT,
    CONF_DELIVERED_FILTER_TYPE,
    DEFAULT_DELIVERED_FILTER_AMOUNT,
    DEFAULT_DELIVERED_FILTER_TYPE,
    HOT_INTERVAL_MINUTES,
    HOT_LOOKAHEAD_HOURS,
    MID_INTERVAL_MINUTES,
    QUIET_WINDOW_END_HOUR,
    QUIET_WINDOW_START_HOUR,
    STAGGER_MINUTES,
    ParcelStatus,
)

_LOGGER = logging.getLogger(__name__)

# Where users report a status we do not map yet. Rewritten by the bootstrap
# script; it must point at the carrier's own repo so the log line is
# copy-pasteable straight into a new issue.
#
# The ``?template=`` parameter matters: without it the link opens a blank form,
# and the report comes back missing the version and the log line we need.
NEW_ISSUE_URL = (
    "https://github.com/ha-parcel-integrations/ha-nova-post/issues/new"
    "?template=unrecognised_status.yml"
)

# ``tracking[].code`` → canonical ParcelStatus. Nova Post's own published
# status tables (tracking, webhooks and the Ukrainian API, checked 2026-12-30) are the authority — the app's independent 18-category
# bucketing corroborates it, in particular the trap that matters most: the
# carrier's own "Delivered" wording (codes 7/8) means *arrived at the branch
# or locker*, not handed over. That is ``at_pickup_point`` here; the carrier's
# word for actually handed over is "Received" (9/10/11/106), mapped to
# ``delivered``. Neither the published table nor the app's bucketing is a
# superset of the other, so codes the tables lack (44, 129) are
# mapped from its bucketing — an unmapped code still falls back to ``unknown``
# with a one-shot warning, same as every other suite carrier.
_STATUS_MAP: dict[str, ParcelStatus] = {
    "1": ParcelStatus.REGISTERED,  # Ready to send
    "2": ParcelStatus.PROBLEM,  # Deleted
    "3": ParcelStatus.UNKNOWN,  # Number not found (Ukrainian API)
    "4": ParcelStatus.IN_TRANSIT,  # Accepted for sending
    "5": ParcelStatus.IN_TRANSIT,  # Sent from the sender's division
    "6": ParcelStatus.IN_TRANSIT,  # Arrived in the recipient's city
    "7": ParcelStatus.AT_PICKUP_POINT,  # Arrived at the division
    "8": ParcelStatus.AT_PICKUP_POINT,  # Arrived at the Postomat
    "9": ParcelStatus.DELIVERED,  # Closed
    "10": ParcelStatus.DELIVERED,  # Closed, money transfer sent to sender
    "11": ParcelStatus.DELIVERED,  # Closed, sender received the money transfer
    "12": ParcelStatus.IN_TRANSIT,  # Nova Post is putting the shipment together
    "13": ParcelStatus.IN_TRANSIT,  # Arrival at transit sorting centre
    "15": ParcelStatus.IN_TRANSIT,  # On the way to Ukraine (Ukrainian API)
    "16": ParcelStatus.IN_TRANSIT,  # Departure from transit sorting centre
    "17": ParcelStatus.IN_TRANSIT,  # Transit-warehouse arrival (carrier: unused)
    "19": ParcelStatus.IN_TRANSIT,  # Transit-warehouse departure (carrier: unused)
    "30": ParcelStatus.IN_TRANSIT,  # Arrived at customs terminal
    "31": ParcelStatus.IN_TRANSIT,  # Departed from customs terminal
    "41": ParcelStatus.IN_TRANSIT,  # In the sender's city
    "44": ParcelStatus.IN_TRANSIT,  # On the way
    "70": ParcelStatus.IN_TRANSIT,  # Added to the manifest (international)
    "80": ParcelStatus.IN_TRANSIT,  # Departed from the airport by aircraft
    "81": ParcelStatus.IN_TRANSIT,  # Arrived at the destination airport
    "99": ParcelStatus.PROBLEM,  # Delivery to Postomat impossible
    "101": ParcelStatus.OUT_FOR_DELIVERY,  # Uploaded to the courier
    "102": ParcelStatus.RETURNING,  # Returns (sender ordered a return)
    "103": ParcelStatus.RETURNING,  # Refusal of shipment
    "104": ParcelStatus.IN_TRANSIT,  # Redirecting
    "105": ParcelStatus.PROBLEM,  # Utilization
    "106": ParcelStatus.DELIVERED,  # Received; return-shipment docs created
    "107": ParcelStatus.AT_PICKUP_POINT,  # At pickup point
    "110": ParcelStatus.IN_TRANSIT,  # Transferred to temporary storage
    "111": ParcelStatus.PROBLEM,  # Failed delivery attempt
    "112": ParcelStatus.IN_TRANSIT,  # Delivery date postponed
    "113": ParcelStatus.PROBLEM,  # Storage period expired
    "114": ParcelStatus.IN_TRANSIT,  # Customs: awaiting clearance
    "115": ParcelStatus.IN_TRANSIT,  # Arrived at customs terminal
    "116": ParcelStatus.PROBLEM,  # Broker refusal — under resolution
    "117": ParcelStatus.PROBLEM,  # Cargo not found or lost (customs)
    "118": ParcelStatus.PROBLEM,  # Forbidden content — delivery impossible
    "119": ParcelStatus.IN_TRANSIT,  # Customs: clearance in progress
    "120": ParcelStatus.IN_TRANSIT,  # Customs: clearance completed
    "121": ParcelStatus.IN_TRANSIT,  # Sent to destination city after customs
    "122": ParcelStatus.IN_TRANSIT,  # Customs: preparing documents
    "123": ParcelStatus.PROBLEM,  # Awaiting information from the recipient
    "124": ParcelStatus.PROBLEM,  # Lost
    "125": ParcelStatus.IN_TRANSIT,  # Customs: verifying
    "126": ParcelStatus.IN_TRANSIT,  # Customs: document processing
    "127": ParcelStatus.IN_TRANSIT,  # Customs: document processing
    "128": ParcelStatus.IN_TRANSIT,  # Customs: document processing
    "129": ParcelStatus.RETURNING,  # Refused
    "130": ParcelStatus.PROBLEM,  # Import prohibited by customs
    "131": ParcelStatus.RETURNING,  # Return of uncleared cargo
    "132": ParcelStatus.RETURNING,  # Preparing for return
    "133": ParcelStatus.PROBLEM,  # Client communication re: customs comment
    "134": ParcelStatus.IN_TRANSIT,  # Handed to the customs broker
    "135": ParcelStatus.IN_TRANSIT,  # Placed in storage area
    "138": ParcelStatus.PROBLEM,  # Delay: incorrect recipient information
    "141": ParcelStatus.PROBLEM,  # Storage period expired
    "144": ParcelStatus.PROBLEM,  # Storage period expired
    "149": ParcelStatus.IN_TRANSIT,  # In storage
    "155": ParcelStatus.PROBLEM,  # Transferred for disposal
    "197": ParcelStatus.IN_TRANSIT,  # Customs inspection
    "198": ParcelStatus.IN_TRANSIT,  # Customs inspection
    "199": ParcelStatus.IN_TRANSIT,  # Customs: clearance stage
    "999": ParcelStatus.UNKNOWN,  # Undetermined — the carrier's own catch-all
}

# "Received" bucket — the carrier's own word for actually handed over, as
# opposed to merely arrived and waiting. Used both by the status map above and
# by ``_delivered_at`` below to find which hop was the delivery itself.
_RECEIVED_CODES = frozenset({"9", "10", "11", "106"})

# Status codes we have already warned about, so each unmapped one is logged
# only once per HA session instead of on every poll.
_unmapped_statuses_logged: set[str] = set()


def _warn_unmapped_status(code: str) -> None:
    """Log an unmapped carrier status once, with a copy-paste issue link."""
    if code in _unmapped_statuses_logged:
        return
    _unmapped_statuses_logged.add(code)
    _LOGGER.warning(
        "Unrecognised Nova Post tracking code — help us map it. Open an issue "
        "and paste this line: %s\n  code=%s → reported as 'unknown'",
        NEW_ISSUE_URL,
        code,
    )


def map_parcel_status(code: str | None) -> ParcelStatus:
    """Map a Nova Post ``tracking[].code`` to a canonical :class:`ParcelStatus`.

    ``None`` (no scan yet, or a not-yet-fetched placeholder) reports
    ``unknown`` silently; an unrecognised code reports ``unknown`` with a
    one-shot warning. Map on the numeric ``code`` only — never on
    ``event_name``, the human-readable text paired with it, which is localised.
    """
    if not code:
        return ParcelStatus.UNKNOWN
    mapped = _STATUS_MAP.get(code)
    if mapped is not None:
        return mapped
    _warn_unmapped_status(code)
    return ParcelStatus.UNKNOWN


def parse_api_key_expires(value: Any) -> date | None:
    """Return the stored API key expiry date, or ``None`` when absent or malformed."""
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def parse_iso(value: str | None) -> datetime | None:
    """Parse an ISO 8601 string to an aware datetime, or ``None`` on failure.

    Naive values are treated as UTC so a list always sorts without crashing on
    a mixed set.
    """
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _moment(value: Any, zone: tzinfo) -> tuple[datetime, bool, str] | None:
    """Return ``(aware datetime, date_only, text)`` for a carrier time, or ``None``.

    A naive time or a bare date gets ``zone``; an aware time keeps its offset
    and, when it came in as a string, its own spelling.
    """
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        moment = datetime.combine(value, time.min, tzinfo=zone)
        return moment, True, moment.isoformat()
    elif isinstance(value, str) and value:
        try:
            if len(value) == 10:
                moment = datetime.combine(
                    date.fromisoformat(value), time.min, tzinfo=zone
                )
                return moment, True, moment.isoformat()
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        if parsed.tzinfo:
            return parsed, False, value
    else:
        return None
    moment = parsed if parsed.tzinfo else parsed.replace(tzinfo=zone)
    return moment, False, moment.isoformat()


def _end_of_day(moment: datetime, zone: tzinfo) -> datetime:
    local = moment.astimezone(zone)
    return datetime.combine(local.date(), time(23, 59, 59), tzinfo=zone)


def planned_window(
    start: Any, end: Any, *, zone: tzinfo
) -> tuple[str | None, str | None]:
    """Return ``(planned_from, planned_to)`` in the canonical window shape.

    ``start`` and ``end`` are ISO strings, dates or datetimes, or ``None``; an
    epoch number must be converted first (see ``to_iso_timestamp``). A window
    keeps both ends. One moment with a time ends at ``23:59:59`` the same local
    day; a date covers ``00:00:00`` to ``23:59:59``; two dates run from the
    first day's start to the last day's end. Equal values are one moment,
    reversed values are swapped, and ``planned_to`` is never set without
    ``planned_from``. ``zone`` is the carrier's own zone: it dates naive times
    and bare dates and decides which day a moment ends on, so a ``Z`` moment
    still ends on the carrier's local day. When nothing is left of that day
    after the moment, there is no ``planned_to``.
    """
    first = _moment(start, zone)
    last = _moment(end, zone)
    if first is None:
        first, last = last, None
    if first is None:
        return None, None

    def closing(moment: tuple[datetime, bool, str]) -> datetime:
        return _end_of_day(moment[0], zone) if moment[1] else moment[0]

    if last is not None and closing(last) < first[0]:
        first, last = last, first
    if last is not None and closing(last) == first[0]:
        last = None

    if last is None:
        end_of_day = _end_of_day(first[0], zone)
        return first[2], end_of_day.isoformat() if end_of_day > first[0] else None
    return first[2], closing(last).isoformat() if last[1] else last[2]


_NO_WINDOW_STATUSES = frozenset(
    {ParcelStatus.AT_PICKUP_POINT, ParcelStatus.RETURNING, ParcelStatus.DELIVERED}
)


def planned_for_status(
    status: ParcelStatus, planned_from: str | None, planned_to: str | None
) -> tuple[str | None, str | None]:
    """Empty the delivery window once the parcel is at its destination or done."""
    if status in _NO_WINDOW_STATUSES:
        return None, None
    return planned_from, planned_to


def is_pickup(
    route_flag: bool | None,
    status: ParcelStatus,
    event_statuses: Iterable[ParcelStatus | None] = (),
) -> bool:
    """Whether the delivery route ends at a pickup point.

    The carrier's own route flag wins; otherwise the parcel having reached
    ``AT_PICKUP_POINT`` at any point counts, so the value survives collection.
    """
    if route_flag:
        return True
    return status is ParcelStatus.AT_PICKUP_POINT or any(
        event is ParcelStatus.AT_PICKUP_POINT for event in event_statuses
    )


def sort_parcels_by_ts(
    parcels: list[dict], key_field: str, *, descending: bool = False
) -> list[dict]:
    """Return normalised parcels sorted by the ISO timestamp at ``key_field``.

    The suite's sort contract: incoming/outgoing ascending on ``planned_from``,
    delivered descending on ``delivered_at``. Parcels whose value is missing or
    unparseable always sort to the end, regardless of ``descending``.
    """
    with_ts: list[tuple[datetime, dict]] = []
    without_ts: list[dict] = []
    for parcel in parcels:
        parsed = parse_iso(parcel.get(key_field))
        if parsed is None:
            without_ts.append(parcel)
        else:
            with_ts.append((parsed, parcel))
    with_ts.sort(key=lambda item: item[0], reverse=descending)
    return [parcel for _, parcel in with_ts] + without_ts


def apply_delivered_filter(parcels: list[dict], entry: ConfigEntry) -> list[dict]:
    """Trim the delivered list per the entry's retention option.

    ``parcels`` must already be sorted newest-first. ``days`` keeps deliveries
    from the last N days (an unparseable ``delivered_at`` is kept rather than
    silently dropped); the ``parcels`` type keeps the N most recent. Parcels
    stay *tracked* either way — this only controls what the delivered sensor
    shows.
    """
    options = entry.options
    filter_type = options.get(CONF_DELIVERED_FILTER_TYPE, DEFAULT_DELIVERED_FILTER_TYPE)
    amount = int(
        options.get(CONF_DELIVERED_FILTER_AMOUNT, DEFAULT_DELIVERED_FILTER_AMOUNT)
    )
    if filter_type == "days":
        cutoff = datetime.now(UTC) - timedelta(days=amount)
        return [
            parcel
            for parcel in parcels
            if (parsed := parse_iso(parcel.get("delivered_at"))) is None
            or parsed >= cutoff
        ]
    return parcels[:amount]


def _stagger_minutes(entry_id: str) -> int:
    """Deterministic per-install offset, stable across restarts."""
    digest = hashlib.sha256(entry_id.encode()).hexdigest()
    return int(digest, 16) % STAGGER_MINUTES


def _in_quiet_window(moment: datetime) -> bool:
    """Whether ``moment`` (local time) falls in the no-polling window."""
    return QUIET_WINDOW_START_HOUR <= moment.hour < QUIET_WINDOW_END_HOUR


def _next_anchor(now: datetime) -> datetime:
    """Return the next of the two daily anchors (00:00 / 06:00 local)."""
    six_today = now.replace(
        hour=QUIET_WINDOW_END_HOUR, minute=0, second=0, microsecond=0
    )
    if now < six_today:
        return six_today
    return (now + timedelta(days=1)).replace(
        hour=QUIET_WINDOW_START_HOUR, minute=0, second=0, microsecond=0
    )


def _hottest_tier_minutes(
    active_parcels: list[dict], now: datetime, *, stop_when_empty: bool = True
) -> int | None:
    """Tier for the barcode-based model, or the account model.

    ``None`` means "stop polling entirely" — nothing is tracked, or every
    tracked parcel is already delivered (already filtered out of
    ``active_parcels`` by the caller). An account entry passes
    ``stop_when_empty=False``: its mid-tier poll is the only way to discover
    a new parcel, so it never stops.
    """
    if not active_parcels:
        return None if stop_when_empty else MID_INTERVAL_MINUTES

    for parcel in active_parcels:
        if parcel["status"] != ParcelStatus.OUT_FOR_DELIVERY:
            continue
        planned_from = parcel.get("planned_from")
        if not planned_from:
            return HOT_INTERVAL_MINUTES
        planned_dt = dt_util.parse_datetime(planned_from)
        if planned_dt is None:
            return HOT_INTERVAL_MINUTES
        if dt_util.as_utc(now) >= dt_util.as_utc(planned_dt) - timedelta(
            hours=HOT_LOOKAHEAD_HOURS
        ):
            return HOT_INTERVAL_MINUTES

    return MID_INTERVAL_MINUTES


# Home Assistant floors the loop time when it schedules a refresh, so a poll
# aimed exactly at an anchor can fire up to a second early, land just outside
# the quiet window and reschedule itself for the same anchor in a tight loop.
_ANCHOR_SLACK = timedelta(seconds=2)


def _next_update_interval(
    now: datetime, tier_minutes: int | None, entry_id: str
) -> timedelta | None:
    """Turn a tier into the coordinator's next ``update_interval``.

    ``None`` fully suspends scheduling (``DataUpdateCoordinator`` honours
    this natively). Otherwise, clamp the naive next-due time forward to the
    next anchor whenever it would land inside the quiet window — including
    when ``now`` itself is already inside it (an anchor poll computing its
    own follow-up).
    """
    if tier_minutes is None:
        return None

    if _in_quiet_window(now):
        return _next_anchor(now) - now + _ANCHOR_SLACK

    stagger = timedelta(minutes=_stagger_minutes(entry_id))
    candidate = now + timedelta(minutes=tier_minutes) + stagger
    if _in_quiet_window(candidate):
        return _next_anchor(now) - now + _ANCHOR_SLACK
    return candidate - now
