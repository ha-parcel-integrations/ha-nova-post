"""Services for Nova Post: the tracking hub's codes and the contents text.

`nova_post.track_parcel` / `nova_post.untrack_parcel` add or remove a code on
the keyless tracking hub without opening the integration options — so a
Lovelace button can start tracking a parcel straight from a dashboard. They
exist while the hub is loaded. `nova_post.update_contents` sets or clears the
text describing what is in a parcel, tracked or not, on the hub or the
account(s) that list the code.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
import voluptuous as vol

from .config_flow import normalize_tracking_code, valid_tracking_code
from .const import (
    CONF_CONFIG_ENTRY_ID,
    CONF_CONTENTS,
    CONF_PARCELS,
    CONF_TRACKING_CODE,
    DOMAIN,
)
from .contents import ContentsStore, normalize_code

SERVICE_TRACK_PARCEL = "track_parcel"
SERVICE_UNTRACK_PARCEL = "untrack_parcel"
SERVICE_UPDATE_CONTENTS = "update_contents"

_TRACK_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_TRACKING_CODE): cv.string,
        vol.Optional(CONF_CONTENTS): cv.string,
    }
)
_UNTRACK_SCHEMA = vol.Schema({vol.Required(CONF_TRACKING_CODE): cv.string})
_UPDATE_CONTENTS_SCHEMA = _TRACK_SCHEMA.extend(
    {vol.Optional(CONF_CONFIG_ENTRY_ID): cv.string}
)


def _is_hub(entry: ConfigEntry) -> bool:
    """Whether an entry is the keyless tracking hub rather than an account."""
    return CONF_API_KEY not in entry.data


def _resolve_entry(hass: HomeAssistant) -> ConfigEntry:
    """Return the tracking hub, never an account, or raise when it is not set up."""
    for entry in hass.config_entries.async_entries(DOMAIN):
        if _is_hub(entry):
            return entry
    raise ServiceValidationError("Nova Post is not set up")


def _contents_key(entry: ConfigEntry, raw_code: str) -> str:
    """Return the key a code's contents are stored under for this entry.

    The hub keys its codes as the user types them, normalised like every
    tracking code it is given. An account keys them as Nova Post lists them,
    so the key is that listed number when the input names it (ignoring
    spaces, dashes and case), else the input as the contents store keys it.
    """
    if _is_hub(entry):
        return normalize_tracking_code(raw_code)
    wanted = normalize_tracking_code(raw_code)
    for code in sorted(entry.runtime_data.coordinator.known_codes):
        if normalize_tracking_code(code) == wanted:
            return code
    return normalize_code(raw_code)


def _loaded_coordinator(entry):
    """Return the coordinator of a set-up entry, or raise when it is not loaded."""
    if entry.state is not ConfigEntryState.LOADED:
        raise ServiceValidationError("Nova Post is not loaded")
    return entry.runtime_data.coordinator


def _contents_store(entry) -> ContentsStore | None:
    """Return the entry's contents store, or ``None`` when it is not loaded."""
    if entry.state is not ConfigEntryState.LOADED:
        return None
    return entry.runtime_data.coordinator.contents_store


def async_setup_services(hass: HomeAssistant, *, hub: bool = True) -> None:
    """Register the Nova Post services (idempotent).

    ``update_contents`` serves every entry; ``track_parcel`` and
    ``untrack_parcel`` belong to the tracking hub, so an account entry passes
    ``hub=False``.
    """

    async def _track(call: ServiceCall) -> None:
        tracking_code = normalize_tracking_code(call.data[CONF_TRACKING_CODE])
        if not valid_tracking_code(tracking_code):
            raise ServiceValidationError(
                f"'{tracking_code}' is not a valid Nova Post tracking code"
            )
        entry = _resolve_entry(hass)

        has_contents = CONF_CONTENTS in call.data
        coordinator = _loaded_coordinator(entry) if has_contents else None

        parcels = [dict(p) for p in entry.options.get(CONF_PARCELS, [])]
        if any(p[CONF_TRACKING_CODE] == tracking_code for p in parcels):
            # Already tracked: only a changed contents value does anything, and
            # it re-overlays the stored text rather than fetching again.
            if coordinator is not None and coordinator.contents_store.async_set(
                tracking_code, call.data[CONF_CONTENTS]
            ):
                coordinator.async_reapply_contents()
            return
        if coordinator is not None:
            # Stored before the options write, whose listener refreshes.
            coordinator.contents_store.async_set(
                tracking_code, call.data[CONF_CONTENTS]
            )
        parcels.append({CONF_TRACKING_CODE: tracking_code})
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, CONF_PARCELS: parcels}
        )

    async def _untrack(call: ServiceCall) -> None:
        tracking_code = normalize_tracking_code(call.data[CONF_TRACKING_CODE])
        entry = _resolve_entry(hass)
        if (store := _contents_store(entry)) is None:
            # The text would otherwise survive on disk and return on re-tracking.
            store = ContentsStore(hass, entry.entry_id)
            await store.async_load()
        store.async_set(tracking_code, None)
        current = entry.options.get(CONF_PARCELS, [])
        kept = [p for p in current if p[CONF_TRACKING_CODE] != tracking_code]
        if len(kept) != len(current):
            hass.config_entries.async_update_entry(
                entry, options={**entry.options, CONF_PARCELS: kept}
            )

    async def _update_contents(call: ServiceCall) -> None:
        raw_code = call.data[CONF_TRACKING_CODE]
        tracking_code = normalize_tracking_code(raw_code)
        if not valid_tracking_code(tracking_code):
            raise ServiceValidationError(
                f"'{tracking_code}' is not a valid Nova Post tracking code"
            )
        loaded = [
            entry
            for entry in hass.config_entries.async_entries(DOMAIN)
            if entry.state is ConfigEntryState.LOADED
        ]
        if not loaded:
            raise ServiceValidationError("Nova Post is not loaded")
        keys = {entry.entry_id: _contents_key(entry, raw_code) for entry in loaded}
        if entry_id := call.data.get(CONF_CONFIG_ENTRY_ID):
            targets = [entry for entry in loaded if entry.entry_id == entry_id]
            if not targets:
                raise ServiceValidationError(
                    f"'{entry_id}' is not a loaded Nova Post entry"
                )
        elif len(loaded) == 1:
            targets = loaded
        else:
            # A code can sit in two entries, so every entry that lists it gets
            # the value; guessing an entry would write to the wrong one.
            targets = [
                entry
                for entry in loaded
                if keys[entry.entry_id] in entry.runtime_data.coordinator.known_codes
            ]
            if not targets:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="update_contents_entry_required",
                )
        for entry in targets:
            coordinator = entry.runtime_data.coordinator
            if coordinator.contents_store.async_set(
                keys[entry.entry_id], call.data.get(CONF_CONTENTS)
            ):
                coordinator.async_reapply_contents()

    services = [(SERVICE_UPDATE_CONTENTS, _update_contents, _UPDATE_CONTENTS_SCHEMA)]
    if hub:
        services += [
            (SERVICE_TRACK_PARCEL, _track, _TRACK_SCHEMA),
            (SERVICE_UNTRACK_PARCEL, _untrack, _UNTRACK_SCHEMA),
        ]
    for service, handler, schema in services:
        if not hass.services.has_service(DOMAIN, service):
            hass.services.async_register(DOMAIN, service, handler, schema=schema)


def async_unload_services(hass: HomeAssistant, unloading_entry: ConfigEntry) -> None:
    """Remove the services no remaining loaded entry needs.

    ``unloading_entry`` is excluded: HA still lists it, as loaded, while its
    own ``async_unload_entry`` runs. The hub services go with the hub;
    ``update_contents`` stays while any other entry is loaded, so unloading
    one entry never takes a service from another.
    """
    others = [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.entry_id != unloading_entry.entry_id
        and entry.state is ConfigEntryState.LOADED
    ]
    services = []
    if not any(_is_hub(entry) for entry in others):
        services += [SERVICE_TRACK_PARCEL, SERVICE_UNTRACK_PARCEL]
    if not others:
        services.append(SERVICE_UPDATE_CONTENTS)
    for service in services:
        if hass.services.has_service(DOMAIN, service):
            hass.services.async_remove(DOMAIN, service)
