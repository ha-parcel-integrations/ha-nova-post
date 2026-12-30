"""Config flow for the Nova Post parcel tracker integration.

Two entry types: the keyless tracking hub (one per Home Assistant, created
without a form) and any number of accounts, each set up with a region and an
API key. The key is checked against the international API, the only judge of
it. A ``ukraine`` account must also open the Ukrainian API (else
``wrong_region``) and is keyed by its counterparty Ref; an ``international``
one never asks that API and is keyed by its client id from the JWT.
"""

from __future__ import annotations

from collections.abc import Mapping
import logging
import re
from typing import Any

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_API_KEY
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import voluptuous as vol

from .account.client import (
    NovaPostAccountApiClient,
    NovaPostAccountApiError,
    NovaPostAccountAuthError,
    NovaPostUkraineKeyRefusedError,
)
from .const import (
    ACCOUNT_ID_COUNTERPARTY_PREFIX,
    ACCOUNT_REGION_TITLES,
    API_KEY_DEFAULT_LOCALE,
    API_KEY_URL_TEMPLATE,
    CONF_API_KEY_EXPIRES,
    CONF_CLIENT_ID,
    CONF_COUNTERPARTY_REF,
    CONF_DELIVERED_FILTER_AMOUNT,
    CONF_DELIVERED_FILTER_TYPE,
    CONF_INCLUDE_HISTORY,
    CONF_PARCELS,
    CONF_REGION,
    CONF_TRACKING_CODE,
    DEFAULT_DELIVERED_FILTER_AMOUNT,
    DEFAULT_DELIVERED_FILTER_TYPE,
    DEFAULT_INCLUDE_HISTORY,
    DOMAIN,
    REGION_INTERNATIONAL,
    REGION_UKRAINE,
    REGIONS,
    UKRAINE_API_KEY_URL,
)

_LOGGER = logging.getLogger(__name__)


def normalize_tracking_code(value: str) -> str:
    """Return the tracking code upper-cased with separators stripped.

    So a code pasted with spaces or dashes (as it is often printed on a
    shipping label) still validates, and matches regardless of case.
    """
    return re.sub(r"[^A-Za-z0-9]+", "", (value or "")).upper()


def valid_tracking_code(value: str) -> bool:
    """Accept every non-empty code.

    Carriers' real tracking-number formats vary too much and differ from any
    one guessed shape, and an invalid code just comes back "not found" from
    the API anyway.
    """
    return bool(value)


_API_KEY_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_API_KEY): selector.TextSelector(
            selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
        ),
        # The user copies it from Nova Post's key list; never guessed.
        vol.Optional(CONF_API_KEY_EXPIRES): selector.DateSelector(),
    }
)


def _expiry_options(user_input: Mapping[str, Any]) -> dict[str, str]:
    """Return the entered API key expiry as options, or nothing when left empty."""
    value = user_input.get(CONF_API_KEY_EXPIRES)
    return {CONF_API_KEY_EXPIRES: value} if value else {}


_REGION_SELECTOR = selector.SelectSelector(
    selector.SelectSelectorConfig(
        options=list(REGIONS),
        translation_key=CONF_REGION,
        mode=selector.SelectSelectorMode.LIST,
    )
)


_DELIVERED_FILTER_SELECTOR = selector.SelectSelector(
    selector.SelectSelectorConfig(
        options=["days", "parcels"],
        translation_key=CONF_DELIVERED_FILTER_TYPE,
        mode=selector.SelectSelectorMode.LIST,
    )
)
_DELIVERED_AMOUNT_SELECTOR = selector.NumberSelector(
    selector.NumberSelectorConfig(
        min=1, max=365, step=1, mode=selector.NumberSelectorMode.BOX
    )
)


def clean_api_key(value: str) -> str:
    """Return a pasted API key without any whitespace around or inside it."""
    return "".join((value or "").split())


def api_key_url(language: str | None, country: str | None) -> str:
    """Return the international API key page for Home Assistant's language and country.

    The page takes a ``language-country`` tag; ``en-pl`` stands in whole when
    either part is missing, so the link never mixes a guess with a setting.
    """
    lang = (language or "").split("-")[0].split("_")[0].strip().lower()
    land = (country or "").strip().lower()
    locale = f"{lang}-{land}" if lang and land else API_KEY_DEFAULT_LOCALE
    return API_KEY_URL_TEMPLATE.format(locale=locale)


def region_api_key_url(region: str, language: str | None, country: str | None) -> str:
    """Return the one page where an account of ``region`` creates its key."""
    if region == REGION_UKRAINE:
        return UKRAINE_API_KEY_URL
    return api_key_url(language, country)


def account_title(region: str, unique_id: str) -> str:
    """Return an account entry's title: its region and the last 4 id characters.

    Display only, so several accounts can be told apart in the UI. The device keeps the fixed ``ACCOUNT_TITLE``:
    the id part never reaches friendly names or entity ids.
    """
    return f"{ACCOUNT_REGION_TITLES[region]} ({unique_id[-4:]})"


def account_unique_id(region: str, ids: Mapping[str, str]) -> str:
    """Return an account entry's unique id.

    ``counterparty_<Ref>`` for a Ukrainian account, the client id
    (``client_<cid>`` or ``ref_<ref>``) for an international one.
    """
    if region == REGION_UKRAINE:
        return f"{ACCOUNT_ID_COUNTERPARTY_PREFIX}{ids[CONF_COUNTERPARTY_REF]}"
    return ids[CONF_CLIENT_ID]


def same_account(stored: Mapping[str, Any], ids: Mapping[str, str]) -> bool:
    """Whether newly validated ids prove the account a stored entry was made for.

    Either id must match exactly, whatever region either entry uses, so one
    Ukrainian account cannot be added twice under both options; one missing
    on either side proves nothing.
    """
    return any(
        ids.get(key) and ids.get(key) == stored.get(key)
        for key in (CONF_COUNTERPARTY_REF, CONF_CLIENT_ID)
    )


def _current_parcels(entry: ConfigEntry) -> list[dict[str, str]]:
    """Return a mutable copy of the tracked parcels list."""
    return [dict(item) for item in entry.options.get(CONF_PARCELS, [])]


class NovaPostConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the UI-driven configuration flow for the Nova Post integration."""

    VERSION = 1

    _region: str = REGION_UKRAINE

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: ConfigEntry,
    ) -> NovaPostOptionsFlowHandler:
        """Return the options flow handler."""
        return NovaPostOptionsFlowHandler()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose between an account (API key) and the tracking-code hub."""
        return self.async_show_menu(
            step_id="user", menu_options=["account", "tracking"]
        )

    async def async_step_tracking(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Create the Nova Post hub — single instance, no input needed.

        Tracking is keyed on the tracking code alone (no account, no postal
        code), so there is nothing to ask at setup: the entry is created
        straight away and parcels are added afterwards via the options flow,
        the ``nova_post.track_parcel`` service or a dashboard button. Its
        unique id enforces one hub.
        """
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title="Nova Post",
            data={},
            options={
                CONF_PARCELS: [],
                CONF_DELIVERED_FILTER_TYPE: DEFAULT_DELIVERED_FILTER_TYPE,
                CONF_DELIVERED_FILTER_AMOUNT: DEFAULT_DELIVERED_FILTER_AMOUNT,
                CONF_INCLUDE_HISTORY: DEFAULT_INCLUDE_HISTORY,
            },
        )

    async def _async_identify(
        self, api_key: str, region: str
    ) -> tuple[dict[str, str] | None, str | None]:
        """Validate a key and return ``(ids, None)``, or ``(None, form error)``.

        Only the international API judges the key (``invalid_auth``). A
        ``ukraine`` account must then open the Ukrainian API too: a refusal
        there is ``wrong_region``, a network or server failure
        ``cannot_connect``. An ``international`` account never asks that API
        (a Ukrainian key works there too) and needs a client id from the JWT,
        else ``unknown``. Never logs the key.
        """
        if not api_key:
            return None, "invalid_auth"
        client = NovaPostAccountApiClient(async_get_clientsession(self.hass), api_key)
        try:
            await client.async_authorize(force=True)
        except NovaPostAccountAuthError:
            return None, "invalid_auth"
        except NovaPostAccountApiError as err:
            _LOGGER.warning("Nova Post could not check the API key: %s", err)
            return None, "cannot_connect"
        ids: dict[str, str] = {}
        if client.client_id:
            ids[CONF_CLIENT_ID] = client.client_id
        if region == REGION_UKRAINE:
            try:
                ids[CONF_COUNTERPARTY_REF] = await client.async_get_counterparty_ref()
            except NovaPostUkraineKeyRefusedError:
                return None, "wrong_region"
            except NovaPostAccountApiError as err:
                _LOGGER.warning("Nova Post could not identify the account: %s", err)
                return None, "cannot_connect"
        elif not ids:
            return None, "unknown"
        return ids, None

    def _show_api_key_form(
        self,
        step_id: str,
        region: str,
        errors: dict[str, str],
        user_input: Mapping[str, Any] | None = None,
    ) -> ConfigFlowResult:
        # On an error the entered date comes back, the key never does.
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(
                _API_KEY_SCHEMA, _expiry_options(user_input or {})
            ),
            errors=errors,
            description_placeholders={
                "api_key_url": region_api_key_url(
                    region, self.hass.config.language, self.hass.config.country
                )
            },
        )

    async def async_step_account(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask which Nova Post API the account uses."""
        if user_input is not None:
            self._region = user_input[CONF_REGION]
            return await self.async_step_api_key()
        # Preselected from Home Assistant's country; none set, no preselection.
        country = (self.hass.config.country or "").upper()
        default = (
            {"default": REGION_UKRAINE if country == "UA" else REGION_INTERNATIONAL}
            if country
            else {}
        )
        return self.async_show_form(
            step_id="account",
            # The same voluptuous-stub mismatch as every form here.
            data_schema=vol.Schema(  # type: ignore[arg-type]
                {vol.Required(CONF_REGION, **default): _REGION_SELECTOR}
            ),
        )

    async def async_step_api_key(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for an API key and create an account entry for it."""
        errors: dict[str, str] = {}
        if user_input is not None:
            api_key = clean_api_key(user_input[CONF_API_KEY])
            ids, error = await self._async_identify(api_key, self._region)
            if ids is None:
                errors["base"] = error or "unknown"
            else:
                # Either id of any entry counts, in either region: the same
                # account can come back with its other id after a key change.
                for entry in self._async_current_entries(include_ignore=False):
                    if same_account(entry.data, ids):
                        return self.async_abort(reason="already_configured")
                unique_id = account_unique_id(self._region, ids)
                await self.async_set_unique_id(unique_id)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=account_title(self._region, unique_id),
                    data={CONF_API_KEY: api_key, CONF_REGION: self._region, **ids},
                    options={
                        CONF_DELIVERED_FILTER_TYPE: DEFAULT_DELIVERED_FILTER_TYPE,
                        CONF_DELIVERED_FILTER_AMOUNT: DEFAULT_DELIVERED_FILTER_AMOUNT,
                        CONF_INCLUDE_HISTORY: DEFAULT_INCLUDE_HISTORY,
                        **_expiry_options(user_input),
                    },
                )
        return self._show_api_key_form("api_key", self._region, errors, user_input)

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start reauth: Nova Post refused the stored API key."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a working key and swap it in, for the same account only.

        The region stays the entry's own.
        """
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()
        region = entry.data.get(CONF_REGION, REGION_UKRAINE)
        if user_input is not None:
            api_key = clean_api_key(user_input[CONF_API_KEY])
            ids, error = await self._async_identify(api_key, region)
            if ids is None:
                # Reauth cannot switch region: point to the key page only.
                errors["base"] = (
                    "wrong_region_reauth"
                    if error == "wrong_region"
                    else error or "unknown"
                )
            else:
                # A key that does not prove the same account must never
                # rebind this entry: its parcels and contents belong to it.
                if not same_account(entry.data, ids):
                    return self.async_abort(reason="wrong_account")
                # The old key's expiry never outlives it: the new date, or none.
                options = {
                    key: value
                    for key, value in entry.options.items()
                    if key != CONF_API_KEY_EXPIRES
                }
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={CONF_API_KEY: api_key, **ids},
                    options={**options, **_expiry_options(user_input)},
                )
        return self._show_api_key_form("reauth_confirm", region, errors, user_input)


class NovaPostOptionsFlowHandler(OptionsFlowWithReload):
    """Manage the hub's tracked parcels, and every entry's settings.

    The hub's settings apply live via its options-update listener (which
    refreshes the coordinator), so new/removed per-parcel sensors appear and
    disappear immediately. An account entry has no parcel list to manage: it
    goes straight to the same settings form and reloads once the new options
    are saved. Polling is dynamic and
    status-driven, unconditionally — there is no interval to configure here.
    """

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer the hub's parcel management, or an account's settings."""
        # The hub applies options through its update listener, which may not
        # be combined with the automatic reload; an account entry has none.
        self.automatic_reload = CONF_API_KEY in self.config_entry.data
        if self.automatic_reload:
            return await self.async_step_settings(user_input)
        return self.async_show_menu(
            step_id="init", menu_options=["parcels", "settings"]
        )

    async def async_step_parcels(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show and handle the complete tracked-code list."""
        errors: dict[str, str] = {}
        if user_input is not None:
            codes = list(
                dict.fromkeys(
                    normalize_tracking_code(code)
                    for code in user_input.get("tracking_codes", [])
                    if normalize_tracking_code(code)
                )
            )
            if any(not valid_tracking_code(code) for code in codes):
                errors["base"] = "invalid_tracking_code"
            else:
                return self.async_create_entry(
                    title="",
                    data={
                        **self.config_entry.options,
                        CONF_PARCELS: [{CONF_TRACKING_CODE: code} for code in codes],
                    },
                )

        current_codes = [
            parcel[CONF_TRACKING_CODE] for parcel in _current_parcels(self.config_entry)
        ]
        schema = vol.Schema(
            {
                vol.Optional("tracking_codes"): selector.TextSelector(
                    selector.TextSelectorConfig(multiple=True)
                )
            }
        )
        return self.async_show_form(
            step_id="parcels",
            data_schema=self.add_suggested_values_to_schema(
                schema, {"tracking_codes": current_codes}
            ),
            errors=errors,
        )

    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show and handle non-parcel integration settings.

        An account also edits (or clears) its API key's expiry date here.
        """
        is_account = CONF_API_KEY in self.config_entry.data
        if user_input is not None:
            options = {
                key: value
                for key, value in self.config_entry.options.items()
                if not (is_account and key == CONF_API_KEY_EXPIRES)
            }
            return self.async_create_entry(
                title="",
                data={
                    **options,
                    CONF_DELIVERED_FILTER_TYPE: user_input[CONF_DELIVERED_FILTER_TYPE],
                    CONF_DELIVERED_FILTER_AMOUNT: int(
                        user_input[CONF_DELIVERED_FILTER_AMOUNT]
                    ),
                    CONF_INCLUDE_HISTORY: bool(user_input[CONF_INCLUDE_HISTORY]),
                    **(_expiry_options(user_input) if is_account else {}),
                },
            )

        current = self.config_entry.options
        # Only an account has a key, so only an account has its expiry; the
        # date is a suggestion, so it can be cleared.
        expiry: dict[Any, Any] = (
            {
                vol.Optional(
                    CONF_API_KEY_EXPIRES,
                    description={"suggested_value": current.get(CONF_API_KEY_EXPIRES)},
                ): selector.DateSelector()
            }
            if is_account
            else {}
        )
        return self.async_show_form(
            step_id="settings",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_DELIVERED_FILTER_TYPE,
                        default=current.get(
                            CONF_DELIVERED_FILTER_TYPE, DEFAULT_DELIVERED_FILTER_TYPE
                        ),
                    ): _DELIVERED_FILTER_SELECTOR,
                    vol.Required(
                        CONF_DELIVERED_FILTER_AMOUNT,
                        default=current.get(
                            CONF_DELIVERED_FILTER_AMOUNT,
                            DEFAULT_DELIVERED_FILTER_AMOUNT,
                        ),
                    ): _DELIVERED_AMOUNT_SELECTOR,
                    vol.Required(
                        CONF_INCLUDE_HISTORY,
                        default=current.get(
                            CONF_INCLUDE_HISTORY, DEFAULT_INCLUDE_HISTORY
                        ),
                    ): selector.BooleanSelector(),
                    **expiry,
                }
            ),
        )
