# Working in this repository

Home Assistant custom integration for **Nova Post** parcel tracking.
Distributed via the Marketplace; not part of HA core. One carrier in the
[ha-parcel-integrations](https://github.com/ha-parcel-integrations) suite,
**generated from ha-carrier-template** — everything outside *Carrier-specific
notes* is suite-wide; when in doubt check the template or a sibling repo.
No DTO layer.

## Shared conventions — fetch when relevant

Suite-wide rules live in
[`.github/CONVENTIONS.md`](https://github.com/ha-parcel-integrations/.github/blob/main/CONVENTIONS.md)
and are **not** repeated here. Don't fetch it every session — fetch it **before**
you act in one of these areas:

| Before you … | Fetch `CONVENTIONS.md` § |
|---|---|
| touch entities, sensors, config/options flow, coordinator, diagnostics, translations | *Home Assistant developer docs* (its table points on to the canonical HA page — don't rely on memory) |
| add/rename a parcel field, a `ParcelStatus`, or a bus event; change the sort/first-refresh; touch unmapped-status logging | *Parcel contract* — exact key set, units, sort, events + suppression; `tests/tracking/test_parcels.py` and `tests/account/test_parcels.py` (`test_normalize_publishes_exactly_the_canonical_keys`) guard the key set |
| ship anything that rests on unconfirmed data | *Unconfirmed data* — one-shot WARNINGs for every guessed shape/code |
| consider "fixing" a lint/pattern the skill flags (poll interval, inline client, sync requests) | *Deliberate skill divergences* — likely intentional, don't re-flag |
| commit, bump, tag, release, or write release notes; add a feature without a test | *Workflow / Commits / Versioning / Testing* |

**Structure, options flow, dynamic polling and module layout are suite-wide**
and identical in every carrier — the authoritative spec is
[`ha-carrier-template/scaffold/AGENTS.md`](https://github.com/ha-parcel-integrations/ha-carrier-template/blob/main/scaffold/AGENTS.md).
This repo follows it except for what two entry types need: the code is split
into `tracking/`, `account/` and `shared.py`, with the root `api.py`,
`coordinator.py` and `parcels.py` kept as import shims, and an account's options
flow opens the settings form directly and reloads the entry (see *Account
entries*).

**Suite-wide tripwires, kept inline on purpose:**
- **First refresh in `__init__.py`, before `async_forward_entry_setups`** — from
  a forwarded platform HA can't catch `ConfigEntryNotReady` and half-sets-up the
  entry. Runtime-only; tests don't catch a regression.
- **Setup stale-entity sweep is scoped to `domain == "sensor"` and skips
  `non_parcel_unique_ids`** — else it deletes the refresh button / the
  summary+diagnostic sensors. Add a new non-parcel sensor's unique_id to the set.
- **Per-parcel sensors are removed by the summary sensor** via
  `entity_registry.async_remove` (self-removal races and leaves ghosts).

## Carrier-specific notes

**Two entry types since 2026-12-30.** The keyless **tracking hub** (one per
Home Assistant, unique id `nova_post`, created without a form) lives in
`tracking/` (`client.py`, `coordinator.py`, `parcels.py`); the **account**
entry (any number, one per Nova Post account, set up with an API key) lives in
`account/`. The status table, window/pickup helpers, sorting, retention and the
polling tiers they share are in the root `shared.py`. Root `api.py`,
`coordinator.py` and `parcels.py` are thin re-export shims for the old import
paths (`tests/test_compat_imports.py`). The notes on the hub's surface follow
first; the account's are under *Account entries* below.

**2026-08-13: moved from the `novaposhta.ua` JSON-RPC surface
(`getStatusDocuments`) to the `/site/v.1.0/shipments/tracking/{ttn}` website
REST surface**,
on the strength of a real captured payload (maintainer-supplied TTN `12348`,
an in-flight CN→MD parcel) that confirmed `history`, `weight` (kg),
`dimensions` (cm), `pickup_point` and a constructible `url` — everything the
old surface lacked. This section is the HA-side decisions and what changed.

- **`GET`, keyless, tracking code in the URL path — not a POST body.**
  `TRACKING_API_URL` in `const.py` is now a `.format(ttn=...)` template; the
  old surface's `Documents` list body is gone. No headers, no key, nothing to
  register (a protected sibling on the same host, `/mobileapp/v.1.1/`,
  answers `401` with no credential; this route does not).
- **Not-found is a plain HTTP 404, not an in-body status code.** The old
  surface always answered `200`/`success: true` and branched on
  `StatusCode == "3"`; this one answers `404 {"errorMessage": "not_found"}`
  for an unknown number. `tracking/client.py`'s `async_get_parcel` returns `None` on 404,
  raises `NovaPostApiError` on anything else non-2xx.
- **Host is `novaposhta.ua`, not `novapost.com`.** Both are live-confirmed to
  serve byte-identical bodies for the same TTN — one shared NOVA-group
  backend, two brand hostnames.
- **Tracking codes are accepted unvalidated (any non-empty string) — the
  surface itself validates nothing**. Real formats vary too much to gate on
  client-side: confirmed shapes include the original 14-digit Ukrainian
  domestic TTN, short numeric reference codes (`12345`/`12348`/`12349`), and
  cross-border alphanumeric aliases (`SHCN8143247690`, 14 chars), and an
  unrecognised code just comes back not-found from the API anyway.
  `normalize_tracking_code` still upper-cases and keeps letters instead of
  stripping them — the old digits-only regex would have rejected the
  cross-border form outright.
- **The status map (`_STATUS_MAP`, now in `shared.py`) replaced the old
  12-code seed wholesale**, sourced from Nova Post's own published
  tables (the tracking page, the webhook page, which alone has `70`, and the
  Ukrainian API's, which alone has `3`, `12`, `15`, `41` and `124`) plus two
  codes none lists (`44`, `129`) —
  the same numeric `code` space `tracking[].code` uses. Map on `code` only,
  never `event_name` (server-rendered, localised text). The trap that matters most survives from the old
  map: codes `7`/`8` ("arrived at branch/locker") are `at_pickup_point`, not
  `delivered` — the carrier's own word for handed-over is "Received"
  (`9`/`10`/`11`/`106`).
- **`sender`/`receiver` are always `None`.** This surface's `sender`/`recipient`
  blocks carry only `country_code`, `settlement`, `divisionId` and coordinates;
  no name field exists on the wire, and the contract allows names only, never a
  location. They are not part of `KNOWN_CAPABILITIES`.
- **`delivered_at` is inferred, not read from a named field.** No field on
  this surface is named anything like `delivered_at` — `_delivered_at()`
  scans `tracking[]` backwards for the newest hop whose `code` is in the
  "Received" bucket (`9`/`10`/`11`/`106`) and takes its `date`. Warns once via
  `_warn_delivered_at_inferred` the first time this fires — a heads-up, not a
  bug report request, since it *is* now populated (unlike the old surface,
  where it stayed `None` forever).
- **`scheduled_delivery_date` is one moment.** `planned_from` is that moment,
  `planned_to` the end of the same day in Home Assistant's zone (the carrier
  spans several zones, so the HA zone is used). Both are emptied at
  `at_pickup_point`, `returning` and `delivered`.
- **`pickup` is sticky.** Any `tracking[]` hop whose code maps to
  `at_pickup_point` (7/8) sets it, so a collected parcel keeps it. There is no
  structured route field. `pickup_point` is the `division_name` of the newest
  such hop and is `None` unless `pickup`; a transit scan location is never the
  point. Whether `division_name` on a code 7/8 hop is the branch or locker name
  is unconfirmed (no real parcel has reached a pickup point yet), so
  `pickup_point` sits in `PENDING_CAPABILITIES`.
- **Both pickup sensors exist** (`awaiting_pickup`, `en_route_to_pickup_point`)
  although no real parcel has shown a pickup state yet; they read 0 until then.
  A parcel is never `delivered` while `returning`: no back-at-sender signal is
  known.
- **`url` is always constructible once a tracking code exists**, even for a
  code the carrier does not (yet) recognise — `TRACKING_URL_TEMPLATE` in
  `const.py` is `https://novapost.com/en-pl/tracking/{ttn}`: the carrier is
  international, and a fixed locale always resolves.
- **`weight` is `total_weight` (kg), `dimensions` is `parcels[0]`'s
  `length`/`width`/`height` (cm)** — both confirmed on the real capture
  (`total_weight: 0.36` against `24×17×2`, only sane as kg/cm), resolving the
  old surface's g/mm-vs-kg/cm ambiguity for this one. Only the first
  `parcels[]` entry is read; a multi-parcel shipment's later entries are not
  aggregated — a scope decision, not a research finding, revisit if a
  multi-parcel capture ever surfaces.
- **`history` is real now, and `include_history` is a real option.**
  `tracking[]` is an ordered, geo-tagged timeline (confirmed oldest→newest by
  the real capture's timestamps) — `build_history()` maps each hop through the
  same status map used for the current status, capped at
  `HISTORY_MAX_EVENTS` (20). The options flow gained a `history` section
  (`CONF_INCLUDE_HISTORY`, off by default), mirroring every other suite
  carrier's convention — including this one costing no extra request, unlike
  carriers where history needs a second call.
- **Self-reporting covers only what is still a guess**, and warns once: an unrecognised status `code`
  (`_warn_unmapped_status`), an unknown top-level key
  (`_warn_schema_drift`/`check_payload_shape`, keyed off the presence of a
  `tracking` key rather than the old `StatusCode` key to tell a real response
  from the coordinator's `{"number": code}` placeholder), and the
  `delivered_at` inference above.
- **Diagnostics redaction (`diagnostics.py`'s `TO_REDACT`) was rewritten, not
  extended** — none of the old field names (`Number`, `WarehouseRecipient`,
  `CitySender`, …) exist on this surface. `sender`/`recipient` are redacted as
  **whole blocks** because this surface carries something the old one never did:
  GPS coordinates per party and per tracking hop. Location-shaped leaves
  inside `tracking[]` (`settlement_name`, `division_name`,
  `settlement_external_id`, `post_code`, `division_coordinates`) are redacted
  individually, alongside `number`/`parcel_number` (echo the barcode at every
  level), `alternative_numbers`, and the financial/free-text
  `parcel_description`/`insurance_cost`/`insurance_cost_currency_code`.
  `country_code` is deliberately **not** redacted — alone it is not specific
  enough to locate a person and is useful for debugging the status mapping.

### Account entries

`account/` mirrors `tracking/` (`client.py`, `coordinator.py`, `parcels.py`);
its coordinator extends the hub's. Request, response and status detail belongs
in the private research notes, not here.

- **The user picks the region** (`CONF_REGION`, fixed after setup): menu →
  `account` (region) → `api_key`. The two Nova Post APIs differ, so nothing is
  guessed at setup. `ukraine` reads the Ukrainian API's two by-phone lists and
  the international API's two lists; `international` reads only the latter and
  **never sends the Ukrainian API a request**. Each form links the one page
  where that region's keys are created. Reauth keeps the region, hence its own
  `wrong_region_reauth` text.
- **Only the international authorization call judges the key.** Reauth starts
  on a 401, or a 403/422 whose body refuses the key (unknown, expired, inactive, or no
  client behind it). A bare 403 is an ordinary
  failure: a valid key gets one with some User-Agents (seen live). A key the
  Ukrainian API refuses is `wrong_region` at setup; at runtime the
  international API is asked before anything else happens.
- **The key and the JWT never reach a log, an exception text or diagnostics.**
  aiohttp errors are re-raised by type only, `from None`; redirects are not
  followed; exception texts are fixed, plus the HTTP status and all-digit error
  codes. The JWT is in memory only.
- **Identity.** An account outside Ukraine has a stable `cid` claim and a `ref`
  that changes with every token; a Ukrainian one has no `cid` and a stable
  `ref`. So the client id is `client_<cid>`, else `ref_<ref>`. Unique id:
  `counterparty_<Ref>` for `ukraine`, the client id for `international`. Setup
  refuses a key whose ids match either id of any entry, in either region;
  reauth needs one to match. Unconfirmed: whether two keys of one Ukrainian
  account share the `ref`; if not, it can be added once per region.
- **Names.** The entry title carries the region and the last 4 characters of
  the unique id; the device is always `Nova Post account`, because its name
  ends up in entity ids that every user can read.
- **One incoming list is required**: the by-phone one for `ukraine`, the
  international one for `international` and once the by-phone one refuses the
  key. Its failure fails the poll. Every other source keeps its last rows when
  it fails. Only a complete answer removes a parcel: a list cut at the page cap
  or holding an unreadable row is merged over the last rows. Each source warns
  once per kind of problem until it is whole again (`_Source.warned`).
- **The direction filter of the international list (`types[]`) is documented
  for v.2.0 only, without its values**; `incoming` and `outgoing` are confirmed live. That list
  is never asked unfiltered. When the server refuses the filter, the list is `unsupported`, not an auth error.
- **Details** are fetched in batches for every unfinished parcel, plus once
  more after delivery. The route also answers with **other people's
  shipments**: the client keeps only an exact, unique match on the asked number.
- **Direction and redirects** (`resolve_directions`): a redirected or returned
  parcel gets a new waybill that replaces the old one; a redirect keeps the
  direction, a return reverses it. The rules come from the project credited in
  `THIRD_PARTY_NOTICES.md` and are unconfirmed here: the first redirect or
  return warns once. This is the Ukrainian API's model: outside Ukraine
  a redirect keeps the waybill, and a return is a new shipment made after
  delivery, whose direction its own list gives.
- **A new international waybill has no tracking code** until its first scan;
  its document status (`ReadyToShip`, `Returned`, …) stands in. `Issued` is
  `unknown` with a warning, like an undocumented value: the docs give it two
  meanings. `raw_status` always comes from the source that gave the status.
- **Deleted waybills** are left out: `deletedAt`, or code 2 (`Deleted`) in a
  list. That happens after `resolve_directions`, which still needs them.
- **The tracking link** is `novaposhta.ua` for `ukraine`, else
  `novapost.com/en-pl`. A locale Nova Post has no site for
  is a 404, so the link does not follow Home Assistant's.
- **API version.** v.1.0. Only the shipment list also has a v.2.0, which Nova
  Post still calls a future version (checked live 2026-12-30). To move, change
  what the comment above `ACCOUNT_SHIPMENTS_URL` lists, plus the test payloads;
  `raw` already uses v.2.0's names, while diagnostics keep the names as sent.
  One client on purpose: a second one would still need v.1.0 for the rest.
- **The Ukrainian API** (`api.novaposhta.ua/v2.0/json/`) is another, older API
  that only shares the number: name it `ukraine`, never `v2`. Its by-phone lists
  are not in Nova Post's docs, which plan to replace it with the international
  API.
- **Times.** International-API times without an offset are read as UTC: Nova
  Post documents the tracking times as UTC and every one seen live ended in `Z`.
  Its shipment list does not document a zone and is read the same way. The
  Ukrainian API writes Kyiv local times.
- **Returns.** A return waybill is `returning` until received, then `returning`
  **and** `delivered` (back at the sender), without a delivered event.
- **`raw` is an allowlist, not the full record** (a deliberate divergence from
  the parcel contract): the list rows carry phones, addresses, costs and refs,
  and events write `raw` to the recorder. Diagnostics use the same checked
  allowlist; an unknown key keeps its name and loses its value.
- **Events** fire after a successful poll only, on the unfiltered lists.
  Silent besides the usual cases: a number whose every list answers for the
  first time in this run, the first details after tracking failed on the first
  poll, and a changed direction with the same status.
- **Polling never stops** on an account, and the hot tier looks at both
  directions. A failed poll retries at the daytime cadence, even at night.
- **The API key's expiry is entered by the user** (`CONF_API_KEY_EXPIRES`, in
  the options): no API answer carries it, so it is never computed or guessed.
  Its sensor exists only while a date is set and does not depend on the
  coordinator, so it stays available while polls fail. Reauth replaces or drops
  the old key's date. Nova Post extends a key in active use by itself, so the
  date can be too early.
- **Options**: an account reloads after its settings form; the hub keeps its
  update listener and menu.
- **Services**: `track_parcel` / `untrack_parcel` belong to the hub and exist
  while it is loaded. `update_contents` keys an account's text by the number as
  Nova Post lists it.
- **Unconfirmed.** Both test accounts are empty, so no list row was ever seen.
  Each list's first row warns once with its key names; remove that
  (`_warn_first_row`) once a report confirms the shape. Also one-shot warnings:
  a row without its status field, an unmapped document status, the units of
  weight and size (read as kg/cm), delivery types other than the one seen,
  unknown tracking keys, the inferred `delivered_at`. `CAPABILITIES_BY_VARIANT`
  in `const.py` says what is confirmed per entry type.

## Running tests

```
python -m pytest tests/ --cov=custom_components.nova_post
```

Coverage must stay **above 95%** (silver `test-coverage` rule). Run before
committing. A code change updates the README + this file + `docs/` in the same
commit.
