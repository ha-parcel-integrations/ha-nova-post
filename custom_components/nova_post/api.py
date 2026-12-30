"""Compatibility imports for the tracking hub's client.

New code imports from :mod:`nova_post.tracking.client`; this module keeps the
pre-split import path working for custom automations and older tests.
"""

from .tracking.client import NovaPostApiClient, NovaPostApiError

__all__ = ["NovaPostApiClient", "NovaPostApiError"]
