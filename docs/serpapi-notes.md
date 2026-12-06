# What SerpAPI returned in live checks

Notes from live calls that the SerpAPI documentation does not spell out. The
server's output fields follow them; the tests use made-up responses with the same
shape.

## Flights

Checked against two live searches in November 2026: a CRL–BCN round trip on
Ryanair and BRU–LIS one way on Brussels Airlines.

- Round-trip prices in the outbound list are totals for the whole trip: the
  outbound offer, its return flight and the booking option all showed EUR 59.
- A booking option bookable as one ticket comes as `together` with
  `book_with`, `airline` (true when booked with the airline itself),
  `marketed_as` (flight numbers), `price` and `baggage_prices` (text such as
  `1 carry-on bag: 25-72`). Separate tickets (`departing` and `returning`)
  have not been seen yet.
- Brussels Airlines listed each fare package as its own option, with
  `option_title` (Economy Basic, Light, Comfort and Impact, EUR 173 to 248),
  `extensions` (seat selection, changes, refunds, mileage) and
  `baggage_prices`. Agencies selling the same flight had neither
  `option_title` nor `extensions`. The search result showed EUR 173, the
  cheapest package, while two agencies offered EUR 167.
- `google_flights_url` was present in all three responses, but one trip does
  not prove that it is always there; the tools return `null` when it is
  missing.

## Hotels

Checked against live searches for two nights in Lisbon (made in November 2026),
and the details of two hotels.

- 5 of the 20 properties were vacation rentals although `vacation_rentals`
  was not set. Only those 5 had `prices` per provider in the search; hotels
  show their providers only in the details.
- The details of easyHotel Lisbon listed 12 providers under `prices`, the
  hotel's own site marked `official`, and 16 rooms under `featured_prices`,
  each with rates whose `inclusions` name the beds and any free cancellation.
  Some providers were Brazilian sites (Hoteis.com, Expedia.com.br) despite
  `gl=be`.
- The details of Rossio FLH Suites, fetched through ChatGPT, had only two
  providers and no rooms, so `rooms` was empty. Not every hotel has room data.
- Google Hotels showed Rossio FLH Suites as 4 stars, while Expedia and
  Hotels.com show 3. `hotel_class` is Google's star class.
- The details' `other_reviews` gave scores from other review sites: for
  easyHotel Lisbon, Tripadvisor 3.5/5 (239 reviews) and Trip.com 4.4/5 (172).
  Booking.com was not among them, and Booking.com offers no open API.
- SerpAPI's own details links carry only the stay (place, dates, guests,
  currency, language), so a `property_token` does too.
- Provider links are Google ad redirects and are left out; `google_hotels_url`
  (in `search_metadata`) opens the place or the property on Google Hotels.
- Normalized, ten properties came to about 6,600 characters (raw response
  155,000) and the details to about 7,200 (raw 114,000).
- `min_price` and `max_price` bound the price per night, which SerpAPI does not
  document. With `max_price=60` for two nights, all 18 hotels cost at most EUR 60
  a night (the highest exactly 60), while their totals ran from EUR 72 to 120.
- Several amenities combine as AND, which SerpAPI does not document. A search
  with `amenities=9,6` (free breakfast, pool) returned 18 hotels and no
  rentals; every one listed "Free breakfast" and a pool ("Pool", "Pools",
  "Indoor pool" or "Outdoor pool"). Two of them had no price.

## Vacation rentals

Checked against live searches for a stay of three weeks in Valle Gran Rey (La
Gomera), made in November 2026, with `vacation_rentals=true` and
`property_types=2,5,8,10`.

- None of 54 rentals in three result lists had `rate_per_night`, `total_rate` or
  `prices`. The details of one rental had `prices` entries with only `source`,
  `link` and `logo` (the logo URL says `VACATION_RENTALS_RELATED_WEB_RESULTS`), and
  no `featured_prices` or `typical_price_range`. Rentals in Lisbon for two nights
  did have prices; why these had none is not known. The length of the stay is not
  the reason: one week gave the same 18 coastal rentals, also without prices.
- A query that names one property, `q="Finca La Ladera La Gomera"` without
  `vacation_rentals`, returned that property at the top level of the response
  (`name`, `type`, `property_token`, `address`, `phone`, `link`, ratings) with
  `search_information.hotels_results_state` "Showing results for property details",
  and no `properties` list.
- The same query with `vacation_rentals=true` returned a list of 18 rentals around
  that property, up the valley, while `q="Valle Gran Rey, La Gomera"` returned
  rentals on the coast only. A village name works too: `q="El Guro, La Gomera"`
  returned 18 rentals inland, most of them around El Guro.
- Page 2 of the rental search had another shape: every property had `type` "hotel"
  and `address`, but no `overall_rating`, `reviews` or `essential_info`;
  `total_results` went from 41 to 188; 6 of its 18 were page-1 rentals under other
  tokens, and names such as "Apartment ..." suggest the type filter no longer held.
- Google classifies some apartments as "Entire house" (in `essential_info`), and
  `property_types` follows that classification.
