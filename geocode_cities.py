"""Build step 2 of 2: geocode CSV cities missing from city_coords.json and
write routes/data/stations.json with lat/lon per unique US truckstop.

Run: python match_gazetteer.py && python geocode_cities.py
"""
import csv
import json
import os
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "routes", "data")
CSV_PATH = os.path.join(DATA_DIR, "fuel-prices-for-be-assessment.csv")
COORDS_PATH = os.path.join(DATA_DIR, "city_coords.json")
STATIONS_PATH = os.path.join(DATA_DIR, "stations.json")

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

os.makedirs(DATA_DIR, exist_ok=True)


def _fetch_json(url, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": "SpotterFuelAPI/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def _city_variants(city):
    variants = [city]
    for prefix in ("Mc ", "La ", "De "):
        if city.startswith(prefix):
            variants.append(prefix.strip() + city[len(prefix):])
    if city.startswith("S "):
        variants.append("South " + city[2:])
    if city.lower() == "odonnell":
        variants.append("O'Donnell")
    if city.lower() == "oneill":
        variants.append("O'Neill")
    return variants


def geocode(city, state):
    """Return [lat, lon] for a US city/state, or None if no state match."""
    want_state = STATE_NAMES.get(state)
    if not want_state:
        return None

    for name in _city_variants(city):
        url = (
            "https://geocoding-api.open-meteo.com/v1/search?"
            + urllib.parse.urlencode({"name": name, "count": 50, "language": "en", "format": "json"})
        )
        for attempt in range(3):
            try:
                data = _fetch_json(url)
                for r in data.get("results") or []:
                    if r.get("country_code") == "US" and r.get("admin1") == want_state:
                        return [round(r["latitude"], 6), round(r["longitude"], 6)]
                break
            except Exception:
                time.sleep(2 * (attempt + 1))

    # Fallback to Nominatim for small towns/CDPs Open-Meteo doesn't index.
    for name in _city_variants(city):
        for params in (
            {"city": name, "state": want_state, "countrycodes": "us", "format": "json", "limit": 1},
            {"q": f"{name}, {want_state}, USA", "countrycodes": "us", "format": "json", "limit": 1},
        ):
            url = "https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode(params)
            try:
                hits = _fetch_json(url)
                if hits:
                    return [round(float(hits[0]["lat"]), 6), round(float(hits[0]["lon"]), 6)]
            except Exception:
                pass
            time.sleep(1.1)
    return None


def main():
    with open(CSV_PATH, newline="", encoding="utf-8", errors="replace") as f:
        rows = [r for r in csv.DictReader(f) if r["State"].strip() in STATE_NAMES]

    cities = sorted({(r["City"].strip(), r["State"].strip()) for r in rows})
    print(f"{len(rows)} US rows, {len(cities)} unique cities", flush=True)

    coords = {}
    if os.path.exists(COORDS_PATH):
        with open(COORDS_PATH, encoding="utf-8") as f:
            coords = json.load(f)
        print(f"loaded {len(coords)} cached cities", flush=True)

    todo = [c for c in cities if not coords.get(f"{c[0]}|{c[1]}")]
    print(f"to geocode: {len(todo)}", flush=True)

    if todo:
        lock = threading.Lock()
        done = [0]

        def work(pair):
            city, state = pair
            ll = geocode(city, state)
            with lock:
                coords[f"{city}|{state}"] = ll
                done[0] += 1
                if done[0] % 100 == 0:
                    with open(COORDS_PATH, "w", encoding="utf-8") as f:
                        json.dump(coords, f)
                    print(f"... {done[0]}/{len(todo)}", flush=True)

        with ThreadPoolExecutor(max_workers=4) as ex:
            list(ex.map(work, todo))

        with open(COORDS_PATH, "w", encoding="utf-8") as f:
            json.dump(coords, f)

    failed = [f"{c}|{s}" for c, s in cities if not coords.get(f"{c}|{s}")]
    print(f"placed {len(cities) - len(failed)}/{len(cities)} US cities, {len(failed)} failed", flush=True)

    # Deduplicate by OPIS Truckstop ID, keeping the lowest listed retail price.
    by_id = {}
    skipped = 0
    for r in rows:
        city, state = r["City"].strip(), r["State"].strip()
        ll = coords.get(f"{city}|{state}")
        if not ll:
            skipped += 1
            continue
        opis_id = r["OPIS Truckstop ID"].strip()
        price = round(float(r["Retail Price"]), 4)
        existing = by_id.get(opis_id)
        if existing is None or price < existing["price"]:
            by_id[opis_id] = {
                "id": opis_id,
                "name": r["Truckstop Name"].strip(),
                "address": r["Address"].strip(),
                "city": city,
                "state": state,
                "lat": ll[0],
                "lon": ll[1],
                "price": price,
            }

    stations = list(by_id.values())
    with open(STATIONS_PATH, "w", encoding="utf-8") as f:
        json.dump(stations, f)
    print(f"wrote {len(stations)} unique stations to {STATIONS_PATH}, skipped {skipped} rows", flush=True)


if __name__ == "__main__":
    main()
