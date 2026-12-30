"""Tests for the Nova Post account client: the key, the JWT and both APIs."""

import asyncio
from datetime import date
import logging
from unittest.mock import patch

import aiohttp
import pytest

from custom_components.nova_post.account import client as client_module
from custom_components.nova_post.account.client import (
    NovaPostAccountApiClient,
    NovaPostAccountApiError,
    NovaPostAccountAuthError,
    NovaPostShipmentsFilterError,
    NovaPostUkraineKeyRefusedError,
    _jwt_lifetime,
    _page_count,
    _retry_after,
    _whole_number,
    decode_jwt_claims,
)
from custom_components.nova_post.const import (
    ACCOUNT_AUTH_URL,
    JWT_RENEW_MARGIN_SECONDS,
    UKRAINE_API_URL,
)
from tests.account.payloads import FOREIGN, IN_A, IN_B, item, row
from tests.sessions import (
    AUTH,
    COUNTERPARTIES,
    INCOMING,
    OUTGOING,
    SHIPMENTS_IN,
    SHIPMENTS_OUT,
    TRACKING,
    FakeSession,
    counterparty,
    jwt_answer,
    shipments_page,
    ukraine_page,
    ukraine_refused,
)
from tests.tokens import make_jwt

KEY = "SENTINEL-KEY-0123456789abcdef0123456789"
SINCE = date(2026, 7, 3)
UNTIL = date(2026, 12, 31)


def _client(session: FakeSession) -> NovaPostAccountApiClient:
    return NovaPostAccountApiClient(session, KEY)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# JWT helpers
# ---------------------------------------------------------------------------


def test_decode_jwt_claims_reads_the_payload():
    assert decode_jwt_claims(make_jwt({"ref": "r"})) == {"ref": "r"}


@pytest.mark.parametrize("token", ["", "a.b", "a.!!!.c", "a.bm90IGpzb24.c", "a.WzFd.c"])
def test_decode_jwt_claims_returns_empty_for_unreadable_tokens(token):
    assert decode_jwt_claims(token) == {}


def test_jwt_lifetime_uses_its_own_span_or_the_default():
    assert _jwt_lifetime({"iat": 10, "exp": 70}) == 60
    assert _jwt_lifetime({"iat": 10, "exp": 5}) == 3600
    assert _jwt_lifetime({"iat": True, "exp": 70}) == 3600
    assert _jwt_lifetime({}) == 3600


def test_small_helpers():
    assert _retry_after(None) is None
    assert _retry_after("30") == 30
    assert _retry_after("Wed, 21 Oct 2026 07:28:00 GMT") is None
    for value in ("0", "-5", "nan", "inf"):
        assert _retry_after(value) is None
    assert _page_count(250) == 3
    assert _page_count(0) == 0
    assert _whole_number("12") == 12
    for value in ("many", -1, True, None, 1.5):
        assert _whole_number(value) is None


# ---------------------------------------------------------------------------
# Authorization: refused key vs outage
# ---------------------------------------------------------------------------


async def test_authorize_returns_the_jwt_and_its_client_id():
    session = FakeSession({AUTH: jwt_answer("cid-x")})
    client = _client(session)
    token = await client.async_authorize()
    assert decode_jwt_claims(token)["cid"] == "cid-x"
    assert client.client_id == "client_cid-x"
    request = session.requests[0]
    assert request.url == ACCOUNT_AUTH_URL
    assert request.params == {"apiKey": KEY}
    assert request.kwargs["allow_redirects"] is False
    assert request.kwargs["timeout"].total == 30


async def test_authorize_reuses_a_fresh_token():
    session = FakeSession({AUTH: jwt_answer()})
    client = _client(session)
    first = await client.async_authorize()
    assert await client.async_authorize() == first
    assert len(session.calls(AUTH)) == 1
    await client.async_authorize(force=True)
    assert len(session.calls(AUTH)) == 2


async def test_authorize_renews_a_few_minutes_early():
    session = FakeSession({AUTH: jwt_answer(lifetime=3600)})
    client = _client(session)
    with patch.object(client_module.time, "monotonic", return_value=0.0):
        await client.async_authorize()
    almost = 3600 - JWT_RENEW_MARGIN_SECONDS - 1
    with patch.object(client_module.time, "monotonic", return_value=almost):
        await client.async_authorize()
    assert len(session.calls(AUTH)) == 1
    with patch.object(client_module.time, "monotonic", return_value=almost + 2):
        await client.async_authorize()
    assert len(session.calls(AUTH)) == 2


@pytest.mark.parametrize(
    "answer",
    [
        (401, None),
        # A 403 refuses the key only when its body says so, like a 422.
        (403, {"errors": {"errorMessage": "API key expired"}}),
        (403, {"errors": {"apiKey": "The api key is invalid."}}),
        (422, {"errors": {"errorMessage": "API key expired"}}),
        (422, {"errors": {"apiKey": "The api key field must be at least 32."}}),
    ],
)
async def test_authorize_raises_auth_error_only_for_a_refused_key(answer):
    client = _client(FakeSession({AUTH: answer}))
    with pytest.raises(NovaPostAccountAuthError):
        await client.async_authorize()


@pytest.mark.parametrize(
    "answer",
    [
        (422, {"errors": {"errorMessage": "API key was revoked"}}),
        (422, {"errors": {"errorMessage": "Invalid api key"}}),
        (
            422,
            {
                "errors": {
                    "errorMessage": "Jwt creation is not allowed, "
                    "api key status is INACTIVE"
                }
            },
        ),
        (422, {"errors": {"errorMessage": "Vip not found in Ukraine"}}),
        (422, {"errors": {"apiKey": ["The api key is blocked."]}}),
    ],
)
async def test_other_wordings_of_a_refused_key_still_ask_for_a_new_one(answer):
    client = _client(FakeSession({AUTH: answer}))
    with pytest.raises(NovaPostAccountAuthError):
        await client.async_authorize()


@pytest.mark.parametrize(
    "answer",
    [
        (422, {"errors": {"errorMessage": "API key service temporarily unavailable"}}),
        (422, {"errors": {"apiKey": ""}}),
        (422, {"errors": {"apiKey": []}}),
        (422, {"errors": {"apiKey": [5]}}),
        (422, {"errors": {"apiKey": {"x": 1}}}),
        (422, {"errors": {"errorMessage": 5}}),
        (200, {"jwt": "not-a-jwt"}),
        (200, {"jwt": "a.bm90IGpzb24.c"}),
        (422, {"errors": {"errorMessage": "Something else"}}),
        (422, {"errors": "nope"}),
        (422, None),
        (500, None),
        (200, {"token": "x"}),
        (200, ["jwt"]),
        (200, None),
    ],
)
async def test_authorize_treats_everything_else_as_an_outage(answer):
    client = _client(FakeSession({AUTH: answer}))
    with pytest.raises(NovaPostAccountApiError) as err:
        await client.async_authorize()
    assert not isinstance(err.value, NovaPostAccountAuthError)


async def test_authorize_429_carries_retry_after():
    client = _client(FakeSession({AUTH: (429, None, {"Retry-After": "120"})}))
    with pytest.raises(NovaPostAccountApiError) as err:
        await client.async_authorize()
    assert err.value.status_code == 429
    assert err.value.retry_after == 120


@pytest.mark.parametrize(
    ("exc", "detail"),
    [
        (TimeoutError(), "timed out"),
        (aiohttp.ClientConnectionError(f"{ACCOUNT_AUTH_URL}?apiKey={KEY}"), "network"),
    ],
)
async def test_network_errors_never_carry_the_url_or_key(exc, detail):
    client = _client(FakeSession({AUTH: exc}))
    with pytest.raises(NovaPostAccountApiError) as err:
        await client.async_authorize()
    text = str(err.value)
    assert detail in text
    assert KEY not in text
    assert "http" not in text
    assert err.value.__cause__ is None
    assert err.value.__suppress_context__ is True


async def test_a_non_json_body_reads_as_none():
    client = _client(FakeSession({AUTH: (502, ValueError("html"))}))
    with pytest.raises(NovaPostAccountApiError) as err:
        await client.async_authorize()
    assert err.value.status_code == 502


async def test_concurrent_callers_share_one_renewal():
    session = FakeSession({AUTH: jwt_answer()})
    client = _client(session)
    tokens = await asyncio.gather(*(client.async_authorize() for _ in range(5)))
    assert len(set(tokens)) == 1
    assert len(session.calls(AUTH)) == 1


async def test_a_stale_token_renewed_by_another_caller_is_not_renewed_again():
    session = FakeSession({AUTH: [jwt_answer("a"), jwt_answer("b")]})
    client = _client(session)
    old = await client.async_authorize()
    new = await client.async_authorize(stale=old)
    assert new != old
    # A second caller that also saw the old token gets the new one for free.
    assert await client.async_authorize(stale=old) == new
    assert len(session.calls(AUTH)) == 2


# ---------------------------------------------------------------------------
# International data routes
# ---------------------------------------------------------------------------


async def test_shipments_sends_the_bare_jwt_and_pages():
    session = FakeSession(
        {
            AUTH: jwt_answer(),
            SHIPMENTS_OUT: [
                shipments_page([{"number": "1"}, "junk"], page=1, last_page=2),
                shipments_page([{"number": "2"}], page=2, last_page=2),
            ],
        }
    )
    client = _client(session)
    items, complete = await client.async_get_shipments("outgoing")
    # Items come back as they are; the coordinator judges each one.
    assert items == [{"number": "1"}, "junk", {"number": "2"}]
    assert complete is True
    calls = session.calls(SHIPMENTS_OUT)
    assert [dict(c.params)["page"] for c in calls] == ["1", "2"]
    token = calls[0].headers["Authorization"]
    assert not token.startswith("Bearer")
    assert decode_jwt_claims(token)["ref"] == "ref-1"
    # Never unfiltered: every page names its direction.
    assert all(dict(c.params)["types[]"] == "outgoing" for c in calls)


@pytest.mark.parametrize(
    ("claims", "expected"),
    [
        # An international account: a filled cid wins over its changing ref.
        ({"cid": " c-1 ", "ref": "r"}, "client_c-1"),
        # A Ukrainian account: empty cid, stable ref.
        ({"cid": "", "ref": "r"}, "ref_r"),
        ({"cid": "  ", "ref": " r "}, "ref_r"),
        ({"ref": "r"}, "ref_r"),
        ({"cid": 7, "ref": 8}, None),
        ({"cid": "", "ref": ""}, None),
        ({"sub": "s"}, None),
    ],
)
async def test_the_client_id_is_the_cid_else_the_ref(claims, expected):
    session = FakeSession({AUTH: (200, {"jwt": make_jwt(claims)})})
    client = _client(session)
    await client.async_authorize()
    assert client.client_id == expected


async def test_shipments_ask_one_direction_at_a_time():
    session = FakeSession(
        {AUTH: jwt_answer(), SHIPMENTS_IN: shipments_page([{"number": "1"}])}
    )
    assert await _client(session).async_get_shipments("incoming") == (
        [{"number": "1"}],
        True,
    )
    assert session.calls(SHIPMENTS_IN)


@pytest.mark.parametrize(
    "errors",
    [
        {"types": "The selected types is invalid."},
        {"types.0": ["The selected types.0 is invalid."]},
    ],
)
async def test_shipments_a_refused_filter_is_its_own_error(errors):
    session = FakeSession(
        {AUTH: jwt_answer(), SHIPMENTS_OUT: (422, {"errors": errors})}
    )
    with pytest.raises(NovaPostShipmentsFilterError) as err:
        await _client(session).async_get_shipments("outgoing")
    assert str(err.value) == "Nova Post account request failed: types filter refused"


async def test_shipments_another_422_is_an_ordinary_failure():
    session = FakeSession(
        {AUTH: jwt_answer(), SHIPMENTS_OUT: (422, {"errors": {"page": "bad"}})}
    )
    with pytest.raises(NovaPostAccountApiError) as err:
        await _client(session).async_get_shipments("outgoing")
    assert not isinstance(err.value, NovaPostShipmentsFilterError)


async def test_shipments_stop_at_the_page_cap_and_say_so():
    session = FakeSession(
        {
            AUTH: jwt_answer(),
            SHIPMENTS_OUT: shipments_page([{"number": "1"}], last_page=9),
        }
    )
    items, complete = await _client(session).async_get_shipments("outgoing")
    assert complete is False
    assert len(items) == 5
    assert len(session.calls(SHIPMENTS_OUT)) == 5


async def test_shipments_an_empty_account_is_an_empty_list():
    for last_page in (0, 1):
        session = FakeSession(
            {AUTH: jwt_answer(), SHIPMENTS_OUT: shipments_page([], last_page=last_page)}
        )
        assert await _client(session).async_get_shipments("outgoing") == ([], True)


async def test_shipments_an_empty_last_page_after_every_item_is_fine():
    session = FakeSession(
        {
            AUTH: jwt_answer(),
            SHIPMENTS_OUT: [
                (200, {"items": [{"number": "1"}], "last_page": 2, "total": 1}),
                (200, {"items": [], "last_page": 2, "total": 1}),
            ],
        }
    )
    assert await _client(session).async_get_shipments("outgoing") == (
        [{"number": "1"}],
        True,
    )


@pytest.mark.parametrize(
    "answers",
    [
        # an empty page that is not the last one
        [shipments_page([], last_page=3)],
        # an empty first page of a list that says it has items
        [(200, {"items": [], "last_page": 1, "total": 4})],
        # a later empty page before the last one, after a good page
        [
            shipments_page([{"number": "1"}], page=1, last_page=3),
            shipments_page([], page=2, last_page=3),
        ],
        # an empty last page while total counts more items than came
        [
            (200, {"items": [{"number": "1"}], "last_page": 2, "total": 150}),
            (200, {"items": [], "last_page": 2, "total": 150}),
        ],
        # no last_page at all
        [(200, {"items": []})],
    ],
)
async def test_shipments_truncated_pages_fail_the_list(answers):
    session = FakeSession({AUTH: jwt_answer(), SHIPMENTS_OUT: answers})
    with pytest.raises(NovaPostAccountApiError):
        await _client(session).async_get_shipments("outgoing")


@pytest.mark.parametrize(
    "answers",
    [
        [(500, None)],
        [(200, {"items": "x"})],
        [(200, {"items": [], "last_page": "many"})],
        # a later page fails: the whole list fails, never a partial one
        [shipments_page([{"number": "1"}], last_page=2), (502, None)],
    ],
)
async def test_shipments_failures_fail_the_whole_list(answers):
    session = FakeSession({AUTH: jwt_answer(), SHIPMENTS_OUT: answers})
    with pytest.raises(NovaPostAccountApiError):
        await _client(session).async_get_shipments("outgoing")


async def test_a_401_renews_once_and_retries():
    session = FakeSession(
        {
            AUTH: [jwt_answer("a"), jwt_answer("b")],
            SHIPMENTS_OUT: [
                (401, {"errors": {"errorMessage": "Invalid token"}}),
                shipments_page([]),
            ],
        }
    )
    client = _client(session)
    assert await client.async_get_shipments("outgoing") == ([], True)
    assert len(session.calls(AUTH)) == 2
    first, second = session.calls(SHIPMENTS_OUT)
    assert first.headers["Authorization"] != second.headers["Authorization"]


async def test_a_second_401_is_an_ordinary_failure_not_a_loop():
    session = FakeSession({AUTH: jwt_answer(), SHIPMENTS_OUT: (401, None)})
    with pytest.raises(NovaPostAccountApiError) as err:
        await _client(session).async_get_shipments("outgoing")
    assert not isinstance(err.value, NovaPostAccountAuthError)
    assert err.value.status_code == 401
    assert len(session.calls(SHIPMENTS_OUT)) == 2
    assert len(session.calls(AUTH)) == 2


async def test_a_refused_key_on_renewal_is_an_auth_error():
    session = FakeSession(
        {
            AUTH: [
                jwt_answer(),
                (422, {"errors": {"errorMessage": "API key expired"}}),
            ],
            SHIPMENTS_OUT: (401, None),
        }
    )
    with pytest.raises(NovaPostAccountAuthError):
        await _client(session).async_get_shipments("outgoing")


async def test_data_route_429_carries_retry_after():
    session = FakeSession(
        {AUTH: jwt_answer(), TRACKING: (429, None, {"Retry-After": "7"})}
    )
    with pytest.raises(NovaPostAccountApiError) as err:
        await _client(session).async_track([IN_A])
    assert err.value.retry_after == 7


async def test_track_keeps_only_exact_single_matches():
    """The route can answer with other people's shipments: drop them."""
    mine = item(IN_A)
    twin = item(IN_B)
    numeric = item(IN_B)
    numeric["currentStatus"]["number"] = int(IN_B)
    session = FakeSession(
        {
            AUTH: jwt_answer(),
            TRACKING: (
                200,
                {"items": [mine, item(FOREIGN), twin, numeric, "junk", {"x": 1}]},
            ),
        }
    )
    found = await _client(session).async_track([IN_A, IN_B])
    # IN_B matched twice, so neither copy can be trusted.
    assert found == {IN_A: mine}
    assert session.calls(TRACKING)[0].params == [
        ("numbers[]", IN_A),
        ("numbers[]", IN_B),
    ]


async def test_track_accepts_a_numeric_number():
    numeric = item(IN_A)
    numeric["currentStatus"]["number"] = int(IN_A)
    session = FakeSession({AUTH: jwt_answer(), TRACKING: (200, {"items": [numeric]})})
    assert await _client(session).async_track([IN_A]) == {IN_A: numeric}


async def test_track_404_means_none_known():
    session = FakeSession({AUTH: jwt_answer(), TRACKING: (404, {"errors": {}})})
    assert await _client(session).async_track([IN_A]) == {}


@pytest.mark.parametrize("answer", [(500, None), (200, {"items": None})])
async def test_track_failures_raise(answer):
    session = FakeSession({AUTH: jwt_answer(), TRACKING: answer})
    with pytest.raises(NovaPostAccountApiError):
        await _client(session).async_track([IN_A])


# ---------------------------------------------------------------------------
# Ukrainian API
# ---------------------------------------------------------------------------


async def test_incoming_sends_the_by_phone_request_and_pages():
    session = FakeSession(
        {
            INCOMING: [
                ukraine_page([row(IN_A)], total=150),
                ukraine_page([row(IN_B)], total=150),
            ]
        }
    )
    rows, complete = await _client(session).async_get_incoming(SINCE, UNTIL)
    assert [r["Number"] for r in rows] == [IN_A, IN_B]
    assert complete is True
    first = session.calls(INCOMING)[0]
    assert first.url == UKRAINE_API_URL
    assert first.kwargs["allow_redirects"] is False
    assert first.json == {
        "apiKey": KEY,
        "modelName": "InternetDocument",
        "calledMethod": INCOMING,
        "methodProperties": {
            "DateFrom": "03.07.2026 00:00:00",
            "DateTo": "31.12.2026 00:00:00",
            "Limit": "100",
            "Page": "1",
        },
    }


async def test_outgoing_stops_at_the_page_cap():
    session = FakeSession({OUTGOING: ukraine_page([row(IN_A)], total=10_000)})
    _, complete = await _client(session).async_get_outgoing(SINCE, UNTIL)
    assert complete is False
    assert len(session.calls(OUTGOING)) == 5


async def test_ukraine_an_empty_list_is_complete():
    session = FakeSession({INCOMING: ukraine_page([])})
    assert await _client(session).async_get_incoming(SINCE, UNTIL) == ([], True)


@pytest.mark.parametrize(
    "answers",
    [
        # no info, so no count to trust
        [(200, {"success": True, "data": [{"result": []}]})],
        # no data[0].result
        [(200, {"success": True, "data": [], "info": {"totalCount": 0}})],
        [(200, {"success": True, "data": [{}], "info": {"totalCount": 3}})],
        # the count says rows, the first page has none
        [ukraine_page([], total=3)],
        # a later page is empty though the count says more
        [ukraine_page([row(IN_A)], total=150), ukraine_page([], total=150)],
    ],
)
async def test_ukraine_truncated_or_malformed_lists_fail(answers):
    session = FakeSession({INCOMING: answers})
    with pytest.raises(NovaPostAccountApiError):
        await _client(session).async_get_incoming(SINCE, UNTIL)


@pytest.mark.parametrize(
    "answer",
    [
        ukraine_refused(),
        (401, {"success": False, "errors": ["API key incorrect"]}),
        (401, None),
        (403, {"success": False, "errors": ["API key incorrect"]}),
        (403, {"success": False, "errors": [], "errorCodes": ["20000201204"]}),
        (200, {"success": False, "errors": ["API key incorrect"], "errorCodes": []}),
    ],
)
async def test_ukraine_refusal_is_its_own_error(answer):
    session = FakeSession({INCOMING: answer})
    with pytest.raises(NovaPostUkraineKeyRefusedError):
        await _client(session).async_get_incoming(SINCE, UNTIL)


@pytest.mark.parametrize(
    "answer",
    [
        (500, None),
        # A bare 403 is an outage, not a refused key.
        (403, None),
        (403, {}),
        (403, {"success": False, "errors": ["Forbidden"], "errorCodes": []}),
        (200, None),
        (200, {"success": False, "errors": ["Other"], "errorCodes": ["1"]}),
        (200, {"success": True, "data": {}}),
        (200, {"success": True, "data": [{"result": "x"}]}),
        (200, {"success": True, "data": [{"result": []}], "info": {"totalCount": "x"}}),
    ],
)
async def test_ukraine_other_failures_are_plain_errors(answer):
    session = FakeSession({INCOMING: answer})
    with pytest.raises(NovaPostAccountApiError) as err:
        await _client(session).async_get_incoming(SINCE, UNTIL)
    assert not isinstance(err.value, NovaPostUkraineKeyRefusedError)


async def test_ukraine_429_carries_retry_after():
    session = FakeSession({INCOMING: (429, None, {"Retry-After": "9"})})
    with pytest.raises(NovaPostAccountApiError) as err:
        await _client(session).async_get_incoming(SINCE, UNTIL)
    assert err.value.retry_after == 9


async def test_counterparty_ref():
    session = FakeSession({COUNTERPARTIES: counterparty("cp-1")})
    assert await _client(session).async_get_counterparty_ref() == "cp-1"
    assert session.requests[0].json["methodProperties"] == {
        "CounterpartyProperty": "Sender",
        "Page": "1",
    }


@pytest.mark.parametrize("data", [[], [{"Ref": ""}], ["junk"]])
async def test_counterparty_ref_missing_is_an_error(data):
    session = FakeSession({COUNTERPARTIES: (200, {"success": True, "data": data})})
    with pytest.raises(NovaPostAccountApiError):
        await _client(session).async_get_counterparty_ref()


async def test_ukraine_error_values_never_reach_exception_text():
    """Whatever the server echoes back stays out of messages; digits pass."""
    echoed = f"https://api.example/?apiKey={KEY}"
    texts = []
    for codes in (
        [echoed, 20000100001, "20000100002"],
        20000100003,
        {"code": echoed},
        None,
    ):
        body = {"success": False, "errors": [echoed], "errorCodes": codes}
        session = FakeSession({INCOMING: (200, body)})
        with pytest.raises(NovaPostAccountApiError) as err:
            await _client(session).async_get_incoming(SINCE, UNTIL)
        assert not isinstance(err.value, NovaPostUkraineKeyRefusedError)
        texts.append(str(err.value))
    for text in texts:
        assert KEY not in text
        assert "https" not in text
    assert texts[0].endswith("error codes 20000100001, 20000100002")
    assert texts[1].endswith("error codes 20000100003")
    assert texts[2].endswith("error codes none")
    body = {"success": False, "errors": "API key expired", "errorCodes": "x"}
    session = FakeSession({INCOMING: (200, body)})
    with pytest.raises(NovaPostUkraineKeyRefusedError):
        await _client(session).async_get_incoming(SINCE, UNTIL)


async def test_ukraine_numeric_error_codes_are_read():
    body = {"success": False, "errors": [], "errorCodes": [20000201204]}
    session = FakeSession({INCOMING: (200, body)})
    with pytest.raises(NovaPostUkraineKeyRefusedError):
        await _client(session).async_get_incoming(SINCE, UNTIL)
    body = {"success": False, "errors": [], "errorCodes": [123, True]}
    session = FakeSession({INCOMING: (200, body)})
    with pytest.raises(NovaPostAccountApiError) as err:
        await _client(session).async_get_incoming(SINCE, UNTIL)
    assert str(err.value).endswith("error codes 123")


async def test_nothing_secret_is_logged(caplog):
    """No request URL, key or JWT reaches a log line or exception text."""
    caplog.set_level(logging.DEBUG)
    session = FakeSession(
        {
            AUTH: jwt_answer(),
            SHIPMENTS_OUT: aiohttp.ClientConnectionError(f"https://x/?apiKey={KEY}"),
        }
    )
    client = _client(session)
    token = await client.async_authorize()
    with pytest.raises(NovaPostAccountApiError) as err:
        await client.async_get_shipments("outgoing")
    for text in (caplog.text, str(err.value)):
        assert KEY not in text
        assert token not in text
        assert "https://" not in text


@pytest.mark.parametrize(
    "answer",
    [
        # Live: a valid key gets this with some User-Agents.
        (403, {"errors": {"errorMessage": []}}),
        (403, None),
        (403, {}),
        (403, {"errors": {"errorMessage": "Forbidden"}}),
    ],
)
async def test_authorize_a_403_without_a_refusal_is_an_ordinary_failure(answer):
    client = _client(FakeSession({AUTH: answer}))
    with pytest.raises(NovaPostAccountApiError) as err:
        await client.async_authorize()
    assert not isinstance(err.value, NovaPostAccountAuthError)
    assert err.value.status_code == 403
