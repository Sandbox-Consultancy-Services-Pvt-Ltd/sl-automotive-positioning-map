"""Dealer stock (the `resellers` track): the vehicles a dealer currently advertises. Deterministic parsers, never inventing a value (None when absent).

One shop page on a marketplace (ikman.lk/en/shops/<slug>) lists the dealer's own ads. A card gives the title, km, condition, engine cc or body
type, town + category and the price; the ad page adds brand, model, trim, year, fuel and transmission. Card facts are what versions a record
(a price change is a new version); detail facts are filled once per ad and never make a new version. Seller phone numbers on ads are NOT kept:
this is business data only.

QA: a record with no ad id or title, or an implausible price, is rejected with the reason. Softer oddities are kept but listed in `flags`."""
import json
import re
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
from pydantic import BaseModel, Field, ValidationError

from mi.clean import sha256
from mi.dealer_extract import norm_district

STOCK_PARSERS_VERSION = 1

CONDITIONS = {"brand new": "new", "new": "new", "reconditioned": "reconditioned", "recondition": "reconditioned", "used": "used"}
# ad categories whose ad pages are worth opening (cars and commercial vehicles; motorbikes, land, jobs ... are skipped to save the per-run detail budget)
DETAIL_REV = 2               # 2: reads 'Fuel:' and 'Body:' labels (earlier ad pages were read without them)
DETAIL_CATEGORIES = {"cars", "vans", "lorries & trucks", "buses", "heavy duty", "three wheelers"}
FUELS = {"petrol": "Petrol", "diesel": "Diesel", "hybrid": "Hybrid", "electric": "Electric", "cng": "CNG", "lpg": "LPG", "other fuel type": "Other"}
GEARS = {"automatic": "Automatic", "auto": "Automatic", "manual": "Manual", "tiptronic": "Tiptronic", "cvt": "Automatic", "other transmission": "Other"}
BODIES = ("Hatchback", "Saloon", "Sedan", "SUV", "Station Wagon", "Coupe", "Convertible", "Mini Van", "Van", "Pickup", "Double Cab", "Crew Cab",
          "Single Cab", "Truck", "Bus", "Lorry", "Three Wheeler", "Motorbike", "Scooter")
PRICE_MIN, PRICE_MAX = 100_000, 500_000_000      # LKR: anything outside is a typo / placeholder price, not a price

# Closed list used to read a brand out of a title when the ad page was not (yet) opened. Longest first, whole words.
KNOWN_BRANDS = ("Mercedes-Benz", "Mercedes Benz", "Land Rover", "Range Rover", "Royal Enfield", "Ashok Leyland", "Alfa Romeo", "Rolls-Royce", "Aston Martin",
                "Toyota", "Suzuki", "Nissan", "Honda", "Mitsubishi", "Mazda", "Daihatsu", "Micro", "Perodua", "Hyundai", "Kia", "BMW", "Audi", "Isuzu",
                "Subaru", "Lexus", "Volkswagen", "Ford", "Peugeot", "Renault", "Tata", "Mahindra", "MG", "BYD", "Chery", "Tesla", "Volvo", "Porsche",
                "Jaguar", "Mini", "Fiat", "Skoda", "Datsun", "Proton", "Ssangyong", "Hino", "Bajaj", "TVS", "Yamaha", "Kawasaki", "Hero", "KTM", "Vespa",
                "Piaggio", "Jeep", "Citroen", "Opel", "Chevrolet", "Dodge", "Chrysler", "Cadillac", "Maserati", "Ferrari", "Lamborghini", "Bentley",
                "Geely", "Haval", "GWM", "Wuling", "Foton", "JAC", "Dongfeng", "FAW", "Zotye", "Changan", "Kaiyi", "Jetour", "Jaecoo", "Omoda", "Zeekr",
                "Denza", "Leyland", "Eicher", "Force", "Zongshen", "Haojue", "Lifan")


class StockRecord(BaseModel):
    ad_id: str
    dealer_key: str
    title: str
    brand: Optional[str] = None
    model: Optional[str] = None
    trim: Optional[str] = None
    year: Optional[int] = None
    condition: Optional[str] = None
    mileage_km: Optional[int] = None
    engine_cc: Optional[int] = None
    fuel: Optional[str] = None
    transmission: Optional[str] = None
    body_type: Optional[str] = None
    category: Optional[str] = None
    price_lkr: Optional[int] = None
    price_text: Optional[str] = None
    town: Optional[str] = None
    district: Optional[str] = None
    posted_text: Optional[str] = None
    ad_url: str
    source_url: str
    detail_fetched: bool = False
    detail_rev: int = 0          # parser revision that read the ad page; older ads are re-read once when the parser improves
    flags: list[str] = Field(default_factory=list)


# fields read from the CARD: they (and only they) decide whether a record is a new version
CARD_FIELDS = ("ad_id", "dealer_key", "title", "mileage_km", "engine_cc", "condition", "body_type", "category", "price_lkr", "price_text", "town")


def _txt(s) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def _int(s) -> Optional[int]:
    m = re.search(r"\d[\d,]*", s or "")
    return int(m.group(0).replace(",", "")) if m else None


def shop_slug(url: str) -> str:
    return urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]


def ad_id_of(href: str) -> str:
    return urlsplit(href).path.rstrip("/").rsplit("/", 1)[-1]


def page_counts(html: str):
    """'(1-20 of 57)' on a shop page -> (from, to, total) or None."""
    m = re.search(r"\((\d+)-(\d+) of (\d+)\)", html)
    return tuple(int(x) for x in m.groups()) if m else None


def brand_from_title(title: str) -> Optional[str]:
    for b in sorted(KNOWN_BRANDS, key=len, reverse=True):
        if re.match(rf"{re.escape(b)}(?![A-Za-z0-9])", title.strip(), re.I):
            return {"mercedes benz": "Mercedes-Benz", "mg": "MG", "bmw": "BMW", "byd": "BYD", "gwm": "GWM", "tvs": "TVS", "ktm": "KTM"}.get(b.lower(), b)
    return None


def year_from_title(title: str) -> Optional[int]:
    ys = [int(y) for y in re.findall(r"(?<!\d)((?:19[89]\d|20[0-4]\d))(?!\d)", title)]
    return ys[-1] if ys else None


def parse_price(text: str):
    """'Rs 7,190,000' -> (7190000, 'Rs 7,190,000'); 'Negotiable' / '' -> (None, text)."""
    t = _txt(text)
    m = re.search(r"Rs\.?\s*([\d,]{4,})", t)
    return (int(m.group(1).replace(",", "")), t) if m else (None, t or None)


def parse_details(line: str) -> dict:
    """'14,785 km | Used | 660 cc' (any order) -> mileage_km / condition / engine_cc / body_type. Unknown tokens are ignored, not guessed."""
    out = {}
    for tok in (_txt(x) for x in line.split("|")):
        low = tok.lower()
        if re.fullmatch(r"[\d,]+\s*km", low):
            out["mileage_km"] = _int(tok)
        elif re.fullmatch(r"[\d,]+\s*cc", low):
            out["engine_cc"] = _int(tok)
        elif low in CONDITIONS:
            out["condition"] = CONDITIONS[low]
        elif any(low == b.lower() for b in BODIES):
            out["body_type"] = next(b for b in BODIES if b.lower() == low)
    return out


def _cls(el, prefix: str) -> bool:
    return any(c.startswith(prefix) for c in (el.get("class") or []))


def _mk(**kw) -> Optional[StockRecord]:
    try:
        return StockRecord(**{k: v for k, v in kw.items() if v not in ("", [])})
    except ValidationError:
        return None


def parse_ikman_shop(html: str, dealer_key: str, url: str) -> list[StockRecord]:
    """The cards of one shop page. A pinned ('top') ad appears twice on the page: one row per ad id."""
    soup = BeautifulSoup(html, "lxml")
    out, seen = [], set()
    for a in soup.select('a[data-testid="ad-card-link"]'):
        href = a.get("href") or ""
        aid = ad_id_of(href)
        if not aid or aid in seen or "/ad/" not in href:
            continue
        seen.add(aid)
        h2 = a.find("h2")
        title = _txt(h2.get_text(" ") if h2 else a.get("title"))
        det = next((d for d in a.find_all("div") if _cls(d, "details--")), None)
        desc = next((d for d in a.find_all("div") if _cls(d, "description--")), None)
        price_el = next((s for s in a.find_all("span") if "Rs" in s.get_text() and not s.find("span")), None)
        price, ptxt = parse_price(price_el.get_text(" ") if price_el else "")
        place = [x.strip() for x in (desc.get_text(" ") if desc else "").split(",") if x.strip()]
        town, cat = (", ".join(place[:-1]) or None, place[-1]) if len(place) > 1 else (None, None)
        if not ptxt:        # ikman shows "Negotiable"/"Contact for price" as a bare span with no Rs
            spans = [_txt(s.get_text(" ")) for s in a.find_all("span") if not s.find("span") and _txt(s.get_text(" "))]
            ptxt = next((s for s in spans if re.search(r"nego|contact|call", s, re.I)), None)
        d = parse_details(det.get_text(" ") if det else "")
        rec = _mk(ad_id=aid, dealer_key=dealer_key, title=title, brand=brand_from_title(title), year=year_from_title(title), price_lkr=price,
                  price_text=ptxt, town=town, district=norm_district(town), category=cat, ad_url=f"https://ikman.lk{href}"
                  if href.startswith("/") else href, source_url=url, **d)
        if rec:
            out.append(rec)
    return out


_DETAIL_KEYS = {"brand": "brand", "model": "model", "trim / edition": "trim", "year": "year", "fuel type": "fuel", "fuel": "fuel", "transmission": "transmission",
                "body type": "body_type", "body": "body_type", "condition": "condition", "mileage": "mileage_km", "engine": "engine_cc"}


def parse_ikman_ad(html: str) -> dict:
    """Labelled facts of one ad page (Brand: / Model: / Trim / Edition: ...) -> StockRecord field values (only those present)."""
    soup = BeautifulSoup(html, "lxml")
    out = {}
    for lab in soup.find_all("div"):
        if not _cls(lab, "label--"):
            continue
        key = _txt(lab.get_text(" ")).rstrip(":").lower()
        field = _DETAIL_KEYS.get(key)
        if not field or lab.parent is None:
            continue
        val = _txt(lab.parent.get_text(" ")).replace(lab.get_text(" ").strip(), "", 1).strip()
        if not val:
            continue
        if field in ("year", "mileage_km", "engine_cc"):
            v = _int(val)
        elif field == "fuel":
            v = FUELS.get(re.sub(r"[^a-z ]", "", val.lower()).strip()) or next((f for k, f in FUELS.items() if k in val.lower()), None)
        elif field == "transmission":
            v = GEARS.get(val.lower()) or next((g for k, g in GEARS.items() if k in val.lower()), None)
        elif field == "condition":
            v = CONDITIONS.get(val.lower())
        else:
            v = val
        if v not in (None, ""):
            out[field] = v
    pt = soup.get_text(" ")
    i, j = pt.find("views"), pt.find("Brand:")
    price, _ = parse_price(pt[i:j] if 0 <= i < j else "")
    if price:
        out["detail_price_lkr"] = price
    m = re.search(r"Posted on\s*(\d{1,2} \w{3}(?: \d{4})?\s+\d{1,2}:\d{2}\s*[ap]m)", soup.get_text(" "), re.I)
    if m:
        out["posted_text"] = _txt(m.group(1))
    return out


def qa(rec: StockRecord, today: Optional[datetime] = None):
    """-> (reject_reason or None, flags). A reject is dropped (and logged); flags stay on the record."""
    if not rec.title or len(rec.title) < 3:
        return "no title", []
    flags = []
    if rec.price_lkr is not None and not (PRICE_MIN <= rec.price_lkr <= PRICE_MAX):
        return f"implausible price {rec.price_lkr}", []
    yr_max = (today or datetime.now(timezone.utc)).year + 1
    if rec.year is not None and not (1950 <= rec.year <= yr_max):
        flags.append("year_out_of_range")
    if rec.condition == "new" and (rec.mileage_km or 0) > 500:
        flags.append("new_with_mileage")
    if rec.condition in ("used",) and rec.mileage_km == 0:
        flags.append("used_with_zero_km")
    if rec.engine_cc is not None and not (50 <= rec.engine_cc <= 8000):
        flags.append("engine_cc_out_of_range")
    if rec.brand is None:
        flags.append("brand_unknown")
    return None, flags


def card_hash(rec: StockRecord) -> str:
    d = rec.model_dump()
    return sha256(json.dumps({k: d[k] for k in CARD_FIELDS}, sort_keys=True, ensure_ascii=False))


def payload(rec: StockRecord) -> str:
    return json.dumps(rec.model_dump(), sort_keys=True, ensure_ascii=False)


def extract_stock(parser: str, html: str, dealer_key: str, url: str) -> list[StockRecord]:
    if parser != "ikman_shop":
        raise ValueError(f"unknown stock parser '{parser}'. Available: ikman_shop")
    return parse_ikman_shop(html, dealer_key, url)
