"""Tests for Nova Post device triggers."""

from homeassistant.core import callback

from custom_components.nova_post.const import DOMAIN
from custom_components.nova_post.device_trigger import (
    TRIGGER_EVENTS,
    async_attach_trigger,
    async_get_triggers,
)


async def test_get_triggers_returns_every_type(hass):
    triggers = await async_get_triggers(hass, "device123")
    types = {t["type"] for t in triggers}
    assert types == {
        "parcel_registered",
        "parcel_status_changed",
        "parcel_delivered",
        "parcel_delivery_time_changed",
        "outgoing_parcel_status_changed",
        "outgoing_parcel_delivered",
    }
    for trigger in triggers:
        assert trigger["domain"] == DOMAIN
        assert trigger["device_id"] == "device123"


def test_trigger_events_map_to_domain_prefix():
    assert TRIGGER_EVENTS["parcel_registered"] == f"{DOMAIN}_parcel_registered"


async def test_the_outgoing_pair_attaches_with_its_device_filter(hass):
    """An outgoing trigger listens for its own event of its own device only."""
    calls = []

    @callback
    def action(run_variables, context=None):
        calls.append(run_variables["trigger"]["event"].data)

    for trigger_type in ("outgoing_parcel_status_changed", "outgoing_parcel_delivered"):
        unsub = await async_attach_trigger(
            hass,
            {
                "platform": "device",
                "domain": DOMAIN,
                "device_id": "dev-1",
                "type": trigger_type,
            },
            action,
            {"trigger_data": {}, "variables": {}},
        )
        hass.bus.async_fire(TRIGGER_EVENTS[trigger_type], {"device_id": "dev-2"})
        hass.bus.async_fire(
            TRIGGER_EVENTS[trigger_type], {"device_id": "dev-1", "n": 1}
        )
        await hass.async_block_till_done()
        unsub()
    assert calls == [{"device_id": "dev-1", "n": 1}] * 2
