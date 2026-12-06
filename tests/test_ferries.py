from __future__ import annotations

import io
import zipfile
from typing import Any

import httpx
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

from travel_mcp.client import SerpApiClient
from travel_mcp.ferries import MAX_AGE, FerryTimetables
from travel_mcp.server import SearchLimit, create_server

KEY = "nap-key-that-must-stay-private"
# A small feed in the shape of Fred. Olsen's: weekly services in calendar.txt, and one
# Christmas service in calendar_dates.txt that replaces the weekday one.
FILES = {
    "agency.txt": "agency_id,agency_name,agency_url,agency_timezone\n"
                  "FO,Fred. Olsen Express,http://www.fredolsen.es/,Europe/London\n",
    "routes.txt": "route_id,agency_id,route_short_name,route_long_name,route_type\n"
                  "1,FO,Fred. Olsen Express,Tenerife - La Gomera,4\n"
                  "5,FO,Fred. Olsen Express,Tenerife - La Palma,4\n",
    "stops.txt": "stop_id,stop_name,stop_lat,stop_lon\n"
                 "1,Los Cristianos,28.04,-16.71\n"
                 "2,San Sebastian de La Gomera,28.08,-17.10\n"
                 "7,Santa Cruz de La Palma,28.67,-17.76\n",
    "calendar.txt": "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
                    "W,1,1,1,1,1,0,0,20261130,20261231\n",
    "calendar_dates.txt": "service_id,date,exception_type\n"
                          "W,20261225,2\n"
                          "X,20261225,1\n",
    "trips.txt": "route_id,service_id,trip_id\n"
                 "1,W,out\n1,W,back\n1,W,late\n5,X,palma\n5,W,via\n",
    "stop_times.txt": "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                      "out,09:00:00,09:00:00,1,1\nout,09:50:00,09:50:00,2,2\n"
                      # The same ferry as "out", which leaves La Gomera for La Palma.
                      "via,09:00:00,09:00:00,1,1\nvia,10:15:00,10:15:00,2,2\nvia,12:00:00,12:00:00,7,3\n"
                      "back,10:30:00,10:30:00,2,1\nback,11:20:00,11:20:00,1,2\n"
                      "late,24:30:00,24:30:00,1,1\nlate,25:20:00,25:20:00,2,2\n"
                      "palma,23:30:00,23:30:00,1,1\npalma,24:20:00,24:25:00,2,2\npalma,26:00:00,26:00:00,7,3\n",
}


def gtfs_zip(files: dict[str, str] = FILES) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, text in files.items():
            archive.writestr(zipfile.ZipInfo(name, date_time=(2026, 11, 27, 9, 10, 18)), text)
    return buffer.getvalue()


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class FakeNap:
    """Answers NAP downloads in order and records each request."""

    def __init__(self, *responses: httpx.Response | Exception, key: str | Exception = KEY) -> None:
        self.responses = list(responses) or [httpx.Response(200, content=gtfs_zip())]
        self.requests: list[httpx.Request] = []
        self.key = key
        self.clock = FakeClock()
        self.limits = [SearchLimit(40, 3600, "hour"), SearchLimit(120, 86400, "day")]

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        response = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(response, Exception):
            raise response
        return response

    def read_key(self) -> str:
        if isinstance(self.key, Exception):
            raise self.key
        return self.key

    def client(self) -> Client:
        ferries = FerryTimetables(self.read_key, transport=httpx.MockTransport(self.handler), clock=self.clock)
        serpapi = httpx.MockTransport(lambda request: httpx.Response(500))
        return Client(create_server(lambda: SerpApiClient("serp-key", transport=serpapi), self.limits, ferries))


async def search(client: Client, origin: str, destination: str, date: str, **extra: Any) -> Any:
    return await client.call_tool(
        "search_ferries", {"origin": origin, "destination": destination, "date": date, **extra}
    )


async def test_a_search_downloads_with_the_key_in_a_header_and_lists_departures() -> None:
    nap = FakeNap()
    async with nap.client() as client:
        result = await search(client, "los cristianos", "Gomera", "2026-12-01")

    request = nap.requests[0]
    assert str(request.url) == "https://nap.transportes.gob.es/api/Fichero/download/1528"
    assert request.headers["ApiKey"] == KEY
    assert KEY not in str(request.url)
    content = result.structured_content
    assert content["date"] == "2026-12-01"
    # The 24:30 trip of Monday 30 November leaves early on Tuesday 1 December.
    assert content["departures"] == [
        {"operator": "Fred. Olsen Express", "route": "Tenerife - La Gomera", "from": "Los Cristianos",
         "to": "San Sebastian de La Gomera", "departure": "2026-12-01 00:30",
         "arrival": "2026-12-01 01:20", "duration_min": 50},
        {"operator": "Fred. Olsen Express", "route": "Tenerife - La Gomera", "from": "Los Cristianos",
         "to": "San Sebastian de La Gomera", "departure": "2026-12-01 09:00",
         "arrival": "2026-12-01 09:50", "duration_min": 50},
    ]
    assert (content["count"], content["total_found"]) == (2, 2)
    assert content["operators"] == [{
        "name": "Fred. Olsen Express", "url": "http://www.fredolsen.es/",
        "timetable_updated": "2026-11-27", "timetable_until": "2026-12-31",
    }]
    assert content["source"].startswith("Powered by MITRAMS (https://www.transportes.gob.es/)")
    assert "ports" not in content


async def test_the_feed_is_kept_for_a_day_then_downloaded_again() -> None:
    nap = FakeNap()
    async with nap.client() as client:
        await search(client, "Cristianos", "Gomera", "2026-12-01")
        nap.clock.now += MAX_AGE - 1
        await search(client, "Gomera", "Cristianos", "2026-12-02")
        assert len(nap.requests) == 1
        nap.clock.now += 1
        await search(client, "Gomera", "Cristianos", "2026-12-02")

    assert len(nap.requests) == 2


async def test_calendar_dates_add_and_remove_services() -> None:
    nap = FakeNap()
    async with nap.client() as client:
        christmas = await search(client, "Cristianos", "Gomera", "2026-12-25")
        sunday = await search(client, "Cristianos", "Gomera", "2026-12-06")

    # On Christmas only Thursday's 24:30 trip and the La Palma ferry, which calls at
    # La Gomera, leave; the weekday service of the 25th does not run.
    assert [(leg["route"], leg["departure"]) for leg in christmas.structured_content["departures"]] == [
        ("Tenerife - La Gomera", "2026-12-25 00:30"),
        ("Tenerife - La Palma", "2026-12-25 23:30"),
    ]
    empty = sunday.structured_content
    assert empty["departures"] == [] and empty["total_found"] == 0
    assert empty["ports"] == {"Fred. Olsen Express": [
        "Los Cristianos", "San Sebastian de La Gomera", "Santa Cruz de La Palma",
    ]}
    assert "note" not in empty


async def test_a_date_after_the_timetable_says_it_is_not_covered_yet() -> None:
    nap = FakeNap()
    async with nap.client() as client:
        later = await search(client, "Cristianos", "Gomera", "2027-03-01")

    content = later.structured_content
    assert content["departures"] == [] and content["operators"][0]["timetable_until"] == "2026-12-31"
    assert content["note"] == (
        "The timetables run until 2026-12-31 and do not cover 2027-03-01 yet. The empty "
        "list does not mean that no ferry sails that day; check the operator's site."
    )


async def test_every_leg_of_a_longer_trip_counts_on_the_day_it_leaves() -> None:
    nap = FakeNap()
    async with nap.client() as client:
        whole = await search(client, "Cristianos", "La Palma", "2026-12-25")
        middle_on_25th = await search(client, "Gomera", "Palma", "2026-12-25")
        middle_on_26th = await search(client, "Gomera", "Palma", "2026-12-26")

    assert [(leg["departure"], leg["arrival"], leg["duration_min"])
            for leg in whole.structured_content["departures"]] == [("2026-12-25 23:30", "2026-12-26 02:00", 150)]
    assert middle_on_25th.structured_content["departures"] == []
    assert [(leg["departure"], leg["arrival"], leg["duration_min"])
            for leg in middle_on_26th.structured_content["departures"]] == [("2026-12-26 00:25", "2026-12-26 02:00", 95)]


async def test_a_departure_listed_by_two_trips_keeps_its_earliest_arrival() -> None:
    nap = FakeNap()
    async with nap.client() as client:
        gomera = await search(client, "Cristianos", "Gomera", "2026-12-02")
        palma = await search(client, "Cristianos", "Palma", "2026-12-02")

    assert [(leg["route"], leg["departure"], leg["arrival"])
            for leg in gomera.structured_content["departures"]] == [
        ("Tenerife - La Gomera", "2026-12-02 00:30", "2026-12-02 01:20"),
        ("Tenerife - La Gomera", "2026-12-02 09:00", "2026-12-02 09:50"),
    ]
    assert [(leg["route"], leg["departure"], leg["arrival"])
            for leg in palma.structured_content["departures"]] == [
        ("Tenerife - La Palma", "2026-12-02 09:00", "2026-12-02 12:00"),
    ]


async def test_a_trip_on_a_route_missing_from_routes_txt_is_skipped() -> None:
    # Fred. Olsen's file of 2026-12-03 has two trips on route 10, which routes.txt lacks,
    # calling at stops that stops.txt lacks.
    files = dict(FILES)
    files["trips.txt"] += "10,W,ghost\n"
    files["stop_times.txt"] += "ghost,12:00:00,12:00:00,1,1\nghost,13:00:00,13:00:00,99,2\nghost,14:00:00,14:00:00,2,3\n"
    nap = FakeNap(httpx.Response(200, content=gtfs_zip(files)))
    async with nap.client() as client:
        result = await search(client, "Cristianos", "Gomera", "2026-12-01")

    assert [leg["departure"] for leg in result.structured_content["departures"]] == [
        "2026-12-01 00:30", "2026-12-01 09:00",
    ]


async def test_port_names_ignore_case_and_accents_and_unknown_names_list_the_ports() -> None:
    nap = FakeNap()
    async with nap.client() as client:
        accented = await search(client, "SAN SEBASTIÁN", "cristianos", "2026-12-01")
        unknown = await search(client, "Barcelona", "Cristianos", "2026-12-01")

    assert [leg["departure"] for leg in accented.structured_content["departures"]] == ["2026-12-01 10:30"]
    assert unknown.is_error
    assert unknown.content[0].text.endswith(
        "No ferry port matches 'Barcelona'. Ports: Fred. Olsen Express: Los Cristianos, "
        "San Sebastian de La Gomera, Santa Cruz de La Palma."
    )


async def test_max_results_keeps_the_earliest_departures() -> None:
    nap = FakeNap()
    async with nap.client() as client:
        result = await search(client, "Cristianos", "Gomera", "2026-12-01", max_results=1)

    content = result.structured_content
    assert (content["count"], content["total_found"]) == (1, 2)
    assert content["departures"][0]["departure"] == "2026-12-01 00:30"


async def test_invalid_input_fails_without_a_download() -> None:
    nap = FakeNap()
    async with nap.client() as client:
        bad_date = await search(client, "Cristianos", "Gomera", "1/12/2026")
        too_many = await search(client, "Cristianos", "Gomera", "2026-12-01", max_results=51)

    assert bad_date.is_error and too_many.is_error
    assert "date must be a date in YYYY-MM-DD format." in bad_date.content[0].text
    assert nap.requests == []


async def test_nap_failures_reach_the_model_without_the_key_and_count_no_search() -> None:
    cases = [
        (FakeNap(key=ToolError("No NAP key found in the macOS Keychain under service 'nap-api-key'.")),
         "No NAP key found"),
        (FakeNap(httpx.Response(401, text="Api Key was not provided.")), "The NAP refused the API key."),
        (FakeNap(httpx.Response(500)), "failed with status 500"),
        (FakeNap(httpx.Response(302, headers={"Location": f"https://elsewhere.example/?k={KEY}"})),
         "failed with status 302"),
        (FakeNap(httpx.Response(200, content=b"<html>maintenance</html>")), "could not be read"),
        (FakeNap(httpx.ConnectError(f"cannot connect with {KEY}")), "Unable to reach the NAP"),
    ]
    for nap, message in cases:
        async with nap.client() as client:
            result = await search(client, "Cristianos", "Gomera", "2026-12-01")

        text = result.content[0].text
        assert result.is_error and message in text, text
        assert KEY not in text
        assert len(nap.requests) <= 1
        assert [len(limit.times) for limit in nap.limits] == [0, 0]
