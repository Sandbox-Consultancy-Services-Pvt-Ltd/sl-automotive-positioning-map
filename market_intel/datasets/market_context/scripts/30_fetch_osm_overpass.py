"""Sri Lanka EV charging stations and car showrooms / dealers / service points from OpenStreetMap (Overpass API, free, no key).

Writes processed/osm_charging_stations.csv and processed/osm_car_dealers.csv (ODbL: attribute "© OpenStreetMap contributors").
Tries several public mirrors with exponential backoff; safe to re-run. Usage: python scripts/30_fetch_osm_overpass.py
"""
import csv
import json
import sys
import time
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "processed"
MIRRORS = ["https://overpass.kumi.systems/api/interpreter", "https://overpass-api.de/api/interpreter",
           "https://overpass.private.coffee/api/interpreter", "https://maps.mail.ru/osm/tools/overpass/api/interpreter"]
UA = "sl-automotive-positioning-map/1.0 (public-data research)"
QUERIES = {
    "osm_charging_stations": 'nwr["amenity"="charging_station"](area.a);',
    "osm_car_dealers": 'nwr["shop"~"^(car|car_repair|car_parts|motorcycle)$"](area.a);nwr["amenity"="car_rental"](area.a);',
}
COLS = {
    "osm_charging_stations": ["operator", "network", "brand", "capacity", "socket:type2", "socket:ccs", "socket:chademo", "socket:type2_combo",
                              "fee", "opening_hours", "authentication:app", "addr:city", "addr:district"],
    "osm_car_dealers": ["shop", "amenity", "brand", "operator", "brand:wikidata", "website", "phone", "opening_hours", "addr:street", "addr:city", "addr:district"],
}


def fetch(q: str) -> dict:
    body = urllib.parse.urlencode({"data": f'[out:json][timeout:180];area["ISO3166-1"="LK"]->.a;({q});out center tags;'}).encode()
    wait = 10
    for attempt in range(6):
        for url in MIRRORS:
            try:
                with urllib.request.urlopen(urllib.request.Request(url, body, {"User-Agent": UA}), timeout=200) as r:
                    return json.loads(r.read())
            except Exception as e:
                print(f"  {url.split('/')[2]}: {type(e).__name__} {str(e)[:60]}", file=sys.stderr)
        print(f"  all mirrors busy, waiting {wait}s", file=sys.stderr)
        time.sleep(wait)
        wait = min(wait * 2, 120)
    raise SystemExit("Overpass unavailable; try later")


def main():
    for name, q in QUERIES.items():
        data = fetch(q)
        rows = []
        for e in data.get("elements", []):
            t = e.get("tags", {})
            lat, lon = e.get("lat") or e.get("center", {}).get("lat"), e.get("lon") or e.get("center", {}).get("lon")
            rows.append({"osm_id": f'{e["type"]}/{e["id"]}', "name": t.get("name", ""), "lat": lat, "lon": lon,
                         **{c: t.get(c, "") for c in COLS[name]}, "collected_at": date.today().isoformat(), "source": "OpenStreetMap (ODbL) via Overpass API"})
        rows.sort(key=lambda r: r["osm_id"])
        if rows:
            with open(OUT / f"{name}.csv", "w", newline="", encoding="utf-8") as fh:
                w = csv.DictWriter(fh, fieldnames=list(rows[0]), lineterminator="\n")
                w.writeheader()
                w.writerows(rows)
        print(f"{name}: {len(rows)} rows")


if __name__ == "__main__":
    main()
