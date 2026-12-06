from __future__ import annotations

import logging
import subprocess

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from travel_mcp import client as client_module
from travel_mcp.client import (
    ENV_KEY,
    KEYCHAIN_SERVICE,
    SerpAPIError,
    SerpApiClient,
    read_api_key,
    read_keychain_key,
)

TEST_KEY = "test-key-that-must-stay-private"


def make_client(handler) -> SerpApiClient:
    return SerpApiClient(TEST_KEY, transport=httpx.MockTransport(handler))


async def test_search_sends_engine_and_key() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"best_flights": []})

    async with make_client(handler) as client:
        payload = await client.search("google_flights", {"departure_id": "BRU"})

    assert payload == {"best_flights": []}
    url = requests[0].url
    assert (url.host, url.path) == ("serpapi.com", "/search")
    assert dict(url.params) == {
        "departure_id": "BRU",
        "engine": "google_flights",
        "api_key": TEST_KEY,
    }


@pytest.mark.parametrize(
    ("status", "body", "message"),
    [
        (200, {"error": "Google hasn't returned any results for this query."}, "SerpAPI: Google hasn't"),
        (401, {"error": f"Invalid API key {TEST_KEY}."}, "SerpAPI: Invalid API key ***."),
        (500, None, "status 500"),
    ],
)
async def test_errors_never_contain_the_key(status: int, body: dict | None, message: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if body is None:
            return httpx.Response(status, text="<html>error</html>")
        return httpx.Response(status, json=body)

    async with make_client(handler) as client:
        with pytest.raises(SerpAPIError) as excinfo:
            await client.search("google_flights", {})

    assert message in str(excinfo.value)
    assert TEST_KEY not in str(excinfo.value)


async def test_network_errors_hide_the_request_url() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot connect to {request.url}", request=request)

    async with make_client(handler) as client:
        with pytest.raises(SerpAPIError, match="Unable to reach SerpAPI") as excinfo:
            await client.search("google_flights", {})

    assert excinfo.value.__cause__ is None
    assert excinfo.value.__suppress_context__


async def test_request_logging_keeps_the_key_out(caplog: pytest.LogCaptureFixture) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={})

    caplog.set_level(logging.INFO)
    async with make_client(handler) as client:
        await client.search("google_flights", {})
    assert TEST_KEY not in caplog.text

    # Control: at INFO, httpx would write the full URL, key included.
    caplog.set_level(logging.INFO, logger="httpx")
    async with make_client(handler) as client:
        await client.search("google_flights", {})
    assert TEST_KEY in caplog.text


def test_read_keychain_key_asks_security_for_the_service(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout=f"{TEST_KEY}\n", stderr="")

    monkeypatch.setattr(client_module.subprocess, "run", fake_run)

    assert read_keychain_key() == TEST_KEY
    assert calls == [["/usr/bin/security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-w"]]


def test_read_keychain_key_explains_a_missing_item(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 44, stdout="", stderr="could not be found")

    monkeypatch.setattr(client_module.subprocess, "run", fake_run)

    with pytest.raises(ToolError, match=f"No SerpAPI key .* service '{KEYCHAIN_SERVICE}'"):
        read_keychain_key()


def fail_if_called(*args: object, **kwargs: object) -> None:
    raise AssertionError("the Keychain must not be read")


def test_read_api_key_prefers_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_KEY, f" {TEST_KEY}\n")
    monkeypatch.setattr(client_module.subprocess, "run", fail_if_called)

    assert read_api_key() == TEST_KEY


def test_read_api_key_rejects_an_empty_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_KEY, "  ")
    monkeypatch.setattr(client_module.subprocess, "run", fail_if_called)

    with pytest.raises(ToolError, match=f"{ENV_KEY} is set but empty"):
        read_api_key()


def test_read_api_key_falls_back_to_the_keychain(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 0, stdout=f"{TEST_KEY}\n", stderr="")

    monkeypatch.delenv(ENV_KEY, raising=False)
    monkeypatch.setattr(client_module.subprocess, "run", fake_run)

    assert read_api_key() == TEST_KEY


def test_read_api_key_takes_another_variable_service_and_label(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return subprocess.CompletedProcess(args, 44, stdout="", stderr="could not be found")

    monkeypatch.setenv(ENV_KEY, TEST_KEY)
    monkeypatch.delenv("NAP_API_KEY", raising=False)
    monkeypatch.setattr(client_module.subprocess, "run", fake_run)

    with pytest.raises(ToolError, match="No NAP key found .* service 'nap-api-key'"):
        read_api_key("NAP_API_KEY", "nap-api-key", "NAP")
    assert calls == [["/usr/bin/security", "find-generic-password", "-s", "nap-api-key", "-w"]]
