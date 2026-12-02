"""Generic vehicle-page extraction for sites that have no hand-written profile (auto mode).

Principles (same as the Toyota extractor): deterministic, evidence-based, never invent. A field is filled only when the
page states it; everything else stays null. A page becomes a vehicle record only when it *states hard specifications*
(at least MIN_SPEC_KINDS different kinds, e.g. engine cc, kW, Nm, battery kWh, range, fuel tank, seats), so home pages,
listing pages, service pages and most articles are never turned into vehicles. Blog/news posts are skipped by page kind
and URL. The brand comes from the registry, else from the page title, URL path or domain (known-brand list); if none is
found the page is skipped rather than guessed."""
import json
import re
from urllib.parse import unquote, urlsplit

from mi.datasets.prices import parse_amounts
from mi.datasets.specs import extract_page
from mi.extract import VehicleRecord

EXTRACTOR_VERSION = "2026-12-03.2"   # bump when detection logic changes: stored pages are then re-read once on the next run
MIN_SPEC_KINDS = 3
PRICE_RANGE = (1_000_000, 150_000_000)
NUMERIC_KINDS = {"engine_displacement_cc", "engine_displacement_l", "power_kw", "power_hp", "torque_nm", "battery_kwh", "range_km",
                 "fuel_tank_l", "seating_capacity", "transmission_speeds", "airbags", "wheel_inch", "display_inch"}
NEWS_KINDS = {"post", "news", "article", "attachment", "story"}
NEWS_URL = re.compile(r"/(?:news|newsroom|blog|blogs|press|media-centre|articles?|stories|events?|offers?|promotions?|careers?|"
                      r"tag|category|author|ir|investors?|sustainability|corporate|company|about-us|csr|esg|recruit|"
                      r"annual-reports?|financials?)/|/20\d\d/\d\d/", re.I)
# sub-pages of ONE model's page (/tata-curvv/features/): never a model of their own, they fold into the parent
SUBPAGES = {"features", "feature", "gallery", "variants", "variant", "colours", "colors", "interior", "exterior", "accessories",
            "automobiles", "certified pre owned", "certified pre-owned", "cpo", "specs", "specifications", "technology", "safety",
            "performance", "dimensions", "videos", "360 view", "design", "price", "prices", "pricing", "overview", "brochure", "brochures"}

# canonical name -> aliases (lower case). Longest alias is tried first.
BRANDS = {
    "Toyota": ["toyota"], "Honda": ["honda"], "Nissan": ["nissan"], "Suzuki": ["suzuki"], "Mitsubishi": ["mitsubishi"],
    "Mazda": ["mazda"], "Hyundai": ["hyundai"], "Kia": ["kia"], "Renault": ["renault"], "Peugeot": ["peugeot"],
    "Perodua": ["perodua"], "Daihatsu": ["daihatsu"], "Isuzu": ["isuzu"], "Subaru": ["subaru"], "Lexus": ["lexus"],
    "BMW": ["bmw"], "Mercedes-Benz": ["mercedes-benz", "mercedes benz", "mercedes"], "Audi": ["audi"],
    "Volkswagen": ["volkswagen"], "Volvo": ["volvo"], "Porsche": ["porsche"], "Land Rover": ["land rover", "landrover"],
    "Jaguar": ["jaguar"], "MG": ["mg"], "BYD": ["byd"], "Denza": ["denza"], "Chery": ["chery"], "Omoda": ["omoda"],
    "Jaecoo": ["jaecoo"], "Jetour": ["jetour"], "Geely": ["geely"], "Haval": ["haval"], "GWM": ["gwm", "great wall"],
    "Changan": ["changan"], "Dongfeng": ["dongfeng"], "JAC": ["jac"], "Foton": ["foton"], "DFSK": ["dfsk"],
    "Wuling": ["wuling"], "BAW": ["baw"], "Tata": ["tata"], "Mahindra": ["mahindra"], "Deepal": ["deepal"], "JMEV": ["jmev"], "Higer": ["higer"], "Torrex": ["torrex"],
    "Leapmotor": ["leapmotor"], "Kaiyi": ["kaiyi"], "SRM": ["srm"], "Zeekr": ["zeekr"], "Xpeng": ["xpeng"], "Tesla": ["tesla"],
    "Ford": ["ford"], "Chevrolet": ["chevrolet"], "Jeep": ["jeep"], "Fiat": ["fiat"], "Skoda": ["skoda"], "Citroen": ["citroen"],
    "Mini": ["mini"], "Proton": ["proton"], "KGM": ["kgm", "ssangyong"], "Hino": ["hino"], "Eicher": ["eicher"], "Ashok Leyland": ["ashok leyland", "lal"],
}
MODEL_URL = re.compile(r"/(?:product|products|vehicle|vehicles|vehicle-model|models?|cars?|new-cars?|our-vehicles|range|showroom|"
                       r"utility-vehicles|passenger-vehicles|commercial-vehicles|ice|ev)/[^/?#]+", re.I)
GENERIC_TITLES = {"model overview", "overview", "models", "model", "vehicles", "vehicle", "products", "product", "home", "configure",
                  "configurator", "specifications", "specs", "brochures", "brochure", "compare", "range", "our range", "showroom",
                  "new cars", "cars", "passenger vehicles", "commercial vehicles", "electric vehicles", "page not found", "404"}
VARIANT_WORDS = {"dynamic", "standard", "premium", "advanced", "superior", "comfort", "sport", "luxury", "base", "plus", "pro", "evo",
                 "lite", "std", "gt", "ex", "lx", "xl", "auto", "manual", "at", "mt", "cvt", "hev", "phev", "mhev"}
_ALIASES = sorted(((a, canon) for canon, al in BRANDS.items() for a in al), key=lambda x: -len(x[0]))
_SEP = re.compile(r"\s*[|–—]\s*|\s+-\s+|\s*:\s*")
_NOISE = re.compile(r"\b(?:price(?:s)?(?: in sri lanka)?|pricing|in sri lanka|sri lanka|specifications?|specs?|review|brochure|"
                    r"buy(?: now)?|book a test drive|test drive|brand new|all[- ]new|new)\b", re.I)
_ENGINE_TAIL = re.compile(r"\s+(?:\d\.\d\s?l?\b|\d{3,4}\s?cc\b|turbo\b|hybrid\b|hev\b|phev\b|mhev\b|diesel\b|petrol\b).*$", re.I)
BODY = (("pickup", r"\b(?:pick-?up|double cab|single cab|crew cab)\b"), ("suv", r"\bsuv\b|\bcrossover\b"), ("sedan", r"\bsedan\b|\bsaloon\b"),
        ("hatchback", r"\bhatch(?:back)?\b"), ("mpv", r"\bmpv\b|\bpeople mover\b|\bminivan\b"), ("van", r"\bvan\b|\bminibus\b"),
        ("coupe", r"\bcoupe\b|\bcoupé\b"), ("truck", r"\btruck\b|\blorry\b"), ("convertible", r"\bconvertible\b|\bcabriolet\b"))


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def infer_brand(cfg_brand, title, url):
    """registry brand > title > URL path > domain. Returns the canonical name or None (never a guess)."""
    if cfg_brand:
        return cfg_brand
    low = f" {(title or '').lower()} "
    for alias, canon in _ALIASES:
        if re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z])", low):
            return canon
    p = urlsplit(url)
    path = f" {re.sub(r'[-_/]+', ' ', p.path.lower())} "
    for alias, canon in _ALIASES:
        if re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z])", path):
            return canon
    host = _norm((p.hostname or "").removeprefix("www."))
    label = _norm((p.hostname or "").removeprefix("www.").split(".")[0])
    for alias, canon in _ALIASES:
        a = _norm(alias)
        if (len(a) >= 4 and a in host) or (len(a) >= 3 and label.startswith(a)) or a == label:     # gwmsrilanka.lk -> GWM
            return canon
    return None


def clean_model_name(title: str, brand: str | None):
    """'Kia Seltos | Kia Motors Lanka' -> 'Seltos'; 'BYD ATTO 1 Dynamic - Price in Sri Lanka' -> 'ATTO 1 Dynamic'."""
    parts = [s for s in _SEP.split(title or "") if s.strip()]
    if not parts:
        return None
    name = _NOISE.sub(" ", parts[0])
    if brand:
        for alias in sorted(BRANDS.get(brand, [brand.lower()]) + [brand.lower()], key=len, reverse=True):
            name = re.sub(rf"^\s*{re.escape(alias)}(?![a-z0-9])[\s\-]*", "", name, flags=re.I)
    name = re.sub(r"\s+(?:electric car|electric vehicle|car|cars|vehicle)$", "", name, flags=re.I)      # "Nexon Car" -> "Nexon"
    short = _ENGINE_TAIL.sub("", name)                                                                  # "Carnival 1.6L Turbo Hybrid" -> "Carnival"
    name = short if len(short) >= 2 else name
    name = re.sub(r"\s+", " ", name).strip(" -–—|:")
    if len(name) < 2 or len(name) > 40 or len(name.split()) > 6:                # a headline ("AMW expands ... showroom"), not a model
        return None
    low_name = re.sub(r"[-_]+", " ", name.lower())
    if low_name in GENERIC_TITLES or low_name in SUBPAGES or _norm(name) == _norm(brand or "") or re.search(r"\bcertified pre[- ]?owned\b|\bcpo\b", low_name):
        return None
    # a title that is only a brand / sub-brand ("Deepal" on every deepal.lk model page under brand Changan) names no model:
    # return None so the URL slug (/models/s07/) is used, otherwise all those pages collapse into one record
    if any(_norm(name) == _norm(alias) for alias, _canon in _ALIASES):
        return None
    if name.endswith("."):                                                     # a sentence ("Multifunction sports steering wheel."), not a model
        return None
    return name.title() if name.isupper() and len(name) > 4 and name.replace(" ", "").isalpha() else name   # "YARIS CROSS" yes, "E6 EV" no


def variant_of(model: str):
    """Trim words at the END of a model name: 'ATTO 1 Dynamic' -> 'Dynamic', 'Atto 3 Evo Advanced' -> 'Evo Advanced'. The model name itself is kept
    unchanged (so model_key and the spec join do not move); None when the name has no trim suffix or is only trim words."""
    toks = (model or "").split()
    k = len(toks)
    while k > 1 and toks[k - 1].lower() in VARIANT_WORDS:
        k -= 1
    return " ".join(toks[k:]) or None if k < len(toks) else None


def name_from_url(url: str):
    """Fallback when the page title is generic ("Model overview"): the slug after /models/, /product/, /vehicle/ ... or the page file name."""
    segs = [s for s in urlsplit(url).path.split("/") if s]
    while len(segs) > 1 and re.sub(r"[-_]+", " ", segs[-1].lower()) in SUBPAGES:      # /tata-curvv/features/ -> the model is tata-curvv
        segs = segs[:-1]
    seg = None
    for i, s in enumerate(segs[:-1]):
        if re.fullmatch(r"(?:product|products|vehicle|vehicles|vehicle-model|models?|cars?|ice|ev|utility-vehicles)", s, re.I):
            seg = segs[i + 1]
            break
    if seg is None and segs:
        seg = segs[-1]
    if not seg:
        return None
    seg = re.sub(r"\.(?:html?|php|aspx?)$", "", seg, flags=re.I)
    seg = re.sub(r"[-_](?:detail|details|page|overview)$", "", seg, flags=re.I)
    name = re.sub(r"[-_]+", " ", seg).strip()
    if not 2 <= len(name) <= 30:
        return None
    return name.upper() if len(name) <= 3 else name.title()


def core_tokens(model: str, brand: str | None) -> set:
    """Identifying words of a model name: lower-case tokens without the brand and without trim/variant words ("Dynamic", "Premium")."""
    drop = VARIANT_WORDS | set(re.findall(r"[a-z0-9]+", (brand or "").lower()))
    toks = set(re.findall(r"[a-z0-9]+", (model or "").lower())) - drop
    return toks if sum(len(t) for t in toks) >= 3 else set()


def brochure_matches(model: str, brand: str | None, pdf_links) -> bool:
    """True when a linked PDF's file name carries the model name, e.g. 'Kia-EV5.pdf' for 'EV5'."""
    core = core_tokens(model, brand)
    return bool(core) and any(core <= file_tokens(u) for u in pdf_links)


def file_tokens(url: str) -> set:
    """Lower-case words of a file name, URL-decoded first ('2025%20MAZDA%20CX-5%20SPEC.pdf' -> {2025, mazda, cx, 5, spec})."""
    return set(re.findall(r"[a-z0-9]+", unquote(urlsplit(url).path.rsplit("/", 1)[-1]).lower()))


def spec_kinds(text: str) -> dict:
    """First value seen per numeric spec kind on the page: {'torque_nm': 440.0, ...}."""
    found = {}
    for key, _vt, vn, _unit, _snip in extract_page(text):
        if key in NUMERIC_KINDS and key not in found:
            found[key] = vn
    return found


def extract_vehicle_auto(company, cfg_brand, url, title, text, pdf_links, kind=None, prices=True):
    """-> (VehicleRecord, payload_json) or None when the page is not a vehicle page we can attribute to a brand."""
    if (kind or "").lower() in NEWS_KINDS or NEWS_URL.search(urlsplit(url).path + "/"):
        return None
    brand = infer_brand(cfg_brand, title, url)
    model = (clean_model_name(title, brand) or name_from_url(url)) if brand else None
    if not brand or not model or model.lower() in GENERIC_TITLES or model.lower() in SUBPAGES:
        return None
    found = spec_kinds(text)
    # accept when the page states hard specs, OR it is a model-detail URL with at least one spec or a brochure,
    # OR it links a brochure whose file name carries the model name (dealer pages are mostly marketing prose; the specs live in the PDF)
    detail = bool(MODEL_URL.search(urlsplit(url).path))
    if not (len(found) >= MIN_SPEC_KINDS or (detail and (found or pdf_links)) or brochure_matches(model, brand, pdf_links)):
        return None
    low = text.lower()
    pt = []
    if re.search(r"\bplug[- ]in\b|\bphev\b", low):
        pt.append("plug-in hybrid")
    elif re.search(r"\bhybrid\b|\bhev\b", low):
        pt.append("hybrid")
    if re.search(r"\bbev\b|battery electric|fully electric|pure electric|100% electric|kwh\b", low) and "battery_kwh" in found:
        pt.append("electric")
    pt += [k for k, pat in (("diesel", r"\bdiesel\b"), ("petrol", r"\bpetrol\b|\bgasoline\b"), ("turbo", r"\bturbo")) if re.search(pat, low)]
    body_src = f"{title} {text[:400]}"
    body = next((b for b, pat in BODY if re.search(pat, body_src, re.I)), None)
    cc = found.get("engine_displacement_cc")
    tq = re.search(r"(\d{2,4})\s?N\.?m\b(?:\s*@\s*[\d,\-–\s]+\s*rpm)?", text, re.I)
    # prices only for Sri Lankan sites: a global maker's site quotes JPY / CNY / INR / EUR, and "Rs." on an Indian page is rupees, not LKR
    amounts = [a for a in parse_amounts(text) if PRICE_RANGE[0] <= a <= PRICE_RANGE[1]] if prices else []
    price = min(amounts) if amounts else None
    desc = next((ln for ln in text.split("\n") if len(ln) > 80), None)
    try:
        rec = VehicleRecord(
            company=company, brand=brand, model=model, variant=variant_of(model), body_type=body, powertrain=pt,
            engine_displacement_cc=int(cc) if cc and 600 <= cc <= 8000 else None,
            max_torque=re.sub(r"\s+", " ", tq.group(0)).strip() if tq else None,
            fuel_tank_l=int(found["fuel_tank_l"]) if "fuel_tank_l" in found and 20 <= found["fuel_tank_l"] <= 200 else None,
            brochure_urls=list(pdf_links), price=price, currency="LKR" if price else None,
            price_type="advertised" if price else "not_published",
            price_note=(f"lowest of {len(amounts)} prices stated on the page" if len(amounts) > 1 else None),
            source_url=url, description=desc)
    except Exception:
        return None
    return rec, json.dumps(rec.model_dump(), sort_keys=True, ensure_ascii=False)
