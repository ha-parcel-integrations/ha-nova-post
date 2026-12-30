"""Sensor platform for the Nova Post parcel tracker integration."""

from __future__ import annotations

from datetime import date, datetime
import logging
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import NovaPostConfigEntry
from .account.coordinator import NovaPostAccountCoordinator
from .const import CONF_API_KEY_EXPIRES, DOMAIN, ParcelStatus
from .device import ATTRIBUTION, build_device_info
from .shared import parse_api_key_expires, parse_iso
from .tracking.coordinator import NovaPostCoordinator

_LOGGER = logging.getLogger(__name__)

# The DataUpdateCoordinator handles fan-out to all entities; HA's per-entity
# update throttling adds nothing here.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NovaPostConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Nova Post sensor entities from a config entry."""
    # The coordinator is already refreshed by __init__.py before platforms are
    # forwarded, so ConfigEntryNotReady is raised from the entry setup rather
    # than (too late) from this forwarded platform.
    coordinator = entry.runtime_data.coordinator

    current_barcodes: set[str] = {p.get("barcode", "") for p in coordinator.data or []}
    entry_id = entry.entry_id

    # Remove per-parcel sensors from the registry whose barcode is no longer
    # active (e.g. the code was removed, or the parcel was delivered between
    # restarts). Scoped to the sensor domain so it never touches the refresh
    # button or the diagnostic last-update sensor.
    registry = er.async_get(hass)
    non_parcel_unique_ids = {
        f"{entry_id}_incoming_parcels",
        f"{entry_id}_en_route_to_pickup_point",
        f"{entry_id}_awaiting_pickup",
        f"{entry_id}_next_delivery",
        f"{entry_id}_delivered_parcels",
        f"{entry_id}_outgoing_parcels",
        f"{entry_id}_outgoing_delivered_parcels",
        f"{entry_id}_last_update",
    }
    # Kept only while the user has entered a date: once cleared, the sweep
    # below removes the sensor from the registry.
    expires = (
        parse_api_key_expires(entry.options.get(CONF_API_KEY_EXPIRES))
        if isinstance(coordinator, NovaPostAccountCoordinator)
        else None
    )
    if expires is not None:
        non_parcel_unique_ids.add(f"{entry_id}_api_key_expires")
    for entity_entry in er.async_entries_for_config_entry(registry, entry_id):
        if (
            entity_entry.domain == "sensor"
            and entity_entry.unique_id.startswith(f"{entry_id}_")
            and entity_entry.unique_id not in non_parcel_unique_ids
        ):
            barcode = entity_entry.unique_id[len(f"{entry_id}_") :]
            if barcode not in current_barcodes:
                registry.async_remove(entity_entry.entity_id)

    entities: list[SensorEntity] = [
        NovaPostIncomingParcelsSensor(
            coordinator, entry, async_add_entities, current_barcodes
        ),
        NovaPostEnRouteToPickupPointSensor(coordinator, entry),
        NovaPostAwaitingPickupSensor(coordinator, entry),
    ]
    entities.extend(
        NovaPostParcelSensor(coordinator, entry, parcel.get("barcode", ""))
        for parcel in coordinator.data or []
    )
    entities.append(NovaPostNextDeliverySensor(coordinator, entry))
    entities.append(NovaPostDeliveredParcelsSensor(coordinator, entry))
    if isinstance(coordinator, NovaPostAccountCoordinator):
        # Only an account knows the parcels it sends.
        entities.append(NovaPostOutgoingParcelsSensor(coordinator, entry))
        entities.append(NovaPostOutgoingDeliveredSensor(coordinator, entry))
    entities.append(NovaPostLastUpdateSensor(coordinator, entry))
    if expires is not None:
        entities.append(NovaPostApiKeyExpiresSensor(entry, expires))

    async_add_entities(entities)


class _NovaPostPickupListSensor(CoordinatorEntity[NovaPostCoordinator], SensorEntity):
    """Base for the canonical pickup-point summary views."""

    _attr_has_entity_name = True
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_attribution = ATTRIBUTION
    _unrecorded_attributes = frozenset({"parcels"})
    _suffix: str

    def __init__(self, coordinator: NovaPostCoordinator, entry: ConfigEntry) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_{self._suffix}"
        self._attr_device_info = build_device_info(entry)

    def _parcels(self) -> list[dict]:
        raise NotImplementedError

    @property
    def native_value(self) -> int:
        """Return the native value of the sensor."""
        return len(self._parcels())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the extra state attributes."""
        return {"parcels": self._parcels()}


class NovaPostEnRouteToPickupPointSensor(_NovaPostPickupListSensor):
    """Active parcels destined for, but not yet at, a pickup point."""

    _attr_translation_key = "en_route_to_pickup_point"
    _suffix = "en_route_to_pickup_point"

    def _parcels(self) -> list[dict]:
        return [
            parcel
            for parcel in self.coordinator.data or []
            if parcel.get("pickup")
            and parcel.get("status")
            not in (ParcelStatus.AT_PICKUP_POINT, ParcelStatus.RETURNING)
        ]


class NovaPostAwaitingPickupSensor(_NovaPostPickupListSensor):
    """Parcels that have arrived at a pickup point and are ready to collect."""

    _attr_translation_key = "awaiting_pickup"
    _suffix = "awaiting_pickup"

    def _parcels(self) -> list[dict]:
        return [
            parcel
            for parcel in self.coordinator.data or []
            if parcel.get("status") == ParcelStatus.AT_PICKUP_POINT
        ]


class NovaPostIncomingParcelsSensor(
    CoordinatorEntity[NovaPostCoordinator], SensorEntity
):
    """Summary sensor: count of active (not-yet-delivered) tracked parcels.

    Spawns a per-parcel sensor for each new barcode and removes stale ones
    from the registry (via the registry, not self-removal, to avoid the ghost
    entity race).
    """

    _attr_has_entity_name = True
    _attr_translation_key = "incoming_parcels"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_attribution = ATTRIBUTION
    _unrecorded_attributes = frozenset({"parcels"})

    def __init__(
        self,
        coordinator: NovaPostCoordinator,
        entry: ConfigEntry,
        async_add_entities: AddEntitiesCallback,
        known_barcodes: set[str] | None = None,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._entry = entry
        self._async_add_entities = async_add_entities
        self._attr_unique_id = f"{entry.entry_id}_incoming_parcels"
        self._attr_device_info = build_device_info(entry)
        self._known_barcodes: set[str] = known_barcodes or set()

    @property
    def native_value(self) -> int:
        """Return the native value of the sensor."""
        return len(self.coordinator.data or [])

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the extra state attributes."""
        return {"parcels": self.coordinator.data or []}

    def _handle_coordinator_update(self) -> None:
        current_barcodes: set[str] = {
            p.get("barcode", "") for p in (self.coordinator.data or [])
        }

        new_barcodes = current_barcodes - self._known_barcodes
        if new_barcodes:
            self._async_add_entities(
                NovaPostParcelSensor(self.coordinator, self._entry, barcode)
                for barcode in new_barcodes
            )

        removed_barcodes = self._known_barcodes - current_barcodes
        if removed_barcodes:
            registry = er.async_get(self.hass)
            for barcode in removed_barcodes:
                entity_id = registry.async_get_entity_id(
                    "sensor", DOMAIN, f"{self._entry.entry_id}_{barcode}"
                )
                if entity_id:
                    registry.async_remove(entity_id)

        self._known_barcodes = current_barcodes
        super()._handle_coordinator_update()


class NovaPostParcelSensor(CoordinatorEntity[NovaPostCoordinator], SensorEntity):
    """Per-parcel sensor reporting the status of one tracked Nova Post parcel."""

    _attr_has_entity_name = True
    _attr_translation_key = "parcel"
    _attr_attribution = ATTRIBUTION
    _unrecorded_attributes = frozenset({"raw", "history"})

    def __init__(
        self, coordinator: NovaPostCoordinator, entry: ConfigEntry, barcode: str
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._entry = entry
        self._barcode = barcode
        self._attr_unique_id = f"{entry.entry_id}_{barcode}"
        self._attr_translation_placeholders = {"barcode": barcode}
        self._attr_device_info = build_device_info(entry)

    def _get_parcel(self) -> dict[str, Any] | None:
        for parcel in self.coordinator.data or []:
            if parcel.get("barcode") == self._barcode:
                return parcel
        return None

    @property
    def native_value(self) -> str | None:
        """Return the native value of the sensor."""
        parcel = self._get_parcel()
        return parcel.get("status") if parcel else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the extra state attributes."""
        parcel = self._get_parcel()
        return dict(parcel) if parcel else {}


class NovaPostNextDeliverySensor(CoordinatorEntity[NovaPostCoordinator], SensorEntity):
    """Earliest expected delivery datetime across all active parcels."""

    _attr_has_entity_name = True
    _attr_translation_key = "next_delivery"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_attribution = ATTRIBUTION

    def __init__(self, coordinator: NovaPostCoordinator, entry: ConfigEntry) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_next_delivery"
        self._attr_device_info = build_device_info(entry)

    def _delivery_moments(self) -> list[tuple[datetime, dict]]:
        result: list[tuple[datetime, dict]] = []
        now = dt_util.utcnow()
        for parcel in self.coordinator.data or []:
            moment = parse_iso(parcel.get("planned_from"))
            if moment is None:
                if parcel.get("planned_from"):
                    _LOGGER.debug(
                        "Could not parse delivery moment: %s", parcel["planned_from"]
                    )
                continue
            if (parse_iso(parcel.get("planned_to")) or moment) < now:
                continue
            result.append((moment, parcel))
        return result

    @property
    def native_value(self) -> datetime | None:
        """Return the native value of the sensor."""
        moments = self._delivery_moments()
        return min(dt for dt, _ in moments) if moments else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the extra state attributes."""
        moments = self._delivery_moments()
        if not moments:
            return {}
        _, earliest = min(moments, key=lambda x: x[0])
        return {
            "barcode": earliest.get("barcode"),
            "sender": earliest.get("sender"),
            "receiver": earliest.get("receiver"),
            "contents": earliest.get("contents"),
        }


class NovaPostDeliveredParcelsSensor(
    CoordinatorEntity[NovaPostCoordinator], SensorEntity
):
    """Recently delivered tracked Nova Post parcels."""

    _attr_has_entity_name = True
    _attr_translation_key = "delivered_parcels"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_attribution = ATTRIBUTION
    _unrecorded_attributes = frozenset({"parcels"})

    def __init__(self, coordinator: NovaPostCoordinator, entry: ConfigEntry) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_delivered_parcels"
        self._attr_device_info = build_device_info(entry)

    @property
    def native_value(self) -> int:
        """Return the native value of the sensor."""
        return len(self.coordinator.delivered)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the extra state attributes."""
        return {"parcels": self.coordinator.delivered}


class NovaPostOutgoingParcelsSensor(
    CoordinatorEntity[NovaPostAccountCoordinator], SensorEntity
):
    """Summary sensor: count of active outgoing parcels of an account."""

    _attr_has_entity_name = True
    _attr_translation_key = "outgoing_parcels"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_attribution = ATTRIBUTION
    _unrecorded_attributes = frozenset({"parcels"})

    def __init__(
        self, coordinator: NovaPostAccountCoordinator, entry: ConfigEntry
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_outgoing_parcels"
        self._attr_device_info = build_device_info(entry)

    @property
    def native_value(self) -> int:
        """Return the native value of the sensor."""
        return len(self.coordinator.outgoing or [])

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the extra state attributes."""
        return {"parcels": self.coordinator.outgoing or []}


class NovaPostOutgoingDeliveredSensor(
    CoordinatorEntity[NovaPostAccountCoordinator], SensorEntity
):
    """Summary sensor: count of delivered outgoing parcels of an account."""

    _attr_has_entity_name = True
    _attr_translation_key = "outgoing_delivered_parcels"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_attribution = ATTRIBUTION
    _unrecorded_attributes = frozenset({"parcels"})

    def __init__(
        self, coordinator: NovaPostAccountCoordinator, entry: ConfigEntry
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_outgoing_delivered_parcels"
        self._attr_device_info = build_device_info(entry)

    @property
    def native_value(self) -> int:
        """Return the native value of the sensor."""
        return len(self.coordinator.delivered_outgoing or [])

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the extra state attributes."""
        return {"parcels": self.coordinator.delivered_outgoing or []}


class NovaPostLastUpdateSensor(CoordinatorEntity[NovaPostCoordinator], SensorEntity):
    """Diagnostic sensor reporting when Nova Post was last polled successfully."""

    _attr_has_entity_name = True
    _attr_translation_key = "last_update"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_attribution = ATTRIBUTION

    def __init__(self, coordinator: NovaPostCoordinator, entry: ConfigEntry) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_last_update"
        self._attr_device_info = build_device_info(entry)

    @property
    def native_value(self) -> datetime | None:
        """Return the native value of the sensor."""
        return self.coordinator.last_success_time


class NovaPostApiKeyExpiresSensor(SensorEntity):
    """Diagnostic sensor: the day the account's API key expires.

    The date is the one the user entered (no Nova Post answer carries it), so
    it does not follow the coordinator: it stays available while polls fail,
    which is when it matters most. A changed date reloads the entry.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "api_key_expires"
    _attr_device_class = SensorDeviceClass.DATE
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry, expires: date) -> None:
        """Initialize the sensor."""
        self._attr_unique_id = f"{entry.entry_id}_api_key_expires"
        self._attr_device_info = build_device_info(entry)
        self._attr_native_value = expires
