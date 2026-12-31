"""pytest configuration for the Nova Post test suite."""

import sys

import pytest
from pytest_homeassistant_custom_component.plugins import hass  # noqa: F401

from custom_components.nova_post import shared as parcels_shared
from custom_components.nova_post.account import parcels as account_parcels
from custom_components.nova_post.tracking import parcels


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Make ``custom_components.nova_post`` loadable from config-flow / setup tests."""


@pytest.fixture(autouse=True)
def reset_one_shot_warnings():
    """Clear the "warn once per HA session" sets between tests.

    They are module-level by design — a user must not be told about the same
    unmapped status or unconfirmed field on every poll — but that also makes
    them leak across tests, so whether a warning fires would otherwise depend
    on test order.

    ``_uncertain_statuses_logged`` used to live here too (StatusCode 2's
    every-occurrence warning); removed along with the mechanism itself in the
    2026-08-10 correction — see parcels.py. ``_nonempty_field_logged`` /
    ``_first_delivered_logged`` (the old "first non-empty field"
    mechanism) were removed in the 2026-08-13 surface move; replaced by
    ``_schema_drift_logged`` and ``_delivered_at_inferred_logged``.
    """
    parcels_shared._unmapped_statuses_logged.clear()
    parcels._schema_drift_logged = False
    parcels._delivered_at_inferred_logged = False
    account_parcels._first_rows_logged.clear()
    account_parcels._missing_status_logged.clear()
    account_parcels._document_statuses_logged.clear()
    account_parcels._chain_logged = False
    account_parcels._unknown_delivery_types_logged.clear()
    account_parcels._tracking_drift_logged = False
    account_parcels._units_logged = False
    account_parcels._delivered_at_inferred_logged = False


if sys.platform == "win32":
    # pytest-homeassistant-custom-component blocks socket *creation*
    # (``disable_socket(allow_unix_socket=True)``) in its per-test setup hook.
    # That is fine on Linux, where asyncio's self-pipe is an AF_UNIX
    # socketpair — but Windows event loops build theirs from AF_INET sockets,
    # so every async test dies with ``SocketBlockedError`` while the event
    # loop fixture is being created. Neutralise the creation block on Windows
    # and keep the network guard as the plugin's connect-time allowlist
    # (``socket_allow_hosts(["127.0.0.1"])``, applied right before the
    # ``disable_socket`` call we swallow here).
    import pytest_socket

    pytest_socket.disable_socket = lambda allow_unix_socket=False: None

    # HA's aiohttp helper hardcodes aiohttp's AsyncResolver, whose aiodns
    # backend refuses the Proactor loop the suite runs on under Windows.
    # Swap in the threaded resolver for the tests — no test resolves DNS.
    from aiohttp.resolver import ThreadedResolver
    import homeassistant.helpers.aiohttp_client as _ha_aiohttp_client

    _ha_aiohttp_client.AsyncResolver = ThreadedResolver
