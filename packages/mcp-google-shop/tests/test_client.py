import asyncio

import httpx
import pytest

import mcp_google_shop.client as client_mod
from mcp_google_shop.client import ANALYTICS_SCOPE, MERCHANT_SCOPE, GoogleAPIError, GoogleClient

PRODUCTS = "/products/v1/accounts/1/products"


class FakeTokens:
    def __init__(self):
        self.scopes = []

    async def token(self, scope):
        self.scopes.append(scope)
        return "test-token"


@pytest.fixture
def sleeps(monkeypatch):
    recorded = []

    async def fake_sleep(seconds):
        recorded.append(seconds)

    monkeypatch.setattr(client_mod.asyncio, "sleep", fake_sleep)
    return recorded


def make_client(*responses):
    """A client that answers with `responses` in order. Exceptions are raised."""
    queue, requests, tokens = list(responses), [], FakeTokens()

    def handler(request):
        requests.append(request)
        response = queue.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    return GoogleClient(tokens, transport=httpx.MockTransport(handler)), requests, tokens


def error(status, message="nope", reason="SOME_STATUS", **kwargs):
    return httpx.Response(status, json={"error": {"message": message, "status": reason}}, **kwargs)


def test_merchant_request_has_token_and_skips_empty_params():
    client, requests, tokens = make_client(httpx.Response(200, json={"products": []}))
    result = asyncio.run(client.merchant("GET", PRODUCTS, params={"pageSize": 5, "pageToken": None}))
    assert result == {"products": []}
    assert str(requests[0].url) == f"https://merchantapi.googleapis.com{PRODUCTS}?pageSize=5"
    assert requests[0].headers["authorization"] == "Bearer test-token"
    assert tokens.scopes == [MERCHANT_SCOPE]


def test_analytics_uses_readonly_scope_and_host():
    client, requests, tokens = make_client(httpx.Response(200, json={}))
    asyncio.run(client.analytics("POST", "/v1beta/properties/2:runReport", body={"limit": "1"}))
    assert str(requests[0].url) == "https://analyticsdata.googleapis.com/v1beta/properties/2:runReport"
    assert tokens.scopes == [ANALYTICS_SCOPE]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/products/v1/accounts/1/productInputs:insert"),
        ("DELETE", "/products/v1/accounts/1/productInputs/abc"),
        ("PATCH", "/products/v1/accounts/1/productInputs/abc"),
        ("POST", PRODUCTS),
        ("DELETE", "/accounts/v1/accounts/1"),
        ("POST", "/accounts/v1/accounts/1/developerRegistration:registerGcp"),
        ("POST", "/issueresolution/v1/accounts/1:triggeraction"),
        ("GET", f"{PRODUCTS}/../productInputs"),
        ("GET", f"{PRODUCTS}?x=1"),
        ("GET", f"{PRODUCTS}\n"),
    ],
)
def test_anything_but_listed_reads_is_blocked_before_a_token_is_fetched(method, path):
    client, requests, tokens = make_client()
    with pytest.raises(GoogleAPIError, match="allowlist"):
        asyncio.run(client.merchant(method, path))
    assert requests == []
    assert tokens.scopes == []


def test_analytics_blocks_audience_export_creation():
    client, requests, _ = make_client()
    with pytest.raises(GoogleAPIError, match="allowlist"):
        asyncio.run(client.analytics("POST", "/v1beta/properties/2/audienceExports"))
    assert requests == []


def test_retries_on_server_errors_and_network_errors(sleeps):
    client, requests, _ = make_client(
        error(503), httpx.ConnectError("down"), httpx.Response(200, json={"ok": True})
    )
    assert asyncio.run(client.merchant("GET", PRODUCTS)) == {"ok": True}
    assert len(requests) == 3
    assert sleeps == [1, 2]


def test_retry_after_is_honoured_but_capped(sleeps):
    client, _, _ = make_client(
        error(429, headers={"retry-after": "7"}),
        error(429, headers={"retry-after": "9999"}),
        httpx.Response(200, json={}),
    )
    asyncio.run(client.merchant("GET", PRODUCTS))
    assert sleeps == [7.0, 30.0]


def test_gives_up_with_googles_message(sleeps):
    client, requests, _ = make_client(*[error(429, "Quota exceeded", "RESOURCE_EXHAUSTED") for _ in range(4)])
    with pytest.raises(GoogleAPIError, match="429 RESOURCE_EXHAUSTED: Quota exceeded") as exc_info:
        asyncio.run(client.merchant("GET", PRODUCTS))
    assert exc_info.value.status_code == 429
    assert len(requests) == 4


def test_network_error_on_every_attempt(sleeps):
    client, _, _ = make_client(*[httpx.ConnectError("down") for _ in range(4)])
    with pytest.raises(GoogleAPIError, match="Could not reach Google"):
        asyncio.run(client.merchant("GET", PRODUCTS))


def test_unregistered_project_gets_a_hint_and_no_retry(sleeps):
    message = "GCP project with id x and number 1 is not registered with the merchant account."
    client, requests, _ = make_client(error(401, message, "UNAUTHENTICATED"))
    with pytest.raises(GoogleAPIError, match="registerGcp"):
        asyncio.run(client.merchant("GET", PRODUCTS))
    assert len(requests) == 1


def test_permission_denied_gets_a_hint():
    client, _, _ = make_client(error(403))
    with pytest.raises(GoogleAPIError, match="service account has access"):
        asyncio.run(client.merchant("GET", PRODUCTS))


def test_non_json_error_body():
    client, _, _ = make_client(httpx.Response(404, text="<html>"))
    with pytest.raises(GoogleAPIError, match="404: no error details"):
        asyncio.run(client.merchant("GET", PRODUCTS))
