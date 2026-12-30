"""Tests for Nova Post setup and unload."""

from unittest.mock import AsyncMock, patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import device_registry as dr, entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nova_post.account.coordinator import NovaPostAccountCoordinator
from custom_components.nova_post.const import CONF_PARCELS, CONF_TRACKING_CODE, DOMAIN
from custom_components.nova_post.tracking.client import NovaPostApiError
from tests.account.payloads import IN_A, OUT_A, item, row
from tests.sessions import (
    AUTH,
    INCOMING,
    account_entry,
    account_session,
    setup_account,
    ukraine_page,
    use_session,
)

from .payloads import ACTIVE_CODE, in_transit_sample as _sample

OTHER_CODE = "20450000000008"


async def test_setup_and_unload(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        options={CONF_PARCELS: [{CONF_TRACKING_CODE: ACTIVE_CODE}]},
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.nova_post.tracking.client.NovaPostApiClient.async_get_parcel",
        new=AsyncMock(return_value=_sample()),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED

    # The active parcel produced a per-parcel sensor and the summary sensor.
    incoming = hass.states.get("sensor.nova_post_incoming_parcels")
    assert incoming is not None
    assert incoming.state == "1"

    # Services registered on setup...
    assert hass.services.has_service(DOMAIN, "track_parcel")

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED

    # ...and removed on unload (single-instance integration).
    assert not hass.services.has_service(DOMAIN, "track_parcel")


async def test_setup_retries_when_first_refresh_fails(hass):
    """When the first data fetch fails, setup retries from the entry itself.

    The first refresh runs in __init__.py before platforms are forwarded, so a
    failure raises ConfigEntryNotReady from the entry setup (SETUP_RETRY) rather
    than — too late — from a forwarded platform.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        options={CONF_PARCELS: [{CONF_TRACKING_CODE: ACTIVE_CODE}]},
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.nova_post.tracking.client.NovaPostApiClient.async_get_parcel",
        new=AsyncMock(side_effect=NovaPostApiError("Nova Post unreachable")),
    ):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_per_parcel_sensor_spawn_and_remove(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        options={CONF_PARCELS: [{CONF_TRACKING_CODE: ACTIVE_CODE}]},
    )
    entry.add_to_hass(hass)

    mock = AsyncMock(return_value=_sample())
    with patch(
        "custom_components.nova_post.tracking.client.NovaPostApiClient.async_get_parcel",
        new=mock,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        registry = er.async_get(hass)
        assert registry.async_get_entity_id(
            "sensor", DOMAIN, f"{entry.entry_id}_{ACTIVE_CODE}"
        )

        # The next poll returns a different tracking code: the summary sensor
        # spawns a new per-parcel sensor and removes the stale one.
        mock.return_value = _sample(OTHER_CODE)
        await entry.runtime_data.coordinator.async_request_refresh()
        await hass.async_block_till_done()

        assert registry.async_get_entity_id(
            "sensor", DOMAIN, f"{entry.entry_id}_{OTHER_CODE}"
        )
        assert (
            registry.async_get_entity_id(
                "sensor", DOMAIN, f"{entry.entry_id}_{ACTIVE_CODE}"
            )
            is None
        )


async def test_options_update_applies_live_without_reload(hass):
    """Adding a parcel via options refreshes the coordinator immediately."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        options={CONF_PARCELS: [{CONF_TRACKING_CODE: ACTIVE_CODE}]},
    )
    entry.add_to_hass(hass)

    mock = AsyncMock(return_value=_sample())
    with patch(
        "custom_components.nova_post.tracking.client.NovaPostApiClient.async_get_parcel",
        new=mock,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        mock.side_effect = lambda code: _sample(code)
        hass.config_entries.async_update_entry(
            entry,
            options={
                **entry.options,
                CONF_PARCELS: [
                    {CONF_TRACKING_CODE: ACTIVE_CODE},
                    {CONF_TRACKING_CODE: OTHER_CODE},
                ],
            },
        )
        await hass.async_block_till_done()

    incoming = hass.states.get("sensor.nova_post_incoming_parcels")
    assert incoming.state == "2"


# ---------------------------------------------------------------------------
# Account entries next to the hub
# ---------------------------------------------------------------------------


async def _setup_hub(hass) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        options={CONF_PARCELS: [{CONF_TRACKING_CODE: ACTIVE_CODE}]},
    )
    entry.add_to_hass(hass)
    with patch(
        "custom_components.nova_post.tracking.client.NovaPostApiClient.async_get_parcel",
        new=AsyncMock(return_value=_sample()),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def test_hub_entry_is_unchanged_after_the_upgrade(hass):
    """An existing hub keeps its unique id, entities, services and device."""
    entry = await _setup_hub(hass)
    assert entry.unique_id == DOMAIN
    registry = er.async_get(hass)
    unique_ids = {
        e.unique_id for e in er.async_entries_for_config_entry(registry, entry.entry_id)
    }
    assert f"{entry.entry_id}_incoming_parcels" in unique_ids
    assert f"{entry.entry_id}_{ACTIVE_CODE}" in unique_ids
    assert not any("outgoing" in uid for uid in unique_ids)
    for service in ("track_parcel", "untrack_parcel", "update_contents"):
        assert hass.services.has_service(DOMAIN, service)
    device = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)[0]
    assert device.name == "Nova Post"


async def test_two_accounts_and_the_hub_side_by_side(hass):
    hub = await _setup_hub(hass)
    first = await setup_account(
        hass,
        account_session(
            incoming=[row(IN_A)], outgoing=[row(OUT_A)], tracking={IN_A: item(IN_A)}
        ),
    )
    second = await setup_account(
        hass,
        account_session(),
        account_entry(
            key="SENTINEL-KEY-2-abcdef0123456789abcdef",
            counterparty_ref="cp-2",
            client_id="cl-2",
        ),
    )
    for entry in (hub, first, second):
        assert entry.state is ConfigEntryState.LOADED
    assert isinstance(first.runtime_data.coordinator, NovaPostAccountCoordinator)

    registry = er.async_get(hass)
    first_ids = {
        e.unique_id for e in er.async_entries_for_config_entry(registry, first.entry_id)
    }
    assert f"{first.entry_id}_outgoing_parcels" in first_ids
    assert f"{first.entry_id}_outgoing_delivered_parcels" in first_ids
    # Per-parcel sensors are for active incoming parcels only.
    assert f"{first.entry_id}_{IN_A}" in first_ids
    assert f"{first.entry_id}_{OUT_A}" not in first_ids
    device = dr.async_entries_for_config_entry(dr.async_get(hass), first.entry_id)[0]
    assert device.name == "Nova Post account"

    outgoing = next(
        hass.states.get(e.entity_id)
        for e in er.async_entries_for_config_entry(registry, first.entry_id)
        if e.unique_id == f"{first.entry_id}_outgoing_parcels"
    )
    assert outgoing.state == "1"
    assert outgoing.attributes["parcels"][0]["barcode"] == OUT_A

    # Unloading an account keeps every service the others still need.
    assert await hass.config_entries.async_unload(second.entry_id)
    assert hass.services.has_service(DOMAIN, "track_parcel")
    # Unloading the hub takes its own services, not the shared one.
    assert await hass.config_entries.async_unload(hub.entry_id)
    assert not hass.services.has_service(DOMAIN, "track_parcel")
    assert not hass.services.has_service(DOMAIN, "untrack_parcel")
    assert hass.services.has_service(DOMAIN, "update_contents")
    assert await hass.config_entries.async_unload(first.entry_id)
    assert not hass.services.has_service(DOMAIN, "update_contents")


async def test_an_account_alone_offers_only_update_contents(hass):
    await setup_account(hass, account_session())
    assert hass.services.has_service(DOMAIN, "update_contents")
    assert not hass.services.has_service(DOMAIN, "track_parcel")


async def test_a_refused_key_at_setup_starts_reauth(hass):
    session = account_session()
    session.set(AUTH, (422, {"errors": {"errorMessage": "API key expired"}}))
    session.set(INCOMING, ukraine_page([]))
    entry = account_entry()
    entry.add_to_hass(hass)
    with use_session(session):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert any(flow["context"]["source"] == "reauth" for flow in flows)


async def test_an_outage_at_setup_retries(hass):
    session = account_session()
    session.set(INCOMING, (503, None))
    entry = account_entry()
    entry.add_to_hass(hass)
    with use_session(session):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
