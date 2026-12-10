import asyncio
import base64
import json

from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request
from google.oauth2 import service_account
from mcp.server.mcpserver.exceptions import ToolError

REQUIRED_FIELDS = ("client_email", "private_key", "token_uri")


class CredentialsError(ToolError):
    """Credentials are missing, malformed or rejected. Messages never include key material."""


def parse_service_account(raw: str) -> dict:
    """Parse a service account key given as raw JSON or as base64-encoded JSON."""
    text = raw.strip()
    # Errors are raised `from None`: JSON/base64 exceptions carry the input document.
    if not text.startswith("{"):
        try:
            text = base64.b64decode("".join(text.split()), validate=True).decode("utf-8")
        except ValueError:
            raise CredentialsError("the value is neither JSON nor valid base64") from None
    try:
        info = json.loads(text)
    except ValueError:
        raise CredentialsError("the value does not contain valid JSON") from None
    if not isinstance(info, dict):
        raise CredentialsError("the JSON is not an object")
    missing = [field for field in REQUIRED_FIELDS if not info.get(field)]
    if missing:
        raise CredentialsError(f"not a service account key, missing: {', '.join(missing)}")
    return info


class TokenProvider:
    """Hands out access tokens per scope, refreshing them when they are about to expire."""

    def __init__(self, info: dict):
        try:
            self._base = service_account.Credentials.from_service_account_info(info)
        except (ValueError, GoogleAuthError):
            raise CredentialsError("the private key could not be loaded") from None
        self._scoped: dict[str, service_account.Credentials] = {}
        self._lock = asyncio.Lock()

    async def token(self, scope: str) -> str:
        async with self._lock:
            credentials = self._scoped.get(scope)
            if credentials is None:
                credentials = self._scoped[scope] = self._base.with_scopes([scope])
            if not credentials.valid:
                try:
                    # google-auth is synchronous; keep it off the event loop.
                    await asyncio.to_thread(credentials.refresh, Request())
                except GoogleAuthError as exc:
                    raise CredentialsError(
                        f"Google did not issue an access token ({type(exc).__name__}). Check that the "
                        "service account key is still active and that the server can reach Google."
                    ) from None
            return credentials.token
