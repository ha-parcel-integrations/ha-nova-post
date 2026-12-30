"""The pre-split import paths must keep resolving.

`api.py`, `coordinator.py` and `parcels.py` at package root became re-export
shims when the tracking hub moved into `tracking/`. Nothing in this repo imports
them any more, so only a test notices if a rename quietly breaks a user's
automation or an external import.
"""

from custom_components.nova_post import api, coordinator, parcels, shared
from custom_components.nova_post.tracking import (
    client as tracking_client,
    coordinator as tracking_coordinator,
    parcels as tracking_parcels,
)


def test_root_api_module_re_exports_the_client():
    assert api.NovaPostApiClient is tracking_client.NovaPostApiClient
    assert api.NovaPostApiError is tracking_client.NovaPostApiError


def test_root_coordinator_module_re_exports_the_coordinator():
    assert coordinator.NovaPostCoordinator is tracking_coordinator.NovaPostCoordinator


def test_root_parcels_module_re_exports_the_normaliser():
    for name in parcels.__all__:
        source = tracking_parcels if hasattr(tracking_parcels, name) else shared
        assert getattr(parcels, name) is getattr(source, name), name
