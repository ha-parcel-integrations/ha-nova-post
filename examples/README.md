# Examples

Ready-to-paste Home Assistant snippets for the Nova Post integration.

| Folder | Contents |
|---|---|
| [`automations/`](automations/) | YAML automations — copy them into your `automations.yaml` or paste them into the Automation editor in **raw editor** mode. |
| [`dashboards/`](dashboards/) | Lovelace snippets, including [`add_parcel_card.yaml`](dashboards/add_parcel_card.yaml) — track a new parcel straight from a dashboard via the `nova_post.track_parcel` service. |

All examples assume the tracking-code hub (`sensor.nova_post_…`). With an account, its entities start with `sensor.nova_post_account_…`; adjust entity IDs to match yours.

**Feeding Nova Post from e-mail:** on the tracking-code hub every parcel must be registered by its tracking code before it can be tracked (an account finds its parcels by itself). [`automations/track_parcels_from_email.yaml`](automations/track_parcels_from_email.yaml) extracts tracking codes from incoming shipping mails (core IMAP integration + regex, with an optional AI fallback) and registers them automatically; setup guide and pitfalls in [`automations/track_parcels_from_email.md`](automations/track_parcels_from_email.md).

**API key expiry (account):** [`automations/notify_api_key_expiry.yaml`](automations/notify_api_key_expiry.yaml) sends a notification 14 days before the date entered under **API key expires on**, read from `sensor.nova_post_account_api_key_expires`.

## Services

| Service | Description |
|---|---|
| `nova_post.track_parcel` | Start tracking a parcel (`tracking_code`). |
| `nova_post.untrack_parcel` | Stop tracking a parcel (`tracking_code`). |

## Events used in the examples

The coordinator fires these on the HA event bus:

| Event | When | Payload |
|---|---|---|
| `nova_post_parcel_registered` | A new parcel appears in the active list | The full normalised parcel dict |
| `nova_post_parcel_status_changed` | A parcel's canonical status changes | Same, plus `old_status` / `new_status` |
| `nova_post_parcel_delivered` | A parcel reaches the delivered status | The full normalised parcel dict (fires *instead of* `status_changed` on that final hop) |
| `nova_post_parcel_delivery_time_changed` | A parcel's expected delivery time changes | Same, plus `old_planned_from` / `new_planned_from` / `old_planned_to` / `new_planned_to` |

Events are suppressed on the first refresh after start-up.
