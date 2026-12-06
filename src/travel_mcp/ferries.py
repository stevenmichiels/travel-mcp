"""Ferry timetables from Spain's National Access Point (NAP), read from GTFS files.

Timetables only: the files hold no prices or seats. Each feed is downloaded with the
NAP key, kept in memory and renewed after a day, since the licence
(nap.transportes.gob.es/licencia-datos) asks for current data and a "Powered by
MITRAMS" attribution. No SerpAPI search is involved.
"""

from __future__ import annotations

import csv
import io
import time
import unicodedata
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import partial
from typing import Any

import httpx
from mcp.server.mcpserver.exceptions import ToolError
from typing_extensions import NotRequired, TypedDict

from travel_mcp.client import read_api_key

DOWNLOAD_URL = "https://nap.transportes.gob.es/api/Fichero/download/{}"
# NAP file IDs. Baleària's (1527) is left out: on 2026-11-28 its last service date was
# 2025-03-31.
FEEDS = {"Fred. Olsen Express": 1528}
MAX_AGE = 86400.0
SOURCE = (
    "Powered by MITRAMS (https://www.transportes.gob.es/): raw timetable data from "
    "Spain's National Access Point, nap.transportes.gob.es."
)
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
read_nap_key = partial(read_api_key, "NAP_API_KEY", "nap-api-key", "NAP")


class FerrySearchResult(TypedDict):
    """Ferry departures on one date, earliest first, with each operator's timetable."""

    date: str
    count: int
    total_found: int
    departures: list[dict[str, Any]]
    operators: list[dict[str, Any]]
    ports: NotRequired[dict[str, list[str]]]
    note: NotRequired[str]
    source: str


@dataclass(frozen=True)
class Trip:
    route: str
    service: str
    # (stop_id, arrival, departure), in the order the ferry calls, in seconds after the
    # start of the service day; past 24:00 means the next day.
    stops: tuple[tuple[str, int, int], ...]


@dataclass
class Feed:
    operator: str
    url: str
    updated: str
    last_date: str
    ports: dict[str, str]
    trips: list[Trip]
    weekly: dict[str, tuple[frozenset[int], date, date]]
    added: dict[str, set[date]]
    removed: dict[str, set[date]]
    loaded: float

    def runs(self, service: str, day: date) -> bool:
        if day in self.removed.get(service, ()):
            return False
        if day in self.added.get(service, ()):
            return True
        pattern = self.weekly.get(service)
        return bool(pattern) and pattern[1] <= day <= pattern[2] and day.weekday() in pattern[0]


def _day(value: str) -> date:
    return datetime.strptime(value.strip(), "%Y%m%d").date()


def _seconds(value: str) -> int:
    hours, minutes, seconds = (int(part) for part in value.strip().split(":"))
    return hours * 3600 + minutes * 60 + seconds


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(char for char in decomposed if not unicodedata.combining(char)).casefold().strip()


def parse_feed(operator: str, content: bytes, loaded: float) -> Feed:
    """Read the parts of a GTFS zip that a departure search needs."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
        names = set(archive.namelist())

        def rows(member: str) -> list[dict[str, str]]:
            if member not in names:
                return []
            with archive.open(member) as handle:
                return list(csv.DictReader(io.TextIOWrapper(handle, encoding="utf-8-sig")))

        agency = rows("agency.txt")[0]
        routes = {row["route_id"]: row.get("route_long_name") or row["route_short_name"]
                  for row in rows("routes.txt")}
        ports = {row["stop_id"]: row["stop_name"].strip() for row in rows("stops.txt")}
        calls: dict[str, list[tuple[int, str, int, int]]] = {}
        for row in rows("stop_times.txt"):
            calls.setdefault(row["trip_id"], []).append((
                int(row["stop_sequence"]), row["stop_id"],
                _seconds(row["arrival_time"]), _seconds(row["departure_time"]),
            ))
        # A trip on a route that routes.txt lacks is left out rather than failing the feed:
        # Fred. Olsen's file of 2026-12-03 had two, which also called at unknown stops.
        trips = [
            Trip(routes[row["route_id"]], row["service_id"],
                 tuple(call[1:] for call in sorted(calls[row["trip_id"]])))
            for row in rows("trips.txt") if row["trip_id"] in calls and row["route_id"] in routes
        ]
        weekly = {
            row["service_id"]: (
                frozenset(index for index, name in enumerate(WEEKDAYS) if row[name].strip() == "1"),
                _day(row["start_date"]), _day(row["end_date"]),
            )
            for row in rows("calendar.txt")
        }
        added: dict[str, set[date]] = {}
        removed: dict[str, set[date]] = {}
        for row in rows("calendar_dates.txt"):
            target = added if row["exception_type"].strip() == "1" else removed
            target.setdefault(row["service_id"], set()).add(_day(row["date"]))
        ends = [end for _, _, end in weekly.values()] + [day for days in added.values() for day in days]
        year, month, day = max(info.date_time for info in archive.infolist())[:3]
    except (zipfile.BadZipFile, KeyError, IndexError, ValueError, csv.Error, UnicodeDecodeError):
        raise ToolError(f"The {operator} timetable from the NAP could not be read.") from None
    if not trips or not ends:
        raise ToolError(f"The {operator} timetable from the NAP has no trips.")
    return Feed(operator, agency.get("agency_url", ""), f"{year:04d}-{month:02d}-{day:02d}",
                max(ends).isoformat(), ports, trips, weekly, added, removed, loaded)


def departures(feed: Feed, origins: set[str], destinations: set[str], day: date) -> list[dict[str, Any]]:
    """Legs from an origin port to a later destination port that leave on `day`.

    A trip of the day before counts too when it leaves after 24:00.
    """
    found = []
    for service_day in (day - timedelta(days=1), day):
        start = datetime.combine(service_day, datetime.min.time())
        for trip in feed.trips:
            if not feed.runs(trip.service, service_day):
                continue
            for index, (origin, _, leave) in enumerate(trip.stops):
                departure = start + timedelta(seconds=leave)
                if origin not in origins or departure.date() != day:
                    continue
                for destination, arrive, _ in trip.stops[index + 1:]:
                    if destination in destinations:
                        arrival = start + timedelta(seconds=arrive)
                        found.append({
                            "operator": feed.operator,
                            "route": trip.route,
                            "from": feed.ports[origin],
                            "to": feed.ports[destination],
                            "departure": departure.strftime("%Y-%m-%d %H:%M"),
                            "arrival": arrival.strftime("%Y-%m-%d %H:%M"),
                            "duration_min": (arrive - leave) // 60,
                        })
                        break
    return found


class FerryTimetables:
    """The NAP feeds, downloaded on first use and again once they are a day old."""

    def __init__(
        self,
        key: Callable[[], str] = read_nap_key,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.key, self.transport, self.clock = key, transport, clock
        self.feeds: dict[str, Feed] = {}

    async def _download(self, operator: str, file_id: int) -> bytes:
        api_key = self.key()
        # No redirects: the key goes to the NAP only, in a header, never in a URL.
        async with httpx.AsyncClient(timeout=60, transport=self.transport) as client:
            try:
                response = await client.get(DOWNLOAD_URL.format(file_id), headers={"ApiKey": api_key})
            except httpx.RequestError:
                raise ToolError("Unable to reach the NAP (nap.transportes.gob.es).") from None
        if response.status_code in (401, 403):
            raise ToolError("The NAP refused the API key.")
        if response.status_code != 200:
            raise ToolError(f"The NAP download of the {operator} timetable failed "
                            f"with status {response.status_code}.")
        return response.content

    async def load(self) -> list[Feed]:
        for operator, file_id in FEEDS.items():
            feed = self.feeds.get(operator)
            if feed is None or self.clock() - feed.loaded >= MAX_AGE:
                content = await self._download(operator, file_id)
                self.feeds[operator] = parse_feed(operator, content, self.clock())
        return list(self.feeds.values())

    async def search(self, origin: str, destination: str, day: date, max_results: int) -> FerrySearchResult:
        feeds = await self.load()
        ports = {feed.operator: sorted(set(feed.ports.values())) for feed in feeds}
        matches = []
        for name in (origin, destination):
            wanted = _fold(name)
            found = {feed.operator: {stop for stop, port in feed.ports.items()
                                     if wanted and wanted in _fold(port)} for feed in feeds}
            if not any(found.values()):
                listed = "; ".join(f"{operator}: {', '.join(names)}" for operator, names in ports.items())
                raise ToolError(f"No ferry port matches '{name}'. Ports: {listed}.")
            matches.append(found)
        # Fred. Olsen's La Palma ferry is in the feed twice from Los Cristianos: as the
        # trip to La Gomera and as a trip that leaves La Gomera 25 minutes later. The
        # operator sells it once, so each departure keeps only its earliest arrival.
        legs: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        for feed in feeds:
            for leg in departures(feed, matches[0][feed.operator], matches[1][feed.operator], day):
                key = (leg["operator"], leg["from"], leg["to"], leg["departure"])
                if key not in legs or leg["arrival"] < legs[key]["arrival"]:
                    legs[key] = leg
        found = sorted(
            legs.values(),
            key=lambda leg: (leg["departure"], leg["arrival"], leg["operator"]),
        )
        result: FerrySearchResult = {
            "date": day.isoformat(),
            "count": min(len(found), max_results),
            "total_found": len(found),
            "departures": found[:max_results],
            "operators": [
                {"name": feed.operator, "url": feed.url, "timetable_updated": feed.updated,
                 "timetable_until": feed.last_date}
                for feed in feeds
            ],
            "source": SOURCE,
        }
        if not found:
            result["ports"] = ports
        # A trip past midnight can leave the day after the last service date, so this
        # only explains an empty list.
        if not found and all(day.isoformat() > feed.last_date for feed in feeds):
            until = max(feed.last_date for feed in feeds)
            result["note"] = (
                f"The timetables run until {until} and do not cover {day.isoformat()} yet. The "
                "empty list does not mean that no ferry sails that day; check the operator's site."
            )
        return result
