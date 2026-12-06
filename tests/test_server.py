from __future__ import annotations

import base64
import json
import logging
import zlib
from typing import Any, get_args

import httpx
import pytest
from mcp import Client

from travel_mcp import server as server_module
from travel_mcp.client import SerpApiClient
from travel_mcp.server import SearchLimit, create_server


def flight(origin: str, destination: str, number: str) -> dict[str, Any]:
    return {
        "departure_airport": {"name": f"{origin} airport", "id": origin, "time": "2026-12-01 07:00"},
        "arrival_airport": {"name": f"{destination} airport", "id": destination, "time": "2026-12-01 11:30"},
        "duration": 270,
        "airplane": "Boeing 737",
        "airline": "Ryanair",
        "airline_logo": "https://example.com/fr.png",
        "travel_class": "Economy",
        "flight_number": number,
        "legroom": "30 in",
        "extensions": ["Average legroom (30 in)"],
    }


OUTBOUND = {
    "best_flights": [
        {
            "flights": [flight("CRL", "TFS", "FR 1234")],
            "total_duration": 270,
            "carbon_emissions": {"this_flight": 210000},
            "price": 189,
            "type": "Round trip",
            "airline_logo": "https://example.com/fr.png",
            "departure_token": "dep-1",
        }
    ],
    "other_flights": [
        {
            "flights": [flight("BRU", "MAD", "IB 1"), flight("MAD", "TFS", "IB 2")],
            "layovers": [{"duration": 95, "name": "Madrid", "id": "MAD"}],
            "total_duration": 400,
            "price": 240,
            "type": "Round trip",
            "departure_token": "dep-2",
        }
    ],
    "price_insights": {
        "lowest_price": 189,
        "price_level": "low",
        "typical_price_range": [180, 320],
        "price_history": [[1762210800, 200]],
    },
    "search_metadata": {"google_flights_url": "https://www.google.com/travel/flights?x=1"},
}
RETURN = {
    "best_flights": [
        {"flights": [flight("TFS", "CRL", "FR 1235")], "price": 189, "booking_token": "book-1"}
    ]
}
BOOKING = {
    "booking_options": [
        {
            "together": {
                "book_with": "Ryanair",
                "airline_logos": ["https://example.com/fr.png"],
                "price": 189,
                "booking_request": {"url": "https://www.google.com/travel/clk/f", "post_data": "u=..."},
            }
        }
    ]
}


HOTELS = {
    "search_metadata": {"google_hotels_url": "https://www.google.com/travel/search?q=Lisbon"},
    "serpapi_pagination": {"current_from": 1, "current_to": 2, "next_page_token": "page-2"},
    "properties": [
        {
            "type": "hotel",
            "name": "Hotel Alfama",
            "description": "Budget hotel.",
            "link": "https://example.com/alfama",
            "property_token": "prop-1",
            "serpapi_property_details_link": "https://serpapi.com/search.json?property_token=prop-1",
            "gps_coordinates": {"latitude": 38.7, "longitude": -9.1},
            "check_in_time": "3:00 PM",
            "rate_per_night": {"display_price": "€53", "lowest": "€53", "extracted_lowest": 53},
            "total_rate": {"lowest": "€106", "extracted_lowest": 106},
            "hotel_class": "2-star hotel",
            "extracted_hotel_class": 2,
            "overall_rating": 4.1,
            "reviews": 2033,
            "ratings": [{"stars": 5, "count": 987}],
            "amenities": ["Free Wi-Fi", "Restaurant"],
            "images": [{"thumbnail": "https://example.com/alfama.jpg"}],
            "nearby_places": [{"name": "Santa Justa Lift"}],
        },
        {
            "type": "vacation rental",
            "name": "Lisbon Lodge",
            "property_token": "prop-2",
            "rate_per_night": {"extracted_lowest": 44},
            "essential_info": ["Entire house", "1 bedroom"],
            "prices": [
                {
                    "source": "Bluepillow",
                    "logo": "https://example.com/bluepillow.png",
                    "num_guests": 2,
                    "rate_per_night": {"extracted_lowest": 44},
                }
            ],
        },
    ],
}
DETAILS = {
    "search_metadata": {"google_hotels_url": "https://www.google.com/travel/hotels/entity/prop-1"},
    "type": "hotel",
    "name": "Hotel Alfama",
    "address": "R. de Santa Marta 60, Lisboa",
    "phone": "+351 21 000 0000",
    "rate_per_night": {"extracted_lowest": 51},
    "total_rate": {"extracted_lowest": 102},
    "typical_price_range": {"lowest": "€40", "extracted_lowest": 40, "extracted_highest": 84},
    "amenities": ["Wi-Fi"],
    "excluded_amenities": ["Breakfast"],
    "images": [{"thumbnail": "https://example.com/alfama.jpg"}],
    "other_reviews": [
        {
            "source": "Tripadvisor",
            "source_icon": "https://example.com/tripadvisor.png",
            "source_rating": {"score": 3.5, "max_score": 5},
            "reviews": 239,
            "user_review": {"username": "someone", "comment": "Fine."},
            "source_number": 100532569,
            "serpapi_link": "https://serpapi.com/search.json?engine=google_hotels_reviews",
        },
        {"source": "Trip.com", "source_rating": {"score": 4.400000095367432, "max_score": 5}, "reviews": 172},
        {"source": "Unrated", "reviews": 3},
    ],
    "prices": [
        {
            "source": "Hotel Alfama",
            "official": True,
            "link": "https://www.google.com/travel/lodging/clk?pc=1",
            "logo": "https://example.com/alfama.png",
            "rate_per_night": {"extracted_lowest": 53},
            "total_rate": {"extracted_lowest": 106},
        },
        {
            "source": "Booking.com",
            "free_cancellation": True,
            "free_cancellation_until_date": "Dec 14",
            "rate_per_night": {"extracted_lowest": 58},
            "total_rate": {"extracted_lowest": 116},
        },
    ],
    "featured_prices": [
        {
            "source": "Booking.com",
            "link": "https://www.google.com/aclk?ad=1",
            "rooms": [
                {
                    "name": "Standard Double Room",
                    "link": "https://www.google.com/aclk?ad=2",
                    "rate_per_night": {"extracted_lowest": 51},
                    "rates": [
                        {
                            "link": "https://www.google.com/aclk?ad=3",
                            "beds": [{"type": "Double", "count": 1}],
                            "rate_per_night": {"extracted_lowest": 60},
                            "total_rate": {"extracted_lowest": 121},
                            "inclusions": ["1 double bed", "Free cancellation until Dec 14"],
                        }
                    ],
                }
            ],
        }
    ],
}
# A query that names one property returns that property itself, without a list.
ONE_PROPERTY = {
    "search_metadata": {"google_hotels_url": "https://www.google.com/travel/search?q=Finca"},
    "search_information": {"hotels_results_state": "Showing results for property details"},
    "ads": [{"name": "Las Hayas", "source": "Booking.com", "property_token": "ad-1"}],
    "type": "hotel",
    "name": "Finca La Ladera, Vivienda vacacional",
    "link": "http://finkalagomera.com/",
    "property_token": "prop-9",
    "address": "Cam. de la Ladera del Hornillo, 38879 Valle Gran Rey",
    "phone": "+34 600 00 00 00",
    "gps_coordinates": {"latitude": 28.11, "longitude": -17.31},
    "overall_rating": 5,
    "reviews": 3,
}
STAY = {"query": "Lisbon", "check_in_date": "2026-12-15", "check_out_date": "2026-12-17"}


class FakeSerpApi:
    def __init__(self, *responses: dict[str, Any]) -> None:
        self.responses = list(responses)
        self.requests: list[dict[str, str]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(dict(request.url.params))
        return httpx.Response(200, json=self.responses.pop(0))

    def client(self, limits: list[SearchLimit] | None = None) -> Client:
        transport = httpx.MockTransport(self.handler)
        return Client(create_server(lambda: SerpApiClient("test-key", transport=transport), limits))


def wrapped(params: Any, serpapi_token: str = "dep-1", raw: bytes | None = None) -> str:
    """Build a token the way the server does: zlib and base64url of JSON, a dot, SerpAPI's token."""
    payload = zlib.compress(raw if raw is not None else json.dumps(params).encode())
    return base64.urlsafe_b64encode(payload).decode().rstrip("=") + "." + serpapi_token


async def test_all_tools_are_read_only() -> None:
    async with FakeSerpApi().client() as client:
        tools = (await client.list_tools()).tools

    assert {tool.name for tool in tools} == {
        "search_flights",
        "search_multi_city",
        "get_next_flights",
        "get_booking_options",
        "search_hotels",
        "get_more_hotels",
        "get_hotel_details",
        "search_ferries",
    }
    for tool in tools:
        assert tool.annotations.model_dump(by_alias=True, exclude_none=True) == {
            "readOnlyHint": True,
            "openWorldHint": True,
        }


async def test_round_trip_search_maps_parameters_and_normalizes_offers() -> None:
    api = FakeSerpApi(OUTBOUND)
    async with api.client() as client:
        result = await client.call_tool(
            "search_flights",
            {
                "origin": "BRU, CRL",
                "destination": "TFS",
                "departure_date": "2026-12-01",
                "return_date": "2026-12-22",
                "adults": 2,
                "cabin_class": "business",
                "max_stops": 0,
                "sort_by": "price",
                "bags": 1,
            },
        )

    assert not result.is_error
    assert api.requests == [
        {
            "gl": "be",
            "hl": "en",
            "currency": "EUR",
            "adults": "2",
            "travel_class": "3",
            "stops": "1",
            "departure_id": "BRU,CRL",
            "arrival_id": "TFS",
            "outbound_date": "2026-12-01",
            "return_date": "2026-12-22",
            "type": "1",
            "sort_by": "2",
            "bags": "1",
            "engine": "google_flights",
            "api_key": "test-key",
        }
    ]
    content = result.structured_content
    assert content["count"] == content["total_found"] == 2
    assert content["price_insights"] == {
        "lowest_price": 189,
        "price_level": "low",
        "typical_price_range": [180, 320],
    }
    assert content["google_flights_url"] == "https://www.google.com/travel/flights?x=1"
    first = dict(content["offers"][0])
    assert first.pop("departure_token").endswith(".dep-1")
    assert first == {
        "best": True,
        "stops": 0,
        "segments": [
            {
                "origin": "CRL",
                "departure": "2026-12-01 07:00",
                "destination": "TFS",
                "arrival": "2026-12-01 11:30",
                "airline": "Ryanair",
                "flight_number": "FR 1234",
                "duration_min": 270,
                "travel_class": "Economy",
                "airplane": "Boeing 737",
                "legroom": "30 in",
            }
        ],
        "price": 189,
        "type": "Round trip",
        "total_duration_min": 270,
    }
    other = content["offers"][1]
    assert (other["best"], other["stops"], other["price"]) == (False, 1, 240)
    assert other["layovers"] == [{"airport": "MAD", "duration_min": 95}]


TRIP = {"origin": "CRL", "destination": "TFS", "departure_date": "2026-12-01", "return_date": "2026-12-22"}
LEGS = [
    {"origin": "BRU", "destination": "LIS", "date": "2027-04-01", "times": "6,12"},
    {"origin": "OPO", "destination": "BRU", "date": "2027-04-10"},
]


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("search_flights", TRIP),
        (
            "search_flights",
            {
                **TRIP,
                "adults": 2,
                "children": 1,
                "cabin_class": "business",
                "max_stops": 1,
                "currency": "usd",
                "max_price": 500,
                "include_airlines": ["FR"],
                "outbound_times": "6,12",
                "return_times": "10,20",
                "bags": 1,
                "deep_search": True,
                "sort_by": "price",
            },
        ),
        ("search_flights", {**TRIP, "exclude_airlines": ["SN", "STAR_ALLIANCE"]}),
        ("search_multi_city", {"legs": LEGS}),
    ],
)
async def test_tokens_carry_the_search_parameters_to_a_new_server(
    tool: str, arguments: dict[str, Any]
) -> None:
    # Each step runs on a fresh server, as after a restart or a scale to zero.
    search_api, next_api, booking_api = FakeSerpApi(OUTBOUND), FakeSerpApi(RETURN), FakeSerpApi(BOOKING)
    async with search_api.client() as client:
        outbound = await client.call_tool(tool, arguments)
    async with next_api.client() as client:
        departure_token = outbound.structured_content["offers"][0]["departure_token"]
        returns = await client.call_tool("get_next_flights", {"departure_token": departure_token})
    async with booking_api.client() as client:
        booking_token = returns.structured_content["offers"][0]["booking_token"]
        booking = await client.call_tool("get_booking_options", {"booking_token": booking_token})

    assert not returns.is_error and not booking.is_error
    search = search_api.requests[0]
    assert next_api.requests == [{**search, "departure_token": "dep-1"}]
    assert booking_api.requests == [{**search, "booking_token": "book-1"}]
    assert booking.structured_content["booking_options"] == [
        {"together": {"book_with": "Ryanair", "price": 189}}
    ]


@pytest.mark.parametrize(
    "token",
    [
        "unknown",
        "not-base64!.dep-1",
        wrapped({"gl": "be"}, serpapi_token=""),
        wrapped(None, raw=b"not json"),
        wrapped(["gl", "be"]),
        wrapped({"adults": 2}),
        wrapped({"gl": "be", "engine": "google_hotels"}),
        wrapped({"gl": "be", "api_key": "someone-elses-key"}),
        wrapped(None, raw=b'{"gl": "' + b"x" * 1_000_000 + b'"}'),
    ],
)
async def test_malformed_or_altered_token_fails_without_a_search(token: str) -> None:
    api = FakeSerpApi()
    async with api.client() as client:
        next_flights = await client.call_tool("get_next_flights", {"departure_token": token})
        booking = await client.call_tool("get_booking_options", {"booking_token": token})
        hotel = await client.call_tool("get_hotel_details", {"property_token": token})
        page = await client.call_tool("get_more_hotels", {"next_page_token": token})

    assert next_flights.is_error and booking.is_error and hotel.is_error and page.is_error
    assert api.requests == []


async def test_hotel_search_maps_parameters_and_normalizes_properties() -> None:
    api = FakeSerpApi(HOTELS)
    arguments = {
        **STAY,
        "query": " Lisbon ",
        "children_ages": [5, 9],
        "sort_by": "lowest_price",
        "min_price": 50,
        "max_price": 150,
        "min_rating": 4,
        "hotel_class": [4, 3],
        "free_cancellation": True,
        "currency": "eur",
    }
    async with api.client() as client:
        result = await client.call_tool("search_hotels", arguments)

    assert not result.is_error
    assert api.requests == [
        {
            "gl": "be",
            "hl": "en",
            "currency": "EUR",
            "q": "Lisbon",
            "check_in_date": "2026-12-15",
            "check_out_date": "2026-12-17",
            "adults": "2",
            "children": "2",
            "children_ages": "5,9",
            "sort_by": "3",
            "min_price": "50",
            "max_price": "150",
            "rating": "8",
            "hotel_class": "3,4",
            "free_cancellation": "true",
            "engine": "google_hotels",
            "api_key": "test-key",
        }
    ]
    content = result.structured_content
    assert (content["count"], content["total_found"]) == (2, 2)
    assert content["google_hotels_url"] == "https://www.google.com/travel/search?q=Lisbon"
    hotel, rental = (dict(prop) for prop in content["properties"])
    assert hotel.pop("property_token").endswith(".prop-1")
    assert hotel == {
        "type": "hotel",
        "name": "Hotel Alfama",
        "description": "Budget hotel.",
        "hotel_class": 2,
        "overall_rating": 4.1,
        "reviews": 2033,
        "check_in_time": "3:00 PM",
        "link": "https://example.com/alfama",
        "price_per_night": 53,
        "total_price": 106,
        "gps_coordinates": {"latitude": 38.7, "longitude": -9.1},
        "amenities": ["Free Wi-Fi", "Restaurant"],
    }
    assert rental.pop("property_token").endswith(".prop-2")
    assert rental == {
        "type": "vacation rental",
        "name": "Lisbon Lodge",
        "price_per_night": 44,
        "essential_info": ["Entire house", "1 bedroom"],
        "prices": [{"source": "Bluepillow", "price_per_night": 44}],
    }


async def test_vacation_rentals_send_bedrooms_and_max_results_limits() -> None:
    api = FakeSerpApi(HOTELS)
    arguments = {**STAY, "vacation_rentals": True, "min_bedrooms": 2, "max_results": 1}
    async with api.client() as client:
        result = await client.call_tool("search_hotels", arguments)

    request = api.requests[0]
    assert (request["vacation_rentals"], request["bedrooms"]) == ("true", "2")
    assert "children" not in request and "sort_by" not in request
    assert (result.structured_content["count"], result.structured_content["total_found"]) == (1, 2)


async def test_a_query_naming_one_property_returns_that_property() -> None:
    api = FakeSerpApi(ONE_PROPERTY)
    async with api.client() as client:
        result = await client.call_tool("search_hotels", {**STAY, "query": "Finca La Ladera"})

    content = result.structured_content
    assert (content["count"], content["total_found"], content["next_page_token"]) == (1, 1, None)
    prop = dict(content["properties"][0])
    assert prop.pop("property_token").endswith(".prop-9")
    assert prop == {
        "type": "hotel",
        "name": "Finca La Ladera, Vivienda vacacional",
        "overall_rating": 5,
        "reviews": 3,
        "link": "http://finkalagomera.com/",
        "gps_coordinates": {"latitude": 28.11, "longitude": -17.31},
    }


@pytest.mark.parametrize(
    ("changes", "amenities", "property_types"),
    [
        (
            {"amenities": ["pool", "free_wifi", "free_breakfast"],
             "property_types": ["resort", "boutique_hotel"]},
            "6,9,35",
            "13,17",
        ),
        (
            {"vacation_rentals": True, "amenities": ["free_wifi", "kitchen", "pool"],
             "property_types": ["villa", "apartment"]},
            "15,29,32",
            "1,10",
        ),
    ],
)
async def test_amenities_and_property_types_use_the_codes_of_hotels_or_rentals(
    changes: dict[str, Any], amenities: str, property_types: str
) -> None:
    api = FakeSerpApi(HOTELS)
    async with api.client() as client:
        result = await client.call_tool("search_hotels", {**STAY, **changes})

    assert not result.is_error
    request = api.requests[0]
    assert (request["amenities"], request["property_types"]) == (amenities, property_types)
    token = result.structured_content["properties"][0]["property_token"]
    stay = json.loads(zlib.decompress(base64.urlsafe_b64decode(token.split(".")[0] + "==")))
    assert "amenities" not in stay and "property_types" not in stay


def test_every_amenity_and_property_type_name_has_a_code() -> None:
    amenities = server_module.HOTEL_AMENITIES.keys() | server_module.RENTAL_AMENITIES.keys()
    types = server_module.HOTEL_TYPES.keys() | server_module.RENTAL_TYPES.keys()
    assert set(get_args(server_module.Amenity)) == amenities
    assert set(get_args(server_module.PropertyType)) == types


async def test_property_token_carries_the_search_to_a_new_server() -> None:
    search_api, details_api = FakeSerpApi(HOTELS), FakeSerpApi(DETAILS)
    async with search_api.client() as client:
        search = await client.call_tool("search_hotels", {**STAY, "min_rating": 4.5})
    async with details_api.client() as client:
        token = search.structured_content["properties"][0]["property_token"]
        details = await client.call_tool("get_hotel_details", {"property_token": token})

    assert not details.is_error
    search_request = search_api.requests[0]
    assert search_request["rating"] == "9"
    stay = {key: value for key, value in search_request.items() if key != "rating"}
    assert details_api.requests == [{**stay, "property_token": "prop-1"}]
    assert details.structured_content == {
        "property": {
            "type": "hotel",
            "name": "Hotel Alfama",
            "price_per_night": 51,
            "total_price": 102,
            "amenities": ["Wi-Fi"],
            "excluded_amenities": ["Breakfast"],
            "address": "R. de Santa Marta 60, Lisboa",
            "phone": "+351 21 000 0000",
            "typical_price_range": [40, 84],
            "other_ratings": [
                {"source": "Tripadvisor", "reviews": 239, "score": 3.5, "max_score": 5},
                {"source": "Trip.com", "reviews": 172, "score": 4.4, "max_score": 5},
            ],
        },
        "prices": [
            {"source": "Hotel Alfama", "official": True, "price_per_night": 53, "total_price": 106},
            {
                "source": "Booking.com",
                "free_cancellation": True,
                "free_cancellation_until_date": "Dec 14",
                "price_per_night": 58,
                "total_price": 116,
            },
        ],
        "rooms": [
            {
                "source": "Booking.com",
                "room": "Standard Double Room",
                "price_per_night": 51,
                "rates": [
                    {
                        "price_per_night": 60,
                        "total_price": 121,
                        "inclusions": ["1 double bed", "Free cancellation until Dec 14"],
                    }
                ],
            }
        ],
        "google_hotels_url": "https://www.google.com/travel/hotels/entity/prop-1",
    }


async def test_hotel_and_flight_tokens_do_not_mix() -> None:
    api = FakeSerpApi()
    flight_token = wrapped({"gl": "be", "departure_id": "BRU", "type": "2"}, "book-1")
    hotel_token = wrapped({"gl": "be", "q": "Lisbon", "check_in_date": "2026-12-15"}, "prop-1")
    async with api.client() as client:
        hotel_tool = await client.call_tool("get_hotel_details", {"property_token": flight_token})
        page = await client.call_tool("get_more_hotels", {"next_page_token": flight_token})
        booking = await client.call_tool("get_booking_options", {"booking_token": hotel_token})
        next_flights = await client.call_tool("get_next_flights", {"departure_token": hotel_token})

    assert hotel_tool.is_error and page.is_error and booking.is_error and next_flights.is_error
    assert api.requests == []


@pytest.mark.parametrize(
    "changes",
    [
        {"check_in_date": "15/12/2026"},
        {"check_out_date": "2026-12-15"},
        {"adults": 0},
        {"children_ages": [0]},
        {"children_ages": [18]},
        {"min_rating": 3.0},
        {"hotel_class": [6]},
        {"vacation_rentals": True, "hotel_class": [4]},
        {"vacation_rentals": True, "free_cancellation": True},
        {"min_bedrooms": 2},
        {"vacation_rentals": True, "min_bedrooms": -1},
        {"max_results": 21},
        {"amenities": ["kitchen"]},
        {"amenities": ["sauna"]},
        {"vacation_rentals": True, "amenities": ["free_breakfast"]},
        {"property_types": ["villa"]},
        {"vacation_rentals": True, "property_types": ["resort"]},
    ],
)
async def test_invalid_hotel_input_fails_without_a_search(changes: dict[str, Any]) -> None:
    api = FakeSerpApi()
    async with api.client() as client:
        result = await client.call_tool("search_hotels", {**STAY, **changes})

    assert result.is_error
    assert api.requests == []


async def test_error_messages_reach_the_model_without_the_key() -> None:
    api = FakeSerpApi({"error": "Invalid API key test-key. Your API key should be here."})
    async with api.client() as client:
        bad_date = await client.call_tool(
            "search_flights", {"origin": "BRU", "destination": "TFS", "departure_date": "1/12/2026"}
        )
        bad_token = await client.call_tool("get_next_flights", {"departure_token": "unknown"})
        serpapi = await client.call_tool(
            "search_flights", {"origin": "BRU", "destination": "TFS", "departure_date": "2026-12-01"}
        )

    texts = [result.content[0].text for result in (bad_date, bad_token, serpapi)]
    assert "departure_date must be a date in YYYY-MM-DD format." in texts[0]
    assert "Invalid token" in texts[1]
    assert "SerpAPI: Invalid API key ***." in texts[2]
    assert not any("test-key" in text for text in texts)


async def test_one_way_search_limits_results() -> None:
    api = FakeSerpApi(OUTBOUND)
    async with api.client() as client:
        result = await client.call_tool(
            "search_flights",
            {"origin": "CRL", "destination": "TFS", "departure_date": "2026-12-01", "max_results": 1},
        )

    assert api.requests[0]["type"] == "2"
    assert "return_date" not in api.requests[0]
    assert (result.structured_content["count"], result.structured_content["total_found"]) == (1, 2)


async def test_multi_city_sends_legs_as_json() -> None:
    api = FakeSerpApi(OUTBOUND)
    legs = [
        {"origin": "BRU", "destination": "LIS", "date": "2027-04-01", "times": "6,12"},
        {"origin": "OPO", "destination": "BRU", "date": "2027-04-10"},
    ]
    async with api.client() as client:
        result = await client.call_tool("search_multi_city", {"legs": legs})

    assert not result.is_error
    request = api.requests[0]
    assert request["type"] == "3"
    assert "outbound_date" not in request
    assert json.loads(request["multi_city_json"]) == [
        {"departure_id": "BRU", "arrival_id": "LIS", "date": "2027-04-01", "times": "6,12"},
        {"departure_id": "OPO", "arrival_id": "BRU", "date": "2027-04-10"},
    ]


async def test_invalid_input_fails_without_a_search() -> None:
    api = FakeSerpApi()
    base = {"origin": "BRU", "destination": "TFS", "departure_date": "2026-12-01"}
    async with api.client() as client:
        bad_date = await client.call_tool("search_flights", {**base, "departure_date": "1/12/2026"})
        both_filters = await client.call_tool(
            "search_flights", {**base, "include_airlines": ["FR"], "exclude_airlines": ["SN"]}
        )
        one_leg = await client.call_tool(
            "search_multi_city", {"legs": [{"origin": "BRU", "destination": "LIS", "date": "2027-04-01"}]}
        )

    assert bad_date.is_error and both_filters.is_error and one_leg.is_error
    assert api.requests == []


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


async def test_searches_stop_at_the_limit_and_resume_after_the_window() -> None:
    clock = FakeClock()
    api = FakeSerpApi(HOTELS, HOTELS, HOTELS)
    limits = [SearchLimit(2, 3600, "hour", clock), SearchLimit(5, 86400, "day", clock)]
    async with api.client(limits) as client:
        first = await client.call_tool("search_hotels", STAY)
        clock.now = 600
        second = await client.call_tool("search_hotels", STAY)
        clock.now = 1200
        refused = await client.call_tool("search_hotels", STAY)
        clock.now = 3600
        third = await client.call_tool("search_hotels", STAY)

    assert not first.is_error and not second.is_error and not third.is_error
    assert refused.is_error
    assert refused.content[0].text.endswith(
        "Search limit reached: this server allows 2 SerpAPI searches per hour. "
        "Try again in about 41 minutes."
    )
    assert len(api.requests) == 3


async def test_a_refused_search_counts_toward_no_limit() -> None:
    clock = FakeClock()
    api = FakeSerpApi(HOTELS)
    limits = [SearchLimit(5, 3600, "hour", clock), SearchLimit(1, 86400, "day", clock)]
    async with api.client(limits) as client:
        invalid = await client.call_tool("search_hotels", {**STAY, "max_results": 21})
        allowed = await client.call_tool("search_hotels", STAY)
        refused = await client.call_tool("search_hotels", STAY)

    assert invalid.is_error and not allowed.is_error and refused.is_error
    assert "per day" in refused.content[0].text
    assert [len(limit.times) for limit in limits] == [1, 1]
    assert len(api.requests) == 1


async def test_each_search_logs_its_tool_and_counts_but_no_parameters(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="travel_mcp.calls")
    api = FakeSerpApi(HOTELS, DETAILS)
    async with api.client() as client:
        search = await client.call_tool("search_hotels", {**STAY, "query": "Alfama"})
        token = search.structured_content["properties"][0]["property_token"]
        await client.call_tool("get_hotel_details", {"property_token": token})
        await client.call_tool("search_hotels", {**STAY, "max_results": 21})

    lines = [record.getMessage() for record in caplog.records if record.name == "travel_mcp.calls"]
    assert lines == [
        "SerpAPI search for search_hotels (1 this hour, 1 this day)",
        "SerpAPI search for get_hotel_details (2 this hour, 2 this day)",
    ]
    assert len(api.requests) == 2


def token_params(token: str) -> dict[str, str]:
    packed = token.split(".")[0]
    return json.loads(zlib.decompress(base64.urlsafe_b64decode(packed + "=" * (-len(packed) % 4))))


async def test_the_next_page_repeats_the_whole_search_and_ends_with_null() -> None:
    page_2 = {
        "serpapi_pagination": {"current_from": 3, "current_to": 3},
        "properties": [{"type": "hotel", "name": "Hotel Baixa", "property_token": "prop-3"}],
    }
    search_api, page_api = FakeSerpApi(HOTELS), FakeSerpApi(page_2)
    filters = {**STAY, "min_rating": 4.5, "amenities": ["pool"], "max_price": 150, "max_results": 1}
    async with search_api.client() as client:
        first = await client.call_tool("search_hotels", filters)
    async with page_api.client() as client:
        token = first.structured_content["next_page_token"]
        second = await client.call_tool("get_more_hotels", {"next_page_token": token})

    assert (first.structured_content["count"], first.structured_content["total_found"]) == (1, 2)
    assert not second.is_error
    search_request = search_api.requests[0]
    assert (search_request["rating"], search_request["amenities"], search_request["max_price"]) == (
        "9", "6", "150"
    )
    assert page_api.requests == [{**search_request, "next_page_token": "page-2"}]
    content = second.structured_content
    assert content["next_page_token"] is None
    assert [prop["name"] for prop in content["properties"]] == ["Hotel Baixa"]
    stay = token_params(content["properties"][0]["property_token"])
    assert "rating" not in stay and "amenities" not in stay and stay["q"] == "Lisbon"


async def test_hotel_pages_are_shown_whole_by_default() -> None:
    # get_more_hotels continues after the whole page, so a shorter default would skip
    # the rest of each page: hotels 11 to 20 of a page of 20.
    def page(first: int, next_page_token: str | None) -> dict[str, Any]:
        pagination = {"next_page_token": next_page_token} if next_page_token else {}
        return {
            "serpapi_pagination": pagination,
            "properties": [{"name": f"Hotel {n}"} for n in range(first, first + 20)],
        }

    async with FakeSerpApi(page(1, "page-2"), page(21, None)).client() as client:
        first = await client.call_tool("search_hotels", STAY)
        token = first.structured_content["next_page_token"]
        second = await client.call_tool("get_more_hotels", {"next_page_token": token})

    names = [prop["name"] for result in (first, second) for prop in result.structured_content["properties"]]
    assert names == [f"Hotel {n}" for n in range(1, 41)]
