"""The device every entity of this integration belongs to.

One place, because sensors, the button and the calendar must all land on the
*same* device entry — and because the device is named per entry type here: the
hub, and any number of accounts.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY
from homeassistant.helpers.device_registry import DeviceEntryType
from homeassistant.helpers.entity import DeviceInfo

from .const import ACCOUNT_TITLE, DOMAIN

# Nova Poshta's own site — a general "learn more" link, distinct from the
# canonical per-parcel ``url`` field, which both entry types build from the
# tracking number (``TRACKING_URL_TEMPLATE``).
CONFIGURATION_URL = "https://novaposhta.ua"

ATTRIBUTION = "Data provided by Nova Post"


def build_device_info(entry: ConfigEntry) -> DeviceInfo:
    """Return the DeviceInfo shared by every entity of this entry.

    An account is left out of its device name: every Home Assistant user can
    read it in friendly names and entity ids, not just admins.
    """
    return DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        name=ACCOUNT_TITLE if CONF_API_KEY in entry.data else "Nova Post",
        manufacturer="Nova Post",
        entry_type=DeviceEntryType.SERVICE,
        configuration_url=CONFIGURATION_URL,
    )
