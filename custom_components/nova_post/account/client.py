"""Nova Post account API client: one API key, two APIs.

* The international API (``api.novapost.com``) trades the key for a JWT
  at ``/clients/authorization`` and opens ``/shipments`` (the account's
  waybills, asked one direction at a time with the ``types[]``
  filter) and ``/shipments/tracking`` (details per number) to it.
  That authorization call is the only judge of the key.
* The Ukrainian JSON API (``api.novaposhta.ua/v2.0/json/``) takes the key in
  the request body and lists the parcels sent to and from the account's phone
  number. A key from outside Ukraine may not open it at all.

Contract the config flow and the coordinator rely on:

* :class:`NovaPostAccountAuthError` only when the authorization call refuses
  the key: HTTP 401, or a 403 or 422 whose body refuses the key (see
  :func:`_is_key_refusal`). A 403 alone is not proof: live, the call answers
  ``403 {"errors": {"errorMessage": []}}`` for a valid key depending on the
  client's User-Agent, while a bad key was only ever seen as a 422. Anything
  else, a 5xx outage or a malformed answer included, is a plain
  :class:`NovaPostAccountApiError` and never starts a reauth.
* :class:`NovaPostUkraineKeyRefusedError` when the Ukrainian API refuses the key;
  the caller asks the international API whether the key is still good.
* :class:`NovaPostShipmentsFilterError` when ``/shipments`` refuses the
  ``types[]`` filter: the filter is gone, the key is fine.
* Every :class:`NovaPostAccountApiError` carries ``status_code`` and, for a
  429, the ``Retry-After`` seconds.

The key travels in a query string or a request body, and the JWT in a header,
so no exception text or log line built here holds a URL, the key or the JWT:
aiohttp errors are caught and described by their type only, and re-raised
``from None`` so their own text (which names the URL) is not chained either.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
from collections.abc import Mapping
from datetime import date
import json
import logging
import math
import time
from typing import Any

import aiohttp

from ..const import (
    ACCOUNT_AUTH_URL,
    ACCOUNT_ID_CLIENT_PREFIX,
    ACCOUNT_ID_REF_PREFIX,
    ACCOUNT_SHIPMENTS_URL,
    ACCOUNT_TRACKING_URL,
    JWT_DEFAULT_LIFETIME_SECONDS,
    JWT_RENEW_MARGIN_SECONDS,
    LIST_MAX_PAGES,
    LIST_PAGE_SIZE,
    REQUEST_TIMEOUT_SECONDS,
    UKRAINE_API_URL,
)

_LOGGER = logging.getLogger(__name__)

# The Ukrainian API's error code for a key it does not know ("API key
# expired"), live-confirmed 2026-12-30.
_UKRAINE_KEY_REFUSED_CODES = frozenset({"20000201204"})


class NovaPostAccountApiError(Exception):
    """Raised when a Nova Post account request fails for a non-auth reason."""

    def __init__(
        self,
        detail: str,
        *,
        status_code: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        """Store the status code and the ``Retry-After`` seconds, if any."""
        super().__init__(f"Nova Post account request failed: {detail}")
        self.detail = detail
        self.status_code = status_code
        self.retry_after = retry_after


class NovaPostAccountAuthError(NovaPostAccountApiError):
    """Raised when the international API refuses the key.

    Distinct from :class:`NovaPostAccountApiError` on purpose: only this one
    may start Home Assistant's reauth flow.
    """


class NovaPostUkraineKeyRefusedError(NovaPostAccountApiError):
    """Raised when the Ukrainian API refuses the key.

    Not a reauth on its own: a key from outside Ukraine opens only the
    international API, so the caller asks that one before it decides.
    """


class NovaPostShipmentsFilterError(NovaPostAccountApiError):
    """Raised when ``/shipments`` refuses the ``types[]`` filter (a 422 about it).

    The filter is undocumented; this means the server no longer knows it, not
    that the key is bad.
    """


def _refuses_types_filter(body: Any) -> bool:
    """Whether a 422 from ``/shipments`` is about the ``types`` field."""
    errors = body.get("errors") if isinstance(body, dict) else None
    return isinstance(errors, dict) and any(
        isinstance(key, str) and key.split(".")[0] == "types" for key in errors
    )


def decode_jwt_claims(token: str) -> dict[str, Any]:
    """Return a JWT's claims without verifying it, or ``{}`` when unreadable."""
    parts = token.split(".")
    if len(parts) != 3:
        return {}
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return {}
    return claims if isinstance(claims, dict) else {}


def _jwt_lifetime(claims: Mapping[str, Any]) -> float:
    """Return how long a JWT lives, from its own ``exp`` and ``iat``.

    Measured as a span rather than against the wall clock, so a skewed clock
    on the Home Assistant host cannot make a fresh token look expired.
    """
    issued, expires = claims.get("iat"), claims.get("exp")
    if (
        isinstance(issued, int)
        and isinstance(expires, int)
        and not isinstance(issued, bool)
        and not isinstance(expires, bool)
        and expires > issued
    ):
        return float(expires - issued)
    return float(JWT_DEFAULT_LIFETIME_SECONDS)


# Words that make an authorization error about the API key a refusal of it,
# not, say, a temporarily unavailable key service.
_REFUSAL_WORDS = (
    "expired",
    "invalid",
    "incorrect",
    "not found",
    "blocked",
    "revoked",
    "disabled",
    "deactivated",
    # "Jwt creation is not allowed, api key status is <status>"
    "not allowed",
)
# Documented for a Ukrainian key no client was found for; names no API key.
_UNKNOWN_CLIENT = "vip not found"


def _non_empty_text(value: Any) -> bool:
    """Whether a value is a non-empty string or a non-empty list of strings."""
    if isinstance(value, str):
        return bool(value.strip())
    return (
        isinstance(value, list)
        and bool(value)
        and all(isinstance(item, str) and item.strip() for item in value)
    )


def _is_key_refusal(body: Any) -> bool:
    """Whether a 403 or 422 from the authorization call refuses the key itself.

    The two shapes confirmed on 2026-12-30: an unknown key answers
    ``{"errors": {"errorMessage": "API key expired"}}``, a malformed one
    ``{"errors": {"apiKey": "The api key field must be at least 32
    characters."}}``. Other wording of the same refusal counts too, as long as
    it names the API key and says it is refused: a revoked key must still ask
    for a new one. Any other 403 or 422 (such as the empty
    ``{"errors": {"errorMessage": []}}`` 403 a valid key gets with some
    User-Agents) is not proof the key is bad.
    """
    errors = body.get("errors") if isinstance(body, dict) else None
    if not isinstance(errors, dict):
        return False
    if _non_empty_text(errors.get("apiKey")):
        return True
    message = errors.get("errorMessage")
    if not isinstance(message, str):
        return False
    text = message.casefold()
    return _UNKNOWN_CLIENT in text or (
        "api key" in text and any(word in text for word in _REFUSAL_WORDS)
    )


def _as_list(value: Any) -> list[Any]:
    """Return a list field as a list, a lone value as a list of one."""
    if isinstance(value, list):
        return value
    return [] if value is None else [value]


def _error_codes(value: Any) -> list[str]:
    """Return the Ukrainian API's error codes that are plain digits.

    Anything else is dropped: a code ends up in exception text, which must
    never carry what the server echoed back.
    """
    codes = []
    for code in _as_list(value):
        if isinstance(code, int) and not isinstance(code, bool):
            code = str(code)
        if isinstance(code, str) and code.isdigit() and len(code) <= 20:
            codes.append(code)
    return codes


def _ukraine_refuses_key(body: Any) -> bool:
    """Whether an answer of the Ukrainian API refuses the key."""
    if not isinstance(body, dict):
        return False
    return bool(
        _UKRAINE_KEY_REFUSED_CODES & set(_error_codes(body.get("errorCodes")))
    ) or (
        any(
            isinstance(text, str) and "api key" in text.casefold()
            for text in _as_list(body.get("errors"))
        )
    )


def _retry_after(value: str | None) -> float | None:
    """Return ``Retry-After`` as seconds.

    An HTTP date, a non-finite or a non-positive value counts as absent, so
    the caller's own backoff applies.
    """
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        return None
    return seconds if math.isfinite(seconds) and seconds > 0 else None


def _status_error(status: int, retry_after: str | None) -> NovaPostAccountApiError:
    """The plain error for an unexpected status, with the 429 wait attached."""
    return NovaPostAccountApiError(
        f"HTTP {status}",
        status_code=status,
        retry_after=_retry_after(retry_after) if status == 429 else None,
    )


def _whole_number(value: Any) -> int | None:
    """Return a non-negative count from an int or a digit string, else ``None``."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        return int(value)
    return None


def _page_count(total: int) -> int:
    """Return the pages a ``totalCount`` spans."""
    return -(-total // LIST_PAGE_SIZE)


class NovaPostAccountApiClient:
    """Client for the account routes of both Nova Post APIs.

    The JWT lives in memory only: the key can always buy another, so nothing
    but the key is ever stored. One renewal runs at a time.
    """

    def __init__(self, session: aiohttp.ClientSession, api_key: str) -> None:
        """Initialise the client with a session and the account's key."""
        self._session = session
        self._api_key = api_key
        self._jwt: str | None = None
        self._jwt_claims: dict[str, Any] = {}
        self._jwt_renew_at = 0.0
        self._lock = asyncio.Lock()
        self._timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_SECONDS)

    @property
    def client_id(self) -> str | None:
        """The account's client id from the current JWT, or ``None``.

        ``client_<cid>`` when the ``cid`` claim is filled: an account outside
        Ukraine, whose ``cid`` is the same in every token while its ``ref``
        changes with each one. Else ``ref_<ref>``: a Ukrainian account, whose
        ``cid`` is empty and ``ref`` stable. Both seen live on 2026-12-30.
        """
        for claim, prefix in (
            ("cid", ACCOUNT_ID_CLIENT_PREFIX),
            ("ref", ACCOUNT_ID_REF_PREFIX),
        ):
            value = self._jwt_claims.get(claim)
            if isinstance(value, str) and value.strip():
                return f"{prefix}{value.strip()}"
        return None

    async def _request(
        self,
        method: str,
        url: str,
        *,
        params: Any = None,
        json_body: Any = None,
        headers: Mapping[str, str] | None = None,
    ) -> tuple[int, Any, str | None]:
        """Send one request; return ``(status, parsed body or None, Retry-After)``.

        Redirects are not followed: the key or the JWT must never be sent on
        to a host this client did not choose.
        """
        call = self._session.post if method == "post" else self._session.get
        try:
            async with call(
                url,
                params=params,
                json=json_body,
                headers=dict(headers) if headers else None,
                timeout=self._timeout,
                allow_redirects=False,
            ) as response:
                status = response.status
                retry_after = response.headers.get("Retry-After")
                try:
                    # content_type=None: an error page may come as text/html.
                    body = await response.json(content_type=None)
                except ValueError:
                    body = None
        except TimeoutError:
            raise NovaPostAccountApiError("timed out") from None
        except aiohttp.ClientError as err:
            raise NovaPostAccountApiError(
                f"network error ({type(err).__name__})"
            ) from None
        return status, body, retry_after

    async def async_authorize(
        self, *, force: bool = False, stale: str | None = None
    ) -> str:
        """Return a valid JWT, buying a new one when needed.

        ``stale`` is a token a data route just refused: it is renewed unless
        another call renewed it while this one waited for the lock. ``force``
        always asks the authorization route — the check of the key itself.
        """
        async with self._lock:
            if stale is not None and self._jwt is not None and self._jwt != stale:
                return self._jwt
            if (
                not force
                and stale is None
                and self._jwt is not None
                and time.monotonic() < self._jwt_renew_at
            ):
                return self._jwt
            status, body, retry_after = await self._request(
                "get", ACCOUNT_AUTH_URL, params={"apiKey": self._api_key}
            )
            if status == 401 or (status in (403, 422) and _is_key_refusal(body)):
                self._jwt = None
                raise NovaPostAccountAuthError(f"HTTP {status}", status_code=status)
            if status != 200:
                raise _status_error(status, retry_after)
            token = body.get("jwt") if isinstance(body, dict) else None
            claims = decode_jwt_claims(token) if isinstance(token, str) else {}
            if not isinstance(token, str) or not claims:
                raise NovaPostAccountApiError(
                    "unexpected authorization answer", status_code=status
                )
            self._jwt = token
            self._jwt_claims = claims
            self._jwt_renew_at = (
                time.monotonic() + _jwt_lifetime(claims) - JWT_RENEW_MARGIN_SECONDS
            )
            return token

    async def _jwt_get(self, url: str, params: Any) -> tuple[int, Any]:
        """GET an international data route with the JWT.

        A 401 renews the JWT once and retries once; a second 401 right after a
        good renewal is an ordinary failure, never a loop and never a reauth.
        """
        token = await self.async_authorize()
        status, body, retry_after = await self._request(
            "get", url, params=params, headers={"Authorization": token}
        )
        if status == 401:
            token = await self.async_authorize(stale=token)
            status, body, retry_after = await self._request(
                "get", url, params=params, headers={"Authorization": token}
            )
        if status == 429:
            raise _status_error(status, retry_after)
        return status, body

    async def async_get_shipments(self, direction: str) -> tuple[list[Any], bool]:
        """Return one direction's waybills, and whether that is all of them.

        ``direction`` is ``incoming`` or ``outgoing``, sent as ``types[]``;
        the list is never asked unfiltered. A 422 about ``types`` raises
        :class:`NovaPostShipmentsFilterError`.

        Pages through 100 at a time, at most ``LIST_MAX_PAGES`` per call; a
        list cut there comes back with ``False``. A page that fails fails the
        whole call: a partial list must never look like a complete one. So
        does an empty page the answer itself says is not the last one, or an
        empty page while ``total`` counts more items than came so far. Items are
        returned as they came, whatever their type: the caller decides whether
        each one is usable.
        """
        items: list[Any] = []
        page = 1
        while True:
            status, body = await self._jwt_get(
                ACCOUNT_SHIPMENTS_URL,
                [
                    ("types[]", direction),
                    ("limit", str(LIST_PAGE_SIZE)),
                    ("page", str(page)),
                ],
            )
            if status == 422 and _refuses_types_filter(body):
                raise NovaPostShipmentsFilterError(
                    "types filter refused", status_code=status
                )
            if status != 200:
                raise _status_error(status, None)
            rows = body.get("items") if isinstance(body, dict) else None
            if not isinstance(rows, list):
                raise NovaPostAccountApiError(
                    "unexpected shipments answer", status_code=status
                )
            last_page = _whole_number(body.get("last_page"))
            total = _whole_number(body.get("total"))
            if last_page is None or (
                not rows
                and (page < last_page or (total is not None and total > len(items)))
            ):
                raise NovaPostAccountApiError(
                    "unexpected shipments answer", status_code=status
                )
            items.extend(rows)
            if page >= last_page or not rows:
                return items, True
            if page >= LIST_MAX_PAGES:
                return items, False
            page += 1

    async def async_track(self, numbers: list[str]) -> dict[str, dict[str, Any]]:
        """Return tracking details by number for one batch of numbers.

        The route also matches other references, so it can answer with other
        people's shipments. Only an item whose ``currentStatus.number`` is
        exactly one of the asked numbers, and the only such item, is kept;
        everything else is dropped here, before anything is logged or stored.
        A 404 means none of the numbers is known.
        """
        status, body = await self._jwt_get(
            ACCOUNT_TRACKING_URL, [("numbers[]", number) for number in numbers]
        )
        if status == 404:
            return {}
        if status != 200:
            raise _status_error(status, None)
        rows = body.get("items") if isinstance(body, dict) else None
        if not isinstance(rows, list):
            raise NovaPostAccountApiError(
                "unexpected tracking answer", status_code=status
            )
        wanted = set(numbers)
        matches: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            current = row.get("currentStatus") if isinstance(row, dict) else None
            number = current.get("number") if isinstance(current, dict) else None
            if isinstance(number, int) and not isinstance(number, bool):
                number = str(number)
            if isinstance(number, str) and number in wanted:
                matches.setdefault(number, []).append(row)
        return {
            number: found[0] for number, found in matches.items() if len(found) == 1
        }

    async def _ukraine_call(
        self, model: str, method: str, properties: dict[str, str]
    ) -> dict[str, Any]:
        """Call the Ukrainian JSON API and return its answer when it succeeded."""
        status, body, retry_after = await self._request(
            "post",
            UKRAINE_API_URL,
            json_body={
                "apiKey": self._api_key,
                "modelName": model,
                "calledMethod": method,
                "methodProperties": properties,
            },
        )
        # As on the international API, a 403 refuses the key only when its
        # body says so; a bare 403 is an ordinary failure, never "wrong region".
        if status == 401 or (status == 403 and _ukraine_refuses_key(body)):
            raise NovaPostUkraineKeyRefusedError(f"HTTP {status}", status_code=status)
        if status != 200:
            raise _status_error(status, retry_after)
        if not isinstance(body, dict):
            raise NovaPostAccountApiError("unexpected answer", status_code=status)
        if body.get("success") is not True:
            if _ukraine_refuses_key(body):
                raise NovaPostUkraineKeyRefusedError("key refused", status_code=status)
            codes = _error_codes(body.get("errorCodes"))
            raise NovaPostAccountApiError(
                f"error codes {', '.join(codes[:5]) or 'none'}", status_code=status
            )
        if not isinstance(body.get("data"), list):
            raise NovaPostAccountApiError("unexpected answer", status_code=status)
        return body

    async def async_get_counterparty_ref(self) -> str:
        """Return the account's own counterparty Ref, its stable id."""
        body = await self._ukraine_call(
            "Counterparty",
            "getCounterparties",
            {"CounterpartyProperty": "Sender", "Page": "1"},
        )
        data = body["data"]
        first = data[0] if data and isinstance(data[0], dict) else {}
        ref = first.get("Ref")
        if not isinstance(ref, str) or not ref:
            raise NovaPostAccountApiError("no counterparty in the answer")
        return ref

    async def _ukraine_documents(
        self, method: str, since: date, until: date
    ) -> tuple[list[Any], bool]:
        """Page through one by-phone document list; ``False`` when cut short.

        The answer must carry ``data[0].result`` and a readable
        ``info.totalCount``; a page without rows where the count says there
        are some fails the whole list, as does any malformed page. Rows are
        returned as they came, whatever their type.
        """
        items: list[Any] = []
        page = 1
        while True:
            body = await self._ukraine_call(
                "InternetDocument",
                method,
                {
                    "DateFrom": f"{since:%d.%m.%Y} 00:00:00",
                    "DateTo": f"{until:%d.%m.%Y} 00:00:00",
                    "Limit": str(LIST_PAGE_SIZE),
                    "Page": str(page),
                },
            )
            data = body["data"]
            first = data[0] if data else None
            rows = first.get("result") if isinstance(first, dict) else None
            info = body.get("info")
            total = (
                _whole_number(info.get("totalCount"))
                if isinstance(info, dict)
                else None
            )
            if not isinstance(rows, list) or total is None:
                raise NovaPostAccountApiError("unexpected document list")
            if not rows and total > (page - 1) * LIST_PAGE_SIZE:
                raise NovaPostAccountApiError("unexpected document list")
            items.extend(rows)
            pages = _page_count(total)
            if page >= pages or not rows:
                return items, True
            if page >= LIST_MAX_PAGES:
                return items, False
            page += 1

    async def async_get_incoming(
        self, since: date, until: date
    ) -> tuple[list[Any], bool]:
        """Return the parcels sent to the account's phone number."""
        return await self._ukraine_documents(
            "getIncomingDocumentsByPhone", since, until
        )

    async def async_get_outgoing(
        self, since: date, until: date
    ) -> tuple[list[Any], bool]:
        """Return the parcels sent from the account's phone number."""
        return await self._ukraine_documents(
            "getOutgoingDocumentsByPhone", since, until
        )
