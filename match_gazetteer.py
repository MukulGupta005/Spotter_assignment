"""Match CSV cities against the US Census Gazetteer (local file, no API calls).
Merges results into routes/data/city_coords.json, keeping existing valid coords.
Usage: python match_gazetteer.py [gazetteer_txt_path]
"""
import csv
import json
import os
import re
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "routes", "data")
GAZ = sys.argv[1] if len(sys.argv) > 1 else os.path.join(DATA_DIR, "2024_Gaz_place_national.txt")
COORDS = os.path.join(DATA_DIR, "city_coords.json")
CSV_PATH = os.path.join(DATA_DIR, "fuel-prices-for-be-assessment.csv")

SUFFIXES = (" cdp", " city", " town", " village", " borough", " municipality")


def norm(name):
    n = name.strip().lower()
    n = n.replace("mt. ", "mount ").replace("st. ", "saint ").replace("ft. ", "fort ")
    for s in SUFFIXES:
        if n.endswith(s):
            n = n[: -len(s)]
    n = re.sub(r"[^a-z0-9 ]+", " ", n)
    return re.sub(r"\s+", " ", n).strip()


def main():
    gaz = {}
    with open(GAZ, encoding="utf-8") as f:
        header = [h.strip() for h in f.readline().rstrip("\n").split("\t")]
        i_state, i_name = header.index("USPS"), header.index("NAME")
        i_lat, i_lon = header.index("INTPTLAT"), header.index("INTPTLONG")
        for line in f:
            p = line.rstrip("\n").split("\t")
            key = (norm(p[i_name]), p[i_state])
            gaz.setdefault(key, (float(p[i_lat]), float(p[i_lon])))
    print("gazetteer places:", len(gaz))

    with open(CSV_PATH, newline="", encoding="utf-8", errors="replace") as f:
        rows = list(csv.DictReader(f))
    cities = sorted({(r["City"].strip(), r["State"].strip()) for r in rows})

    coords = {}
    if os.path.exists(COORDS):
        with open(COORDS, encoding="utf-8") as f:
            coords = json.load(f)

    need = [(c, s) for c, s in cities if not coords.get(f"{c}|{s}")]
    print("cities needing coords:", len(need))

    matched, unmatched = 0, []
    for city, state in need:
        hit = gaz.get((norm(city), state))
        if not hit and " " in city:
            hit = gaz.get((norm(city.replace(" ", "")), state))
        if hit:
            coords[f"{city}|{state}"] = [round(hit[0], 6), round(hit[1], 6)]
            matched += 1
        else:
            unmatched.append((city, state))

    with open(COORDS, "w", encoding="utf-8") as f:
        json.dump(coords, f)
    print(f"gazetteer matched {matched}, still unmatched {len(unmatched)}")


if __name__ == "__main__":
    main()
