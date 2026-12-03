"""Dealer / reseller extraction (the `resellers` track). Deterministic parsers per directory, never inventing a value (None when absent).

A listing page holds MANY dealers, so records are keyed by `dealer_key` (the directory's own shop id / slug; name+town only when it has none),
not by URL. Volatile counters ("Views: 28013") are scrubbed from the HTML BEFORE it is hashed or parsed, so they can neither create a new
page version on every run nor leak into a record.

Only business data is kept: name, town, district, address, phones as published, brands as stated, category.
Individual-seller profiles are not collected (a shop's own listing is a business; a person's profile is not)."""
import json
import re
from typing import Optional
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
from pydantic import BaseModel, Field, ValidationError

from mi.clean import sha256

PARSERS_VERSION = 3      # bump when a parser changes: stored listing pages are then re-read once (records are idempotent)

DISTRICTS = ("Ampara", "Anuradhapura", "Badulla", "Batticaloa", "Colombo", "Galle", "Gampaha", "Hambantota", "Jaffna", "Kalutara", "Kandy",
             "Kegalle", "Kilinochchi", "Kurunegala", "Mannar", "Matale", "Matara", "Monaragala", "Mullaitivu", "Nuwara Eliya", "Polonnaruwa",
             "Puttalam", "Ratnapura", "Trincomalee", "Vavuniya")
_DISTRICT_ALIAS = {"anuradapura": "Anuradhapura", "moneragala": "Monaragala", "nuwaraeliya": "Nuwara Eliya", "nuwara-eliya": "Nuwara Eliya"}
_DISTRICT = {d.lower(): d for d in DISTRICTS} | _DISTRICT_ALIAS

CATEGORIES = ("car_new_authorised", "car_brandnew_listed", "car_sales", "vehicle_dealer", "motorbike_3w", "commercial", "other")


class DealerRecord(BaseModel):
    dealer_key: str
    name: str
    branch: Optional[str] = None
    town: Optional[str] = None
    district: Optional[str] = None
    address: Optional[str] = None
    phones: list[str] = Field(default_factory=list)
    brands_stated: list[str] = Field(default_factory=list)
    category: str = "other"
    website: Optional[str] = None
    listing_url: Optional[str] = None
    source_url: str


# ------------------------------------------------------------------ normalisation
def _national(digits: str) -> str:
    if digits.startswith("0094"):
        digits = digits[2:]
    if digits.startswith("94") and len(digits) >= 11:
        return digits[2:]
    return digits[1:] if digits.startswith("0") else digits


def _numbers(digits: str, plus: bool = False) -> list[str]:
    """One run of digits -> Sri Lankan numbers. Nine national digits make a number; what follows is a second number (starts with 0 / +94) or an
    extension that is dropped ('0113 082 990-5'). A '+' number that is not +94 (e.g. +86...) is foreign and skipped, never mangled."""
    if plus and not digits.startswith("94"):
        return []
    n = _national(digits)
    if len(n) < 9:
        return []
    out = ["+94" + n[:9]]
    rest = n[9:]
    if len(rest) >= 9 and rest.startswith("0"):
        out += _numbers(rest)
    return out


def norm_phone(raw: str | None) -> str | None:
    """'0777 904702' / '+94 112 999 555' / '0114 266 666' -> '+94777904702'. None if it is not a plausible Sri Lankan number."""
    got = phones_in(raw)
    return got[0] if got and len(re.sub(r"\D", "", raw or "")) <= 12 else None


def phones_in(text: str | None) -> list[str]:
    out = []
    for m in re.finditer(r"(\+?)\d[\d\s\-().]{6,}\d", text or ""):
        for p in _numbers(re.sub(r"\D", "", m.group(0)), plus=bool(m.group(1))):
            if p not in out:
                out.append(p)
    return out


def norm_district(s: str | None) -> str | None:
    return _DISTRICT.get(re.sub(r"\s+", " ", (s or "").strip()).lower())


def split_place(place: str | None):
    """'Mount Lavinia, Colombo' -> ('Mount Lavinia', 'Colombo');  'Colombo' -> (None, 'Colombo');  'Kandy' -> ('Kandy', 'Kandy')."""
    parts = [x.strip() for x in (place or "").split(",") if x.strip()]
    if not parts:
        return None, None
    dist = norm_district(parts[-1])
    if dist:
        town = ", ".join(parts[:-1]) or (None if len(parts) == 1 and parts[0].lower() == dist.lower() and dist == "Colombo" else dist)
        return town, dist
    return ", ".join(parts), None


def slug_key(*parts) -> str:
    return re.sub(r"[^a-z0-9]+", "-", " ".join(p or "" for p in parts).lower()).strip("-")


def _txt(s) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip()


# ------------------------------------------------------------------ scrubbing (volatile text) + page counts
_VOLATILE = re.compile(r"(Views:\s*\d+|\b\d[\d,]*\s+views?\b)", re.I)


def scrub(html: str) -> str:
    """Remove counters that change on every fetch (Auto-Lanka 'Views: 28013'). Applied before hashing AND parsing."""
    return _VOLATILE.sub("", html)


def total_items(html: str, rx: str) -> Optional[int]:
    m = re.search(rx, html)
    return int(m.group(1).replace(",", "")) if m else None


# ------------------------------------------------------------------ parsers: (html, page_url, opts) -> [DealerRecord]
def _category_autolanka(label: str, default: str) -> str:
    low = label.lower()
    if "brand" in low and "new" in low:
        return "car_brandnew_listed"      # the directory's own label ("Brandnew Dealers"); NOT proof that the dealer is an authorised distributor
    if "motorbike" in low or "three" in low:
        return "motorbike_3w"
    if "car sales" in low:
        return "car_sales"
    return default


def parse_autolanka(html: str, url: str, opts: dict) -> list[DealerRecord]:
    soup = BeautifulSoup(html, "lxml")
    out = []
    for a in soup.select("a[href*='/shops/']"):
        card = a.select_one(".avdt-item")
        m = re.search(r"/shops/(.+)/(\d+)\.htm", a["href"])
        if not card or not m:
            continue
        name = _txt((card.select_one(".item-title") or a).get_text(" "))
        town, district = split_place(_txt((card.select_one(".item-cat") or a).get_text(" ")))
        if not district:        # many cards show no place; the shop URL ends with the district:  /shops/<name>-<District>/<id>.htm
            tail = re.split(r"-", m.group(1))
            district = next((d for d in (norm_district(" ".join(tail[-2:])), norm_district(tail[-1])) if d), None)
        label = _txt((card.select_one(".item-price") or a).get_text(" "))
        meta = _txt((card.select_one(".meta-content") or a).get_text(" "))
        out.append(_mk(dealer_key=f"autolanka:{m.group(2)}", name=name, town=town, district=district, phones=phones_in(meta),
                       category=_category_autolanka(label, opts.get("default_category", "other")),
                       listing_url=f"https://www.auto-lanka.com/shops/{m.group(1)}/{m.group(2)}.htm", source_url=url))
    return [r for r in out if r]


def parse_motorguide(html: str, url: str, opts: dict) -> list[DealerRecord]:
    """MotorGuide embeds the WHOLE category as one schema.org ItemList of LocalBusiness (143 dealers for category 402 on one page)."""
    out = []
    for m in re.finditer(r'<script type="application/ld\+json"[^>]*>(.*?)</script>', html, re.S):
        try:
            data = json.loads(m.group(1))
        except ValueError:
            continue
        if data.get("@type") != "ItemList":
            continue
        for el in data.get("itemListElement", []):
            it = el.get("item") or {}
            addr = it.get("address") or {}
            link = it.get("url") or ""
            slug = urlsplit(link).path.rstrip("/").rsplit("/", 1)[-1] or slug_key(it.get("name"), addr.get("addressLocality"))
            out.append(_mk(dealer_key=f"motorguide:{slug}", name=_txt(it.get("name")), town=_txt(addr.get("addressLocality")) or None,
                           district=norm_district(addr.get("addressRegion")), address=_txt(addr.get("streetAddress")) or None,
                           phones=phones_in(it.get("telephone")), category=opts.get("default_category", "vehicle_dealer"),
                           listing_url=link or None, source_url=url))
    return [r for r in out if r]


def parse_gac(html: str, url: str, opts: dict) -> list[DealerRecord]:
    """gacsrilanka.com/dealership-details/: after the 'Dealers & showrooms' heading each block is  name / address / phone / 'View On map'."""
    lines = [_txt(x) for x in BeautifulSoup(html, "lxml").get_text("\n").split("\n")]
    lines = [x for x in lines if x]
    start = next((i for i, x in enumerate(lines) if re.search(r"showrooms", x, re.I)), None)
    if start is None:
        return []
    out, block = [], []
    for x in lines[start + 1:]:
        if re.fullmatch(r"view on map", x, re.I):
            if len(block) >= 3 and phones_in(block[-1]):
                name, phone, addr = block[0], block[-1], ", ".join(block[1:-1])
                town_hit = re.search(r"(Colombo\s*\d+|Kandy|Galle|Kurunegala|Jaffna|Negombo|Matara)\s*$", addr, re.I)
                town = _txt(town_hit.group(1)).title() if town_hit else None
                dist = norm_district("Colombo" if town and town.lower().startswith("colombo") else town)
                out.append(_mk(dealer_key=f"gac:{slug_key(name)}", name=name, town=town, district=dist, address=addr, phones=phones_in(phone),
                               brands_stated=["GAC"], category="car_new_authorised", source_url=url))
            block = []
        else:
            block.append(x)
    return [r for r in out if r]


def _mk(**kw) -> Optional[DealerRecord]:
    kw = {k: (v if v not in ("", []) else None) if k not in ("phones", "brands_stated") else (v or []) for k, v in kw.items()}
    try:
        rec = DealerRecord(**kw)
    except ValidationError:
        return None
    if not rec.name or len(rec.name) < 2:
        return None
    return rec


PARSERS = {"autolanka": parse_autolanka, "motorguide": parse_motorguide, "gac": parse_gac}


def extract_dealers(parser: str, html: str, url: str, opts: dict | None = None) -> list[DealerRecord]:
    fn = PARSERS.get(parser)
    if fn is None:
        raise ValueError(f"unknown dealer parser '{parser}'. Available: {', '.join(PARSERS)}")
    seen, out = set(), []
    for r in fn(html, url, opts or {}):
        if r.dealer_key not in seen:         # one row per dealer per page
            seen.add(r.dealer_key)
            out.append(r)
    return out


def payload(rec: DealerRecord) -> str:
    return json.dumps(rec.model_dump(), sort_keys=True, ensure_ascii=False)


def record_hash(rec: DealerRecord) -> str:
    """Hash of the dealer's facts only: the page it was seen on (it moves between pages as a directory re-sorts) is not part of it."""
    return sha256(json.dumps(rec.model_dump(exclude={"source_url"}), sort_keys=True, ensure_ascii=False))
