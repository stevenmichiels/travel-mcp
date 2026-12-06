"""MCP tools for Google Flights and Google Hotels through SerpAPI, and Spanish ferry timetables."""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import time
import zlib
from collections import deque
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

import uvicorn
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import ToolAnnotations
from typing_extensions import NotRequired, TypedDict

if TYPE_CHECKING:
    from starlette.applications import Starlette

from travel_mcp.client import SerpApiClient
from travel_mcp.ferries import FerrySearchResult, FerryTimetables

ClientFactory = Callable[[], SerpApiClient]
CabinClass = Literal["economy", "premium_economy", "business", "first"]
SortBy = Literal["top", "price", "departure_time", "arrival_time", "duration", "emissions"]
MaxStops = Literal[0, 1, 2]
HotelSortBy = Literal["relevance", "lowest_price", "highest_rating", "most_reviewed"]
Amenity = Literal[
    "free_wifi", "pool", "air_conditioning", "fitness_center", "beach_access",
    "child_friendly", "pet_friendly", "free_breakfast", "free_parking", "parking",
    "indoor_pool", "outdoor_pool", "restaurant", "bar", "spa", "room_service",
    "all_inclusive", "wheelchair_accessible", "ev_charger", "kitchen", "hot_tub",
    "fireplace", "outdoor_grill", "patio", "cot",
]
PropertyType = Literal[
    "boutique_hotel", "beach_hotel", "resort", "spa_hotel", "hostel", "inn", "motel",
    "bed_and_breakfast", "apartment_hotel", "apartment", "house", "villa", "cottage",
    "chalet", "cabin", "bungalow", "gite", "holiday_village", "houseboat",
]

CABIN_CLASSES = ("economy", "premium_economy", "business", "first")
SORT_ORDERS = ("top", "price", "departure_time", "arrival_time", "duration", "emissions")
# max_stops 0, 1, 2 map to SerpAPI stops 1 (nonstop), 2 (one or fewer), 3 (two or fewer).
COUNTRY, LANGUAGE = "be", "en"
# SerpAPI needs the original search parameters with a departure or booking token, so
# each token the server hands out carries them: base64url(zlib(JSON)), a dot, and
# SerpAPI's own token. Only parameters the search tools set are accepted back.
FLIGHT_TOKEN_PARAMS = frozenset({
    "gl", "hl", "currency", "adults", "children", "travel_class", "stops", "departure_id",
    "arrival_id", "outbound_date", "return_date", "type", "sort_by", "max_price",
    "include_airlines", "exclude_airlines", "outbound_times", "return_times", "bags",
    "deep_search", "multi_city_json",
})
# A property token carries only the stay, as SerpAPI's own details links do; the
# search filters do not apply to one property.
HOTEL_TOKEN_PARAMS = frozenset({
    "gl", "hl", "currency", "q", "check_in_date", "check_out_date", "adults", "children",
    "children_ages",
})
# A next-page token carries the whole search, filters included, as SerpAPI's own
# pagination links do.
HOTEL_PAGE_PARAMS = HOTEL_TOKEN_PARAMS | {
    "sort_by", "min_price", "max_price", "rating", "hotel_class", "amenities",
    "property_types", "free_cancellation", "vacation_rentals", "bedrooms",
}
MAX_TOKEN_PARAMS_BYTES = 8192
INVALID_TOKEN = "Invalid token: pass a token exactly as a search returned it."
# Google Hotels codes: sort_by for the non-default orders, rating for a minimum rating.
HOTEL_SORT_CODES = {"lowest_price": "3", "highest_rating": "8", "most_reviewed": "13"}
RATING_CODES = {3.5: "7", 4.0: "8", 4.5: "9"}
# Hotels and vacation rentals number their amenities and property types differently;
# the codes come from serpapi.com/google-hotels-amenities, -property-types and the
# google-hotels-vacation-rentals- pages of each.
HOTEL_AMENITIES = {
    "free_parking": "1", "parking": "3", "indoor_pool": "4", "outdoor_pool": "5",
    "pool": "6", "fitness_center": "7", "restaurant": "8", "free_breakfast": "9",
    "spa": "10", "beach_access": "11", "child_friendly": "12", "bar": "15",
    "pet_friendly": "19", "room_service": "22", "free_wifi": "35",
    "air_conditioning": "40", "all_inclusive": "52", "wheelchair_accessible": "53",
    "ev_charger": "61",
}
RENTAL_AMENITIES = {
    "hot_tub": "2", "air_conditioning": "4", "outdoor_grill": "6", "fireplace": "10",
    "patio": "12", "kitchen": "15", "fitness_center": "16", "cot": "18",
    "beach_access": "20", "child_friendly": "21", "pet_friendly": "24", "free_wifi": "29",
    "pool": "32",
}
HOTEL_TYPES = {
    "beach_hotel": "12", "boutique_hotel": "13", "hostel": "14", "inn": "15", "motel": "16",
    "resort": "17", "spa_hotel": "18", "bed_and_breakfast": "19", "apartment_hotel": "21",
}
RENTAL_TYPES = {
    "apartment": "1", "bungalow": "2", "cabin": "3", "chalet": "4", "cottage": "5",
    "gite": "6", "holiday_village": "7", "house": "8", "houseboat": "9", "villa": "10",
}
PROPERTY_FIELDS = {
    "type": "type", "name": "name", "description": "description",
    "extracted_hotel_class": "hotel_class", "overall_rating": "overall_rating",
    "reviews": "reviews", "location_rating": "location_rating",
    "check_in_time": "check_in_time", "check_out_time": "check_out_time", "link": "link",
}
PRICE_FIELDS = {
    key: key for key in ("source", "official", "free_cancellation",
                         "free_cancellation_until_date", "free_cancellation_until_time")
}
DROPPED_BOOKING_KEYS = {"airline_logo", "airline_logos", "booking_request"}
SEGMENT_FIELDS = {
    "airline": "airline", "flight_number": "flight_number", "duration": "duration_min",
    "travel_class": "travel_class", "airplane": "airplane", "legroom": "legroom",
}
LAYOVER_FIELDS = {"id": "airport", "duration": "duration_min", "overnight": "overnight"}
OFFER_FIELDS = {
    "price": "price", "type": "type", "total_duration": "total_duration_min",
    "departure_token": "departure_token", "booking_token": "booking_token",
}
READ_TOOL_ANNOTATIONS = ToolAnnotations(read_only_hint=True, open_world_hint=True)
# One line on stderr per SerpAPI search, with the tool and the counts against the limits,
# so the logs show how many searches an answer took. Never the parameters, which hold
# the places and dates asked for, nor the request path, which over HTTP is the secret.
CALL_LOG = logging.getLogger("travel_mcp.calls")
CALL_LOG.setLevel(logging.INFO)


class Leg(TypedDict):
    """One leg of a multi-city trip."""

    origin: str
    destination: str
    date: str
    times: NotRequired[str]


class FlightSearchResult(TypedDict):
    """Normalized flight options, best first, then the others."""

    offers: list[dict[str, Any]]
    count: int
    total_found: int
    price_insights: dict[str, Any] | None
    google_flights_url: str | None


class BookingOptionsResult(TypedDict):
    """Booking options as SerpAPI returns them, minus logos and form posts."""

    booking_options: list[dict[str, Any]]
    google_flights_url: str | None


class HotelSearchResult(TypedDict):
    """Normalized properties in Google's order, and a token for the next page."""

    properties: list[dict[str, Any]]
    count: int
    total_found: int
    next_page_token: str | None
    google_hotels_url: str | None


class HotelDetailsResult(TypedDict):
    """One property, its prices per provider, and the featured rooms and rates."""

    property: dict[str, Any]
    prices: list[dict[str, Any]]
    rooms: list[dict[str, Any]]
    google_hotels_url: str | None


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _pick(source: Any, fields: dict[str, str]) -> dict[str, Any]:
    if not isinstance(source, dict):
        return {}
    picked = {name: source.get(api_name) for api_name, name in fields.items()}
    return {k: v for k, v in picked.items() if v is not None and not isinstance(v, (dict, list))}


def _offer(group: dict[str, Any], *, best: bool) -> dict[str, Any] | None:
    flights = _dicts(group.get("flights"))
    if not flights:
        return None
    segments = [
        {
            **_pick(flight.get("departure_airport"), {"id": "origin", "time": "departure"}),
            **_pick(flight.get("arrival_airport"), {"id": "destination", "time": "arrival"}),
            **_pick(flight, SEGMENT_FIELDS),
        }
        for flight in flights
    ]
    offer = {"best": best, "stops": len(flights) - 1, "segments": segments}
    if layovers := [_pick(item, LAYOVER_FIELDS) for item in _dicts(group.get("layovers"))]:
        offer["layovers"] = layovers
    return {**offer, **_pick(group, OFFER_FIELDS)}


def _metadata_url(payload: dict[str, Any], key: str) -> str | None:
    metadata = payload.get("search_metadata")
    url = metadata.get(key) if isinstance(metadata, dict) else None
    return url if isinstance(url, str) else None


def _search_result(payload: dict[str, Any], max_results: int) -> FlightSearchResult:
    groups = [(group, True) for group in _dicts(payload.get("best_flights"))]
    groups += [(group, False) for group in _dicts(payload.get("other_flights"))]
    offers = [offer for group, best in groups if (offer := _offer(group, best=best))]
    raw = found if isinstance(found := payload.get("price_insights"), dict) else {}
    insights = {k: raw[k] for k in ("lowest_price", "price_level", "typical_price_range") if k in raw}
    return {
        "offers": offers[:max_results],
        "count": min(len(offers), max_results),
        "total_found": len(offers),
        "price_insights": insights or None,
        "google_flights_url": _metadata_url(payload, "google_flights_url"),
    }


def _prune(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _prune(v) for k, v in value.items() if k not in DROPPED_BOOKING_KEYS}
    if isinstance(value, list):
        return [_prune(item) for item in value]
    return value


def _date(value: str, name: str) -> str:
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        raise ToolError(f"{name} must be a date in YYYY-MM-DD format.") from None
    return value


def _wrap_token(params: dict[str, str], serpapi_token: str) -> str:
    packed = zlib.compress(json.dumps(params, separators=(",", ":")).encode(), 9)
    return base64.urlsafe_b64encode(packed).decode().rstrip("=") + "." + serpapi_token


def _unwrap_token(token: str, allowed: frozenset[str]) -> tuple[dict[str, str], str]:
    packed, _, serpapi_token = token.partition(".")
    if not serpapi_token:
        raise ToolError(INVALID_TOKEN)
    try:
        inflater = zlib.decompressobj()
        raw = inflater.decompress(base64.urlsafe_b64decode(packed + "=" * (-len(packed) % 4)),
                                  MAX_TOKEN_PARAMS_BYTES)
        if inflater.unconsumed_tail or not inflater.eof:
            raise ToolError(INVALID_TOKEN)
        params = json.loads(raw)
    except (ValueError, zlib.error):
        raise ToolError(INVALID_TOKEN) from None
    if not (isinstance(params, dict) and params.keys() <= allowed
            and all(isinstance(value, str) for value in params.values())):
        raise ToolError(INVALID_TOKEN)
    return params, serpapi_token


def _base_params(
    adults: int, children: int, cabin_class: CabinClass, max_stops: MaxStops | None,
    currency: str, max_results: int,
) -> dict[str, str]:
    if not 1 <= adults <= 9 or children < 0:
        raise ToolError("adults must be between 1 and 9 and children must not be negative.")
    if not 1 <= max_results <= 50:
        raise ToolError("max_results must be between 1 and 50.")
    params = {"gl": COUNTRY, "hl": LANGUAGE, "currency": currency.upper(), "adults": str(adults)}
    params["travel_class"] = str(CABIN_CLASSES.index(cabin_class) + 1)
    if children:
        params["children"] = str(children)
    if max_stops is not None:
        params["stops"] = str(max_stops + 1)
    return params


def _strings(value: Any) -> list[str]:
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _amounts(item: dict[str, Any]) -> dict[str, Any]:
    """The lowest nightly and total rate of a property, provider, room or rate."""
    amounts = {}
    for api_name, name in (("rate_per_night", "price_per_night"), ("total_rate", "total_price")):
        rate = item.get(api_name)
        if isinstance(rate, dict) and rate.get("extracted_lowest") is not None:
            amounts[name] = rate["extracted_lowest"]
    return amounts


def _property(item: dict[str, Any], extra_lists: tuple[str, ...]) -> dict[str, Any]:
    prop = {**_pick(item, PROPERTY_FIELDS), **_amounts(item)}
    if gps := _pick(item.get("gps_coordinates"), {"latitude": "latitude", "longitude": "longitude"}):
        prop["gps_coordinates"] = gps
    for key in extra_lists:
        if values := _strings(item.get(key)):
            prop[key] = values
    return prop


def _prices(item: dict[str, Any]) -> list[dict[str, Any]]:
    return [{**_pick(price, PRICE_FIELDS), **_amounts(price)} for price in _dicts(item.get("prices"))]


def _hotel_details(payload: dict[str, Any]) -> HotelDetailsResult:
    prop = _property(payload, ("amenities", "excluded_amenities"))
    prop.update(_pick(payload, {"address": "address", "phone": "phone"}))
    typical = payload.get("typical_price_range")
    if isinstance(typical, dict) and {"extracted_lowest", "extracted_highest"} <= typical.keys():
        prop["typical_price_range"] = [typical["extracted_lowest"], typical["extracted_highest"]]
    for review in _dicts(payload.get("other_reviews")):
        rating = review.get("source_rating")
        if isinstance(rating, dict) and isinstance(score := rating.get("score"), (int, float)):
            prop.setdefault("other_ratings", []).append({
                **_pick(review, {"source": "source", "reviews": "reviews"}),
                "score": round(score, 1),
                **_pick(rating, {"max_score": "max_score"}),
            })
    rooms = [
        {
            "source": offer.get("source"),
            "room": room.get("name"),
            **_amounts(room),
            "rates": [
                {**_amounts(rate), "inclusions": _strings(rate.get("inclusions"))}
                for rate in _dicts(room.get("rates"))
            ],
        }
        for offer in _dicts(payload.get("featured_prices"))
        for room in _dicts(offer.get("rooms"))
    ]
    return {
        "property": prop,
        "prices": _prices(payload),
        "rooms": rooms,
        "google_hotels_url": _metadata_url(payload, "google_hotels_url"),
    }


class SearchLimit:
    """Refuses a SerpAPI search once `limit` were made in the rolling `window` seconds.

    The counts live in this process, for one replica; a restart starts them over.
    They guard the monthly quota against a leaked URL or a model stuck in a loop.
    """

    def __init__(self, limit: int, window: float, unit: str,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.limit, self.window, self.unit, self.clock = limit, window, unit, clock
        self.times: deque[float] = deque()

    def check(self) -> None:
        now = self.clock()
        while self.times and now - self.times[0] >= self.window:
            self.times.popleft()
        if len(self.times) >= self.limit:
            minutes = int((self.times[0] + self.window - now) // 60) + 1
            raise ToolError(
                f"Search limit reached: this server allows {self.limit} SerpAPI searches "
                f"per {self.unit}. Try again in about {minutes} minutes."
            )

    def record(self) -> None:
        self.times.append(self.clock())


def default_limits() -> list[SearchLimit]:
    return [SearchLimit(40, 3600, "hour"), SearchLimit(120, 86400, "day")]


def create_server(
    client_factory: ClientFactory | None = None,
    limits: Sequence[SearchLimit] | None = None,
    ferries: FerryTimetables | None = None,
) -> MCPServer:
    """Build the server, allowing an injected client factory, limits and ferry feeds for tests."""
    factory = client_factory or SerpApiClient.from_configured_key
    search_limits = default_limits() if limits is None else limits
    timetables = ferries or FerryTimetables()

    def serpapi(tool: str) -> SerpApiClient:
        """A client for one search, if the limits still allow one; the search counts."""
        for limit in search_limits:
            limit.check()
        for limit in search_limits:
            limit.record()
        counts = ", ".join(f"{len(limit.times)} this {limit.unit}" for limit in search_limits)
        CALL_LOG.info("SerpAPI search for %s (%s)", tool, counts)
        return factory()

    server = MCPServer(
        "Travel",
        instructions=(
            "Search Google Flights and Google Hotels through SerpAPI, and ferry "
            "timetables in the Canary Islands. Every flight or hotel tool call uses "
            "one search from a limited monthly SerpAPI quota. Use at most 3 of those "
            "calls for one answer; before making more, for example to sweep dates, "
            "airports or places or to fetch details for several results, tell the "
            "user how many you need and ask. search_ferries is free and uses no "
            "SerpAPI search. Prices are in EUR unless currency is set. Pass tokens "
            "from results back exactly as returned."
        ),
        # INFO would let httpx log request URLs, which carry the API key.
        log_level="WARNING",
    )

    async def run(
        tool: str, base: dict[str, str], extra: dict[str, str], max_results: int
    ) -> FlightSearchResult:
        async with serpapi(tool) as client:
            payload = await client.search("google_flights", {**base, **extra})
        result = _search_result(payload, max_results)
        for offer in result["offers"]:
            for key in ("departure_token", "booking_token"):
                if token := offer.get(key):
                    offer[key] = _wrap_token(base, token)
        return result

    @server.tool(annotations=READ_TOOL_ANNOTATIONS)
    async def search_flights(
        origin: str,
        destination: str,
        departure_date: str,
        return_date: str | None = None,
        adults: int = 1,
        children: int = 0,
        cabin_class: CabinClass = "economy",
        max_stops: MaxStops | None = None,
        sort_by: SortBy = "top",
        max_price: int | None = None,
        include_airlines: list[str] | None = None,
        exclude_airlines: list[str] | None = None,
        outbound_times: str | None = None,
        return_times: str | None = None,
        bags: int = 0,
        currency: str = "EUR",
        deep_search: bool = False,
        max_results: int = 15,
    ) -> FlightSearchResult:
        """Search one-way or round-trip flights on Google Flights.

        origin and destination are IATA codes; separate several with commas,
        e.g. "BRU,CRL". With return_date the result lists outbound flights and
        get_next_flights(departure_token) lists the return flights, which carry
        the booking_token. Each offer shows one price; get_booking_options lists
        the airline's fare packages (e.g. Economy Light vs Comfort) with their
        bags, changes and refunds. outbound_times and return_times are hour
        ranges, "6,12" for departure or "6,12,10,18" for departure and arrival.
        max_stops 0 is nonstop only; bags counts carry-on bags. Airline filters
        take 2-letter IATA codes or STAR_ALLIANCE, SKYTEAM, ONEWORLD.
        deep_search is slower but closer to the browser.
        """
        if include_airlines and exclude_airlines:
            raise ToolError("Use include_airlines or exclude_airlines, not both.")
        if return_times and not return_date:
            raise ToolError("return_times needs a return_date.")
        base = _base_params(adults, children, cabin_class, max_stops, currency, max_results)
        base.update(
            departure_id=origin.replace(" ", ""),
            arrival_id=destination.replace(" ", ""),
            outbound_date=_date(departure_date, "departure_date"),
            type="1" if return_date else "2",
            sort_by=str(SORT_ORDERS.index(sort_by) + 1),
        )
        optional = {
            "return_date": return_date and _date(return_date, "return_date"),
            "max_price": max_price,
            "include_airlines": ",".join(include_airlines or []),
            "exclude_airlines": ",".join(exclude_airlines or []),
            "outbound_times": outbound_times,
            "return_times": return_times,
            "bags": bags,
            "deep_search": "true" if deep_search else None,
        }
        base.update({key: str(value) for key, value in optional.items() if value})
        return await run("search_flights", base, {}, max_results)

    @server.tool(annotations=READ_TOOL_ANNOTATIONS)
    async def search_multi_city(
        legs: list[Leg],
        adults: int = 1,
        children: int = 0,
        cabin_class: CabinClass = "economy",
        max_stops: MaxStops | None = None,
        currency: str = "EUR",
        max_results: int = 15,
    ) -> FlightSearchResult:
        """Search a multi-city trip of two or more legs.

        Each leg has origin and destination (IATA codes), date (YYYY-MM-DD) and
        optional times (hour ranges as in search_flights). The result lists the
        first leg; get_next_flights(departure_token) lists the next one.
        """
        if len(legs) < 2:
            raise ToolError("A multi-city trip needs at least two legs.")
        legs_json = [
            {
                "departure_id": leg["origin"].replace(" ", ""),
                "arrival_id": leg["destination"].replace(" ", ""),
                "date": _date(leg["date"], "date"),
                **({"times": times} if (times := leg.get("times")) else {}),
            }
            for leg in legs
        ]
        base = _base_params(adults, children, cabin_class, max_stops, currency, max_results)
        base.update(type="3", multi_city_json=json.dumps(legs_json, separators=(",", ":")))
        return await run("search_multi_city", base, {}, max_results)

    @server.tool(annotations=READ_TOOL_ANNOTATIONS)
    async def get_next_flights(departure_token: str, max_results: int = 15) -> FlightSearchResult:
        """List return flights, or the next multi-city leg, for an offer's departure_token."""
        if not 1 <= max_results <= 50:
            raise ToolError("max_results must be between 1 and 50.")
        base, serpapi_token = _unwrap_token(departure_token, FLIGHT_TOKEN_PARAMS)
        return await run("get_next_flights", base, {"departure_token": serpapi_token}, max_results)

    @server.tool(annotations=READ_TOOL_ANNOTATIONS)
    async def get_booking_options(booking_token: str) -> BookingOptionsResult:
        """List the sellers, prices and fare packages for an offer's booking_token.

        When the airline sells fare packages, each is its own option with
        option_title (e.g. "Economy Light"), price, extensions (seats, changes,
        refunds) and baggage_prices.
        """
        base, serpapi_token = _unwrap_token(booking_token, FLIGHT_TOKEN_PARAMS)
        params = {**base, "booking_token": serpapi_token}
        async with serpapi("get_booking_options") as client:
            payload = await client.search("google_flights", params)
        return {
            "booking_options": [_prune(item) for item in _dicts(payload.get("booking_options"))],
            "google_flights_url": _metadata_url(payload, "google_flights_url"),
        }

    async def hotel_page(
        tool: str, base: dict[str, str], extra: dict[str, str], max_results: int
    ) -> HotelSearchResult:
        async with serpapi(tool) as client:
            payload = await client.search("google_hotels", {**base, **extra})
        items = _dicts(payload.get("properties"))
        if not items and payload.get("property_token"):
            # A query that names one property returns that property itself, not a list.
            items = [payload]
        stay ={key: value for key, value in base.items() if key in HOTEL_TOKEN_PARAMS}
        properties = []
        for item in items[:max_results]:
            prop = _property(item, ("essential_info", "amenities"))
            if prices := _prices(item):
                prop["prices"] = prices
            if isinstance(token := item.get("property_token"), str) and token:
                prop["property_token"] = _wrap_token(stay, token)
            properties.append(prop)
        pagination = payload.get("serpapi_pagination")
        next_page = pagination.get("next_page_token") if isinstance(pagination, dict) else None
        return {
            "properties": properties,
            "count": len(properties),
            "total_found": len(items),
            "next_page_token": _wrap_token(base, next_page) if isinstance(next_page, str) and next_page else None,
            "google_hotels_url": _metadata_url(payload, "google_hotels_url"),
        }

    @server.tool(annotations=READ_TOOL_ANNOTATIONS)
    async def search_hotels(
        query: str,
        check_in_date: str,
        check_out_date: str,
        adults: int = 2,
        children_ages: list[int] | None = None,
        sort_by: HotelSortBy = "relevance",
        min_price: int | None = None,
        max_price: int | None = None,
        min_rating: float | None = None,
        hotel_class: list[int] | None = None,
        amenities: list[Amenity] | None = None,
        property_types: list[PropertyType] | None = None,
        free_cancellation: bool = False,
        vacation_rentals: bool = False,
        min_bedrooms: int = 0,
        currency: str = "EUR",
        max_results: int = 20,
    ) -> HotelSearchResult:
        """Search hotels, or vacation rentals, on Google Hotels.

        query is a place or free text, e.g. "Lisbon" or "hotels near Alfama".
        Results cluster where Google places the query, such as the coast for a
        valley; to search one part of an area, name a village there, or a
        property: that returns the property itself, or with vacation_rentals
        the rentals around it. Dates are YYYY-MM-DD; children_ages has one age
        (1-17) per child.
        min_price and max_price bound the price per night, not for the stay.
        min_rating is 3.5, 4.0 or 4.5. hotel_class lists star classes 2-5 and,
        like free_cancellation, applies to hotels only; these are Google's star
        classes, which can differ from the official classification or other
        sites. min_bedrooms applies to vacation rentals only. amenities and
        property_types depend on vacation_rentals. For both: free_wifi, pool,
        air_conditioning, fitness_center, beach_access, child_friendly,
        pet_friendly. Rentals only: kitchen, cot, hot_tub, fireplace,
        outdoor_grill, patio, and the types apartment, house, villa, cottage,
        chalet, cabin, bungalow, gite, holiday_village, houseboat. Everything
        else is for hotels only. Results have all the amenities asked for, not
        just one of them. Each property shows its lowest price per night
        and for the stay. No price means Google has none for these dates,
        which is common for vacation rentals; a price does not confirm
        availability. get_hotel_details(property_token) lists its prices
        per provider (Booking.com, Expedia, the hotel itself) and per room.
        A page holds about 20 properties, all shown by default.
        get_more_hotels(next_page_token) continues after the whole page, so a
        lower max_results leaves out the rest of this one.
        """
        check_in = _date(check_in_date, "check_in_date")
        if _date(check_out_date, "check_out_date") <= check_in:
            raise ToolError("check_out_date must be after check_in_date.")
        ages = children_ages or []
        if adults < 1 or min_bedrooms < 0 or not all(1 <= age <= 17 for age in ages):
            raise ToolError("adults must be 1 or more, children's ages 1 to 17, min_bedrooms 0 or more.")
        if min_rating is not None and min_rating not in RATING_CODES:
            raise ToolError("min_rating must be 3.5, 4.0 or 4.5.")
        if not all(2 <= stars <= 5 for stars in hotel_class or []):
            raise ToolError("hotel_class takes star classes from 2 to 5.")
        if vacation_rentals and (hotel_class or free_cancellation):
            raise ToolError("hotel_class and free_cancellation apply to hotels only.")
        if min_bedrooms and not vacation_rentals:
            raise ToolError("min_bedrooms applies to vacation rentals only.")
        kind = "vacation rentals" if vacation_rentals else "hotels"
        amenity_codes = RENTAL_AMENITIES if vacation_rentals else HOTEL_AMENITIES
        type_codes = RENTAL_TYPES if vacation_rentals else HOTEL_TYPES
        for name, chosen, codes in (("amenities", amenities, amenity_codes),
                                    ("property_types", property_types, type_codes)):
            if unknown := sorted(set(chosen or []) - codes.keys()):
                raise ToolError(f"{name} {', '.join(unknown)} not available for {kind}; "
                                f"choose from {', '.join(codes)}.")
        if not 1 <= max_results <= 20:
            raise ToolError("max_results must be between 1 and 20.")
        base = {
            "gl": COUNTRY, "hl": LANGUAGE, "currency": currency.upper(), "q": query.strip(),
            "check_in_date": check_in, "check_out_date": check_out_date, "adults": str(adults),
        }
        optional = {
            "children": len(ages),
            "children_ages": ",".join(map(str, ages)),
            "sort_by": HOTEL_SORT_CODES.get(sort_by),
            "min_price": min_price,
            "max_price": max_price,
            "rating": RATING_CODES[min_rating] if min_rating is not None else None,
            "hotel_class": ",".join(map(str, sorted(set(hotel_class or [])))),
            "amenities": ",".join(sorted({amenity_codes[n] for n in amenities or []}, key=int)),
            "property_types": ",".join(sorted({type_codes[n] for n in property_types or []}, key=int)),
            "free_cancellation": "true" if free_cancellation else None,
            "vacation_rentals": "true" if vacation_rentals else None,
            "bedrooms": min_bedrooms,
        }
        base.update({key: str(value) for key, value in optional.items() if value})
        return await hotel_page("search_hotels", base, {}, max_results)

    @server.tool(annotations=READ_TOOL_ANNOTATIONS)
    async def get_more_hotels(next_page_token: str, max_results: int = 20) -> HotelSearchResult:
        """List the next page of a hotel search, with the same filters.

        next_page_token comes from search_hotels or from an earlier page; it is
        null on the last page. Uses one search, like every call. For vacation
        rentals, later pages can lack ratings, repeat rentals from earlier
        pages and include other property types.
        """
        if not 1 <= max_results <= 20:
            raise ToolError("max_results must be between 1 and 20.")
        base, serpapi_token = _unwrap_token(next_page_token, HOTEL_PAGE_PARAMS)
        return await hotel_page("get_more_hotels", base, {"next_page_token": serpapi_token}, max_results)

    @server.tool(annotations=READ_TOOL_ANNOTATIONS)
    async def get_hotel_details(property_token: str) -> HotelDetailsResult:
        """List one property's prices per provider and per room, with its address and amenities.

        prices has one entry per provider; official is true for the hotel's own
        site. An entry without a price only shows that the site lists the
        property, not an offer for these dates. rooms lists the room types and rates Google features, each with
        what it includes, such as beds and free cancellation. other_ratings
        holds the scores on other review sites, such as Tripadvisor, when
        Google shows them; overall_rating is Google's own.
        """
        base, serpapi_token = _unwrap_token(property_token, HOTEL_TOKEN_PARAMS)
        async with serpapi("get_hotel_details") as client:
            payload = await client.search("google_hotels", {**base, "property_token": serpapi_token})
        return _hotel_details(payload)

    @server.tool(annotations=READ_TOOL_ANNOTATIONS)
    async def search_ferries(
        origin: str, destination: str, date: str, max_results: int = 20
    ) -> FerrySearchResult:
        """List ferry departures between two ports on a date, from official timetables.

        Covers Fred. Olsen Express between the Canary Islands: Tenerife, La Gomera,
        La Palma, El Hierro, Gran Canaria, Fuerteventura and Lanzarote. origin and
        destination are port names; case and accents do not matter and part of a
        name is enough, e.g. "Los Cristianos" (south Tenerife), "Santa Cruz de
        Tenerife", "Agaete" (Gran Canaria), "Gomera", "Corralejo", "Playa Blanca".
        A name that matches no port returns the list of ports, as does an empty
        result. A date after operators[].timetable_until is not covered yet, and
        note then says so. Times are local; an arrival can fall on a later date.
        Timetables only: no prices or seats, so book on the operator's site
        (operators[].url).
        Free: uses no SerpAPI search. Mention the source line when you show the
        departures.
        """
        if not 1 <= max_results <= 50:
            raise ToolError("max_results must be between 1 and 50.")
        day = datetime.strptime(_date(date, "date"), "%Y-%m-%d").date()
        return await timetables.search(origin, destination, day, max_results)

    return server


mcp = create_server()


def main() -> None:
    """Run the local server over the MCP SDK's default stdio transport."""
    mcp.run()


def http_app(secret_path: str, public_host: str) -> Starlette:
    """The server over stateless streamable HTTP, only at /<secret_path>/mcp and for public_host.

    The path is the only secret: ChatGPT offers no static token or API key, and the
    tools are read-only. Tokens carry their own state, so no session is needed.
    """
    return mcp.streamable_http_app(
        streamable_http_path=f"/{secret_path}/mcp",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            allowed_hosts=[public_host],
            # Not known whether ChatGPT sends an Origin header; this allows it if it does.
            allowed_origins=["https://chatgpt.com"],
        ),
    )


def main_http() -> None:
    """Serve http_app on port 8000, configured by TRAVEL_MCP_PATH and TRAVEL_MCP_HOST."""
    secret_path = os.environ.get("TRAVEL_MCP_PATH", "")
    public_host = os.environ.get("TRAVEL_MCP_HOST", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,}", secret_path) or not public_host:
        raise SystemExit(
            "Set TRAVEL_MCP_PATH to at least 32 URL-safe characters (A-Z, a-z, 0-9, _ or -) "
            "and TRAVEL_MCP_HOST to the public host name."
        )
    # No access log: it would write every request path, and with it the secret.
    uvicorn.run(http_app(secret_path, public_host), host="0.0.0.0", port=8000,
                access_log=False, log_level="warning")
