# travel-mcp

Ask Claude or ChatGPT about flights and hotels, and let it look them up on
Google Flights and Google Hotels for you. travel-mcp is a small
[MCP](https://modelcontextprotocol.io) server that runs those searches through
[SerpAPI](https://serpapi.com) and hands back the results in a compact form. It
also knows the ferry timetables between the Canary Islands, from Spain's
National Access Point for transport data. It only searches; it never books.

Because the results come from Google Flights, low-cost carriers such as Ryanair
show up too. The idea comes from
[ravinahp/flights-mcp](https://github.com/ravinahp/flights-mcp), which uses the
Duffel API; this code is new.

This repository is a snapshot of version 0.3.1. It is not maintained, and
issues and pull requests are not followed up. Fork it if you want to build on it.

## What you can ask

- "Find a direct flight from Brussels to Lisbon on 15 December."
- "Which fares does Brussels Airlines have on that flight?" The answer lists
  each fare package, such as Economy Basic, Light, Comfort and Impact, with its
  price, bags, changes and refunds.
- "And a return flight a week later?"
- "A hotel in Lisbon from 15 to 17 December, at least 4 stars."
- "Which rooms and cancellation terms does that hotel have?" The answer lists
  the prices on each site (Booking.com, Expedia, the hotel itself) and, when
  Google has them, the rooms with what each rate includes.
- "Which ferries go from Los Cristianos to La Gomera on 20 December?" The answer
  lists the Fred. Olsen departures with their times; prices and booking are on
  the operator's site.

Results are for Belgium, in English, with prices in EUR unless you ask for
another currency. Flights assume 1 adult and hotels 2, unless you say otherwise.

## Tools

| Tool | What it does |
| --- | --- |
| `search_flights` | One-way or round trip. Several airports per side, e.g. `BRU,CRL`. Filters for stops, cabin, times, price, airlines and carry-on bags. |
| `search_multi_city` | A trip of two or more legs; lists the options for the first leg. |
| `get_next_flights` | The return flights of a round trip, or the next leg of a multi-city trip. |
| `get_booking_options` | Where a flight can be booked and at what price, including the airline's fare packages. |
| `search_hotels` | Hotels or vacation rentals for a place and dates. Filters for price per night, minimum rating, star class, amenities (free Wi-Fi, breakfast, pool, kitchen, ...), property type (boutique hotel, resort, apartment, villa, ...), free cancellation and bedrooms. |
| `get_more_hotels` | The next page of a hotel search, about 20 more properties with the same filters. |
| `get_hotel_details` | One property's address, amenities, prices per site, scores on other review sites such as Tripadvisor, and rooms and rates. |
| `search_ferries` | Fred. Olsen ferry departures between two ports in the Canary Islands on a date, from the official timetables. No prices. |

`get_next_flights`, `get_booking_options`, `get_more_hotels` and
`get_hotel_details` take a token from an earlier result. Each token carries the
search it came from, so it keeps working after the server restarts.

## What it costs

Every flight or hotel tool call is one SerpAPI search, and SerpAPI plans come
with a monthly number of searches. `search_ferries` is free and does not count. An ordinary question takes one to three calls. The server
asks the model to stay at three per answer and to check with you before doing
more, for example before comparing ten hotels. That is guidance for the model,
not a hard limit. SerpAPI answers a repeated search within an hour from its
cache, which does not count.

The hard limit is in the server: at most 40 searches in any hour and 120 in any
day. Beyond that a tool returns an error saying when to try again, so a leaked
URL or a model stuck in a loop cannot use up the month. The counts live in the
server process and start over when it restarts.

## Setup on a Mac

You need [uv](https://docs.astral.sh/uv/) and a SerpAPI key.

Store the key in your login Keychain. `security` asks for it, so it stays out of
your shell history:

```zsh
security add-generic-password -U -a "$USER" -s serpapi-api-key -w
```

Leave out `-T ""`: the server reads the key with `/usr/bin/security` on every
search, and a confirmation dialog each time would block it.

The ferry timetables need a second, free key from Spain's National Access Point:
register as a user at
[nap.transportes.gob.es](https://nap.transportes.gob.es/Account/SignIn) and store
the key the same way. Without it only `search_ferries` fails.

```zsh
security add-generic-password -U -a "$USER" -s nap-api-key -w
```

Then, in your copy of this repository, install the dependencies and register the
server in Claude Code for all projects:

```zsh
uv sync
claude mcp add --scope user travel -- "$(command -v uv)" --directory "$PWD" run travel-mcp
```

Restart Claude Code, and the tools appear as `mcp__travel__*`. Other MCP clients
can start the same command; it speaks MCP over stdio.

## Using it from ChatGPT

ChatGPT needs the server on the internet. `travel-mcp-http` serves the same tools
over HTTP on port 8000. ChatGPT cannot send an API key or a token, so the URL
path is the secret:

- `TRAVEL_MCP_PATH` holds the path, at least 32 URL-safe characters, and
  `TRAVEL_MCP_HOST` the public host name. Without them the server will not
  start.
- It answers only at `/<TRAVEL_MCP_PATH>/mcp` and only for that host. Any other
  path gets a 404, another host a 421.
- It keeps no access log, because that would record the path.
- In a container there is no Keychain, so it reads the keys from
  `SERPAPI_API_KEY` and `NAP_API_KEY`.

In ChatGPT, add `https://<host>/<path>/mcp` as an app without authentication.
After every update of the server, refresh the app there so ChatGPT picks up new
tools and descriptions.

The `Dockerfile` builds an image of this HTTP server:

```zsh
docker build --platform linux/amd64 -t travel-mcp .
```

Run it on a container platform that serves it over HTTPS, and set the four
variables from the platform's secret store. The server keeps its search limits
in memory, so run one replica. Rebuild the image now and then to pick up
security fixes in the base image.

## How the key stays safe

- On a Mac the key is read from the Keychain for each search. It never ends up in
  an environment variable, a file or a tool result.
- In a container it comes from `SERPAPI_API_KEY`, which the platform fills from a
  secret store. An empty value is an error, not a quiet fallback to the Keychain.
- SerpAPI takes the key as a URL parameter, and the HTTP library logs every
  request URL at the INFO level. The server therefore logs only warnings, and a
  test checks this. The one exception is a line per SerpAPI search with the tool
  and the counts against the limits, such as `SerpAPI search for search_hotels
  (3 this hour, 12 this day)`: never the parameters, the path or the key.
- Expected errors, such as a wrong date, an invalid token or an error from
  SerpAPI, reach the model with their message, which never contains the key or
  the URL. Anything else shows only "Error executing tool <name>".
- A token that comes back may only carry parameters the server's own searches
  set, and a flight token does not work for hotels or the other way round.
  Anything else is refused before SerpAPI is called.
- The NAP key works the same way, from the Keychain or `NAP_API_KEY`. It goes
  only to `nap.transportes.gob.es`, in a header rather than the URL, and the
  server follows no redirect from there.

## Ferry timetables

`search_ferries` reads the Fred. Olsen timetable that Spain's Ministry of
Transport publishes on its National Access Point (NAP) as GTFS. The server
downloads it on the first ferry search, keeps it in memory and downloads it
again once it is a day old. It holds departures and arrivals, not prices or
seats. A date after the end of the timetable returns no departures and a note that
the timetable does not cover it yet. Baleària's timetable is on the NAP too, but it
ends in March 2025, so it is left out.

Powered by MITRAMS ([transportes.gob.es](https://www.transportes.gob.es/)): raw
data from the NAP, under its
[licence](https://nap.transportes.gob.es/licencia-datos). Each result names this
source and the date of the timetable.

## Development

```zsh
uv sync --extra test
uv run pytest
```

The tests never call SerpAPI or the NAP. What live responses looked like,
including details the SerpAPI documentation leaves out, is in
[docs/serpapi-notes.md](docs/serpapi-notes.md).

## License

MIT
