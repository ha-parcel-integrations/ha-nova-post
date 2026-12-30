"""Tests for the Nova Post services (track_parcel / untrack_parcel)."""

from unittest.mock import AsyncMock, patch

from homeassistant.exceptions import ServiceValidationError
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nova_post.const import CONF_PARCELS, CONF_TRACKING_CODE, DOMAIN
from tests.account.payloads import IN_A, IN_B, OUT_A, row
from tests.sessions import account_entry, account_session, setup_account

from .payloads import ACTIVE_CODE, in_transit_sample

_SAMPLE = in_transit_sample()
CODE = "20450000000001"


async def _setup(hass, parcels: list[dict] | None = None) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        options={CONF_PARCELS: parcels or []},
    )
    entry.add_to_hass(hass)
    with patch(
        "custom_components.nova_post.tracking.client.NovaPostApiClient.async_get_parcel",
        new=AsyncMock(return_value=_SAMPLE),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def test_track_parcel_adds_to_options(hass):
    entry = await _setup(hass)
    with patch(
        "custom_components.nova_post.tracking.client.NovaPostApiClient.async_get_parcel",
        new=AsyncMock(return_value=_SAMPLE),
    ):
        await hass.services.async_call(
            DOMAIN,
            "track_parcel",
            {CONF_TRACKING_CODE: CODE},
            blocking=True,
        )
        await hass.async_block_till_done()

    parcels = entry.options[CONF_PARCELS]
    assert parcels == [{CONF_TRACKING_CODE: CODE}]


async def test_track_parcel_normalizes_code(hass):
    entry = await _setup(hass)
    with patch(
        "custom_components.nova_post.tracking.client.NovaPostApiClient.async_get_parcel",
        new=AsyncMock(return_value=_SAMPLE),
    ):
        await hass.services.async_call(
            DOMAIN,
            "track_parcel",
            {CONF_TRACKING_CODE: "2045 0000-000001"},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert entry.options[CONF_PARCELS] == [{CONF_TRACKING_CODE: CODE}]


async def test_track_parcel_rejects_blank_code(hass):
    await _setup(hass)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "track_parcel", {CONF_TRACKING_CODE: "---"}, blocking=True
        )


async def test_track_parcel_duplicate_is_noop(hass):
    entry = await _setup(hass)
    with patch(
        "custom_components.nova_post.tracking.client.NovaPostApiClient.async_get_parcel",
        new=AsyncMock(return_value=_SAMPLE),
    ):
        for _ in range(2):
            await hass.services.async_call(
                DOMAIN,
                "track_parcel",
                {CONF_TRACKING_CODE: CODE},
                blocking=True,
            )
            await hass.async_block_till_done()

    assert len(entry.options[CONF_PARCELS]) == 1


async def test_untrack_parcel_removes_from_options(hass):
    entry = await _setup(hass, parcels=[{CONF_TRACKING_CODE: CODE}])
    with patch(
        "custom_components.nova_post.tracking.client.NovaPostApiClient.async_get_parcel",
        new=AsyncMock(return_value=_SAMPLE),
    ):
        await hass.services.async_call(
            DOMAIN,
            "untrack_parcel",
            {CONF_TRACKING_CODE: CODE},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert entry.options[CONF_PARCELS] == []


async def test_untrack_unknown_code_is_noop(hass):
    entry = await _setup(hass, parcels=[{CONF_TRACKING_CODE: CODE}])
    with patch(
        "custom_components.nova_post.tracking.client.NovaPostApiClient.async_get_parcel",
        new=AsyncMock(return_value=_SAMPLE),
    ):
        await hass.services.async_call(
            DOMAIN,
            "untrack_parcel",
            {CONF_TRACKING_CODE: "20450000000009"},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert len(entry.options[CONF_PARCELS]) == 1


# ---------------------------------------------------------------------------
# A hub and accounts side by side
# ---------------------------------------------------------------------------

HUB_CLIENT = "custom_components.nova_post.tracking.client.NovaPostApiClient"


async def _setup_hub(hass, codes=(ACTIVE_CODE,)) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        options={CONF_PARCELS: [{CONF_TRACKING_CODE: code} for code in codes]},
    )
    entry.add_to_hass(hass)
    with patch(
        f"{HUB_CLIENT}.async_get_parcel",
        new=AsyncMock(side_effect=lambda code: in_transit_sample(code)),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def _update(hass, **data) -> None:
    await hass.services.async_call(DOMAIN, "update_contents", data, blocking=True)


def _all(entry) -> dict[str, dict]:
    coordinator = entry.runtime_data.coordinator
    lists = [coordinator.data, coordinator.delivered]
    lists += [
        getattr(coordinator, "outgoing", []),
        getattr(coordinator, "delivered_outgoing", []),
    ]
    return {p["barcode"]: p for parcels in lists for p in parcels}


async def _two_accounts_and_hub(hass):
    hub = await _setup_hub(hass)
    first = await setup_account(
        hass, account_session(incoming=[row(IN_A)], outgoing=[row(OUT_A)])
    )
    second = await setup_account(
        hass,
        account_session(incoming=[row(IN_A), row(IN_B)]),
        account_entry(counterparty_ref="cp-2", client_id="cl-2"),
    )
    return hub, first, second


async def test_update_contents_reaches_every_entry_that_lists_the_code(hass):
    hub, first, second = await _two_accounts_and_hub(hass)
    await _update(hass, tracking_code=IN_A.lower(), contents="Lamp")
    assert _all(first)[IN_A]["contents"] == "Lamp"
    assert _all(second)[IN_A]["contents"] == "Lamp"

    await _update(hass, tracking_code=OUT_A, contents="Gift")
    assert _all(first)[OUT_A]["contents"] == "Gift"

    await _update(hass, tracking_code=ACTIVE_CODE, contents="Shoes")
    assert _all(hub)[ACTIVE_CODE]["contents"] == "Shoes"


async def test_update_contents_needs_an_entry_for_an_unknown_code(hass):
    _, first, _ = await _two_accounts_and_hub(hass)
    with pytest.raises(ServiceValidationError) as err:
        await _update(hass, tracking_code="20450000000555", contents="x")
    assert err.value.translation_key == "update_contents_entry_required"

    await _update(
        hass,
        tracking_code="20450000000555",
        contents="x",
        config_entry_id=first.entry_id,
    )
    assert first.runtime_data.coordinator.contents_store.get("20450000000555") == "x"


async def test_update_contents_rejects_an_unknown_entry(hass):
    await _two_accounts_and_hub(hass)
    with pytest.raises(ServiceValidationError):
        await _update(hass, tracking_code=IN_A, contents="x", config_entry_id="nope")


async def test_track_parcel_always_goes_to_the_hub(hass):
    hub, first, _ = await _two_accounts_and_hub(hass)
    with patch(
        f"{HUB_CLIENT}.async_get_parcel",
        new=AsyncMock(side_effect=lambda code: in_transit_sample(code)),
    ):
        await hass.services.async_call(
            DOMAIN, "track_parcel", {"tracking_code": "20450000000777"}, blocking=True
        )
        await hass.async_block_till_done()
    codes = [p[CONF_TRACKING_CODE] for p in hub.options[CONF_PARCELS]]
    assert "20450000000777" in codes
    assert CONF_PARCELS not in first.options


async def test_update_contents_uses_the_number_as_the_account_lists_it(hass):
    """An account number with a dash is matched and stored as listed."""
    await _setup_hub(hass)
    account = await setup_account(hass, account_session(incoming=[row("NP-123")]))
    await _update(hass, tracking_code="np 123", contents="Lamp")
    assert _all(account)["NP-123"]["contents"] == "Lamp"
    assert account.runtime_data.coordinator.contents_store.get("NP-123") == "Lamp"

    # An explicit target for a code the account does not list yet.
    await _update(
        hass, tracking_code="xy-9", contents="Soon", config_entry_id=account.entry_id
    )
    assert account.runtime_data.coordinator.contents_store.get("XY-9") == "Soon"


async def test_update_contents_on_the_hub_keeps_its_normalisation(hass):
    hub = await _setup_hub(hass)
    await setup_account(hass, account_session())
    await _update(
        hass, tracking_code=f"{ACTIVE_CODE[:4]} {ACTIVE_CODE[4:]}", contents="x"
    )
    assert hub.runtime_data.coordinator.contents_store.get(ACTIVE_CODE) == "x"
