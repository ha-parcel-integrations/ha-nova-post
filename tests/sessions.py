"""A fake aiohttp session for the account client and coordinator tests.

Requests are routed by what they ask for: an international-API GET by its
URL (``/shipments`` also by its ``types[]`` filter), a Ukrainian-API POST by
its ``calledMethod``. Each route holds a queue of
answers — ``(status, body)``, ``(status, body, headers)``, an exception to
raise, or a callable that receives the request and returns one of those. The
last answer of a queue is reused. Every request is recorded.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass, field
import itertools
from typing import Any
from unittest.mock import patch

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nova_post.config_flow import account_title
from custom_components.nova_post.const import (
    ACCOUNT_AUTH_URL,
    ACCOUNT_SHIPMENTS_URL,
    ACCOUNT_TRACKING_URL,
    CONF_CLIENT_ID,
    CONF_COUNTERPARTY_REF,
    CONF_DELIVERED_FILTER_AMOUNT,
    CONF_DELIVERED_FILTER_TYPE,
    CONF_REGION,
    DOMAIN,
    REGION_UKRAINE,
    UKRAINE_API_URL,
)
from tests.tokens import make_jwt

AUTH = ACCOUNT_AUTH_URL
# /shipments by its direction filter; an unfiltered call has no route.
SHIPMENTS_IN = f"{ACCOUNT_SHIPMENTS_URL}?types[]=incoming"
SHIPMENTS_OUT = f"{ACCOUNT_SHIPMENTS_URL}?types[]=outgoing"
TRACKING = ACCOUNT_TRACKING_URL
INCOMING = "getIncomingDocumentsByPhone"
OUTGOING = "getOutgoingDocumentsByPhone"
COUNTERPARTIES = "getCounterparties"


@dataclass
class Request:
    """One recorded request."""

    method: str
    url: str
    params: Any = None
    json: Any = None
    headers: dict | None = None
    kwargs: dict = field(default_factory=dict)

    @property
    def route(self) -> str:
        if self.method == "post" and self.url == UKRAINE_API_URL:
            return self.json["calledMethod"]
        if self.url == ACCOUNT_SHIPMENTS_URL:
            types = [value for key, value in self.params or () if key == "types[]"]
            if len(types) == 1:
                return f"{self.url}?types[]={types[0]}"
        return self.url


class _Response:
    def __init__(self, status: int, body: Any, headers: dict | None) -> None:
        self.status = status
        self._body = body
        self.headers = headers or {}

    async def json(self, content_type: Any = "application/json") -> Any:
        if isinstance(self._body, BaseException):
            raise self._body
        return self._body


class _Context:
    def __init__(self, answer: Any) -> None:
        self._answer = answer

    async def __aenter__(self) -> _Response:
        if isinstance(self._answer, BaseException):
            raise self._answer
        status, body, *rest = self._answer
        return _Response(status, body, rest[0] if rest else None)

    async def __aexit__(self, *exc: object) -> bool:
        return False


class FakeSession:
    """Routes requests to queued answers and records them."""

    def __init__(self, routes: dict[str, Any] | None = None) -> None:
        self.routes: dict[str, list[Any]] = {}
        self.requests: list[Request] = []
        for route, answers in (routes or {}).items():
            self.set(route, answers)

    def set(self, route: str, answers: Any) -> None:
        """Replace a route's queue (a single answer becomes a queue of one)."""
        if isinstance(answers, list):
            self.routes[route] = list(answers)
        else:
            self.routes[route] = [answers]

    def calls(self, route: str) -> list[Request]:
        return [request for request in self.requests if request.route == route]

    def _answer(self, request: Request) -> Any:
        self.requests.append(request)
        queue = self.routes.get(request.route)
        if not queue:
            raise AssertionError(f"unexpected request to {request.route}")
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        if callable(answer) and not isinstance(answer, BaseException):
            answer = answer(request)
        return answer

    def _call(self, method: str, url: str, **kwargs: Any) -> _Context:
        request = Request(
            method,
            url,
            params=kwargs.get("params"),
            json=kwargs.get("json"),
            headers=kwargs.get("headers"),
            kwargs=kwargs,
        )
        return _Context(self._answer(request))

    def get(self, url: str, **kwargs: Any) -> _Context:
        return self._call("get", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> _Context:
        return self._call("post", url, **kwargs)


_token_refs = itertools.count(1)


def jwt_answer(
    cid: str = "", ref: str | None = "ref-1", *, lifetime: int = 3600
) -> Callable[[Request], tuple]:
    """A good authorization answer; every call buys a new token.

    The defaults are a Ukrainian account's token as seen live: empty ``cid``,
    stable ``ref``. ``ref=None`` gives a new ``ref`` in every token, as for an
    account outside Ukraine (whose ``cid`` is filled and stable).
    """

    def _answer(request: Request) -> tuple:
        claims = {
            "cid": cid,
            "ref": ref if ref is not None else f"token-ref-{next(_token_refs)}",
            "sub": "s",
            "iat": 1000,
            "exp": 1000 + lifetime,
            "jti": next(_token_refs),
        }
        return (200, {"jwt": make_jwt(claims)})

    return _answer


def foreign_jwt(cid: str = "cid-1") -> Callable[[Request], tuple]:
    """An international account's token: stable ``cid``, a new ``ref`` each time."""
    return jwt_answer(cid, None)


def ukraine_page(rows: list[dict], total: int | None = None) -> tuple:
    """A successful Ukrainian-API document page."""
    return (
        200,
        {
            "success": True,
            "data": [{"result": rows}],
            "errors": [],
            "errorCodes": [],
            "info": {"totalCount": len(rows) if total is None else total},
        },
    )


def ukraine_refused() -> tuple:
    """The Ukrainian API's answer for a key it does not know."""
    return (
        200,
        {
            "success": False,
            "data": [],
            "errors": ["API key expired"],
            "errorCodes": ["20000201204"],
        },
    )


def counterparty(ref: str = "counterparty-ref-1") -> tuple:
    return (
        200,
        {"success": True, "data": [{"Ref": ref}], "errors": [], "errorCodes": []},
    )


def shipments_page(items: list[dict], page: int = 1, last_page: int = 1) -> tuple:
    return (
        200,
        {
            "current_page": page,
            "last_page": last_page,
            "per_page": 100,
            "total": len(items),
            "items": items,
        },
    )


def tracking_answer(items_by_number: dict[str, dict]) -> Callable[[Request], tuple]:
    """Answer a tracking batch with the known items among the asked numbers."""

    def _answer(request: Request) -> tuple:
        asked = [value for _, value in request.params]
        items = [items_by_number[n] for n in asked if n in items_by_number]
        if not items:
            return (404, {"errors": {"errorMessage": "not_found"}})
        return (200, {"items": items})

    return _answer


def account_session(
    *,
    incoming: list[dict] | None = None,
    outgoing: list[dict] | None = None,
    shipments_in: list[dict] | None = None,
    shipments_out: list[dict] | None = None,
    tracking: dict[str, dict] | None = None,
) -> FakeSession:
    """A session for an account whose every route answers well."""
    return FakeSession(
        {
            AUTH: jwt_answer(),
            COUNTERPARTIES: counterparty(),
            INCOMING: ukraine_page(incoming or []),
            OUTGOING: ukraine_page(outgoing or []),
            SHIPMENTS_IN: shipments_page(shipments_in or []),
            SHIPMENTS_OUT: shipments_page(shipments_out or []),
            TRACKING: tracking_answer(tracking or {}),
        }
    )


def foreign_account_session(**lists: Any) -> FakeSession:
    """An account outside Ukraine: its own token, and the Ukrainian API refuses it."""
    session = account_session(**lists)
    session.set(AUTH, foreign_jwt())
    for route in (COUNTERPARTIES, INCOMING, OUTGOING):
        session.set(route, ukraine_refused())
    return session


def use_session(session: FakeSession):
    """Patch the integration (setup and config flow) to use ``session``."""
    stack = ExitStack()
    for target in (
        "custom_components.nova_post.async_get_clientsession",
        "custom_components.nova_post.config_flow.async_get_clientsession",
    ):
        stack.enter_context(patch(target, return_value=session))
    return stack


ACCOUNT_KEY = "SENTINEL-KEY-0123456789abcdef0123456789"


def account_entry(
    *,
    key: str = ACCOUNT_KEY,
    region: str = REGION_UKRAINE,
    counterparty_ref: str | None = "counterparty-ref-1",
    client_id: str | None = "ref_ref-1",
    **options: Any,
):
    """An account config entry, not yet added to Home Assistant.

    Defaults to a Ukrainian account; an international one stores no
    counterparty Ref.
    """
    data: dict[str, Any] = {"api_key": key, CONF_REGION: region}
    if client_id:
        data[CONF_CLIENT_ID] = client_id
    if counterparty_ref and region == REGION_UKRAINE:
        data[CONF_COUNTERPARTY_REF] = counterparty_ref
    unique = (
        f"counterparty_{counterparty_ref}"
        if region == REGION_UKRAINE
        else str(client_id)
    )
    return MockConfigEntry(
        domain=DOMAIN,
        title=account_title(region, unique),
        data=data,
        options={
            CONF_DELIVERED_FILTER_TYPE: "parcels",
            CONF_DELIVERED_FILTER_AMOUNT: 100,
            **options,
        },
        unique_id=unique,
    )


async def setup_account(hass, session: FakeSession, entry=None):
    """Add and set up an account entry that talks to ``session``."""
    entry = entry or account_entry()
    entry.add_to_hass(hass)
    with use_session(session):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry
