# Nova Post Parcel Tracker

<!-- ha-marketplace:exclude-start -->
[![Release](https://img.shields.io/github/v/release/ha-parcel-integrations/ha-nova-post.svg)](https://github.com/ha-parcel-integrations/ha-nova-post/releases)
[![Downloads](https://img.shields.io/github/downloads/ha-parcel-integrations/ha-nova-post/total.svg)](https://github.com/ha-parcel-integrations/ha-nova-post/releases)
[![Marketplace](https://img.shields.io/badge/Marketplace-Default-41BDF5.svg)](https://hacs.xyz)
[![License](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
<!-- ha-marketplace:exclude-end -->

> 📦 Part of [**ha-parcel-integrations**](https://ha-parcel-integrations.github.io/), a family of package-tracking integrations for Home Assistant that all publish the same parcel format, statuses and events, so they plug into cross-carrier automations and the optional [Parcel Aggregator](https://github.com/ha-parcel-integrations/ha-parcel-aggregator). Browse the other carriers on the website.
>
> 💬 Questions or feedback? Join the discussion on the [Home Assistant community](https://community.home-assistant.io/t/packages-postnl-dhl-nl-dpd-and-gls-parcel-integration/112433/).

A custom Home Assistant integration that tracks your [Nova Post](https://novaposhta.ua) (Nova Poshta) parcels — Ukraine's largest parcel-locker and courier network, with cross-border delivery across Europe and the US. No account and no API key are needed — you enter the tracking number yourself, just like on the Nova Poshta website.

An unrecognised status still reports `unknown` rather than a wrong one, logging a one-shot warning with a ready-made issue link — if you see one, [please report it](https://github.com/ha-parcel-integrations/ha-nova-post/issues/new?template=unrecognised_status.yml).

## Contents

- [Features](#features)
- [Requirements](#requirements)
- [Installation](#installation)
- [Configuration](#configuration)
- [Options](#options)
- [Dynamic polling](#dynamic-polling)
- [Removal](#removal)
- [Sensors](#sensors)
- [Parcel status reference](#parcel-status-reference)
- [Events](#events)
- [Services](#services)
- [Examples](#examples)
- [Debugging](#debugging)
- [Troubleshooting](#troubleshooting)
- [Related integrations](#related-integrations)
- [Disclaimer](#disclaimer)
- [Contributing](#contributing)
- [License](#license)

## Features

- Track any number of Nova Post parcels by their tracking number — no account needed, and it takes the Ukrainian domestic TTN, a short reference code and a cross-border alias alike
- Per-parcel sensor with the canonical status (`registered` / `in_transit` / `at_pickup_point` / `delivered` / …) and the carrier's own status text
- Weight, dimensions, a delivery-window estimate, the pickup-point/branch name and a direct link to the parcel's tracking page, when the carrier provides them
- Optional per-parcel status history (opt-in, off by default)
- Summary sensors: incoming parcels, recently delivered parcels
- `nova_post.track_parcel` / `nova_post.untrack_parcel` services, so a dashboard button can add a parcel
- A `contents` note per parcel (what is in it, in your own words), set with `nova_post.update_contents` or the `contents` field of `nova_post.track_parcel`
- Events + device triggers for no-code automations (parcel registered, status changed, delivered, delivery time changed)
- Manual refresh button and a diagnostic last-update sensor

## Requirements

- A Nova Post (Nova Poshta) parcel and its tracking number, from the shipping
  confirmation, the tracking page or the missed-delivery card — no account
  needed

<!-- ha-marketplace:exclude-start -->
## Installation

### Marketplace (recommended)

1. Open the Marketplace and search for **Nova Post**.
2. Install it and restart Home Assistant if it asks you to.

Or click the button below to open it directly in the Marketplace:

[![Open your Home Assistant instance and open a repository inside the Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ha-parcel-integrations&repository=ha-nova-post&category=integration)

### Manual

Copy `custom_components/nova_post` into your `config/custom_components/` folder and restart Home Assistant.
<!-- ha-marketplace:exclude-end -->

## Configuration

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=nova_post)

Or set it up by hand: add the integration via **Settings → Devices & Services → Add Integration → Nova Post**. There is nothing to fill in: the hub is created immediately (Nova Post tracking needs no account).

Then add parcels via the integration's **Configure** dialog, the [`nova_post.track_parcel`](#services) service, or a [dashboard button](examples/dashboards/add_parcel_card.yaml). The tracking number (TTN) is on your shipping confirmation or the missed-delivery card.

## Options

Open **Configure** on the integration entry:

| Section | Option | Default | Description |
|---|---|---|---|
| Parcels | Add / remove | — | Manage the tracked codes. Changes apply immediately, no restart. |
| Delivered parcels | Filter by / amount | last 7 days | How long delivered parcels stay visible on the delivered sensor. |
| Parcel history | Include status history | off | Adds a per-parcel `history` attribute listing each tracking event. Off by default — it's a large attribute. |

## Dynamic polling

Instead of polling Nova Post at the same rate around the clock, the
integration adjusts its own cadence to what your tracked parcels are
actually doing:

- **Quiet hours** — no polling between 00:00–06:00 local time, aside from one
  catch-up check at each end of that window (around midnight and around 6
  AM).
- **Hot (every 15 minutes)** — as soon as a tracked parcel is
  `out_for_delivery`, starting an hour before its expected delivery time (or
  immediately if no time is known).
- **Mid (every 45 minutes)** — any other in-progress parcel.
- **Fully stopped** — nothing is tracked, or every tracked parcel has been
  delivered. Adding a parcel back (via the options dialog, the
  `nova_post.track_parcel` service, or a dashboard button) resumes polling
  immediately.
- A small, fixed per-hub offset is added on top, so not every Nova Post hub
  out there polls at exactly the same second.

This is not user-configurable — it is the only polling behaviour this
integration has.

## Removal

Standard HA removal applies: **Settings → Devices & Services → Nova Post → ⋮ → Delete**. Nothing is stored on Nova Post's side.

## Sensors

| Entity | Description |
|---|---|
| `sensor.nova_post_incoming_parcels` | Number of active tracked parcels, full list under the `parcels` attribute |
| `sensor.nova_post_parcel_<code>` | One per tracked parcel; state is the canonical status, attributes carry the full normalised parcel |
| `sensor.nova_post_next_delivery` | Earliest expected delivery moment across all active parcels |
| `sensor.nova_post_en_route_to_pickup_point` | Incoming parcels on their way to a pickup point that have not arrived yet |
| `sensor.nova_post_awaiting_pickup` | Incoming parcels that are ready to collect at a pickup point |
| `sensor.nova_post_delivered_parcels` | Recently delivered parcels (see the retention option) |
| `calendar.nova_post_deliveries` | Read-only calendar of expected deliveries, no extra API calls |
| `sensor.nova_post_last_successful_update` | Diagnostic: when Nova Post was last polled successfully |

A delivered parcel moves from its per-parcel sensor to the delivered sensor automatically.

A **Deliveries** calendar entity is also created, showing the scheduled
delivery date for active parcels — read-only, no extra API calls.

A **Refresh** button entity forces an immediate poll without waiting for the
next scheduled interval.

## Parcel status reference

The `status` field is the carrier-agnostic enum shared by the whole integration family, mapped from Nova Post's own published tracking-code table:

| Status | Meaning |
|---|---|
| `registered` | New waybill created, not yet handed over |
| `in_transit` | Dispatched, on the way, in the destination city, or moving through customs |
| `out_for_delivery` | Uploaded to the courier for delivery to the address |
| `at_pickup_point` | Arrived at a branch or parcel locker, ready to collect |
| `delivered` | Received (picked up) |
| `returning` | Refused, or a return in progress |
| `problem` | An exception, a deleted waybill, or a customs issue |
| `unknown` | Not yet scanned, or a status we have not mapped yet |

The carrier's own human-readable text is available as `raw_status`. The
mapping is sourced from Nova Post's own published 57-code status table, not a
third-party reconstruction.

## Events

The integration fires these on the event bus (also available as device triggers on the Nova Post device):

| Event | When |
|---|---|
| `nova_post_parcel_registered` | A new parcel appears in the active list |
| `nova_post_parcel_status_changed` | A parcel's canonical status changes (`old_status` / `new_status` in the payload), except the final hop to delivered |
| `nova_post_parcel_delivered` | A parcel is delivered |
| `nova_post_parcel_delivery_time_changed` | The expected delivery window changes |

Every payload is the full normalised parcel plus the hub's `device_id`. Events are suppressed on the first refresh after start-up.

## Services

| Service | Fields | Description |
|---|---|---|
| `nova_post.track_parcel` | `tracking_code`, `contents` (optional) | Start tracking a parcel |
| `nova_post.untrack_parcel` | `tracking_code` | Stop tracking a parcel |
| `nova_post.update_contents` | `tracking_code`, `contents` | Set, replace or clear (empty text) a note on what is in a parcel |

The `contents` text is stored locally, never sent to Nova Post, and fills the parcel's `contents` field; it titles the parcel's calendar event and shows on the next-delivery sensor.

## Examples

Ready-to-paste automations and dashboard snippets live in [`examples/`](examples/), including tracking a new parcel straight from a dashboard.

### Community Lovelace cards

Third-party cards that work with this integration's sensors:

- [jonisnet/ha-parcel-card](https://github.com/jonisnet/ha-parcel-card)
- [klaptafel/ha-package-tracker-card](https://github.com/klaptafel/ha-package-tracker-card)

## Debugging

```yaml
logger:
  logs:
    custom_components.nova_post: debug
```

## Troubleshooting

- **A parcel shows `unknown`** — Nova Post has not scanned it yet, or the tracking code is wrong. It will pick up automatically once scanned.
- **A status logs "Unrecognised Nova Post tracking code"** — please [open an issue](https://github.com/ha-parcel-integrations/ha-nova-post/issues/new?template=unrecognised_status.yml) with the logged line so the mapping can be extended.
- **`sender`/`receiver` are empty** — this API exposes only a country/city for either party, never a name, so nothing is published.
- **`delivered_at` looks slightly off** — it is inferred from the newest tracking event in the carrier's "Received" bucket, not a field the carrier names as such. [Open an issue](https://github.com/ha-parcel-integrations/ha-nova-post/issues/new?template=unrecognised_status.yml) if it does not match the real delivery time.
- **The delivery window runs to the end of the day** — Nova Post gives a single estimated delivery moment, so it is read as "from then, during that day" (end of day in Home Assistant's time zone).

## Related integrations

This integration is part of [**ha-parcel-integrations**](https://ha-parcel-integrations.github.io/) — a family of
parcel-carrier integrations that all publish the same canonical parcel format,
statuses and events.

- [**Parcel Aggregator**](https://github.com/ha-parcel-integrations/ha-parcel-aggregator) rolls every installed carrier
  up into one set of sensors.
- Browse [the organisation](https://ha-parcel-integrations.github.io/) for the current list of supported carriers.

## Disclaimer

This is an independent, community-built project. It is not affiliated with, endorsed by, sponsored by, or supported by Nova Poshta, Home Assistant, or any other third party referenced in this project. Please don't contact Nova Poshta for support with this integration.

All third-party trademarks, trade names, product names, logos, and other brand assets are the property of their respective owners. References to them are solely to identify the relevant carrier or service and do not imply affiliation, sponsorship, or endorsement. Nothing in this project grants or implies any licence or right to use third-party brand assets.

This integration may rely on public, unofficial, or undocumented carrier interfaces, accessed with your own account or API key where required. These may change or be withdrawn without notice and may be subject to Nova Poshta's terms. Data is sent only to Nova Poshta's own services or those of its group; this project operates no servers of its own. You are responsible for ensuring that your use complies with applicable law and those terms. Use is at your own risk; see the [licence](LICENSE) for warranty limitations.

This integration uses the same public, keyless tracking endpoint as the Nova Poshta consumer website.

## Contributing

Pull requests and issues are welcome. Please open an issue before
submitting a large change.

## License

[MIT](LICENSE)
