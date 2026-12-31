# API fields: Account

> The `extra` attribute is not in the integration yet. This list shows what it
> will hold.

A parcel is put together from the account's lists and its tracking details. The lists have not been seen with a real parcel yet, so the types of their fields are not confirmed.

## Top level

| Field | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|

## `list`

An object: the parcel's row in the lists by phone number. Only an account in
Ukraine has these.

| Field | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|
| `list.Number` | not confirmed | no | `barcode`, `url` | Already in `barcode` |
| `list.TrackingStatusCode` | not confirmed | no | `status`, `delivered`, `pickup` | Already in `status` |
| `list.TrackingStatusName` | not confirmed | no | `raw_status` | Already in `raw_status` |
| `list.TrackingUpdateDate` | not confirmed | no | `delivered_at` | Decides which source has the newest status, and dates a delivery |
| `list.ScheduledDeliveryDate` | not confirmed | no | `planned_from`, `planned_to` | Already in `planned_from` |
| `list.ReceivingDateTime` | not confirmed | no | `delivered_at` | Already in `delivered_at` |
| `list.DateTime` | not confirmed | no | – | When the parcel was registered with the carrier |
| `list.CargoDescription` | not confirmed | no | `contents` | Already in `contents` |
| `list.CounterpartySenderDescription` | not confirmed | no | `sender` | Already in `sender` |
| `list.CounterpartyRecipientDescription` | not confirmed | no | `receiver` | Already in `receiver` |
| `list.TypeOfDocument` | not confirmed | `direction` | – | Whether you receive or sent the parcel |
| `list.OwnerDocumentType` | not confirmed | no | `status` | Tells a return or a redirect from an ordinary shipment |
| `list.LinkedEWs` | not confirmed | no | – | Other tracking codes: the shipments that replace this one |
| `list.CargoType` | not confirmed | `cargo_type` | – | The kind of shipment |
| `list.ServiceType` | not confirmed | `service_type` | – | How the parcel is handed in and delivered |
| `list.PayerType` | not confirmed | `payer_type` | – | Who pays for the shipping |
| `list.PaymentMethod` | not confirmed | `payment_method` | – | How the shipping is paid |
| `list.PhoneRecipient` | not confirmed | no | – | Personal |
| `list.RecipientAddress` | not confirmed | no | – | Personal |

## `shipment`

An object: the shipment in the account's own lists.

| Field | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|
| `shipment.number` | not confirmed | no | `barcode`, `url` | Already in `barcode` |
| `shipment.status` | not confirmed | no | `status`, `raw_status` | Already in `status` |
| `shipment.createdAt` | not confirmed | no | – | When the shipment was made; only decides whether it is recent enough to follow |
| `shipment.dateTime` | not confirmed | no | – | Read when `shipment.createdAt` is empty |
| `shipment.scheduledDeliveryDate` | not confirmed | no | `planned_from`, `planned_to` | Already in `planned_from` |
| `shipment.deletedAt` | not confirmed | no | – | A deleted shipment is left out |
| `shipment.sender` | not confirmed | no | `sender` | Personal; only the name is used |
| `shipment.recipient` | not confirmed | no | `receiver` | Personal; only the name is used |

## `shipment.onlineTracking`

An object: the latest status of the shipment.

| Field | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|
| `shipment.onlineTracking.tracking_status_code` | not confirmed | no | `status`, `delivered`, `pickup` | Already in `status` |
| `shipment.onlineTracking.tracking_update_date` | not confirmed | no | `delivered_at` | Already in `delivered_at` |

## `tracking`

An object: the tracking details of the parcel.

| Field | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|
| `tracking.detailsTracking` | list | no | – | Also holds stops the parcel has not reached yet |
| `tracking.alternativeNumbers` | list | no | – | Other codes of the shipment, such as an order number |
| `tracking.alternativeNumbersGW` | list | no | – | Other codes of the shipment, such as an order number |
| `tracking.alternativeNumbersGWNew` | list | no | – | Other codes of the shipment, such as an order number |
| `tracking.deliveryInfo` | not confirmed | no | – | No filled value seen yet |
| `tracking.parcelsDetailsTracking` | not confirmed | no | – | No filled value seen yet |
| `tracking.parcelsHistoryOnlineTracking` | not confirmed | no | – | No filled value seen yet |

## `tracking.currentStatus`

An object: the current status.

| Field | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|
| `tracking.currentStatus.number` | string | no | `barcode` | Already in `barcode` |
| `tracking.currentStatus.statusCode` | integer, such as `5` | no | `status`, `delivered`, `pickup` | Already in `status` |
| `tracking.currentStatus.status` | string | no | `raw_status` | Already in `raw_status` |
| `tracking.currentStatus.statusDate` | ISO 8601 string | no | `delivered_at` | Already in `delivered_at` |
| `tracking.currentStatus.scheduledDate` | ISO 8601 string | no | `planned_from`, `planned_to` | Already in `planned_from` |
| `tracking.currentStatus.adjustedDate` | not confirmed | no | `planned_from`, `planned_to` | Already in `planned_from` |
| `tracking.currentStatus.scheduledDateOriginal` | ISO 8601 string | `scheduled_date_original` | – | The delivery date first expected |
| `tracking.currentStatus.createdDate` | ISO 8601 string | `created_date` | – | When the parcel was registered with the carrier |
| `tracking.currentStatus.closingDate` | not confirmed | no | – | No filled value seen yet |
| `tracking.currentStatus.deliveryType` | string, such as `Division` | no | `pickup` | Already in `pickup` |
| `tracking.currentStatus.deliveryCountry` | string, such as `UA` | `destination_country` | – | Country the parcel goes to |
| `tracking.currentStatus.recipientName` | string | no | `receiver` | Already in `receiver` |

## `tracking.historyOnlineTracking`

A list of objects: every event so far. Turn on the parcel history option to get
these as the `history` attribute.

| Field | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|
| `tracking.historyOnlineTracking.number` | string | no | – | Tells the parcel's own events from those of a related shipment |
| `tracking.historyOnlineTracking.date` | ISO 8601 string | no | `delivered_at`, `history` | Already in `delivered_at` |
| `tracking.historyOnlineTracking.code` | string, such as `6` | no | `status`, `pickup`, `history` | Already in `status` |
| `tracking.historyOnlineTracking.eventName` | string | no | `history` | Already in `history` |
| `tracking.historyOnlineTracking.event` | string | no | – | An internal name of the event |
| `tracking.historyOnlineTracking.eventStatus` | string | no | – | Only steers the carrier's progress bar |
| `tracking.historyOnlineTracking.countryCode` | string | no | – | Where a scan took place |
| `tracking.historyOnlineTracking.parcelNumber` | string | no | – | Repeats the tracking code |
| `tracking.historyOnlineTracking.postCode` | string | no | – | Where a scan took place |
| `tracking.historyOnlineTracking.divisionName` | string | no | `pickup_point` | Already in `pickup_point` |
| `tracking.historyOnlineTracking.settlementName` | string | no | – | Where a scan took place |
| `tracking.historyOnlineTracking.settlementExternalId` | string | no | – | Internal id |
| `tracking.historyOnlineTracking.hideSettlement` | boolean | no | – | Steers the carrier's own page |

## `tracking.parcels`

A list of objects: the packages in the shipment.

| Field | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|
| `tracking.parcels.parcelDescription` | string | no | `contents` | Already in `contents` |
| `tracking.parcels.actualWeight` | number, kilograms | no | `weight` | Already in `weight` |
| `tracking.parcels.volumetricWeight` | number, kilograms | `volumetric_weight` | – | Weight calculated from the size |
| `tracking.parcels.length` | number, centimetres | no | `dimensions` | Already in `dimensions` |
| `tracking.parcels.width` | number, centimetres | no | `dimensions` | Already in `dimensions` |
| `tracking.parcels.height` | number, centimetres | no | `dimensions` | Already in `dimensions` |
| `tracking.parcels.insuranceCost` | number | `insurance_cost` | – | Insured value of the package |
