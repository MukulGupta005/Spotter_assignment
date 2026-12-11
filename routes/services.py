"""Core logic for the Spotter fuel-stop API.

External calls per request:
  1. OSRM (router.project-osrm.org) -- one call for the driving route.
  2. Open-Meteo geocoding (geocoding-api.open-meteo.com) -- at most two calls
     when place names are passed (cached in memory; zero calls for lat/lon).

Truckstop coordinates are pre-built into routes/data/stations.json so there
are no per-station API calls at request time.
"""
import json
import math
import os
import urllib.parse
import urllib.request
from functools import lru_cache

from django.conf import settings

EARTH_RADIUS_MILES = 3958.8
DATA_DIR = os.path.join(os.path.dirname(__file__), "data")
STATIONS_PATH = os.path.join(DATA_DIR, "stations.json")

US_BBOX = {"lat_min": 18.0, "lat_max": 72.0, "lon_min": -180.0, "lon_max": -66.0}


class ApiError(ValueError):
    """Client-facing error mapped to HTTP 400."""


def haversine_miles(lat1, lon1, lat2, lon2):
    """Great-circle distance in miles between two lat/lon points."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(dlambda / 2) ** 2
    )
    return 2 * EARTH_RADIUS_MILES * math.asin(math.sqrt(a))


def _http_json(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "SpotterFuelAPI/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


STATE_NAMES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas",
    "CA": "California", "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware",
    "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia",
    "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana",
    "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
    "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan",
    "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri", "MT": "Montana",
    "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire",
    "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio",
    "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania",
    "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
    "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont",
    "VA": "Virginia", "WA": "Washington", "WV": "West Virginia",
    "WI": "Wisconsin", "WY": "Wyoming",
}
STATE_BY_LOWER = {v.lower(): v for v in STATE_NAMES.values()}


def _parse_state(token):
    t = token.strip()
    if not t:
        return None
    if t.upper() in STATE_NAMES:
        return STATE_NAMES[t.upper()]
    return STATE_BY_LOWER.get(t.lower())


def _in_us_bbox(lat, lon):
    return (
        US_BBOX["lat_min"] <= lat <= US_BBOX["lat_max"]
        and US_BBOX["lon_min"] <= lon <= US_BBOX["lon_max"]
    )


@lru_cache(maxsize=512)
def geocode_place(query):
    """Geocode a US place name to (lat, lon) via Open-Meteo (cached)."""
    parts = [p.strip() for p in query.split(",") if p.strip()]
    if not parts:
        raise ApiError("Location cannot be empty.")
    name = parts[0]
    want_state = _parse_state(parts[1]) if len(parts) > 1 else None

    url = (
        "https://geocoding-api.open-meteo.com/v1/search?"
        + urllib.parse.urlencode({"name": name, "count": 50, "language": "en", "format": "json"})
    )
    try:
        data = _http_json(url)
    except Exception as exc:
        raise ApiError(f"Could not geocode {query!r}: {exc}") from exc

    results = [r for r in (data.get("results") or []) if r.get("country_code") == "US"]
    if not results:
        raise ApiError(f"Could not find US location: {query!r}")

    if want_state:
        pick = next((r for r in results if r.get("admin1") == want_state), None)
        if not pick:
            raise ApiError(f"Could not find {query!r} in {want_state}.")
    else:
        pick = results[0]

    lat, lon = pick["latitude"], pick["longitude"]
    if not _in_us_bbox(lat, lon):
        raise ApiError(f"{query!r} is outside the USA.")
    return lat, lon


def resolve_point(value, label):
    """Accept a place name ('Dallas, TX') or {'lat': .., 'lon': ..} / [lon, lat]."""
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ApiError(f"{label} cannot be empty.")
        lat, lon = geocode_place(text)
        return {"lat": lat, "lon": lon, "label": text}

    try:
        if isinstance(value, dict) and "lat" in value and "lon" in value:
            lat, lon = float(value["lat"]), float(value["lon"])
        elif isinstance(value, (list, tuple)) and len(value) == 2:
            lon, lat = float(value[0]), float(value[1])  # GeoJSON order
        else:
            raise ApiError(f"{label} must be a place name or {{lat, lon}}.")
    except (TypeError, ValueError) as exc:
        raise ApiError(f"{label} has invalid coordinates.") from exc

    if not (math.isfinite(lat) and math.isfinite(lon) and _in_us_bbox(lat, lon)):
        raise ApiError(f"{label} is outside the USA.")
    return {"lat": lat, "lon": lon, "label": f"{lat:.4f}, {lon:.4f}"}


@lru_cache(maxsize=128)
def get_route(start_lat, start_lon, finish_lat, finish_lon):
    """Fetch a driving route from OSRM. Returns (coords, distance_miles, duration_hours)."""
    coords = f"{start_lon},{start_lat};{finish_lon},{finish_lat}"
    url = (
        "https://router.project-osrm.org/route/v1/driving/"
        + coords
        + "?overview=full&geometries=geojson"
    )
    try:
        data = _http_json(url)
    except Exception as exc:
        raise ApiError(f"Routing service unavailable: {exc}") from exc
    routes = data.get("routes") or []
    if not routes:
        raise ApiError("No driving route found between these locations.")
    route = routes[0]
    return (
        route["geometry"]["coordinates"],
        route["distance"] / 1609.344,
        route["duration"] / 3600.0,
    )


def cumulative_miles(coords):
    """Cumulative haversine distance (miles) at each route vertex."""
    cum = [0.0]
    for (lon1, lat1), (lon2, lat2) in zip(coords, coords[1:]):
        cum.append(cum[-1] + haversine_miles(lat1, lon1, lat2, lon2))
    return cum


@lru_cache(maxsize=1)
def load_stations():
    """Load pre-geocoded US truckstops from routes/data/stations.json."""
    with open(STATIONS_PATH, encoding="utf-8") as f:
        return json.load(f)


def _sample_route(coords, cum, step_miles=2.0):
    """Sample (lon, lat, miles_from_start) roughly every step_miles along the route."""
    samples = [(coords[0][0], coords[0][1], 0.0)]
    next_at = step_miles
    for i in range(1, len(coords)):
        lon0, lat0 = coords[i - 1]
        lon1, lat1 = coords[i]
        m0, m1 = cum[i - 1], cum[i]
        seg_len = m1 - m0
        while seg_len > 0 and next_at <= m1:
            t = (next_at - m0) / seg_len
            samples.append((lon0 + t * (lon1 - lon0), lat0 + t * (lat1 - lat0), next_at))
            next_at += step_miles
    if samples[-1][2] < cum[-1]:
        samples.append((coords[-1][0], coords[-1][1], cum[-1]))
    return samples


def stations_near_route(samples, max_detour_miles):
    """Return stations within max_detour_miles of the route, sorted by route_miles."""
    lats = [lat for _, lat, _ in samples]
    lons = [lon for lon, _, _ in samples]
    lat_min, lat_max = min(lats) - 1.0, max(lats) + 1.0
    lon_min, lon_max = min(lons) - 1.0, max(lons) + 1.0

    cell = 0.5
    grid = {}
    for idx, (lon, lat, _miles) in enumerate(samples):
        grid.setdefault((int(lat // cell), int(lon // cell)), []).append(idx)

    near = []
    for st in load_stations():
        if not (lat_min <= st["lat"] <= lat_max and lon_min <= st["lon"] <= lon_max):
            continue
        ci, cj = int(st["lat"] // cell), int(st["lon"] // cell)
        best_detour, best_miles = None, None
        for di in (-1, 0, 1):
            for dj in (-2, -1, 0, 1, 2):
                for idx in grid.get((ci + di, cj + dj), ()):
                    lon, lat, miles = samples[idx]
                    d = haversine_miles(st["lat"], st["lon"], lat, lon)
                    if best_detour is None or d < best_detour:
                        best_detour, best_miles = d, miles
        if best_detour is not None and best_detour <= max_detour_miles:
            near.append({
                "station": st,
                "route_miles": best_miles,
                "detour_miles": round(best_detour, 1),
            })
    near.sort(key=lambda s: (s["route_miles"], s["station"]["price"]))
    return near


def plan_fuel_stops(total_miles, near_stations):
    """Find the minimum-cost sequence of fuel stops along the route.

    The vehicle starts with a full tank (MAX_RANGE_MILES). At each stop it buys
    just enough fuel to reach the next strictly cheaper station within range
    (preferring hops >= MIN_STOP_SPACING_MILES to avoid tiny top-ups), or fills
    up when at a local price minimum.
    """
    max_range = settings.MAX_RANGE_MILES
    min_hop = getattr(settings, "MIN_STOP_SPACING_MILES", 150)
    mpg = settings.MPG
    if total_miles <= max_range:
        return []

    cands = sorted(
        (s for s in near_stations if 0 < s["route_miles"] < total_miles),
        key=lambda s: (s["route_miles"], s["station"]["price"]),
    )
    if not cands:
        raise ApiError(
            "No fuel station from the price list is within reach on this "
            "route before the tank runs dry."
        )

    prev = 0.0
    for s in cands:
        if s["route_miles"] - prev > max_range:
            raise ApiError(
                "No fuel station from the price list is within reach on this "
                "route before the tank runs dry."
            )
        prev = s["route_miles"]
    if total_miles - prev > max_range:
        raise ApiError(
            "No fuel station from the price list is within reach on this "
            "route before the tank runs dry."
        )

    n = len(cands)

    def simulate(start_idx):
        idx = start_idx
        rem = max_range - cands[idx]["route_miles"]
        plan = []
        cost = 0.0
        steps = 0

        while True:
            steps += 1
            if steps > n + 5:
                raise ApiError("Could not plan fuel stops for this route.")

            pos = cands[idx]["route_miles"]
            price = cands[idx]["station"]["price"]

            cheaper_idx = None
            fallback_cheaper = None
            has_far = False
            for j in range(idx + 1, n):
                dist = cands[j]["route_miles"] - pos
                if dist > max_range:
                    break
                if dist >= min_hop:
                    has_far = True
                if cands[j]["station"]["price"] < price:
                    if dist >= min_hop:
                        cheaper_idx = j
                        break
                    if fallback_cheaper is None:
                        fallback_cheaper = j

            target = cheaper_idx
            if target is None and fallback_cheaper is not None and not has_far:
                target = fallback_cheaper

            if target is not None:
                dist = cands[target]["route_miles"] - pos
                buy_miles = max(0.0, dist - rem)
                if buy_miles > 1e-6:
                    gallons = buy_miles / mpg
                    cost += gallons * price
                    plan.append((idx, gallons))
                rem = max(0.0, rem - dist)
                idx = target
                continue

            if total_miles - pos <= max_range:
                buy_miles = max(0.0, (total_miles - pos) - rem)
                if buy_miles > 1e-6:
                    gallons = buy_miles / mpg
                    cost += gallons * price
                    plan.append((idx, gallons))
                return cost, plan

            buy_miles = max_range - rem
            if buy_miles > 1e-6:
                gallons = buy_miles / mpg
                cost += gallons * price
                plan.append((idx, gallons))

            best_j = None
            best_fallback = None
            for j in range(idx + 1, n):
                dist = cands[j]["route_miles"] - pos
                if dist > max_range:
                    break
                key = (cands[j]["station"]["price"], -cands[j]["route_miles"])
                if dist >= min_hop:
                    if best_j is None or key < (cands[best_j]["station"]["price"], -cands[best_j]["route_miles"]):
                        best_j = j
                elif best_fallback is None or key < (cands[best_fallback]["station"]["price"], -cands[best_fallback]["route_miles"]):
                    best_fallback = j

            next_j = best_j if best_j is not None else best_fallback
            rem = max_range - (cands[next_j]["route_miles"] - pos)
            idx = next_j

    best_cost = None
    best_plan = None
    seen_miles = set()
    for i, s in enumerate(cands):
        if s["route_miles"] > max_range:
            break
        if s["route_miles"] in seen_miles:
            continue
        seen_miles.add(s["route_miles"])
        cost, plan = simulate(i)
        if best_cost is None or (cost, len(plan)) < (best_cost, len(best_plan)):
            best_cost = cost
            best_plan = plan

    return [
        {**cands[idx], "gallons_purchased": gallons}
        for idx, gallons in (best_plan or [])
    ]


def plan_trip(start, finish):
    """Geocode endpoints, fetch one OSRM route, and compute optimal fuel stops."""
    start_pt = resolve_point(start, "start")
    finish_pt = resolve_point(finish, "finish")
    coords, distance_miles, duration_hours = get_route(
        start_pt["lat"], start_pt["lon"], finish_pt["lat"], finish_pt["lon"]
    )
    if distance_miles < 1:
        raise ApiError("Start and finish are the same place.")

    cum = cumulative_miles(coords)
    total_miles = cum[-1]
    samples = _sample_route(coords, cum)
    near = stations_near_route(samples, settings.MAX_DETOUR_MILES)
    stops = plan_fuel_stops(total_miles, near)

    mpg = settings.MPG
    fuel_stops = []
    total_cost = 0.0
    total_bought = 0.0
    for s in stops:
        gallons = round(s["gallons_purchased"], 2)
        if gallons <= 0:
            continue
        cost = round(gallons * s["station"]["price"], 2)
        total_cost += cost
        total_bought += gallons
        fuel_stops.append({
            "stop_number": len(fuel_stops) + 1,
            "station": {
                "name": s["station"]["name"],
                "address": s["station"]["address"],
                "city": s["station"]["city"],
                "state": s["station"]["state"],
                "lat": s["station"]["lat"],
                "lon": s["station"]["lon"],
                "price_per_gallon_usd": s["station"]["price"],
            },
            "distance_from_start_miles": round(s["route_miles"], 1),
            "detour_from_route_miles": s["detour_miles"],
            "gallons_purchased": gallons,
            "cost_usd": cost,
        })

    return {
        "start": start_pt,
        "finish": finish_pt,
        "route": {
            "distance_miles": round(distance_miles, 1),
            "duration_hours": round(duration_hours, 1),
            "geometry": {"type": "LineString", "coordinates": coords},
        },
        "fuel_stops": fuel_stops,
        "total_gallons_consumed": round(distance_miles / mpg, 2),
        "total_gallons_purchased": round(total_bought, 2),
        "total_fuel_cost_usd": round(total_cost, 2),
        "assumptions": [
            f"Vehicle starts with a full tank ({settings.MAX_RANGE_MILES}-mile range).",
            f"Fuel economy is {mpg} miles per gallon.",
            "At each stop the optimizer buys enough fuel to reach a cheaper station ahead, or fills up when at a local minimum.",
            "Fuel already in the tank at the start is not included in pump spend; total_gallons_consumed is reported separately.",
            f"Stops are US truckstops from the provided price list within {settings.MAX_DETOUR_MILES} miles of the route.",
            "Route and geocoding use OSRM and Open-Meteo (one route call per trip, cached in memory).",
        ],
    }
