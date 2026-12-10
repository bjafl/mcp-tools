import asyncio
import base64
import json

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from google.auth.exceptions import RefreshError
from google.oauth2 import service_account

from mcp_google_shop.auth import CredentialsError, TokenProvider, parse_service_account

SECRET = "SUPER-SECRET-KEY-MATERIAL"
INFO = {
    "type": "service_account",
    "client_email": "reader@example.iam.gserviceaccount.com",
    "private_key": SECRET,
    "token_uri": "https://oauth2.googleapis.com/token",
}


@pytest.fixture(scope="module")
def valid_info():
    """A throwaway key generated per run, so no key is stored in the repo."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    return {**INFO, "private_key": pem.decode()}


def test_parse_accepts_raw_json():
    assert parse_service_account(f"  {json.dumps(INFO)}\n") == INFO


def test_parse_accepts_base64_with_line_breaks():
    assert parse_service_account(base64.encodebytes(json.dumps(INFO).encode()).decode()) == INFO


@pytest.mark.parametrize(
    "raw",
    [
        '{"private_key": "' + SECRET,
        SECRET + "!",
        base64.b64encode(SECRET.encode()).decode(),
        base64.b64encode(b"\xff\xfe" + SECRET.encode()).decode(),
        json.dumps({"private_key": SECRET}),
        base64.b64encode(json.dumps([SECRET]).encode()).decode(),
    ],
)
def test_parse_errors_never_contain_the_input(raw):
    with pytest.raises(CredentialsError) as exc_info:
        parse_service_account(raw)
    assert SECRET not in str(exc_info.value)
    assert exc_info.value.__suppress_context__ or exc_info.value.__context__ is None


def test_bad_private_key_is_reported_without_key_material():
    with pytest.raises(CredentialsError) as exc_info:
        TokenProvider(INFO)
    assert SECRET not in str(exc_info.value)


def test_token_is_refreshed_once_per_scope(monkeypatch, valid_info):
    refreshed = []

    def fake_refresh(self, request):
        refreshed.append(tuple(self.scopes))
        self.token = f"token-{self.scopes[0]}"

    monkeypatch.setattr(service_account.Credentials, "refresh", fake_refresh)

    async def run():
        provider = TokenProvider(valid_info)
        return await asyncio.gather(provider.token("a"), provider.token("a"), provider.token("b"))

    assert asyncio.run(run()) == ["token-a", "token-a", "token-b"]
    assert sorted(refreshed) == [("a",), ("b",)]


def test_expired_token_is_refreshed(monkeypatch, valid_info):
    count = 0

    def fake_refresh(self, request):
        nonlocal count
        count += 1
        self.token = f"token-{count}"

    monkeypatch.setattr(service_account.Credentials, "refresh", fake_refresh)

    async def run():
        provider = TokenProvider(valid_info)
        first = await provider.token("a")
        provider._scoped["a"].token = None  # google-auth reports valid=False, as when expired
        return first, await provider.token("a")

    assert asyncio.run(run()) == ("token-1", "token-2")


def test_refresh_failure_is_wrapped(monkeypatch, valid_info):
    def fake_refresh(self, request):
        raise RefreshError("invalid_grant", {"assertion": SECRET})

    monkeypatch.setattr(service_account.Credentials, "refresh", fake_refresh)
    with pytest.raises(CredentialsError) as exc_info:
        asyncio.run(TokenProvider(valid_info).token("a"))
    assert "RefreshError" in str(exc_info.value)
    assert SECRET not in str(exc_info.value)
