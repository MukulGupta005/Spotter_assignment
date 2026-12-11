# Spotter Fuel Stop Route API

## Overview

`POST /api/v1/route/` takes a US start and finish location and returns:

- the driving route (distance, duration, GeoJSON `LineString` geometry),
- the cost-optimal fuel stops along the route using the provided truckstop price list (500-mile range), and
- the total fuel spend at 10 miles per gallon.

A Leaflet demo page at `/` plots the route and each fuel stop on a map.

## Quick start

```bash
python -m venv .venv
# Linux/macOS: source .venv/bin/activate
# Windows:     .venv\Scripts\activate
pip install -r requirements.txt
python manage.py runserver
```

Open http://127.0.0.1:8000/ to view the map UI, or call the API directly from Postman.

## API

### `POST /api/v1/route/`

```json
{ "start": "New York, NY", "finish": "Chicago, IL" }
```

`start` and `finish` accept place names (`"City, ST"` or `"City, State"`) or coordinates (`{"lat": 40.7128, "lon": -74.0060}` or `[lon, lat]`).
`GET /api/v1/route/?start=New York, NY&finish=Chicago, IL` is also supported.

### Example response

```json
{
  "start": {"lat": 40.71427, "lon": -74.00597, "label": "New York, NY"},
  "finish": {"lat": 41.85003, "lon": -87.65005, "label": "Chicago, IL"},
  "route": {
    "distance_miles": 789.6,
    "duration_hours": 11.7,
    "geometry": {"type": "LineString", "coordinates": [[-74.006, 40.714], "..."]}
  },
  "fuel_stops": [
    {
      "stop_number": 1,
      "station": {
        "name": "SHEETZ #639",
        "address": "I-80 Exit 223",
        "city": "Youngstown",
        "state": "OH",
        "lat": 41.09978,
        "lon": -80.64952,
        "price_per_gallon_usd": 3.059
      },
      "distance_from_start_miles": 390.0,
      "detour_from_route_miles": 3.8,
      "gallons_purchased": 5.6,
      "cost_usd": 17.13
    }
  ],
  "total_gallons_consumed": 78.96,
  "total_gallons_purchased": 28.81,
  "total_fuel_cost_usd": 86.97,
  "assumptions": ["..."]
}
```

### `GET /api/v1/health/`

Returns `{"status": "ok", "stations_loaded": 6626, "max_range_miles": 500, "mpg": 10}`.

## Architecture and design choices

**Minimal external API calls:**

1. One OSRM call (`router.project-osrm.org`, free, no API key) per trip for the driving route.
2. At most two Open-Meteo geocoding calls (`geocoding-api.open-meteo.com`, free, no API key) when place names are supplied instead of coordinates. Both route and geocode lookups use `lru_cache` so repeated requests make zero external calls.

**Pre-geocoded station dataset (`routes/data/stations.json`):**

The provided CSV (`fuel-prices-for-be-assessment.csv`, 8,151 rows) has city and state names without coordinates, includes 620 Canadian rows, and contains multiple price rows for some OPIS truckstop IDs. All 3,813 unique US cities were geocoded once ahead of time (US Census Gazetteer + Open-Meteo/Nominatim with strict state matching) and deduplicated by OPIS ID (keeping the lowest listed price), producing 6,626 US stations ready in memory at startup with zero per-request geocoding.

**Cost-optimal fuel stop planner:**

The vehicle starts with a full 500-mile (50-gallon) tank and gets 10 mpg. For trips longer than 500 miles, `plan_fuel_stops` finds the minimum-cost sequence of stops within 15 miles of the route:

- If a strictly cheaper station is reachable within 500 miles ahead (preferring hops of at least 150 miles to avoid tiny top-ups), buy only enough fuel to get there.
- Otherwise, the current station is a local price minimum, so fill the tank to full (or buy just enough to reach the finish if within 500 miles).

**Speed:**

The route polyline is sampled every 2 miles and indexed into a 0.5-degree spatial grid, so matching 6,626 stations takes a few milliseconds. End-to-end requests take ~3-4 s cold (mostly OSRM network latency) and <50 ms when cached.

## Assumptions

- Vehicle starts with a full tank (500-mile range, 50-gallon capacity) at 10 mpg.
- Fuel already in the tank at the start is not included in `total_fuel_cost_usd`; `total_gallons_consumed` is returned alongside `total_gallons_purchased` so both numbers are clear.
- Only US stations from the provided CSV within 15 miles of the route are considered.
- Public OSRM has rate limits; for production traffic, swap the single call in `routes/services.py:get_route` to a self-hosted OSRM instance or a commercial routing API.

## Tests

```bash
python manage.py test
```

Covers haversine math, fuel-stop optimization (short trips, partial top-ups to cheaper stations ahead, full fill-ups at cheap hubs, multi-stop cross-country reachability, unreachable-gap errors), route sampling/dataset integrity, and Django API endpoints with mocked routing.

## Layout

```
fuelapi/                      Django settings, URLs, WSGI
routes/
  services.py                 Geocoding, OSRM routing, spatial lookup, fuel optimizer
  views.py                    /api/v1/route/, /api/v1/health/, index map view
  tests.py                    Unit and API tests
  templates/routes/index.html Leaflet map demo
  data/
    fuel-prices-for-be-assessment.csv
    stations.json             6,626 pre-geocoded US truckstops
    city_coords.json          City coordinate cache
match_gazetteer.py            Optional offline Census Gazetteer matcher
geocode_cities.py             Rebuilds routes/data/stations.json from the CSV
```
