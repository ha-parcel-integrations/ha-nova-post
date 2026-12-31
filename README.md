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

A custom Home Assistant integration that tracks your [Nova Post](https://novapost.com) parcels — an international parcel-locker and courier network across Europe, known as Nova Poshta in Ukraine, with delivery to the US and beyond. Two ways to set it up, usable side by side:

- **Account** — paste an API key of your Nova Post account and the parcels sent to and from it appear by themselves. This is new and [not yet confirmed with a real parcel](#limits-of-the-account-mode).
- **Tracking codes** — no account and no API key: you enter the tracking number yourself, just like on the Nova Post website.

An unrecognised status still reports `unknown` rather than a wrong one, logging a one-shot warning with a ready-made issue link — if you see one, [please report it](https://github.com/ha-parcel-integrations/ha-nova-post/issues/new?template=unrecognised_status.yml).

## Contents

- [Features](#features)
- [Requirements](#requirements)
- [Installation](#installation)
- [Configuration](#configuration)
- [Options](#options)
- [Dynamic polling](#dynamic-polling)
- [Limits of the account mode](#limits-of-the-account-mode)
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
- [Acknowledgements](#acknowledgements)
- [Contributing](#contributing)
- [License](#license)

## Features

- Account mode: the parcels sent to and from your Nova Post account appear on their own, incoming and outgoing apart, with one API key (not yet confirmed with a real parcel)
- Tracking codes: track any number of Nova Post parcels by their tracking number — no account needed, and it takes the Ukrainian domestic TTN, a short reference code and a cross-border alias alike
- Per-parcel sensor with the canonical status (`registered` / `in_transit` / `at_pickup_point` / `delivered` / …) and the carrier's own status text
- Weight, dimensions, a delivery-window estimate, the pickup-point/branch name and a direct link to the parcel's tracking page, when the carrier provides them
- Optional per-parcel status history (opt-in, off by default)
- Summary sensors: incoming parcels, recently delivered parcels, and on an account outgoing and delivered outgoing parcels
- `nova_post.track_parcel` / `nova_post.untrack_parcel` services, so a dashboard button can add a parcel
- A `contents` note per parcel (what is in it, in your own words), set with `nova_post.update_contents` or the `contents` field of `nova_post.track_parcel`
- Events + device triggers for no-code automations (parcel registered, status changed, delivered, delivery time changed; outgoing parcel status changed and delivered)
- Manual refresh button and a diagnostic last-update sensor

## Requirements

**Account:** a Nova Post API key. When you add the account you pick which
Nova Post API it uses; each needs a key from its own site:

| Option | Pick it when | Key from | Follows |
|---|---|---|---|
| **Ukraine (Nova Poshta)** | your account is a Ukrainian Nova Poshta account | your business cabinet, [Settings → Security](https://new.novaposhta.ua/dashboard/settings/developers) | the parcels sent to or from the account's phone number, once handed over, plus the account's own incoming and outgoing waybills |
| **Other countries (Nova Post)** | your account is with Nova Post outside Ukraine | [Integrations → API Keys](https://my.novapost.com/#/en-pl/api-keys) in My Nova Post | the account's incoming and outgoing waybills |

On the API keys page link, change the `en-pl` part to your own language and
country (for example `de-de` or `pl-pl`); the setup form links the page for
your Home Assistant's language and country. A Ukrainian key works with
**Other countries** too, but then the parcels by phone number are not
followed. A key from outside Ukraine does not work with **Ukraine**: the form
says so.

Anyone with a personal Nova Post account can create a key: Nova Post issues
keys to private persons, and you do not need a business contract. (A contract
only matters when a company uses the API; it then names the person whose key is
used.)

API keys are temporary: by default a key is valid for one year. (The Ukrainian
cabinet also shows the mobile app's own key, which has no expiry date.) A key
can be extended:

- **Automatically:** Nova Post [extends a
  key](https://api-portal.novapost.com/changelog-1/2026/november-2) that is in
  active use by itself (announced for its international API), so check the
  date again before you replace one.
- **By hand:** in the Ukrainian cabinet, click the clock icon next to the key
  under [Settings →
  Security](https://new.novaposhta.ua/dashboard/settings/developers). This
  works [only before the key expires](https://developers.novaposhta.ua/faq);
  an expired key has to be replaced.

Nova Post's key list on my.novapost.com shows each key's validity period, and
Nova Post can e-mail reminders to the notification address you gave when
creating the key. No Nova Post answer tells the integration the date, so the
key form has an optional **API key expires on** field: enter the date from
Nova Post's key list to get a sensor for it (you can change or clear it later
under **Configure**). When the key has expired, Home Assistant asks for a new
one; enter the new key's date there too, or the old date is dropped.

**Tracking codes:**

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

Or set it up by hand: add the integration via **Settings → Devices & Services → Add Integration → Nova Post**, then choose **Account (auto-import)** or **Tracking codes**.

### Account

1. Choose **Ukraine (Nova Poshta)** or **Other countries (Nova Post)** (see [Requirements](#requirements) for which to pick). The form preselects one from your Home Assistant's country (Ukraine → **Ukraine**, any other country → **Other countries**, none set → nothing). The choice cannot be changed later; remove the entry and add it again instead.
2. Paste your API key; the form links the page where that option's keys are created. Spaces and line breaks pasted with it are dropped.
3. The key is checked with Nova Post before the entry is created, and the entry is tied to the account the key belongs to. Adding the same account twice is refused, also under the other option.
4. Your account's parcels appear on the first poll: incoming parcels get the same sensors as tracked codes, outgoing ones are counted on their own sensors.

The entry is titled with its option and the last 4 characters of the account's id (for example *Nova Post Ukraine (a1b2)*), so several accounts can be told apart in the integrations list. The device and its entities are named *Nova Post account* whatever the title.

You can add several accounts, and the tracking-code hub next to them. When Nova Post stops accepting the key, Home Assistant asks for a new one; a key of a different account is refused there (add it as a new entry instead).

### Tracking codes

There is nothing to fill in: the hub is created immediately (Nova Post tracking needs no account). There is one tracking-code hub.

Then add parcels via the integration's **Configure** dialog, the [`nova_post.track_parcel`](#services) service, or a [dashboard button](examples/dashboards/add_parcel_card.yaml). The tracking number (TTN) is on your shipping confirmation or the missed-delivery card.

## Options

Open **Configure** on the integration entry. An account shows the settings straight away (no parcel list: its parcels come from Nova Post) and reloads once you save them.

| Section | Option | Default | Description |
|---|---|---|---|
| Parcels *(tracking hub)* | Add / remove | — | Manage the tracked codes. Changes apply immediately, no restart. |
| Delivered parcels | Filter by / amount | last 7 days | How long delivered parcels stay visible on the delivered sensors. |
| Parcel history | Include status history | off | Adds a per-parcel `history` attribute listing each tracking event. Off by default — it's a large attribute. |
| API key *(account)* | API key expires on | empty | The date from Nova Post's key list; gives the `api_key_expires` sensor. Clear it to remove the sensor. |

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
- **Fully stopped** — on the tracking hub only: nothing is tracked, or every
  tracked parcel has been delivered. Adding a parcel back (via the options
  dialog, the `nova_post.track_parcel` service, or a dashboard button) resumes
  polling immediately. An account never stops: with nothing in progress it
  keeps the mid cadence, since that is how a new parcel is found.
- A small, fixed per-hub offset is added on top, so not every Nova Post hub
  out there polls at exactly the same second.

This is not user-configurable — it is the only polling behaviour this
integration has.

## Limits of the account mode

- **A parcel sent to or from your phone number appears once it is handed
  over.** Nova Poshta's by-phone lists (the **Ukraine** option only) show a
  parcel only after the sender has handed it in. A waybill the account
  creates itself is listed straight away, so it can show up (as
  `registered`) before it is handed over.
- **The last 180 days.** The account lists cover parcels created in the last
  180 days; an older parcel drops out of them and is no longer followed. A
  waybill the account created whose creation date Nova Post does not give is
  kept.
- **Large accounts.** Each list is read up to 500 parcels per poll. A longer
  list, or one with a row the integration cannot read, counts as incomplete:
  no parcel is dropped from it until it comes back whole, and one warning in
  the log says so.
- **Outages.** With **Ukraine** the integration reads four lists: the parcels
  to and from your phone number, and the account's incoming and outgoing
  waybills; with **Other countries** only the two waybill lists. When an
  optional list or the parcel details cannot be read, the last known data
  stays and one warning is logged until it answers again. One incoming list
  is required (with **Ukraine** the by-phone one, or the account's incoming
  waybills once the Ukrainian API refuses the key; with **Other countries**
  the account's incoming waybills): when it fails, the whole update fails and
  is retried at the daytime cadence, also around midnight.
- **Not yet seen with a real parcel.** The account lists have only been
  checked empty so far, and the filter that splits the account's waybills
  into incoming and outgoing is not documented by Nova Post. If Nova Post
  stops accepting that filter, the list is skipped and one warning in the log
  says so. The first parcel seen in each list logs a one-time warning with its
  field names (never the values): please report whether that parcel looks
  right. A waybill that is only `Issued`, without any tracking status, is
  `unknown`, because Nova Post's docs give that word two meanings.
- **Deleted waybills** are left out.
- **A Ukrainian key that stops opening the Ukrainian API.** With **Ukraine**,
  the parcels already found by phone are kept (a warning in the log says
  so for each list), but only until Home Assistant restarts or the entry is reloaded. The
  account's incoming and outgoing waybills are still read, and its incoming
  waybills become the required list.
- **Returns.** A parcel Nova Post sends back to its sender is `returning`
  until it is back; then it moves to the delivered sensor with status
  `returning`, without a delivered event.
- Only the active incoming parcels get a sensor of their own; outgoing parcels
  are listed in the `parcels` attribute of the outgoing sensors.

## Removal

Standard HA removal applies: **Settings → Devices & Services → Nova Post → ⋮ → Delete**. Nothing is stored on Nova Post's side.

## Sensors

Entity ids are shown for the tracking hub (`nova_post_…`); an account's start with `nova_post_account_…` (a second account gets a `_2` suffix).

| Entity | Description |
|---|---|
| `sensor.nova_post_incoming_parcels` | Number of active tracked parcels, full list under the `parcels` attribute |
| `sensor.nova_post_parcel_<code>` | One per tracked parcel; state is the canonical status, attributes carry the full normalised parcel |
| `sensor.nova_post_next_delivery` | Earliest expected delivery moment across all active parcels |
| `sensor.nova_post_en_route_to_pickup_point` | Incoming parcels on their way to a pickup point that have not arrived yet |
| `sensor.nova_post_awaiting_pickup` | Incoming parcels that are ready to collect at a pickup point |
| `sensor.nova_post_delivered_parcels` | Recently delivered parcels (see the retention option) |
| `sensor.nova_post_account_outgoing_parcels` | Account only: number of active parcels the account sends, list under `parcels` |
| `sensor.nova_post_account_outgoing_delivered_parcels` | Account only: recently delivered outgoing parcels |
| `calendar.nova_post_deliveries` | Read-only calendar of expected deliveries, no extra API calls |
| `sensor.nova_post_last_successful_update` | Diagnostic: when Nova Post was last polled successfully |
| `sensor.nova_post_account_api_key_expires` | Account only, diagnostic: the day the API key expires, as you entered it; exists only while a date is set and stays available when Nova Post cannot be reached |

A delivered parcel moves from its per-parcel sensor to the delivered sensor automatically.

To be reminded 14 days before the API key expires (see [`examples/automations/notify_api_key_expiry.yaml`](examples/automations/notify_api_key_expiry.yaml)):

```yaml
triggers:
  - trigger: time
    at: "09:00:00"
conditions:
  - condition: template
    value_template: >-
      {% set d = strptime(states('sensor.nova_post_account_api_key_expires'), '%Y-%m-%d', none) %}
      {{ d is not none and (d.date() - now().date()).days == 14 }}
actions:
  - action: notify.mobile_app
    data:
      message: Your Nova Post API key expires in 14 days. Check its date in Nova Post's key list; create a new key if it was not extended.
```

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
mapping is sourced from Nova Post's own published status tables, not a
third-party reconstruction.

## Events

The integration fires these on the event bus (also available as device triggers on the Nova Post device):

| Event | When |
|---|---|
| `nova_post_parcel_registered` | A new parcel appears in the active list |
| `nova_post_parcel_status_changed` | A parcel's canonical status changes (`old_status` / `new_status` in the payload), except the final hop to delivered |
| `nova_post_parcel_delivered` | A parcel is delivered |
| `nova_post_parcel_delivery_time_changed` | The expected delivery window changes |
| `nova_post_outgoing_parcel_status_changed` | Account only: a parcel the account sends changes status, except the final hop to delivered |
| `nova_post_outgoing_parcel_delivered` | Account only: a parcel the account sends is delivered |

Every payload is the full normalised parcel plus the entry's `device_id`. Events are suppressed on the first refresh after start-up. On an account they are also silent for a parcel first seen already delivered, for a parcel never seen before that only lists answering for the first time since start-up have, for the first details of a parcel whose details could not be read at start-up, and for a parcel that moved between incoming and outgoing without changing status (with a new status it fires the event of its new direction). A change that happened while a list was unavailable fires once it answers again.

## Services

| Service | Fields | Description |
|---|---|---|
| `nova_post.track_parcel` | `tracking_code`, `contents` (optional) | Start tracking a parcel on the tracking hub |
| `nova_post.untrack_parcel` | `tracking_code` | Stop tracking a parcel on the tracking hub |
| `nova_post.update_contents` | `tracking_code`, `contents`, `config_entry_id` (optional) | Set, replace or clear (empty text) a note on what is in a parcel |

`track_parcel` and `untrack_parcel` exist while the tracking hub is set up. With several entries, `update_contents` writes to every entry that lists the code; for a code none of them lists, pick the entry with `config_entry_id`.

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
- **`sender`/`receiver` are empty** — on the tracking hub, this API exposes only a country/city for either party, never a name, so nothing is published. On an account, a private person is listed without a name too.
- **"Nova Post refused the API key"** — the key was revoked or expired. Home Assistant shows a reauthentication prompt; paste a new key of the same account.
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

The tracking hub uses the same public, keyless tracking endpoint as the Nova Poshta consumer website. An account uses Nova Post's public API with your own API key; the key is stored in Home Assistant's config-entry storage and sent only to Nova Post.

## Acknowledgements

Parts of the account mode build on third-party open-source work, credited in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Contributing

Pull requests and issues are welcome. Please open an issue before
submitting a large change.

## License

[MIT](LICENSE)
