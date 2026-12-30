"""Tests for the Nova Post config and options flow."""

import json
from pathlib import Path
import re

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_API_KEY
from homeassistant.helpers import device_registry as dr
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
import voluptuous as vol

from custom_components.nova_post.account.client import decode_jwt_claims
from custom_components.nova_post.config_flow import (
    account_unique_id,
    api_key_url,
    clean_api_key,
    normalize_tracking_code,
    region_api_key_url,
    same_account,
    valid_tracking_code,
)
from custom_components.nova_post.const import (
    CONF_CLIENT_ID,
    CONF_COUNTERPARTY_REF,
    CONF_DELIVERED_FILTER_AMOUNT,
    CONF_DELIVERED_FILTER_TYPE,
    CONF_INCLUDE_HISTORY,
    CONF_PARCELS,
    CONF_REGION,
    CONF_TRACKING_CODE,
    DOMAIN,
    REGION_INTERNATIONAL,
    REGION_UKRAINE,
)
from tests.sessions import (
    ACCOUNT_KEY,
    AUTH,
    COUNTERPARTIES,
    INCOMING,
    UKRAINE_API_URL,
    account_entry,
    account_session,
    counterparty,
    foreign_account_session,
    foreign_jwt,
    jwt_answer,
    setup_account,
    ukraine_refused,
    use_session,
)
from tests.tokens import make_jwt

CODE_A = "20450000000001"
CODE_B = "20450000000002"
CROSS_BORDER_CODE = "SHCN8143247690"


def test_normalize_tracking_code_strips_separators_and_upcases():
    assert normalize_tracking_code("2045 0000-000001") == CODE_A
    assert normalize_tracking_code("shcn8143247690") == CROSS_BORDER_CODE
    assert normalize_tracking_code("") == ""
    assert normalize_tracking_code(None) == ""


def test_valid_tracking_code_accepts_any_non_empty_value():
    assert valid_tracking_code(CODE_A)  # 14-digit Ukrainian domestic TTN
    assert valid_tracking_code("12349")  # short consumer reference code
    assert valid_tracking_code(CROSS_BORDER_CODE)  # cross-border alias
    assert valid_tracking_code("1234")
    assert valid_tracking_code("123")
    assert valid_tracking_code("A" * 31)
    assert not valid_tracking_code("")


async def _choose(hass, step: str):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    assert result["type"] == "menu"
    assert result["menu_options"] == ["account", "tracking"]
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": step}
    )


async def test_user_flow_creates_hub_without_input(hass):
    """No account, no postcode — the hub is created straight away."""
    result = await _choose(hass, "tracking")
    assert result["type"] == "create_entry"
    assert result["title"] == "Nova Post"
    assert result["options"][CONF_PARCELS] == []
    assert result["options"][CONF_INCLUDE_HISTORY] is False


async def test_second_hub_rejected(hass):
    MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN).add_to_hass(hass)
    result = await _choose(hass, "tracking")
    assert result["type"] == "abort"
    # One hub only: its fixed unique id is already taken.
    assert result["reason"] == "already_configured"


def _hub(parcels: list[dict]) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        options={CONF_PARCELS: parcels},
    )


def _init_input(
    *,
    add="",
    remove=None,
    filter_type="days",
    amount=7,
    include_history=False,
) -> dict:
    """Build the sectioned options-form submission."""
    parcels: dict = {"add": add}
    if remove is not None:
        parcels["remove"] = remove
    return {
        "parcels": parcels,
        "delivered": {
            CONF_DELIVERED_FILTER_TYPE: filter_type,
            CONF_DELIVERED_FILTER_AMOUNT: amount,
        },
        "history": {CONF_INCLUDE_HISTORY: include_history},
    }


async def _open_options_step(hass, entry, step_id: str):
    """Start the options flow and select one of its two top-level routes."""
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == "menu"
    assert result["menu_options"] == ["parcels", "settings"]
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": step_id}
    )


async def test_options_parcel_list_can_be_cleared(hass):
    """A submitted empty list removes the final manually tracked parcel."""
    entry = MockConfigEntry(
        domain=DOMAIN, options={CONF_PARCELS: [{CONF_TRACKING_CODE: "EXAMPLE111111"}]}
    )
    entry.add_to_hass(hass)
    result = await _open_options_step(hass, entry, "parcels")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"tracking_codes": []}
    )
    assert result["type"] == "create_entry"
    assert result["data"][CONF_PARCELS] == []


async def test_options_settings_preserve_parcel_list(hass):
    """Saving settings must never replace the manually tracked parcel list."""
    parcels = [{CONF_TRACKING_CODE: "EXAMPLE111111"}]
    entry = MockConfigEntry(domain=DOMAIN, options={CONF_PARCELS: parcels})
    entry.add_to_hass(hass)
    result = await _open_options_step(hass, entry, "settings")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_DELIVERED_FILTER_TYPE: "days",
            CONF_DELIVERED_FILTER_AMOUNT: 7,
            CONF_INCLUDE_HISTORY: False,
        },
    )
    assert result["type"] == "create_entry"
    assert result["data"][CONF_PARCELS] == parcels


# ---------------------------------------------------------------------------
# Account entries (API key)
# ---------------------------------------------------------------------------

NEW_KEY = "SENTINEL-NEW-KEY-abcdef0123456789abcdef"
UKRAINE_URL = "https://new.novaposhta.ua/dashboard/settings/developers"
COMPONENT = Path(__file__).parents[1] / "custom_components" / DOMAIN

# "Ask your Nova Post manager" as the old texts said it, in every language.
_MANAGER_WORDS = (
    "manag",
    "manaž",
    "менеджер",
    "opiekun",
    "ansprechpartner",
    "gestor",
    "gestionnaire",
    "referente",
    "contactpersoon",
    "yhteyshenkilö",
    "haldur",
    "vadybinink",
    "menedžer",
    "kapcsolattartó",
)


def assert_placeholders_fill_every_translation(result) -> None:
    """Every placeholder a translation of this step uses is filled."""
    placeholders = result["description_placeholders"] or {}
    step = result["step_id"]
    files = [
        COMPONENT / "strings.json",
        *sorted((COMPONENT / "translations").glob("*.json")),
    ]
    for path in files:
        text = json.loads(path.read_text(encoding="utf-8"))["config"]["step"][step][
            "description"
        ]
        used = set(re.findall(r"{(\w+)}", text))
        assert used <= set(placeholders), (path.name, used - set(placeholders))
        assert not [word for word in _MANAGER_WORDS if word in text.lower()], path


def _hosts(session) -> set[str]:
    return {request.url.split("/")[2] for request in session.requests}


def test_clean_api_key_drops_every_space():
    assert clean_api_key("  ab c\n\td ") == "abcd"
    assert clean_api_key(None) == ""


def test_account_ids():
    ukraine = {CONF_COUNTERPARTY_REF: "cp", CONF_CLIENT_ID: "ref_r"}
    assert account_unique_id(REGION_UKRAINE, ukraine) == "counterparty_cp"
    assert account_unique_id(REGION_INTERNATIONAL, {CONF_CLIENT_ID: "client_c"}) == (
        "client_c"
    )
    assert same_account(ukraine, {CONF_COUNTERPARTY_REF: "cp"})
    assert same_account(ukraine, {CONF_CLIENT_ID: "ref_r", CONF_COUNTERPARTY_REF: "x"})
    # Across regions: an international entry holds the client id only.
    assert same_account({CONF_CLIENT_ID: "ref_r"}, ukraine)
    assert not same_account(ukraine, {CONF_CLIENT_ID: "other"})
    assert not same_account({}, {CONF_CLIENT_ID: "ref_r"})


def test_api_key_url_follows_the_language_and_country():
    assert api_key_url("en", "PL") == "https://my.novapost.com/#/en-pl/api-keys"
    assert api_key_url("pt-BR", "BR") == "https://my.novapost.com/#/pt-br/api-keys"
    assert api_key_url("zh_Hant", "tw") == "https://my.novapost.com/#/zh-tw/api-keys"
    # Either part missing: en-pl as a whole, never half a guess.
    assert api_key_url("uk", None) == "https://my.novapost.com/#/en-pl/api-keys"
    assert api_key_url(None, "UA") == "https://my.novapost.com/#/en-pl/api-keys"
    assert api_key_url("", "") == "https://my.novapost.com/#/en-pl/api-keys"


def test_each_region_has_one_api_key_page():
    assert region_api_key_url(REGION_UKRAINE, "de", "DE") == UKRAINE_URL
    assert region_api_key_url(REGION_INTERNATIONAL, "de", "DE") == (
        "https://my.novapost.com/#/de-de/api-keys"
    )


async def _key_form(hass, region: str):
    """Open the account flow and choose ``region``; return the key form."""
    result = await _choose(hass, "account")
    assert result["type"] == "form"
    assert result["step_id"] == "account"
    assert_placeholders_fill_every_translation(result)
    schema = result["data_schema"].schema
    assert [str(key) for key in schema] == [CONF_REGION]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_REGION: region}
    )
    assert result["type"] == "form"
    assert result["step_id"] == "api_key"
    assert_placeholders_fill_every_translation(result)
    return result


async def _submit_key(
    hass, session, key=f"  {ACCOUNT_KEY}\n", region: str = REGION_UKRAINE
):
    with use_session(session):
        result = await _key_form(hass, region)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: key}
        )
        await hass.async_block_till_done()
    return result


async def _reauth(hass, entry, session, key=NEW_KEY):
    """Reauthenticate ``entry`` (mock or real) with ``key``."""
    with use_session(session):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": "reauth", "entry_id": entry.entry_id},
            data=dict(entry.data),
        )
        assert result["step_id"] == "reauth_confirm"
        assert_placeholders_fill_every_translation(result)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: key}
        )
        await hass.async_block_till_done()
    return result


# ---------------------------------------------------------------------------
# Choosing the region, and the one key link each region shows
# ---------------------------------------------------------------------------


async def test_the_ukrainian_key_form_links_the_business_cabinet(hass):
    hass.config.language = "uk"
    hass.config.country = "UA"
    with use_session(account_session()):
        result = await _key_form(hass, REGION_UKRAINE)
    assert result["description_placeholders"] == {"api_key_url": UKRAINE_URL}


async def test_the_international_key_form_links_the_page_of_the_language_and_country(
    hass,
):
    hass.config.language = "de"
    hass.config.country = "DE"
    with use_session(account_session()):
        result = await _key_form(hass, REGION_INTERNATIONAL)
    assert result["description_placeholders"] == {
        "api_key_url": "https://my.novapost.com/#/de-de/api-keys"
    }


async def test_the_international_key_form_falls_back_to_en_pl_without_a_country(
    hass,
):
    hass.config.language = "de"
    hass.config.country = None
    with use_session(account_session()):
        result = await _key_form(hass, REGION_INTERNATIONAL)
    assert result["description_placeholders"] == {
        "api_key_url": "https://my.novapost.com/#/en-pl/api-keys"
    }


# ---------------------------------------------------------------------------
# Ukraine
# ---------------------------------------------------------------------------


async def test_a_ukrainian_account_is_created(hass):
    session = account_session()
    result = await _submit_key(hass, session)
    assert result["type"] == "create_entry"
    # The title tells accounts apart: region and the last 4 id characters.
    assert result["title"] == "Nova Post Ukraine (ef-1)"
    assert result["data"] == {
        CONF_API_KEY: ACCOUNT_KEY,  # pasted whitespace dropped
        CONF_REGION: REGION_UKRAINE,
        CONF_COUNTERPARTY_REF: "counterparty-ref-1",
        CONF_CLIENT_ID: "ref_ref-1",
    }
    assert result["result"].unique_id == "counterparty_counterparty-ref-1"
    assert CONF_PARCELS not in result["options"]
    # The key was judged by the international API, then the Ukrainian one asked.
    assert session.calls(AUTH)[0].params == {"apiKey": ACCOUNT_KEY}
    assert session.calls(COUNTERPARTIES)


@pytest.mark.parametrize(
    ("routes", "error"),
    [
        (
            {AUTH: (422, {"errors": {"errorMessage": "API key expired"}})},
            "invalid_auth",
        ),
        ({AUTH: (401, None)}, "invalid_auth"),
        ({AUTH: (500, None)}, "cannot_connect"),
        # An empty 403 does not refuse the key (seen live for a valid one).
        ({AUTH: (403, {"errors": {"errorMessage": []}})}, "cannot_connect"),
        (
            {AUTH: (403, {"errors": {"errorMessage": "API key expired"}})},
            "invalid_auth",
        ),
        # Nor does a bare 403 from the Ukrainian API mean the wrong region.
        ({COUNTERPARTIES: (403, None)}, "cannot_connect"),
        # The Ukrainian API down is an outage, not the wrong region.
        ({COUNTERPARTIES: (500, None)}, "cannot_connect"),
        ({COUNTERPARTIES: (502, None)}, "cannot_connect"),
        # A key the international API accepts but the Ukrainian one refuses.
        ({COUNTERPARTIES: ukraine_refused()}, "wrong_region"),
    ],
)
async def test_ukrainian_account_errors(hass, routes, error):
    session = account_session()
    for route, answer in routes.items():
        session.set(route, answer)
    result = await _submit_key(hass, session)
    assert result["type"] == "form"
    assert result["step_id"] == "api_key"
    assert result["errors"] == {"base": error}


async def test_a_ukrainian_account_without_a_client_id_is_still_created(hass):
    session = account_session()
    session.set(AUTH, (200, {"jwt": make_jwt({"cid": "", "ref": ""})}))
    result = await _submit_key(hass, session)
    assert result["type"] == "create_entry"
    assert CONF_CLIENT_ID not in result["data"]
    assert result["result"].unique_id == "counterparty_counterparty-ref-1"


async def test_an_empty_key_is_refused_without_a_request(hass):
    session = account_session()
    result = await _submit_key(hass, session, key="   ")
    assert result["errors"] == {"base": "invalid_auth"}
    assert session.requests == []


async def test_the_flow_never_logs_the_key(hass, caplog):
    session = account_session()
    session.set(AUTH, (500, None))
    await _submit_key(hass, session)
    session.set(AUTH, jwt_answer())
    session.set(COUNTERPARTIES, (500, None))
    await _submit_key(hass, session)
    assert ACCOUNT_KEY not in caplog.text


@pytest.mark.parametrize(
    "stored",
    [
        {"counterparty_ref": "counterparty-ref-1", "client_id": "other"},
        # the same account, matched by its other id only
        {"counterparty_ref": "cp-other", "client_id": "ref_ref-1"},
    ],
)
async def test_the_same_account_twice_is_rejected(hass, stored):
    account_entry(
        counterparty_ref=stored["counterparty_ref"], client_id=stored["client_id"]
    ).add_to_hass(hass)
    result = await _submit_key(hass, account_session())
    assert result["type"] == "abort"
    assert result["reason"] == "already_configured"


async def test_an_account_and_the_hub_side_by_side(hass):
    MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN).add_to_hass(hass)
    result = await _submit_key(hass, account_session())
    assert result["type"] == "create_entry"


async def test_reauth_swaps_the_key_of_the_same_ukrainian_account(hass):
    hass.config.language = "en"
    hass.config.country = "PL"
    session = account_session()
    entry = await setup_account(hass, session)
    with use_session(session):
        form = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": "reauth", "entry_id": entry.entry_id},
            data=dict(entry.data),
        )
    # The entry's own region decides the link, not Home Assistant's country.
    assert form["description_placeholders"]["api_key_url"] == UKRAINE_URL
    hass.config_entries.flow.async_abort(form["flow_id"])

    session.set(COUNTERPARTIES, counterparty("counterparty-ref-1"))
    session.set(AUTH, jwt_answer(ref="ref-2"))  # a new key: a new client id
    result = await _reauth(hass, entry, session)
    assert result["type"] == "abort"
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_API_KEY] == NEW_KEY
    assert entry.data[CONF_REGION] == REGION_UKRAINE
    assert entry.data[CONF_CLIENT_ID] == "ref_ref-2"
    assert entry.state is ConfigEntryState.LOADED


async def test_reauth_refuses_a_key_of_another_ukrainian_account(hass):
    session = account_session()
    entry = await setup_account(hass, session)
    session.set(AUTH, jwt_answer(ref="ref-2"))
    session.set(COUNTERPARTIES, counterparty("counterparty-ref-2"))
    result = await _reauth(hass, entry, session)
    assert result["type"] == "abort"
    assert result["reason"] == "wrong_account"
    assert entry.data[CONF_API_KEY] == ACCOUNT_KEY


@pytest.mark.parametrize(
    ("routes", "error"),
    [
        ({AUTH: (401, None)}, "invalid_auth"),
        ({AUTH: (403, {"errors": {"errorMessage": []}})}, "cannot_connect"),
        # Reauth cannot switch region: its own error only points to the link.
        ({COUNTERPARTIES: ukraine_refused()}, "wrong_region_reauth"),
        ({COUNTERPARTIES: (503, None)}, "cannot_connect"),
    ],
)
async def test_ukrainian_reauth_shows_errors(hass, routes, error):
    session = account_session()
    entry = await setup_account(hass, session)
    for route, answer in routes.items():
        session.set(route, answer)
    result = await _reauth(hass, entry, session)
    assert result["type"] == "form"
    assert result["errors"] == {"base": error}
    assert entry.data[CONF_REGION] == REGION_UKRAINE


# ---------------------------------------------------------------------------
# Other countries
# ---------------------------------------------------------------------------


async def test_an_international_account_never_asks_the_ukrainian_api(hass):
    session = foreign_account_session()
    result = await _submit_key(hass, session, region=REGION_INTERNATIONAL)
    assert result["type"] == "create_entry"
    # Nothing named after the counterparty is stored.
    assert result["data"] == {
        CONF_API_KEY: ACCOUNT_KEY,
        CONF_REGION: REGION_INTERNATIONAL,
        CONF_CLIENT_ID: "client_cid-1",
    }
    assert result["result"].unique_id == "client_cid-1"
    assert result["title"] == "Nova Post international (id-1)"
    # Setup and the first refresh ran too: still only the international host.
    assert result["result"].state is ConfigEntryState.LOADED
    assert _hosts(session) == {"api.novapost.com"}
    assert not [r for r in session.requests if r.url == UKRAINE_API_URL]


async def test_a_ukrainian_key_works_for_an_international_account(hass):
    session = account_session()  # a Ukrainian token: empty cid, stable ref
    result = await _submit_key(hass, session, region=REGION_INTERNATIONAL)
    assert result["type"] == "create_entry"
    assert result["data"][CONF_CLIENT_ID] == "ref_ref-1"
    assert result["result"].unique_id == "ref_ref-1"
    assert _hosts(session) == {"api.novapost.com"}


@pytest.mark.parametrize(
    ("auth", "error"),
    [
        ((401, None), "invalid_auth"),
        ((503, None), "cannot_connect"),
        # A token that names no account at all.
        ((200, {"jwt": make_jwt({"cid": "", "ref": "", "sub": "s"})}), "unknown"),
    ],
)
async def test_international_account_errors(hass, auth, error):
    session = foreign_account_session()
    session.set(AUTH, auth)
    result = await _submit_key(hass, session, region=REGION_INTERNATIONAL)
    assert result["type"] == "form"
    assert result["errors"] == {"base": error}
    assert _hosts(session) <= {"api.novapost.com"}


async def test_an_account_outside_ukraine_is_known_by_its_cid(hass):
    """Every token of such an account carries a new ``ref``; only ``cid`` stays."""
    hass.config.language = "en"
    hass.config.country = "DE"
    session = foreign_account_session()
    result = await _submit_key(hass, session, region=REGION_INTERNATIONAL)
    entry = hass.config_entries.async_get_entry(result["result"].entry_id)

    # The fake behaves like the live account: a new ref in every token.
    answer = session.routes[AUTH][0]
    refs = {make_ref(answer(None)) for _ in range(3)}
    assert len(refs) == 3

    # The same key again: a new token, a new ref, still the same account.
    result = await _reauth(hass, entry, session, key=ACCOUNT_KEY)
    assert result["reason"] == "reauth_successful"
    # A new key of the same account (same cid).
    result = await _reauth(hass, entry, session)
    assert result["reason"] == "reauth_successful"
    assert entry.data == {
        CONF_API_KEY: NEW_KEY,
        CONF_REGION: REGION_INTERNATIONAL,
        CONF_CLIENT_ID: "client_cid-1",
    }

    # Added once more: a duplicate.
    result = await _submit_key(hass, session, region=REGION_INTERNATIONAL)
    assert result["reason"] == "already_configured"

    # A key of another account (another cid) never rebinds the entry.
    session.set(AUTH, foreign_jwt("cid-2"))
    result = await _reauth(hass, entry, session, key="OTHER-KEY")
    assert result["reason"] == "wrong_account"
    assert entry.data[CONF_API_KEY] == NEW_KEY
    assert not [r for r in session.requests if r.url == UKRAINE_API_URL]


def make_ref(answer) -> str:
    return decode_jwt_claims(answer[1]["jwt"])["ref"]


async def test_the_international_reauth_links_the_international_page(hass):
    hass.config.language = "fr"
    hass.config.country = "FR"
    session = foreign_account_session()
    entry = await setup_account(
        hass,
        session,
        account_entry(region=REGION_INTERNATIONAL, client_id="client_cid-1"),
    )
    with use_session(session):
        form = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": "reauth", "entry_id": entry.entry_id},
            data=dict(entry.data),
        )
    assert form["description_placeholders"]["api_key_url"] == (
        "https://my.novapost.com/#/fr-fr/api-keys"
    )


# ---------------------------------------------------------------------------
# Across regions
# ---------------------------------------------------------------------------


async def test_one_ukrainian_account_cannot_be_added_under_both_options(hass):
    session = account_session()
    first = await _submit_key(hass, session)
    assert first["type"] == "create_entry"
    second = await _submit_key(hass, session, region=REGION_INTERNATIONAL)
    assert second["type"] == "abort"
    assert second["reason"] == "already_configured"


async def test_an_international_entry_blocks_the_same_key_as_ukrainian(hass):
    session = account_session()
    first = await _submit_key(hass, session, region=REGION_INTERNATIONAL)
    assert first["type"] == "create_entry"
    second = await _submit_key(hass, session)
    assert second["type"] == "abort"
    assert second["reason"] == "already_configured"


async def test_account_options_go_straight_to_settings_and_reload(hass):
    session = account_session()
    entry = await setup_account(hass, session)
    before = len(session.calls(INCOMING))
    with use_session(session):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        assert result["type"] == "form"
        assert result["step_id"] == "settings"
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_DELIVERED_FILTER_TYPE: "days",
                CONF_DELIVERED_FILTER_AMOUNT: 3,
                CONF_INCLUDE_HISTORY: True,
            },
        )
        await hass.async_block_till_done()
    assert result["type"] == "create_entry"
    assert entry.options[CONF_INCLUDE_HISTORY] is True
    # Reloaded: a fresh first refresh ran.
    assert len(session.calls(INCOMING)) > before
    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    ("country", "expected"),
    [
        ("UA", REGION_UKRAINE),
        ("ua", REGION_UKRAINE),
        ("PL", REGION_INTERNATIONAL),
        ("DE", REGION_INTERNATIONAL),
        (None, None),
    ],
)
async def test_the_region_is_preselected_from_the_country(hass, country, expected):
    hass.config.country = country
    result = await _choose(hass, "account")
    (key,) = result["data_schema"].schema
    default = key.default() if key.default is not vol.UNDEFINED else None
    assert default == expected


async def test_the_account_device_keeps_its_fixed_name(hass):
    """The title carries a piece of the id; the device name never does."""
    session = account_session()
    result = await _submit_key(hass, session)
    entry = result["result"]
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert device.name == "Nova Post account"
    assert entry.title.endswith("(ef-1)")
