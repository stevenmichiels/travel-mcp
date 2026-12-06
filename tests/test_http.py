from __future__ import annotations

from typing import Any

import pytest
from starlette.testclient import TestClient

from travel_mcp import server as server_module
from travel_mcp.server import http_app, main_http

SECRET = "0123456789abcdef" * 4
HOST = "app-travel-mcp.example.belgiumcentral.azurecontainerapps.io"
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
}
LIST_TOOLS = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}


def post(client: TestClient, path: str, body: dict[str, Any], host: str = HOST) -> Any:
    headers = {"Host": host, "Accept": "application/json, text/event-stream"}
    return client.post(path, json=body, headers=headers)


def test_the_secret_path_serves_mcp() -> None:
    with TestClient(http_app(SECRET, HOST)) as client:
        initialize = post(client, f"/{SECRET}/mcp", INITIALIZE)
        tools = post(client, f"/{SECRET}/mcp", LIST_TOOLS)

    assert initialize.status_code == 200
    assert initialize.json()["result"]["serverInfo"]["name"] == "Travel"
    assert tools.status_code == 200
    assert {tool["name"] for tool in tools.json()["result"]["tools"]} == {
        "search_flights",
        "search_multi_city",
        "get_next_flights",
        "get_booking_options",
        "search_hotels",
        "get_more_hotels",
        "get_hotel_details",
        "search_ferries",
    }


@pytest.mark.parametrize("path", ["/mcp", "/", f"/{SECRET}", f"/{SECRET[:-1]}/mcp", f"/x{SECRET}/mcp"])
def test_any_other_path_is_not_found(path: str) -> None:
    with TestClient(http_app(SECRET, HOST)) as client:
        response = post(client, path, INITIALIZE)

    assert response.status_code == 404


def test_another_host_is_rejected() -> None:
    with TestClient(http_app(SECRET, HOST)) as client:
        response = post(client, f"/{SECRET}/mcp", INITIALIZE, host="evil.example.com")

    assert response.status_code == 421


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"TRAVEL_MCP_HOST": HOST},
        {"TRAVEL_MCP_PATH": SECRET},
        {"TRAVEL_MCP_PATH": "too-short", "TRAVEL_MCP_HOST": HOST},
        {"TRAVEL_MCP_PATH": SECRET[:-1] + "/", "TRAVEL_MCP_HOST": HOST},
    ],
)
def test_main_http_refuses_to_start_without_a_valid_configuration(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str]
) -> None:
    for name in ("TRAVEL_MCP_PATH", "TRAVEL_MCP_HOST"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(server_module.uvicorn, "run", lambda *args, **kwargs: pytest.fail("must not start"))

    with pytest.raises(SystemExit) as excinfo:
        main_http()

    assert SECRET not in str(excinfo.value)


def test_main_http_serves_without_access_logs(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setenv("TRAVEL_MCP_PATH", SECRET)
    monkeypatch.setenv("TRAVEL_MCP_HOST", HOST)
    monkeypatch.setattr(server_module.uvicorn, "run", lambda app, **kwargs: calls.append(kwargs))

    main_http()

    # An access log would write every request path, and with it the secret.
    assert calls == [{"host": "0.0.0.0", "port": 8000, "access_log": False, "log_level": "warning"}]
