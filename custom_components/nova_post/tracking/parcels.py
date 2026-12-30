"""Canonical parcel shape, status mapping and list helpers.

Everything in this module is a **pure function** — no I/O, no Home Assistant
objects beyond the config entry's options. That is deliberate: it keeps the
carrier-specific mapping (which you rewrite per carrier) apart from the
coordinator (which is nearly identical everywhere), and it makes the mapping
trivially unit-testable without spinning up HA.

**2026-08-13: rewritten for the ``/site/v.1.0/`` REST surface**, replacing the
``getStatusDocuments`` JSON-RPC mapping. The trigger was a real captured
payload (TTN ``12348``, an in-flight CN→MD parcel) that confirmed
``history``, ``weight``
(kg), ``dimensions`` (cm), ``pickup_point`` and a constructible ``url`` — all
of which the old surface lacked. The one thing lost in the move:
``sender``/``receiver`` are always ``None`` here: the payload's party blocks
carry only geography and the contract wants names, never a location. They are
not part of ``KNOWN_CAPABILITIES`` (const.py).

The payload is now **confirmed**, not reconstructed, so most of this module's
old "first non-empty field" self-reporting (built for a payload whose values
had only ever been seen empty) is gone. What is still a guess and still
warns once: the delivered-at inference (no field is named anything like
``delivered_at`` — the newest "Received"-bucket ``tracking[]`` hop is the best
candidate, not a confirmed one) and an unrecognised status code.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.util import dt as dt_util

from ..const import HISTORY_MAX_EVENTS, TRACKING_URL_TEMPLATE, ParcelStatus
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

# ---------------------------------------------------------------------------
# Self-reporting (see .github/CONVENTIONS.md § Unconfirmed data)
# ---------------------------------------------------------------------------

# The full top-level key inventory of a real captured response (TTN 12348).
# A key outside this set is schema drift worth hearing about — the public
# surface may have grown since this was written.
_KNOWN_TOP_LEVEL_FIELDS = frozenset(
    {
        "number",
        "sender",
        "recipient",
        "scheduled_delivery_date",
        "payer_type",
        "total_weight",
        "tracking",
        "alternative_numbers",
        "parcels",
        "alternativeNumbersGW",
        "alternativeNumbersGWNew",
        "deliveryInfo",
        "parcelActions",
    }
)

_schema_drift_logged = False
_delivered_at_inferred_logged = False


def _warn_schema_drift(fields: list[str]) -> None:
    """Log once when a real response carries a top-level key we never saw."""
    global _schema_drift_logged  # noqa: PLW0603 - one-shot warning flag, reset by tests
    if _schema_drift_logged:
        return
    _schema_drift_logged = True
    _LOGGER.warning(
        "Nova Post response carries field(s) not in this integration's known "
        "shape (%s) — the public surface may have grown since this was "
        "written. Please help us map it by opening an issue and pasting this "
        "line: %s",
        ", ".join(fields),
        NEW_ISSUE_URL,
    )


def _warn_delivered_at_inferred() -> None:
    """Log once, the first time ``delivered_at`` is filled in by inference.

    No field on this surface is named anything like ``delivered_at`` — the
    newest ``tracking[]`` hop whose code falls in the "Received" bucket is the
    best candidate, not a confirmed one. This is a one-shot heads-up, not a
    request for a bug report: if a user's own delivery timestamp does not
    match what shows up here, that is useful to know.
    """
    global _delivered_at_inferred_logged  # noqa: PLW0603 - one-shot warning flag, reset by tests
    if _delivered_at_inferred_logged:
        return
    _delivered_at_inferred_logged = True
    _LOGGER.warning(
        "Nova Post marked a parcel delivered — 'delivered_at' is inferred "
        "from the newest tracking event in the carrier's 'Received' bucket, "
        "not a field the carrier names as such. If it does not match the "
        "real delivery time, please open an issue: %s",
        NEW_ISSUE_URL,
    )


def check_payload_shape(raw: dict) -> None:
    """One-shot WARNING for a real response carrying an unknown top-level key.

    Skips the coordinator's pending placeholder (a bare ``{"number": code}``
    dict with no ``tracking`` key) — every real response carries a
    ``tracking`` key (an empty list at worst), so its absence is what marks
    the placeholder rather than a real response to have an opinion about.
    """
    if "tracking" not in raw:
        return

    unknown_fields = sorted(key for key in raw if key not in _KNOWN_TOP_LEVEL_FIELDS)
    if unknown_fields:
        _warn_schema_drift(unknown_fields)


def _tracking_hops(raw: dict) -> list[dict]:
    """Return ``tracking[]`` as a list of dicts, oldest→newest, as returned.

    Confirmed order by the timestamps in the one real capture on file.
    Non-dict entries are dropped defensively rather than raising.
    """
    hops = raw.get("tracking")
    if not isinstance(hops, list):
        return []
    return [hop for hop in hops if isinstance(hop, dict)]


def _hop_code(hop: dict) -> str | None:
    """Return a tracking hop's ``code`` as a string, or ``None``."""
    code = hop.get("code")
    return str(code) if code not in (None, "") else None


def _pickup_point(hops: list[dict]) -> str | None:
    """Return the ``division_name`` of the newest hop that reached a pickup point.

    A scan location while the parcel is still travelling is not the point, so
    only a branch or locker arrival counts.
    """
    for hop in reversed(hops):
        if _STATUS_MAP.get(_hop_code(hop) or "") is ParcelStatus.AT_PICKUP_POINT:
            return str(hop.get("division_name") or "").strip() or None
    return None


def _delivered_at(hops: list[dict]) -> str | None:
    """Return the timestamp of the newest "Received"-bucket hop, or ``None``.

    Scans from the newest hop backwards — see :func:`_warn_delivered_at_inferred`
    for why this is a best-candidate inference, not a confirmed field.
    """
    for hop in reversed(hops):
        if _hop_code(hop) in _RECEIVED_CODES:
            _warn_delivered_at_inferred()
            return hop.get("date")
    return None


def build_history(
    hops: list[dict], *, max_events: int = HISTORY_MAX_EVENTS
) -> list[dict]:
    """Build the canonical ``history`` list from ``tracking[]``.

    Each entry is ``{timestamp, status, raw_status}`` — identical across all
    suite carriers, and top-level (not under ``raw``) so it survives the
    aggregator's ``strip_raw()``. ``tracking[]`` is already oldest→newest (see
    :func:`_tracking_hops`), so this only drops hops without a usable
    timestamp and caps to the most recent ``max_events``.
    """
    entries = [
        {
            "timestamp": hop["date"],
            "status": map_parcel_status(_hop_code(hop)),
            "raw_status": hop.get("event_name") or _hop_code(hop),
        }
        for hop in hops
        if hop.get("date")
    ]
    return entries[-max_events:]


def _parse_weight_kg(value: Any) -> float | None:
    """Parse ``total_weight`` as a float, ``None`` on anything else.

    Confirmed kilograms on a real capture (``total_weight: 0.36`` against a
    24x17x2 cm parcel).
    """
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _dimensions(parcels: Any) -> dict | None:
    """Return the canonical ``dimensions`` dict from ``parcels[0]``, or ``None``.

    Confirmed centimetres on the same real capture as the weight above
    (``length: 24, width: 17, height: 2`` against ``total_weight: 0.36``).
    Only the first ``parcels[]`` entry is read — a multi-parcel shipment's
    later entries are not aggregated, a deliberate scope decision (see
    AGENTS.md) rather than a research finding.
    """
    if not isinstance(parcels, list) or not parcels or not isinstance(parcels[0], dict):
        return None
    parcel = parcels[0]
    try:
        length = int(parcel["length"])
        width = int(parcel["width"])
        height = int(parcel["height"])
    except (KeyError, TypeError, ValueError):
        return None
    return {
        "length": length,
        "width": width,
        "height": height,
        "text": f"{length} x {width} x {height} cm",
    }


def normalize_parcel(raw: dict, *, include_history: bool = False) -> dict:
    """Return a carrier-agnostic parcel dict with the payload under ``raw``.

    The **keys of the returned dict are the contract**: every carrier in the
    suite returns exactly these, in this order, and the aggregator and
    cross-carrier dashboards depend on it. A key Nova Post does not expose is
    ``None``, never omitted.

    Build decisions worth knowing (see AGENTS.md for the full writeup):

    * **``sender``/``receiver`` are always ``None``** — the party blocks hold
      only geography and the contract allows names only.
    * **``scheduled_delivery_date`` is one moment**, so ``planned_from`` is that
      moment and ``planned_to`` the end of the same day in Home Assistant's
      zone (the carrier spans several); both are emptied once the parcel is
      at a pickup point, returning or delivered.
    * **``delivered_at`` is inferred**, not read from a named field — see
      :func:`_delivered_at`.
    * **``pickup`` is sticky**: any hop that mapped to ``at_pickup_point``
      sets it, so a collected parcel keeps it and its ``pickup_point``.
    * **``url`` is always constructible** once a tracking code exists, even for
      a code the carrier does not (yet) recognise — the tracking *page* takes
      any string, same as this API route.
    """
    check_payload_shape(raw)

    tracking_code = raw.get("number")
    hops = _tracking_hops(raw)
    latest = hops[-1] if hops else None
    code = _hop_code(latest) if latest else None
    status = map_parcel_status(code)
    delivered = status is ParcelStatus.DELIVERED
    planned_from, planned_to = planned_for_status(
        status,
        *planned_window(
            raw.get("scheduled_delivery_date") or None,
            None,
            zone=dt_util.get_default_time_zone(),
        ),
    )
    pickup = is_pickup(
        None,
        status,
        (_STATUS_MAP.get(_hop_code(hop) or "") for hop in hops),
    )

    return {
        "carrier": "Nova Post",
        "barcode": tracking_code,
        "sender": None,
        "receiver": None,
        "contents": None,
        "status": status,
        "raw_status": (latest.get("event_name") or code) if latest else None,
        "delivered": delivered,
        "delivered_at": _delivered_at(hops) if delivered else None,
        "planned_from": planned_from,
        "planned_to": planned_to,
        "pickup": pickup,
        "pickup_point": _pickup_point(hops) if pickup else None,
        "url": (
            TRACKING_URL_TEMPLATE.format(ttn=tracking_code) if tracking_code else None
        ),
        "weight": _parse_weight_kg(raw.get("total_weight")),
        "dimensions": _dimensions(raw.get("parcels")),
        "history": build_history(hops) if include_history else None,
        "raw": raw,
    }
