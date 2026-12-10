import asyncio
import re
from typing import Protocol

import httpx
from mcp.server.mcpserver.exceptions import ToolError

MERCHANT_BASE = "https://merchantapi.googleapis.com"
ANALYTICS_BASE = "https://analyticsdata.googleapis.com"
MERCHANT_SCOPE = "https://www.googleapis.com/auth/content"
ANALYTICS_SCOPE = "https://www.googleapis.com/auth/analytics.readonly"

RETRY_STATUS_CODES = {429, 500, 502, 503, 504}
MAX_ATTEMPTS = 4
MAX_RETRY_DELAY = 30.0

# The `content` scope also grants write access and has no read-only variant, so the read-only
# guarantee is enforced here. Both POST methods are queries that change nothing.
MERCHANT_READS = (
    ("GET", re.compile(r"/products/v1/accounts/\d+/products(/[A-Za-z0-9_-]+)?")),
    ("GET", re.compile(r"/accounts/v1/accounts/\d+/issues")),
    ("GET", re.compile(r"/issueresolution/v1/accounts/\d+/aggregateProductStatuses")),
    ("POST", re.compile(r"/reports/v1/accounts/\d+/reports:search")),
)
ANALYTICS_READS = (
    ("GET", re.compile(r"/v1beta/properties/\d+/metadata")),
    ("POST", re.compile(r"/v1beta/properties/\d+:runReport")),
)


class GoogleAPIError(ToolError):
    # ToolError, because the MCP SDK hides the message of any other exception from the caller.
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class Tokens(Protocol):
    async def token(self, scope: str) -> str: ...


class GoogleClient:
    def __init__(self, tokens: Tokens, transport: httpx.AsyncBaseTransport | None = None):
        self._tokens = tokens
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0), transport=transport)

    async def merchant(
        self, method: str, path: str, params: dict | None = None, body: dict | None = None
    ) -> dict:
        _require_read(MERCHANT_READS, method, path)
        return await self._request(method, MERCHANT_BASE + path, MERCHANT_SCOPE, params, body)

    async def analytics(self, method: str, path: str, body: dict | None = None) -> dict:
        _require_read(ANALYTICS_READS, method, path)
        return await self._request(method, ANALYTICS_BASE + path, ANALYTICS_SCOPE, None, body)

    async def _request(
        self, method: str, url: str, scope: str, params: dict | None, body: dict | None
    ) -> dict:
        query = {k: v for k, v in (params or {}).items() if v is not None}
        for attempt in range(MAX_ATTEMPTS):
            last_attempt = attempt == MAX_ATTEMPTS - 1
            headers = {"Authorization": f"Bearer {await self._tokens.token(scope)}"}
            try:
                response = await self._http.request(method, url, params=query, json=body, headers=headers)
            except httpx.TransportError as exc:
                if last_attempt:
                    raise GoogleAPIError(f"Could not reach Google ({type(exc).__name__})") from exc
                await asyncio.sleep(2**attempt)
                continue

            if response.status_code in RETRY_STATUS_CODES and not last_attempt:
                await asyncio.sleep(_retry_delay(response, attempt))
                continue
            if not response.is_success:
                raise _api_error(response)
            try:
                return response.json()
            except ValueError as exc:
                raise GoogleAPIError("Google returned invalid JSON", response.status_code) from exc
        raise AssertionError("unreachable")

    async def aclose(self) -> None:
        await self._http.aclose()


def _require_read(allowed: tuple, method: str, path: str) -> None:
    if not any(method == m and pattern.fullmatch(path) for m, pattern in allowed):
        raise GoogleAPIError(f"Blocked: {method} {path} is not on the read-only allowlist")


def _retry_delay(response: httpx.Response, attempt: int) -> float:
    try:
        delay = float(response.headers["retry-after"])
    except (KeyError, ValueError):
        delay = 2**attempt
    return min(max(delay, 0.0), MAX_RETRY_DELAY)


def _api_error(response: httpx.Response) -> GoogleAPIError:
    status = response.status_code
    try:
        error = response.json()["error"]
        message, reason = error.get("message", ""), error.get("status", "")
    except (ValueError, KeyError, TypeError, AttributeError):
        message, reason = "no error details returned", ""

    text = f"Google API error {status}{f' {reason}' if reason else ''}: {message}"
    if "not registered" in message.lower():
        text += (
            "\nHint: the Google Cloud project must be registered with the Merchant Center account once "
            "(developerRegistration:registerGcp, requires Admin). Giving the service account access in "
            "Merchant Center is not enough. This server cannot do it. See "
            "https://developers.google.com/merchant/api/guides/quickstart/registration"
        )
    elif status == 403:
        text += (
            "\nHint: check that the API is enabled in the Google Cloud project, and that the service account "
            "has access to this Merchant Center account or GA4 property."
        )
    return GoogleAPIError(text, status)
