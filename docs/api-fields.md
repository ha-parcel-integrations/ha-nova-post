# API fields

> The `extra` attribute is not in the integration yet. This list shows what it
> will hold.

Every field we know of in the carrier's tracking response, what the integration
uses it for, and whether it is in a parcel's `extra` attribute.

`extra` holds useful details that have no attribute of their own, as the carrier
sends them unless the table says otherwise. A field the carrier leaves empty is
not there. The other fields are left out because the parcel's own attributes
already carry them, because they are personal or secret, or because they only
matter to the carrier itself.

A field the carrier adds later is left out too, and its name is logged once per
restart so it can be given a place here. Missing a field? Open an issue and say
what you want to use it for.

A type is *not confirmed* until we have seen the field in a real response.

## Top level

| Field | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|
| `number` | string | no | `barcode`, `url` | Already in `barcode` |
| `scheduled_delivery_date` | ISO 8601 string | no | `planned_from`, `planned_to` | Already in `planned_from` |
| `payer_type` | string, such as `ThirdPerson` | `payer_type` | – | Who pays for the shipping |
| `total_weight` | number, kilograms | no | `weight` | Already in `weight` |
| `alternative_numbers` | list | no | – | Other codes of the shipment, such as an order number |
| `deliveryInfo` | not confirmed | no | – | No filled value seen yet |

## `sender`

An object: the side the parcel was sent from.

| Field | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|
| `sender.country_code` | string, such as `CN` | `origin_country` | – | Country the parcel was sent from |
| `sender.settlement` | string | no | – | Place of the sender |
| `sender.divisionId` | string | no | – | Internal id |
| `sender.latitude` | number | no | – | A live or personal position |
| `sender.longitude` | number | no | – | A live or personal position |

## `recipient`

An object: the side the parcel goes to.

| Field | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|
| `recipient.country_code` | string, such as `MD` | `destination_country` | – | Country the parcel goes to |
| `recipient.settlement` | string | no | – | Place of the recipient |
| `recipient.divisionId` | string | no | – | Internal id |
| `recipient.latitude` | number | no | – | A live or personal position |
| `recipient.longitude` | number | no | – | A live or personal position |

## `tracking`

A list of objects: every event, oldest first. Turn on the parcel history option
to get these as the `history` attribute.

| Field | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|
| `tracking.number` | string | no | `barcode` | Already in `barcode` |
| `tracking.date` | ISO 8601 string | no | `delivered_at`, `history` | Already in `delivered_at` |
| `tracking.code` | string, such as `6` | no | `status`, `delivered`, `pickup`, `history` | Already in `status` |
| `tracking.event_name` | string | no | `raw_status`, `history` | Already in `raw_status` |
| `tracking.event` | string, such as `ReceivedWarehouse` | no | – | An internal name of the event |
| `tracking.event_status` | string, such as `passed` | no | – | Only steers the carrier's progress bar |
| `tracking.country_code` | string | no | – | Where a scan took place |
| `tracking.parcel_number` | string | no | – | Repeats the tracking code |
| `tracking.post_code` | string | no | – | Where a scan took place |
| `tracking.division_name` | string | no | `pickup_point` | Already in `pickup_point` |
| `tracking.settlement_name` | string | no | – | Where a scan took place |
| `tracking.settlement_external_id` | string | no | – | Internal id |

## `tracking.division_coordinates`

An object: where the scan took place.

| Field | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|
| `tracking.division_coordinates.latitude` | number | no | – | A live or personal position |
| `tracking.division_coordinates.longitude` | number | no | – | A live or personal position |

## `parcels`

A list of objects: the packages in the shipment.

| Field | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|
| `parcels.number` | string | no | – | Repeats the tracking code |
| `parcels.row_number` | integer | `parcel_count` | – | Number of packages in the shipment |
| `parcels.untied` | boolean | no | – | Meaning unknown |
| `parcels.cargo_category_group` | string, such as `parcel` | `cargo_category_group` | – | The kind of shipment |
| `parcels.cargoCategoryId` | string | no | – | Internal id |
| `parcels.category_cargo_name` | string, such as `Parcel` | `category_cargo_name` | – | The name of the kind of shipment |
| `parcels.parcel_description` | string | `parcel_description` | – | Description of what is in the parcel |
| `parcels.insurance_cost` | number | `insurance_cost` | – | Insured value of the package |
| `parcels.insurance_cost_currency_code` | string, such as `MDL` | `insurance_cost_currency_code` | – | Currency of the insured value |
| `parcels.length` | integer, centimetres | no | `dimensions` | Already in `dimensions` |
| `parcels.width` | integer, centimetres | no | `dimensions` | Already in `dimensions` |
| `parcels.height` | integer, centimetres | no | `dimensions` | Already in `dimensions` |
| `parcels.actual_weight` | number, kilograms | no | – | The parcel weight already covers this |
| `parcels.volumetric_weight` | number, kilograms | `volumetric_weight` | – | Weight calculated from the size |
| `parcels.length_check` | not confirmed | no | – | No filled value seen yet |
| `parcels.width_check` | not confirmed | no | – | No filled value seen yet |
| `parcels.height_check` | not confirmed | no | – | No filled value seen yet |
| `parcels.actual_weight_check` | not confirmed | no | – | No filled value seen yet |
| `parcels.volumetric_weight_check` | not confirmed | no | – | No filled value seen yet |

## `alternativeNumbersGW`

A list of objects: other numbers of the shipment.

| Field | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|
| `alternativeNumbersGW.name` | string, such as `ClientOrder` | no | – | Only labels the other number |
| `alternativeNumbersGW.number` | string | no | – | Another code of the shipment, such as an order number |
| `alternativeNumbersGW.date` | ISO 8601 string | no | – | When the other number was made |

## `alternativeNumbersGWNew`

A list of objects: other numbers of the shipment, newer form.

| Field | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|
| `alternativeNumbersGWNew.name` | string, such as `Declaration-Export` | no | – | Only labels the other number |
| `alternativeNumbersGWNew.number` | string | no | – | Another code of the shipment, such as an order number |
| `alternativeNumbersGWNew.date` | ISO 8601 string | no | – | When the other number was made |

## `parcelActions`

An object: what can be arranged for the parcel.

| Field | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|
| `parcelActions.canSafePlace` | boolean | `can_safe_place` | – | Whether you can choose a safe place for delivery |
| `parcelActions.isSafePlaceOrdered` | boolean | `is_safe_place_ordered` | – | Whether a safe place has been chosen |
| `parcelActions.serviceId` | not confirmed | no | – | No filled value seen yet |
