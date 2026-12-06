"""Async client for SerpAPI's search engines, and the key lookup it shares with the NAP."""

from __future__ import annotations

import logging
import os
import subprocess
from types import TracebackType
from typing import Any

import httpx
from mcp.server.mcpserver.exceptions import ToolError

API_URL = "https://serpapi.com/search"
KEYCHAIN_SERVICE = "serpapi-api-key"
# Set in the container, from its secret store; on the Mac the Keychain holds the key.
ENV_KEY = "SERPAPI_API_KEY"

# SerpAPI takes api_key as a query parameter, and httpx logs every request URL
# at INFO. Keep both HTTP loggers quiet so the key never reaches stderr logs.
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)


class SerpAPIError(ToolError):
    """An error whose message reaches the model; it never contains the API key.

    As a ToolError, the MCP SDK passes its message on; any other exception reaches
    the model only as "Error executing tool <name>".
    """


def read_keychain_key(service: str = KEYCHAIN_SERVICE, label: str = "SerpAPI") -> str:
    """Return the key stored as a generic password under `service` in the login Keychain."""
    try:
        result = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s", service, "-w"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ToolError(f"Could not run /usr/bin/security to read the {label} key.") from None

    key = result.stdout.strip()
    if result.returncode != 0 or not key:
        raise ToolError(
            f"No {label} key found in the macOS Keychain under service '{service}'. "
            f'Store it with: security add-generic-password -U -a "$USER" -s {service} -w'
        )
    return key


def read_api_key(
    env: str = ENV_KEY, service: str = KEYCHAIN_SERVICE, label: str = "SerpAPI"
) -> str:
    """Return the key from the variable `env` when it is set, otherwise from the Keychain."""
    value = os.environ.get(env)
    if value is None:
        return read_keychain_key(service, label)
    if not value.strip():
        raise ToolError(f"{env} is set but empty.")
    return value.strip()


class SerpApiClient:
    """Small, credential-safe wrapper around SerpAPI's search endpoint."""

    def __init__(
        self,
        api_key: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 90.0,
    ) -> None:
        key = api_key.strip()
        if not key:
            raise ValueError("SerpAPI key must not be empty.")
        self._api_key = key
        self._client = httpx.AsyncClient(
            headers={"Accept": "application/json"},
            timeout=timeout,
            transport=transport,
        )

    @classmethod
    def from_configured_key(cls) -> SerpApiClient:
        return cls(read_api_key())

    async def __aenter__(self) -> SerpApiClient:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self._client.aclose()

    async def search(self, engine: str, params: dict[str, str]) -> dict[str, Any]:
        """Run one search with the given engine; each call uses one search from the quota."""
        query = {**params, "engine": engine, "api_key": self._api_key}
        try:
            response = await self._client.get(API_URL, params=query)
        except httpx.RequestError:
            raise SerpAPIError("Unable to reach SerpAPI.") from None

        try:
            payload = response.json()
        except ValueError:
            payload = None

        if isinstance(payload, dict) and isinstance(payload.get("error"), str):
            message = payload["error"].replace(self._api_key, "***")
            raise SerpAPIError(f"SerpAPI: {message}")
        if response.is_error:
            raise SerpAPIError(
                f"SerpAPI request failed with status {response.status_code}."
            )
        if not isinstance(payload, dict):
            raise SerpAPIError("SerpAPI returned an unexpected response.")
        return payload
