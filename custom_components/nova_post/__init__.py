"""Nova Post parcel tracker custom component for Home Assistant."""

from __future__ import annotations

from dataclasses import dataclass
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .account.client import NovaPostAccountApiClient
from .account.coordinator import NovaPostAccountCoordinator
from .const import PLATFORMS
from .contents import ContentsStore
from .services import async_setup_services, async_unload_services
from .tracking.client import NovaPostApiClient
from .tracking.coordinator import NovaPostCoordinator

_LOGGER = logging.getLogger(__name__)


@dataclass
class NovaPostData:
    """Runtime data attached to a Nova Post config entry."""

    client: NovaPostApiClient | NovaPostAccountApiClient
    coordinator: NovaPostCoordinator | NovaPostAccountCoordinator


type NovaPostConfigEntry = ConfigEntry[NovaPostData]


async def async_setup_entry(hass: HomeAssistant, entry: NovaPostConfigEntry) -> bool:
    """Set up the tracking hub or an account from a config entry.

    An account entry is told apart by the API key in its data. Both use the
    HA-managed session: the hub has no auth at all, and an account's key and
    JWT travel with each request, not in a cookie jar.
    """
    session = async_get_clientsession(hass)
    is_account = CONF_API_KEY in entry.data
    client: NovaPostApiClient | NovaPostAccountApiClient
    coordinator: NovaPostCoordinator
    if is_account:
        account_client = NovaPostAccountApiClient(session, entry.data[CONF_API_KEY])
        client = account_client
        coordinator = NovaPostAccountCoordinator(hass, account_client, entry)
    else:
        hub_client = NovaPostApiClient(session)
        client = hub_client
        coordinator = NovaPostCoordinator(hass, hub_client, entry)

    await coordinator.contents_store.async_load()

    # Fetch initial data here, before forwarding to platforms. Raising
    # ConfigEntryNotReady from a forwarded platform is too late for HA to catch
    # cleanly (it logs a warning and half-sets-up the entry); doing the first
    # refresh here lets a transient failure fail the whole entry so HA retries
    # it with backoff, and a refused API key raise ConfigEntryAuthFailed so HA
    # starts the reauth flow.
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = NovaPostData(client=client, coordinator=coordinator)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    if not is_account:
        # Apply option changes (added/removed parcels, history) live via a
        # coordinator refresh — no reload — so per-parcel sensors appear and
        # disappear immediately. The update listener does NOT reload, so it
        # does not trip the config-entry-listener deprecation. This is also the
        # resume path after polling fully suspended: adding a parcel back
        # triggers this refresh, which recomputes the tier and re-arms
        # scheduling. An account entry has no listener: its options flow
        # reloads it once the new options are saved.
        entry.async_on_unload(entry.add_update_listener(_async_options_updated))

    async_setup_services(hass, hub=not is_account)

    return True


async def _async_options_updated(
    hass: HomeAssistant, entry: NovaPostConfigEntry
) -> None:
    """Apply changed options by refreshing the coordinator."""
    await entry.runtime_data.coordinator.async_request_refresh()


async def async_unload_entry(hass: HomeAssistant, entry: NovaPostConfigEntry) -> bool:
    """Unload a Nova Post config entry."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    async_unload_services(hass, entry)
    return True


async def async_remove_entry(hass: HomeAssistant, entry: NovaPostConfigEntry) -> None:
    """Delete the contents the user set for the removed entry."""
    await ContentsStore(hass, entry.entry_id).async_remove()
