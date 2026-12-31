"""Coordinator for a Nova Post account entry (an API key).

Fetching, source bookkeeping and event firing; the mapping lives in
:mod:`.parcels`. It extends the tracking hub's coordinator, which owns the
contents overlay, the device lookup and the incoming events.

Each poll reads the account's lists, then the tracking details of every parcel
that is not finished. One incoming list is required: the by-phone one for a
``ukraine`` account, the international one for an ``international`` account and
for a Ukrainian one whose key the by-phone list refuses. When it fails, the
poll fails and the last data stays. Any other source keeps its last rows when
it fails, and only a complete answer removes a parcel. An auth error or a 429
from any request fails the whole poll. Everything is published together, once
the poll succeeded.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
import logging
from typing import Any, NoReturn

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.util import dt as dt_util

from ..const import (
    CARRIER_TZ,
    CONF_INCLUDE_HISTORY,
    CONF_REGION,
    DEFAULT_INCLUDE_HISTORY,
    DOMAIN,
    LIST_MAX_PAGES,
    LIST_WINDOW_DAYS,
    REGION_UKRAINE,
    TRACKING_BATCH_SIZE,
    TRACKING_URL_TEMPLATE,
    UKRAINE_TRACKING_URL_TEMPLATE,
    ParcelStatus,
)
from ..contents import normalize_code
from ..shared import (
    _hottest_tier_minutes,
    _next_update_interval,
    _stagger_minutes,
    apply_delivered_filter,
    sort_parcels_by_ts,
)
from ..tracking.coordinator import NovaPostCoordinator
from .client import (
    NovaPostAccountApiClient,
    NovaPostAccountApiError,
    NovaPostAccountAuthError,
    NovaPostShipmentsFilterError,
    NovaPostUkraineKeyRefusedError,
)
from .parcels import (
    DELETED_CODE,
    INCOMING,
    LIST_SOURCES,
    OUTGOING,
    SHIPMENTS_IN,
    SHIPMENTS_OUT,
    Listing,
    check_source_rows,
    check_tracking_item,
    created_within,
    list_code,
    merge_listings,
    normalize_parcel,
    resolve_directions,
    row_number,
)

_LOGGER = logging.getLogger(__name__)

# Base for the 429 backoff when the answer carries no ``Retry-After``:
# ``BACKOFF_BASE_SECONDS * 2**consecutive_429``, capped at
# ``BACKOFF_CAP_SECONDS``.
BACKOFF_BASE_SECONDS = 60
BACKOFF_CAP_SECONDS = 3600

# Source states, as diagnostics show them.
STATE_PENDING = "pending"  # never answered yet
STATE_OK = "ok"  # complete answer
STATE_INCOMPLETE = "incomplete"  # cut at the page cap; merged, nothing dropped
STATE_FAILED = "failed"  # last answer failed; previous rows kept
STATE_REFUSED = "refused"  # the key stopped opening it; previous rows kept
# this key never opened it, or the server no longer knows the list's filter
STATE_UNSUPPORTED = "unsupported"
TRACKING = "tracking"
_ANSWERED = (STATE_OK, STATE_INCOMPLETE)


# One list's answer: its rows and whether they are all of them, or its error.
type _Outcome = tuple[list[Any], bool] | NovaPostAccountApiError


@dataclass
class _Source:
    """One source's last good rows and how its last request went."""

    rows: dict[str, dict] | None = None
    state: str = STATE_PENDING
    last_success: datetime | None = None
    # The states already warned about; emptied once the source is whole again.
    warned: set[str] = field(default_factory=set)


@dataclass
class _Update:
    """What a poll found for one source, not published yet."""

    rows: dict[str, dict] | None
    state: str = STATE_OK
    problem: str | None = None  # the warning to log once


def _rows_by_number(rows: list[Any]) -> tuple[dict[str, dict], int]:
    """Group a list's rows by number; also count the rows without one."""
    by_number: dict[str, dict] = {}
    unusable = 0
    for row in rows:
        if (number := row_number(row)) is not None:
            by_number[number] = row
        else:
            unusable += 1
    return by_number, unusable


def _split_delivered(parcels: list[dict]) -> tuple[list[dict], list[dict]]:
    """Return the active and the delivered parcels, each in the suite's order."""
    return (
        sort_parcels_by_ts([p for p in parcels if not p["delivered"]], "planned_from"),
        sort_parcels_by_ts(
            [p for p in parcels if p["delivered"]], "delivered_at", descending=True
        ),
    )


class NovaPostAccountCoordinator(NovaPostCoordinator):
    """Polls an account's lists and publishes both directions.

    ``data`` is the active incoming parcels and ``delivered`` the delivered
    ones after the retention filter, as on the hub; ``outgoing`` and
    ``delivered_outgoing`` are the same split for the parcels the account
    sends.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        client: NovaPostAccountApiClient,
        entry: ConfigEntry,
    ) -> None:
        """Initialise the coordinator."""
        # The hub coordinator owns the suite-standard contents, device and
        # event behaviour; its own client is never called from here.
        super().__init__(hass, client, entry)  # type: ignore[arg-type]
        self._account = client
        self.outgoing: list[dict] = []
        self.delivered_outgoing: list[dict] = []
        self.region: str = entry.data.get(CONF_REGION, REGION_UKRAINE)
        # An international account never reads the Ukrainian by-phone lists.
        self._list_sources: tuple[str, ...] = (
            LIST_SOURCES
            if self.region == REGION_UKRAINE
            else (SHIPMENTS_IN, SHIPMENTS_OUT)
        )
        self._sources = {name: _Source() for name in (*self._list_sources, TRACKING)}
        # Numbers whose last tracking fetch saw them finished: not asked again.
        self._final: set[str] = set()
        # barcode -> last seen ParcelStatus of an outgoing parcel; ``None``
        # until the first poll, which is the baseline.
        self._known_outgoing_state: dict[str, ParcelStatus] | None = None
        # id(published parcel) -> the contents the carrier itself reported,
        # so clearing the user's text restores it.
        self._carrier_contents: dict[int, str | None] = {}
        self._consecutive_429 = 0
        # Whether either by-phone list answered with this key in this run.
        self._by_phone_worked = False
        # Numbers whose tracking failed on the baseline poll: their first
        # details are their own baseline, not news.
        self._tracking_baseline_pending: set[str] = set()
        self._last_attempt: dict[str, Any] | None = None

    @property
    def payloads(self) -> dict[str, list[dict]]:
        """The accepted rows and tracking items by source, for diagnostics only."""
        return {
            name: list((source.rows or {}).values())
            for name, source in self._sources.items()
        }

    @property
    def last_attempt(self) -> dict[str, Any] | None:
        """When the last poll ran and, if it failed, why (diagnostics only)."""
        return self._last_attempt

    @property
    def source_status(self) -> dict[str, dict[str, Any]]:
        """Each source's state and last good answer, for diagnostics."""
        return {
            name: {
                "state": source.state,
                "last_success": (
                    source.last_success.isoformat() if source.last_success else None
                ),
                "rows": None if source.rows is None else len(source.rows),
            }
            for name, source in self._sources.items()
        }

    @callback
    def async_reapply_contents(self) -> None:
        """Re-read the contents store into every published list, without a poll.

        Publishes new dicts: Home Assistant's current states hold the old ones,
        so changing those in place would look like no change at all.
        """
        carrier_contents: dict[int, str | None] = {}

        def reapplied(parcels: list[dict]) -> list[dict]:
            fresh = []
            for parcel in parcels:
                carrier_value = self._carrier_contents.get(id(parcel))
                copy = self._apply_contents({**parcel, "contents": carrier_value})
                carrier_contents[id(copy)] = carrier_value
                fresh.append(copy)
            return fresh

        self.data = reapplied(self.data or [])
        self.delivered = reapplied(self.delivered)
        self.outgoing = reapplied(self.outgoing)
        self.delivered_outgoing = reapplied(self.delivered_outgoing)
        self._carrier_contents = carrier_contents
        self.async_update_listeners()

    async def _async_update_data(self) -> list[dict]:
        """Poll; after a failure retry at the daytime cadence.

        The hub's failure path looks at incoming parcels only and lets the
        quiet window push a failed midnight poll to the morning. An account
        retries after its own tier over both directions instead — never
        stopping. A 429's ``retry_after`` still wins: Home Assistant applies
        it over this interval.
        """
        attempt = datetime.now(UTC).isoformat()
        try:
            data = await self._async_poll()
        except Exception as err:
            now = dt_util.now()
            tier = _hottest_tier_minutes(
                [*(self.data or []), *self.outgoing], now, stop_when_empty=False
            )
            self.update_interval = timedelta(
                minutes=(tier or 0) + _stagger_minutes(self.config_entry.entry_id)
            )
            self._last_attempt = {
                "at": attempt,
                "ok": False,
                # Our own errors carry fixed texts only; anything else is
                # shown by its type.
                "error": (
                    f"{type(err).__name__}: {err}"
                    if isinstance(err, (UpdateFailed, ConfigEntryAuthFailed))
                    else type(err).__name__
                ),
            }
            raise
        self._last_attempt = {"at": attempt, "ok": True, "error": None}
        return data

    def _raise_if_fatal(self, err: NovaPostAccountApiError) -> None:
        """Fail the poll at once on a refused key or a 429, from any request."""
        if isinstance(err, NovaPostAccountAuthError):
            raise ConfigEntryAuthFailed("Nova Post refused the API key") from None
        if err.status_code == 429:
            self._consecutive_429 += 1
            retry_after = err.retry_after or min(
                BACKOFF_BASE_SECONDS * 2**self._consecutive_429, BACKOFF_CAP_SECONDS
            )
            raise UpdateFailed(
                "Nova Post rate-limited (429)", retry_after=retry_after
            ) from None

    def _fail(self, what: str, err: NovaPostAccountApiError) -> NoReturn:
        """Fail the poll for something it cannot do without; the last data stays."""
        self._raise_if_fatal(err)
        raise UpdateFailed(f"Nova Post {what} unavailable: {err.detail}") from None

    async def _async_fetch_lists(self, since: date, until: date) -> dict[str, _Outcome]:
        """Read every list of this account; raise when the required one fails."""
        account = self._account
        fetchers: dict[str, Callable[[], Awaitable[tuple[list[Any], bool]]]] = {
            INCOMING: lambda: account.async_get_incoming(since, until),
            OUTGOING: lambda: account.async_get_outgoing(since, until),
            SHIPMENTS_IN: lambda: account.async_get_shipments(INCOMING),
            SHIPMENTS_OUT: lambda: account.async_get_shipments(OUTGOING),
        }
        outcomes: dict[str, _Outcome] = {}
        required = self._list_sources[0]
        for name in self._list_sources:
            if name == OUTGOING and required == SHIPMENTS_IN:
                # The key was just refused for the by-phone incoming list.
                outcomes[OUTGOING] = outcomes[INCOMING]
                continue
            try:
                outcomes[name] = await fetchers[name]()
            except NovaPostUkraineKeyRefusedError as err:
                await self._async_check_key()
                outcomes[name] = err
                if name == INCOMING:
                    required = SHIPMENTS_IN
            except NovaPostAccountApiError as err:
                if name == required:
                    # Diagnostics only: its rows and parcels stay as they were.
                    self._sources[name].state = (
                        STATE_UNSUPPORTED
                        if isinstance(err, NovaPostShipmentsFilterError)
                        else STATE_FAILED
                    )
                    self._fail(f"{name} list", err)
                self._raise_if_fatal(err)
                outcomes[name] = err
        return outcomes

    async def _async_check_key(self) -> None:
        """Ask the international API whether a key the Ukrainian one refused is good."""
        try:
            await self._account.async_authorize(force=True)
        except NovaPostAccountApiError as err:
            self._fail("authorization", err)

    def _source_update(self, name: str, outcome: _Outcome) -> _Update:
        """Work out a list's next rows and state from its answer or error."""
        last_rows = dict(self._sources[name].rows or {})
        if isinstance(outcome, NovaPostUkraineKeyRefusedError):
            problem = (
                f"This Nova Post API key does not open the Ukrainian API's {name} "
                "list by phone number; the account's other lists are still followed"
            )
            if self._by_phone_worked:
                # One refusal must not drop every parcel the key found before.
                return _Update(last_rows, STATE_REFUSED, problem)
            return _Update(None, STATE_UNSUPPORTED, problem)
        if isinstance(outcome, NovaPostShipmentsFilterError):
            return _Update(
                last_rows or None,
                STATE_UNSUPPORTED,
                f"Nova Post's {name} list no longer accepts its direction filter, "
                "so it cannot be read; its last known parcels stay",
            )
        if isinstance(outcome, NovaPostAccountApiError):
            return _Update(
                last_rows,
                STATE_FAILED,
                f"Nova Post {name} list unavailable ({outcome.detail}); keeping its "
                "last known parcels until it answers again",
            )

        rows, complete = outcome
        check_source_rows(name, rows)
        fresh, unusable = _rows_by_number(rows)
        if complete and not unusable:
            return _Update(fresh)
        reason = (
            f"{unusable} row(s) without a usable number"
            if complete
            else f"more than {LIST_MAX_PAGES} pages"
        )
        return _Update(
            {**last_rows, **fresh},
            STATE_INCOMPLETE,
            f"Nova Post {name} list is incomplete ({reason}); no parcel is dropped "
            "from it until it comes back whole",
        )

    def _event_baselines(
        self,
        listings: dict[str, Listing],
        updates: dict[str, _Update],
        untracked: set[str],
        incoming: list[dict],
        outgoing: list[dict],
    ) -> set[str]:
        """Return the numbers whose change is no news, and adjust the baselines.

        * A number never seen before is a baseline only when every list that
          has it answers for the first time in this run; one healthy list
          holding it makes it news.
        * The first details of a number whose tracking failed on the baseline
          poll are its baseline.
        * A parcel that changed direction is compared with its last status in
          the other direction: unchanged is silent, a real change fires the
          event of its new direction.
        """
        known_in, known_out = self._known_state, self._known_outgoing_state
        current = {parcel["barcode"] for parcel in incoming + outgoing}
        if known_in is None or known_out is None:
            self._tracking_baseline_pending = untracked & current
            return set()

        first_answers = {
            name
            for name in self._list_sources
            if updates[name].state in _ANSWERED
            and self._sources[name].last_success is None
        }
        quiet = {
            number
            for number in current - known_in.keys() - known_out.keys()
            if listings[number].rows.keys() <= first_answers
        }
        settled = {
            number
            for number in self._tracking_baseline_pending
            if number in (updates[TRACKING].rows or {})
        }
        quiet |= settled
        self._tracking_baseline_pending = (
            self._tracking_baseline_pending & current
        ) - settled

        times = self._known_delivery_times or {}
        moved_in = [
            p
            for p in incoming
            if p["barcode"] in known_out and p["barcode"] not in known_in
        ]
        moved_out = {
            p["barcode"]: known_in[p["barcode"]]
            for p in outgoing
            if p["barcode"] in known_in and p["barcode"] not in known_out
        }
        self._known_state = known_in | {
            p["barcode"]: known_out[p["barcode"]] for p in moved_in
        }
        self._known_delivery_times = times | {
            p["barcode"]: (p["planned_from"], p["planned_to"]) for p in moved_in
        }
        self._known_outgoing_state = known_out | moved_out
        return quiet

    def _publish_sources(self, updates: dict[str, _Update], stamp: datetime) -> None:
        """Store each source's rows and state; warn once until it is whole again."""
        for name, update in updates.items():
            source = self._sources[name]
            source.rows, source.state = update.rows, update.state
            if update.state in _ANSWERED:
                source.last_success = stamp
            if update.problem is None:
                if source.warned:
                    _LOGGER.info("Nova Post %s list is answering again", name)
                source.warned.clear()
            elif update.state not in source.warned:
                source.warned.add(update.state)
                _LOGGER.warning("%s", update.problem)

    async def _async_poll(self) -> list[dict]:
        """Read every source, enrich, normalise and publish both directions."""
        now = dt_util.now()
        today = now.astimezone(CARRIER_TZ).date()
        outcomes = await self._async_fetch_lists(
            today - timedelta(days=LIST_WINDOW_DAYS), today + timedelta(days=1)
        )
        if any(isinstance(outcomes.get(name), tuple) for name in (INCOMING, OUTGOING)):
            self._by_phone_worked = True
        updates = {
            name: self._source_update(name, outcome)
            for name, outcome in outcomes.items()
        }
        window_start = now - timedelta(days=LIST_WINDOW_DAYS)
        for name in (SHIPMENTS_IN, SHIPMENTS_OUT):
            # The server filters these neither by date nor by deletion.
            if rows := updates[name].rows:
                updates[name].rows = {
                    number: row
                    for number, row in rows.items()
                    if not row.get("deletedAt") and created_within(row, window_start)
                }
        listings = merge_listings(
            {name: update.rows or {} for name, update in updates.items()}
        )
        # A deleted waybill is no parcel. Left out only here: it can still name
        # the waybill that replaced it, which takes its direction.
        directions = {
            number: direction
            for number, direction in resolve_directions(listings).items()
            if list_code(listings[number]) != DELETED_CODE
        }
        updates[TRACKING], fetched, untracked = await self._async_enrich(directions)
        details = updates[TRACKING].rows or {}

        include_history = bool(
            self.config_entry.options.get(CONF_INCLUDE_HISTORY, DEFAULT_INCLUDE_HISTORY)
        )
        carrier_contents: dict[int, str | None] = {}
        split: dict[str, list[dict]] = {INCOMING: [], OUTGOING: []}
        for number, direction in directions.items():
            parcel = normalize_parcel(
                listings[number],
                details.get(number),
                include_history=include_history,
                url_template=(
                    UKRAINE_TRACKING_URL_TEMPLATE
                    if self.region == REGION_UKRAINE
                    else TRACKING_URL_TEMPLATE
                ),
            )
            carrier_contents[id(parcel)] = parcel["contents"]
            split[direction].append(self._apply_contents(parcel))
        active_in, delivered_in = _split_delivered(split[INCOMING])
        active_out, delivered_out = _split_delivered(split[OUTGOING])
        incoming, outgoing = active_in + delivered_in, active_out + delivered_out

        # ---- publish: everything below only runs for a successful poll ----
        quiet = self._event_baselines(listings, updates, untracked, incoming, outgoing)
        self._fire_change_events([p for p in incoming if p["barcode"] not in quiet])
        self._fire_outgoing_change_events(
            [p for p in outgoing if p["barcode"] not in quiet]
        )
        self._known_state = {p["barcode"]: p["status"] for p in incoming}
        self._known_delivery_times = {
            p["barcode"]: (p["planned_from"], p["planned_to"]) for p in incoming
        }
        self._known_outgoing_state = {p["barcode"]: p["status"] for p in outgoing}

        self.delivered = apply_delivered_filter(delivered_in, self.config_entry)
        self.outgoing = active_out
        self.delivered_outgoing = apply_delivered_filter(
            delivered_out, self.config_entry
        )
        self._carrier_contents = carrier_contents
        self.known_codes = frozenset(normalize_code(number) for number in directions)
        # A finished parcel is asked once more and then left alone.
        self._final = (self._final | fetched) & {
            p["barcode"] for p in delivered_in + delivered_out
        }

        self.last_success_time = datetime.now(UTC)
        self._publish_sources(updates, self.last_success_time)
        self._consecutive_429 = 0
        self._current_tier_minutes = _hottest_tier_minutes(
            active_in + active_out, now, stop_when_empty=False
        )
        self.update_interval = _next_update_interval(
            dt_util.now(), self._current_tier_minutes, self.config_entry.entry_id
        )
        return active_in

    async def _async_enrich(
        self, directions: dict[str, str]
    ) -> tuple[_Update, set[str], set[str]]:
        """Fetch tracking details for every parcel not known to be finished.

        Returns the details to keep, the numbers that got a usable item this
        poll and the numbers of the failed batches. A number without a usable
        item keeps its cached details and is asked again.
        """
        details = {
            number: item
            for number, item in (self._sources[TRACKING].rows or {}).items()
            if number in directions
        }
        update = _Update(details)
        wanted = [number for number in directions if number not in self._final]
        fetched: set[str] = set()
        untracked: set[str] = set()
        for start in range(0, len(wanted), TRACKING_BATCH_SIZE):
            batch = wanted[start : start + TRACKING_BATCH_SIZE]
            try:
                found = await self._account.async_track(batch)
            except NovaPostAccountApiError as err:
                self._raise_if_fatal(err)
                untracked.update(batch)
                update.state = STATE_FAILED
                update.problem = (
                    f"Nova Post tracking details unavailable ({err.detail}); keeping "
                    "the last known ones until they can be read again"
                )
                continue
            for item in found.values():
                check_tracking_item(item)
            details.update(found)
            fetched.update(found)
        return update, fetched, untracked

    def _fire_outgoing_change_events(self, parcels: list[dict]) -> None:
        """Fire status-changed / delivered events for outgoing parcels.

        Same rules as the incoming events: silent on the first poll, the hop
        to ``delivered`` fires only ``_outgoing_parcel_delivered``, and there is
        no outgoing ``registered`` or ``delivery_time_changed`` event.
        """
        if self._known_outgoing_state is None:
            return
        device_id = self._device_id()
        for parcel in parcels:
            barcode = parcel.get("barcode")
            if not barcode or barcode not in self._known_outgoing_state:
                continue
            old_status = self._known_outgoing_state[barcode]
            new_status = parcel["status"]
            if old_status == new_status:
                continue
            if new_status == ParcelStatus.DELIVERED:
                self.hass.bus.async_fire(
                    f"{DOMAIN}_outgoing_parcel_delivered",
                    {**parcel, "device_id": device_id},
                )
            else:
                self.hass.bus.async_fire(
                    f"{DOMAIN}_outgoing_parcel_status_changed",
                    {
                        **parcel,
                        "device_id": device_id,
                        "old_status": old_status,
                        "new_status": new_status,
                    },
                )
