"""Constants for the Nova Post parcel tracker integration."""

from enum import StrEnum
from zoneinfo import ZoneInfo

from homeassistant.const import Platform

DOMAIN = "nova_post"


class ParcelStatus(StrEnum):
    """Carrier-agnostic parcel status.

    **Do not extend or rename these members.** Every integration in the parcel
    suite publishes exactly this vocabulary on the ``status`` field of each
    normalised parcel, so cross-carrier automations and the aggregator can
    target ``status: out_for_delivery`` regardless of carrier. Listed in
    roughly the order a parcel moves through.
    """

    REGISTERED = "registered"  # Sender announced the parcel; not handed over yet
    IN_TRANSIT = "in_transit"  # In the carrier's network
    OUT_FOR_DELIVERY = "out_for_delivery"  # On a delivery vehicle today
    AT_PICKUP_POINT = "at_pickup_point"  # Ready to collect at a pickup location
    DELIVERED = "delivered"  # Handed over
    RETURNING = "returning"  # Failed delivery, going back to sender
    PROBLEM = "problem"  # Carrier reports an exception/issue
    UNKNOWN = "unknown"  # Raw status we have not mapped yet


PLATFORMS = [Platform.BUTTON, Platform.CALENDAR, Platform.SENSOR]

# Every optional key the parcel contract defines. CAPABILITIES below must be a
# subset of this — it exists so a typo in CAPABILITIES fails a test instead of
# silently dropping this carrier off a table on the docs site.
KNOWN_CAPABILITIES = frozenset(
    {
        "weight",
        "dimensions",
        "delivery_window",
        "pickup_point",
        "url",
        "history",
        "contents",
    }
)

# Which optional contract fields each source actually populates — feeds the
# comparison table on the docs site. Keep in lockstep with
# tracking/parcels.py and account/parcels.py: everything not listed for a
# source comes back as a literal None there.
#
# **Tracking** (the keyless hub): the ``/site/v.1.0/`` REST surface, confirmed
# 2026-08-13 on a real captured payload (TTN 12348): ``weight`` (kg),
# ``dimensions`` (cm), ``url``, ``history`` and ``delivery_window`` from
# ``scheduled_delivery_date``. Its ``sender``/``recipient`` blocks carry
# geography only, so ``sender``/``receiver`` stay ``None`` (the contract allows
# names only); they are not part of ``KNOWN_CAPABILITIES`` anyway.
#
# **Account** (an API key): the item shape of ``/v.1.0/shipments/tracking`` was
# seen live, but never for a parcel of the test account, and the documented
# units (mm, grams) contradict the live values (cm, kg) — so weight and
# dimensions stay pending, as do contents and the pickup point's name.
CAPABILITIES_BY_VARIANT = {
    "Tracking": frozenset(
        {"weight", "dimensions", "delivery_window", "url", "history"}
    ),
    "Account": frozenset({"delivery_window", "url", "history"}),
}

# Fields not confirmed yet — the docs site shows them as "awaiting data".
# Move a field into the declaration above once a real parcel shows it.
# ``pickup_point`` is read from the division name of a hop that mapped to
# ``at_pickup_point`` (codes 7/8); no real parcel has reached that state yet.
PENDING_CAPABILITIES_BY_VARIANT = {
    "Tracking": frozenset({"pickup_point"}),
    "Account": frozenset({"weight", "dimensions", "pickup_point", "contents"}),
}

# The flat pair older consumers read: what any source confirms, and what is
# still awaited without being confirmed by another source.
CAPABILITIES = frozenset().union(*CAPABILITIES_BY_VARIANT.values())
PENDING_CAPABILITIES: frozenset[str] = (
    frozenset().union(*PENDING_CAPABILITIES_BY_VARIANT.values()) - CAPABILITIES
)

# The website's public tracking API (``/site/v.1.0/``), value-confirmed
# 2026-08-13 against a real in-flight parcel.
# GET, keyless, the tracking code travels in the URL path (unlike the old
# JSON-RPC surface's request-body ``Documents`` list).
#
# Host is ``novaposhta.ua``, not ``novapost.com``: both are live-confirmed to
# serve byte-identical bodies for the same TTN (one shared NOVA-group backend,
# two brand hostnames).
#
# No auth of any kind. A bogus/unknown number answers a plain
# ``404 {"errors":{"errorMessage":"not_found"}}`` — unlike the old surface
# there is no second, different not-found shape, and this route accepts any
# string, not just 14-digit TTNs.
#
# No rate-limit evidence either way (25 back-to-back probes, no throttling
# observed) — ``rate_limit: none-observed``, still not enough traffic to call
# it settled.
TRACKING_API_URL = "https://api.novaposhta.ua/site/v.1.0/shipments/tracking/{ttn}"

# The consumer tracking page this same surface backs — confirmed by reading
# the site's own JS bundle: it calls exactly this REST route, client-side,
# unauthenticated.
# Fixed to English: a language or country Nova Post has no site for answers 404,
# so the ``{language}-{country}`` part is not built from Home Assistant's own.
TRACKING_URL_TEMPLATE = "https://novapost.com/en-pl/tracking/{ttn}"
# The same page on the Ukrainian site, for an account in Ukraine.
UKRAINE_TRACKING_URL_TEMPLATE = "https://novaposhta.ua/tracking/{ttn}"

# Tracked parcels live in the config entry options as a list of
# ``{tracking_code}`` dicts — this carrier has no account or parcel feed, so the
# user enters the codes themselves. Kept as dicts so future per-parcel fields
# slot in without an options migration.
CONF_PARCELS = "parcels"
CONF_TRACKING_CODE = "tracking_code"
CONF_CONTENTS = "contents"

# Delivered-parcels retention: keep delivered parcels visible for the last N
# days, or keep only the N most recent — identical across the suite.
CONF_DELIVERED_FILTER_TYPE = "delivered_filter_type"
CONF_DELIVERED_FILTER_AMOUNT = "delivered_filter_amount"
DEFAULT_DELIVERED_FILTER_TYPE = "days"
DEFAULT_DELIVERED_FILTER_AMOUNT = 7

# Dynamic, status-driven polling — unconditional, no user-facing interval
# option.
#
# Quiet window: no polling between these local hours except the two anchors
# below, for overnight / end-of-day catch-up.
QUIET_WINDOW_START_HOUR = 0
QUIET_WINDOW_END_HOUR = 6

# Cadence while polling is active (minutes). Hot = at least one tracked,
# not-yet-delivered parcel is out_for_delivery within HOT_LOOKAHEAD_HOURS of
# its planned_from (or has no planned_from at all); mid = anything else still
# in flight. This is a barcode-based coordinator (Section 2.1): when every
# tracked parcel is delivered, or nothing is tracked, polling stops entirely
# instead of falling to the mid tier — see coordinator.py's
# ``_hottest_tier_minutes``.
HOT_INTERVAL_MINUTES = 15
MID_INTERVAL_MINUTES = 45
HOT_LOOKAHEAD_HOURS = 1

# Small, stable per-install offset added to every computed interval so
# different installs don't all hit an anchor or tier boundary at the same
# second. Deterministic (hash of the config entry id), not random.
STAGGER_MINUTES = 7

# Per-parcel status history is opt-in and off by default, identical across the
# suite. The ``/site/v.1.0/`` surface's ``tracking[]`` array is real and rich
# (a geo-tagged, ordered timeline — see parcels.py) and costs no extra
# request, unlike the old ``getStatusDocuments`` surface which had no events
# array at all. Kept off by default anyway: it is a large attribute, and the
# suite's convention does not special-case "free" history.
CONF_INCLUDE_HISTORY = "include_history"
DEFAULT_INCLUDE_HISTORY = False

# Cap each parcel's history to the most recent N events so the attribute stays
# well under HA's ~16 KB state-attribute limit.
HISTORY_MAX_EVENTS = 20

# ---------------------------------------------------------------------------
# Account entries (an API key)
# ---------------------------------------------------------------------------

# An account entry is told apart from the hub by the API key in its data.
# The user picks the API it uses: ``ukraine`` (Nova Poshta: the Ukrainian
# by-phone lists plus the international ones) or ``international`` (Nova Post
# outside Ukraine: the international API only). Never changed after setup.
CONF_REGION = "region"
REGION_UKRAINE = "ukraine"
REGION_INTERNATIONAL = "international"
REGIONS = (REGION_UKRAINE, REGION_INTERNATIONAL)
# The ids the key was validated against are stored next to it: reauth may only
# swap the key for one that proves the same account. The client id comes from
# the JWT: ``client_<cid>`` when ``cid`` is filled (an account outside
# Ukraine: the same in every token, while its ``ref`` changes with each one),
# else ``ref_<ref>`` (a Ukrainian account: empty ``cid``, stable ``ref``).
CONF_COUNTERPARTY_REF = "counterparty_ref"
CONF_CLIENT_ID = "client_id"
ACCOUNT_ID_CLIENT_PREFIX = "client_"
ACCOUNT_ID_REF_PREFIX = "ref_"
# A Ukrainian entry's unique id is ``counterparty_<Ref>``, an international
# one's its client id: neither can collide with the hub's ``nova_post``.
ACCOUNT_ID_COUNTERPARTY_PREFIX = "counterparty_"
# The device name of every account (never its entry title, which carries a
# piece of the id and only tells entries apart in the integration's list).
ACCOUNT_TITLE = "Nova Post account"
# When the account's API key expires, as the user entered it (ISO date) in
# ``entry.options``. No Nova Post answer carries it: the authorization call
# returns only a one-hour JWT. Keys are temporary — by default valid for a
# year — and Nova Post's key list on my.novapost.com shows each key's validity,
# so the user copies the date from there. Since 2026-11-03 Nova Post extends a
# key in active use by itself, so the entered date can be too early.
CONF_API_KEY_EXPIRES = "api_key_expires"
ACCOUNT_REGION_TITLES = {
    REGION_UKRAINE: "Nova Post Ukraine",
    REGION_INTERNATIONAL: "Nova Post international",
}

# ``update_contents`` picks one entry with this optional field.
CONF_CONFIG_ENTRY_ID = "config_entry_id"

# Where an account creates an API key. International: the page takes a
# ``{language}-{country}`` tag, ``en-pl`` when Home Assistant lacks either
# part. Ukraine: the business cabinet.
API_KEY_URL_TEMPLATE = "https://my.novapost.com/#/{locale}/api-keys"
API_KEY_DEFAULT_LOCALE = "en-pl"
UKRAINE_API_KEY_URL = "https://new.novaposhta.ua/dashboard/settings/developers"

# The international API: the key buys a JWT, the JWT opens the data routes.
ACCOUNT_AUTH_URL = "https://api.novapost.com/v.1.0/clients/authorization"
# Always asked with ``types[]=incoming`` or ``types[]=outgoing``: a filter Nova
# Post documents for v.2.0 only, without its values. Confirmed live with both a Ukrainian and an
# international key (an unknown value answers 422 about ``types``), but never
# yet with a real parcel. Whether the unfiltered list mixes both
# directions is unknown, so it is never asked.
# Only this route has a v.2.0, which renames keys: ``last_page`` in
# ``async_get_shipments``, the block ``_online_tracking`` reads and the status
# key in ``diagnostics.py`` change with this URL.
ACCOUNT_SHIPMENTS_URL = "https://api.novapost.com/v.1.0/shipments"
ACCOUNT_TRACKING_URL = "https://api.novapost.com/v.1.0/shipments/tracking"
# The Ukrainian JSON API: the key travels in the request body.
UKRAINE_API_URL = "https://api.novaposhta.ua/v2.0/json/"

# Every request carries its own timeout.
REQUEST_TIMEOUT_SECONDS = 30
# A JWT lives an hour; it is renewed this long before it runs out.
JWT_RENEW_MARGIN_SECONDS = 300
JWT_DEFAULT_LIFETIME_SECONDS = 3600

# The account lists are read this far back, a page of this size at a time, and
# at most this many pages per list and poll.
LIST_WINDOW_DAYS = 180
LIST_PAGE_SIZE = 100
LIST_MAX_PAGES = 5
# Tracking details are asked for this many numbers per request.
TRACKING_BATCH_SIZE = 20

# The Ukrainian API gives local times without an offset.
CARRIER_TZ = ZoneInfo("Europe/Kyiv")
