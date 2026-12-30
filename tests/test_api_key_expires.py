"""The API key's expiry date: entered by the user, shown by a diagnostic sensor."""

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_API_KEY, STATE_UNAVAILABLE, EntityCategory
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nova_post.const import (
    CONF_API_KEY_EXPIRES,
    CONF_DELIVERED_FILTER_AMOUNT,
    CONF_DELIVERED_FILTER_TYPE,
    CONF_INCLUDE_HISTORY,
    CONF_PARCELS,
    DOMAIN,
    REGION_UKRAINE,
)
from custom_components.nova_post.diagnostics import async_get_config_entry_diagnostics
from custom_components.nova_post.shared import parse_api_key_expires
from tests.sessions import (
    ACCOUNT_KEY,
    AUTH,
    INCOMING,
    account_entry,
    account_session,
    jwt_answer,
    setup_account,
    use_session,
)
from tests.test_config_flow import NEW_KEY, _key_form

EXPIRES = "2027-12-30"


def _sensor_id(hass, entry) -> str | None:
    return er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_api_key_expires"
    )


def _suggested(result) -> dict:
    """The suggested value of every field of a shown form."""
    return {
        str(key): (key.description or {}).get("suggested_value")
        for key in result["data_schema"].schema
    }


async def _create(hass, session, user_input: dict):
    with use_session(session):
        result = await _key_form(hass, REGION_UKRAINE)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input
        )
        await hass.async_block_till_done()
    return result


def test_a_stored_value_is_read_only_when_it_is_a_date():
    assert str(parse_api_key_expires(" 2027-12-30 ")) == "2027-12-30"
    for value in (None, "", "next year", "2027-13-40", 20271230, ["2027-12-30"]):
        assert parse_api_key_expires(value) is None


async def test_an_entered_date_gives_a_diagnostic_sensor(hass):
    session = account_session()
    result = await _create(
        hass, session, {CONF_API_KEY: ACCOUNT_KEY, CONF_API_KEY_EXPIRES: EXPIRES}
    )
    assert result["type"] == "create_entry"
    assert result["options"][CONF_API_KEY_EXPIRES] == EXPIRES
    entry = result["result"]
    entity_id = _sensor_id(hass, entry)
    assert entity_id is not None
    assert hass.states.get(entity_id).state == EXPIRES
    assert hass.states.get(entity_id).attributes["device_class"] == "date"
    registry_entry = er.async_get(hass).async_get(entity_id)
    assert registry_entry.entity_category is EntityCategory.DIAGNOSTIC

    # Diagnostics show the date (it is not personal), never the key.
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["entry_options"][CONF_API_KEY_EXPIRES] == EXPIRES
    assert ACCOUNT_KEY not in str(diagnostics)


async def test_no_date_no_sensor(hass):
    session = account_session()
    result = await _create(hass, session, {CONF_API_KEY: ACCOUNT_KEY})
    assert result["type"] == "create_entry"
    assert CONF_API_KEY_EXPIRES not in result["options"]
    assert _sensor_id(hass, result["result"]) is None


async def test_the_key_form_suggests_nothing_at_first(hass):
    with use_session(account_session()):
        result = await _key_form(hass, REGION_UKRAINE)
    assert _suggested(result) == {CONF_API_KEY: None, CONF_API_KEY_EXPIRES: None}


async def test_an_error_shows_the_entered_date_again_but_never_the_key(hass):
    session = account_session()
    session.set(AUTH, (401, None))
    result = await _create(
        hass, session, {CONF_API_KEY: ACCOUNT_KEY, CONF_API_KEY_EXPIRES: EXPIRES}
    )
    assert result["type"] == "form"
    assert result["errors"] == {"base": "invalid_auth"}
    assert _suggested(result) == {CONF_API_KEY: None, CONF_API_KEY_EXPIRES: EXPIRES}


async def test_a_malformed_stored_date_gives_no_sensor_and_no_crash(hass):
    entry = account_entry(**{CONF_API_KEY_EXPIRES: "soon"})
    await setup_account(hass, account_session(), entry)
    assert entry.state is ConfigEntryState.LOADED
    assert _sensor_id(hass, entry) is None


async def test_the_sensor_stays_available_when_polls_fail(hass):
    session = account_session()
    entry = await setup_account(
        hass, session, account_entry(**{CONF_API_KEY_EXPIRES: EXPIRES})
    )
    session.set(INCOMING, (500, None))
    coordinator = entry.runtime_data.coordinator
    with use_session(session):
        await coordinator.async_refresh()
        await hass.async_block_till_done()
    assert coordinator.last_update_success is False
    state = hass.states.get(_sensor_id(hass, entry))
    assert state.state == EXPIRES
    assert state.state != STATE_UNAVAILABLE


async def _settings(hass, entry, session, user_input: dict):
    with use_session(session):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        assert result["step_id"] == "settings"
        form = result
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_DELIVERED_FILTER_TYPE: "parcels",
                CONF_DELIVERED_FILTER_AMOUNT: 100,
                CONF_INCLUDE_HISTORY: False,
                **user_input,
            },
        )
        await hass.async_block_till_done()
    assert result["type"] == "create_entry"
    return form


async def test_the_account_settings_set_change_and_clear_the_date(hass):
    session = account_session()
    entry = await setup_account(hass, session)
    assert _sensor_id(hass, entry) is None

    # Set: after the reload the sensor exists.
    form = await _settings(hass, entry, session, {CONF_API_KEY_EXPIRES: EXPIRES})
    assert _suggested(form)[CONF_API_KEY_EXPIRES] is None
    assert entry.options[CONF_API_KEY_EXPIRES] == EXPIRES
    entity_id = _sensor_id(hass, entry)
    assert hass.states.get(entity_id).state == EXPIRES

    # Change: the form suggests the stored date.
    form = await _settings(hass, entry, session, {CONF_API_KEY_EXPIRES: "2028-01-15"})
    assert _suggested(form)[CONF_API_KEY_EXPIRES] == EXPIRES
    assert hass.states.get(entity_id).state == "2028-01-15"

    # Clear: the option goes, and the setup sweep removes the sensor.
    await _settings(hass, entry, session, {})
    assert CONF_API_KEY_EXPIRES not in entry.options
    assert _sensor_id(hass, entry) is None
    assert entry.options[CONF_DELIVERED_FILTER_AMOUNT] == 100


async def test_the_hub_has_neither_the_field_nor_the_sensor(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        options={CONF_PARCELS: [], CONF_API_KEY_EXPIRES: EXPIRES},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert _sensor_id(hass, entry) is None

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "settings"}
    )
    assert CONF_API_KEY_EXPIRES not in {
        str(key) for key in result["data_schema"].schema
    }
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_DELIVERED_FILTER_TYPE: "parcels",
            CONF_DELIVERED_FILTER_AMOUNT: 5,
            CONF_INCLUDE_HISTORY: False,
        },
    )
    # The hub's options are kept as they were, nothing added or dropped.
    assert result["data"][CONF_API_KEY_EXPIRES] == EXPIRES


async def _reauth(hass, entry, session, user_input: dict):
    with use_session(session):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": "reauth", "entry_id": entry.entry_id},
            data=dict(entry.data),
        )
        assert CONF_API_KEY_EXPIRES in _suggested(result)
        assert _suggested(result)[CONF_API_KEY_EXPIRES] is None
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input
        )
        await hass.async_block_till_done()
    return result


@pytest.mark.parametrize(
    ("entered", "expected"),
    [
        # The new key's date replaces the old one.
        ({CONF_API_KEY_EXPIRES: "2028-06-01"}, "2028-06-01"),
        # Left empty: the old key's date must not survive.
        ({}, None),
    ],
)
async def test_reauth_replaces_or_removes_the_date(hass, entered, expected):
    session = account_session()
    entry = await setup_account(
        hass, session, account_entry(**{CONF_API_KEY_EXPIRES: EXPIRES})
    )
    session.set(AUTH, jwt_answer(ref="ref-1"))
    result = await _reauth(hass, entry, session, {CONF_API_KEY: NEW_KEY, **entered})
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_API_KEY] == NEW_KEY
    assert entry.options.get(CONF_API_KEY_EXPIRES) == expected
    # Other options stay.
    assert entry.options[CONF_DELIVERED_FILTER_AMOUNT] == 100
    entity_id = _sensor_id(hass, entry)
    if expected is None:
        assert entity_id is None
    else:
        assert hass.states.get(entity_id).state == expected


async def test_a_failed_reauth_keeps_the_entered_date_on_the_form(hass):
    session = account_session()
    entry = await setup_account(hass, session)
    session.set(AUTH, (401, None))
    result = await _reauth(
        hass, entry, session, {CONF_API_KEY: NEW_KEY, CONF_API_KEY_EXPIRES: EXPIRES}
    )
    assert result["errors"] == {"base": "invalid_auth"}
    assert _suggested(result) == {CONF_API_KEY: None, CONF_API_KEY_EXPIRES: EXPIRES}
    assert CONF_API_KEY_EXPIRES not in entry.options
