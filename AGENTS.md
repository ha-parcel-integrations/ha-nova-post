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
| add/rename a parcel field, a `ParcelStatus`, or a bus event; change the sort/first-refresh; touch unmapped-status logging | *Parcel contract* — exact key set, units, sort, events + suppression; `test_parcels.py::test_normalize_publishes_exactly_the_canonical_keys` guards the key set |
| ship anything that rests on unconfirmed data | *Unconfirmed data* — one-shot WARNINGs for every guessed shape/code |
| consider "fixing" a lint/pattern the skill flags (poll interval, inline client, sync requests) | *Deliberate skill divergences* — likely intentional, don't re-flag |
| commit, bump, tag, release, or write release notes; add a feature without a test | *Workflow / Commits / Versioning / Testing* |

**Structure, options flow, dynamic polling and module layout are suite-wide**
and identical in every carrier — the authoritative spec is
[`ha-carrier-template/scaffold/AGENTS.md`](https://github.com/ha-parcel-integrations/ha-carrier-template/blob/main/scaffold/AGENTS.md).
This repo follows it exactly.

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
  for an unknown number. `api.py`'s `async_get_parcel` returns `None` on 404,
  raises `NovaPostApiError` on anything else non-2xx.
- **Host is `novaposhta.ua`, not `novapost.com`.** Both are live-confirmed to
  serve byte-identical bodies for the same TTN — one shared NOVA-group
  backend, two brand hostnames — chosen to match this integration's existing
  branding and its tracking-page URL.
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
  `const.py` is `https://novaposhta.ua/tracking/{ttn}` (no locale prefix: the
  no-prefix form is confirmed to resolve regardless of the user's language,
  unlike `novapost.com`'s required two-segment `{lang}-{country}` tag).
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

## Running tests

```
python -m pytest tests/ --cov=custom_components.nova_post
```

Coverage must stay **above 95%** (silver `test-coverage` rule). Run before
committing. A code change updates the README + this file + `docs/` in the same
commit.
