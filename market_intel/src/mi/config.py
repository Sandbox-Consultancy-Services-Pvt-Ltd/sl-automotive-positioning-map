"""Per-source YAML config with defaults. Adding a website = adding one YAML file."""
import ipaddress
import re
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from mi import scope

DEFAULTS = {
    "source_type": "official_company",
    "priority": "high",
    "interval_min": 180,
    "allowed_domains": [],
    "discovery": ["sitemap", "wp_rest", "rss", "links"],
    "link_depth": 2,                # "links" discovery: follow the home page navigation this many levels...
    "link_cap": 30,                 # ...fetching at most this many pages
    "tavily_map_limit": 50,         # pages per Tavily map call (live: about 1 credit per 5 pages at depth 2)
    "tavily_map_depth": 2,          # how deep Tavily explores (default of the API is 1, which finds very little on app-style sites)
    "tavily_map_days": 30,          # a site is mapped at most once per this many days (credits!)
    "max_pages": None,              # crawl budget: fetch at most this many pages per run (never-fetched, shallow pages first); the rest wait for the next run
    "limit": None,                  # test mode: process at most N pages and N files per source (python -m mi run --limit N)
    "min_delay": 1.5,
    "timeout": 20,
    "retries": 3,
    "verify_interval_hours": 168,   # re-fetch + hash even when hints say "unchanged"
    "miss_threshold": 3,            # consecutive runs absent from discovery before 'removed'
    "min_chars": 200,               # thinner pages are treated as JS-rendered -> Tavily fallback if available
    "exclude_patterns": [],
    "exclude_kinds": [],
    "category_by_kind": {},
    "category_rules": [],           # [{pattern: regex on URL path, category: str}]
    "main_selectors": None,
    "strip_selectors": None,
    "extractors": {},               # {category: 'vehicle'}
    "company": None,
    "brand": None,
    "use_tavily_fallback": True,
}


ROOT = Path(__file__).resolve().parents[2]            # market_intel/
REGISTRY_PATH = ROOT / "registry" / "distributors.yaml"
PROFILE_DIR = ROOT / "registry" / "profiles"
KINDS = ("official_company", "distributor", "manufacturer", "marketplace", "news")
EXTRACTORS = ("vehicle", "dealer", "stock")                            # names accepted in a registry entry's `extract:`
_ID = re.compile(r"^[a-z][a-z0-9_]{1,40}$")


class RegistryError(ValueError):
    pass


def _check_url(url, where):
    p = urlsplit(str(url))
    host = (p.hostname or "").lower()
    if p.scheme not in ("http", "https") or not host:
        raise RegistryError(f"{where}: '{url}' must be an http(s) URL with a host")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if host == "localhost" or host.endswith(".local") or (ip and not ip.is_global):
        raise RegistryError(f"{where}: '{url}' points to a private/local address")
    return host


def build_source_cfg(entry: dict, profile_dir=PROFILE_DIR) -> dict:
    """Merge DEFAULTS < profile yaml < registry entry into the dict the Pipeline expects (validated)."""
    sid = entry.get("id")
    if not isinstance(sid, str) or not _ID.match(sid):
        raise RegistryError(f"source id {sid!r} must be lowercase letters/digits/underscore (e.g. toyota_lk)")
    where = f"source '{sid}'"
    urls, extra = list(entry.get("urls") or []), list(entry.get("extra_urls") or [])
    if not urls:
        raise RegistryError(f"{where}: needs at least one URL in `urls`")
    hosts = [_check_url(u, f"{where} urls") for u in urls] + [_check_url(u, f"{where} extra_urls") for u in extra]
    kind = entry.get("kind", "official_company")
    if kind not in KINDS:
        raise RegistryError(f"{where}: kind '{kind}' must be one of {', '.join(KINDS)}")
    bad = [x for x in (entry.get("extract") or []) if x not in EXTRACTORS]
    if bad:
        raise RegistryError(f"{where}: unknown extractor(s) {bad}; available: {', '.join(EXTRACTORS)}")
    prof = {}
    if entry.get("profile"):
        pp = Path(profile_dir) / f"{entry['profile']}.yaml"
        if not pp.exists():
            raise RegistryError(f"{where}: profile file {pp} not found")
        prof = yaml.safe_load(pp.read_text(encoding="utf-8")) or {}
    cfg = {**DEFAULTS, **prof}
    cfg.update({"id": sid, "name": entry.get("name") or prof.get("name") or sid, "base_url": urls[0],
                "urls": urls, "extra_urls": extra, "source_type": kind if "kind" in entry else cfg["source_type"],
                "enabled": bool(entry.get("enabled", True)), "profile": entry.get("profile")})
    for k in ("brand", "company"):
        if entry.get(k):
            cfg[k] = entry[k]
    for k in ("country", "group"):                          # optional master data, shown in sources.csv
        cfg[k] = str(entry[k]) if entry.get(k) else cfg.get(k, "")
    cfg["brands"] = [str(b) for b in (entry.get("brands") or [])]
    wanted = entry.get("extract")                         # None = not stated in registry/distributors.yaml
    if "dealer" in (wanted or []):   # a dealer-directory source: never run vehicle detection on listing pages (it would invent vehicles from any 'Rs.' text)
        cfg["extractors"] = {"dealer": "dealer"}
        for k in ("dealer_parser", "default_category", "paginate", "count_regex"):
            if entry.get(k) is not None:
                cfg[k] = entry[k]
        if not cfg.get("dealer_parser"):
            raise RegistryError(f"{where}: extract: [dealer] needs `dealer_parser` (in the registry entry or its profile)")
        if "dealer_extra" in entry:
            cfg["dealer_extra"] = list(entry["dealer_extra"] or [])
    elif "stock" in (wanted or []):   # dealer stock: the ads on each dealer's own shop page (shop URLs come from the dealers of the same track)
        cfg["extractors"] = {"stock": "stock"}
        for k in ("stock_parser", "stock_from", "detail_cap"):
            if entry.get(k) is not None:
                cfg[k] = entry[k]
        if not cfg.get("stock_parser") or not cfg.get("stock_from"):
            raise RegistryError(f"{where}: extract: [stock] needs `stock_parser` and `stock_from` (the host whose dealer shop pages are read)")
        cfg["detail_cap"] = int(cfg.get("detail_cap", 1500))
    elif prof:
        cfg["extractors"] = {**(cfg.get("extractors") or {}), **{x: x for x in (wanted or [])}}
    else:   # auto mode: every page is examined and becomes a vehicle record only if it really is a vehicle page. `extract: []` turns it off.
        cfg["extractors"] = {"*": "vehicle"} if (wanted is None or "vehicle" in wanted) else {}
    if not prof and "dealer" not in (wanted or []) and "stock" not in (wanted or []):
        if kind == "manufacturer":
            # global sites are huge: follow the navigation and let Tavily map them instead of downloading whole sitemaps,
            # and fetch at most `max_pages` pages per run (new, shallow pages first; the rest is picked up on the next runs)
            cfg["discovery"] = ["links", "tavily_map"]
            cfg.update(link_depth=3, link_cap=60, max_pages=300, max_files=scope.DEFAULT_MAX_FILES)
            cfg["exclude_patterns"] = list(cfg["exclude_patterns"]) + scope.MAKER_EXCLUDES      # no investor relations, newsroom, annual reports
        else:   # auto mode: also let Tavily map the site (uses free credits; skipped without a key or when the monthly cap is reached)
            cfg["discovery"] = list(cfg["discovery"]) + ["tavily_map"]
    if cfg["extractors"] == {"dealer": "dealer"}:      # directory listing pages: exactly the generated pages / listed URLs, never a site crawl
        cfg["discovery"] = (["paginate"] if cfg.get("paginate") else []) + ["seeds"]
        cfg["link_cap"] = 0
    if cfg["extractors"] == {"stock": "stock"}:
        cfg["discovery"] = ["dealer_pages"] + (["seeds"] if entry.get("extra_urls") else [])
        cfg["link_cap"] = 0
    if entry.get("discovery"):
        cfg["discovery"] = [str(m) for m in entry["discovery"]]
    for k in ("min_delay", "verify_interval_hours", "timeout", "fresh_hours"):       # politeness / freshness per source (registry entry wins over the profile)
        if entry.get(k) is not None:
            cfg[k] = float(entry[k])
    for k in ("max_pages", "max_files", "link_depth", "link_cap", "tavily_map_limit", "tavily_map_depth", "tavily_map_days"):
        if entry.get(k) is not None:
            cfg[k] = int(entry[k])
    # explicit URLs are fetched as "seeds". With a profile (hand-tuned site) only the extras are seeded, so existing behaviour is unchanged;
    # without one the start URLs are seeded too, which makes a site with no sitemap/REST/RSS still work.
    cfg["seed_urls"] = extra + (urls[1:] if prof else urls)
    if cfg["extractors"] == {"stock": "stock"}:        # the start URL only names the host; the shop pages come from the dealers table
        cfg["seed_urls"] = extra
    if cfg["seed_urls"] and "seeds" not in cfg["discovery"]:
        cfg["discovery"] = list(cfg["discovery"]) + ["seeds"]
    if entry.get("scope"):   # pages-only source: fetch exactly the listed URLs, never crawl the rest of the (possibly global) site
        if not str(entry["scope"]).startswith("/"):
            raise RegistryError(f"{where}: scope must be a path starting with /, got {entry['scope']!r}")
        cfg["scope"], cfg["seed_urls"], cfg["crawl"] = entry["scope"], extra + urls, bool(entry.get("crawl"))
        if cfg["crawl"]:   # crawl BELOW the path (a manufacturer's English section) but never the rest of the site; bounded by max_pages
            cfg["discovery"] = ["links", "tavily_map", "seeds"]
            cfg.update(link_depth=max(cfg["link_depth"], 3), link_cap=max(cfg["link_cap"], 60), max_pages=cfg["max_pages"] or 300)
        else:              # pages-only: exactly the listed URLs
            cfg["discovery"] = ["seeds"]
    doms = [h[4:] if h.startswith("www.") else h for h in hosts]
    cfg["allowed_domains"] = sorted(set(list(prof.get("allowed_domains") or []) + doms))
    return cfg


def load_registry(path=None, profile_dir=PROFILE_DIR) -> list:
    """All sources in registry/distributors.yaml as merged cfg dicts; raises RegistryError with a precise message on bad input."""
    path = Path(path or REGISTRY_PATH)
    if not path.exists():
        raise RegistryError(f"registry {path} not found")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    out, seen, names = [], set(), {}
    for i, entry in enumerate(data.get("sources") or []):
        if not isinstance(entry, dict):
            raise RegistryError(f"sources[{i}] must be a mapping")
        cfg = build_source_cfg(entry, profile_dir)
        if cfg["id"] in seen:
            first = next(c for c in out if c["id"] == cfg["id"])
            if first["base_url"] != cfg["base_url"]:
                raise RegistryError(f"duplicate source id '{cfg['id']}' with different websites ({first['base_url']} vs {cfg['base_url']})")
            # the same site registered twice (typically two people ran `go`, and Git kept both appended entries): merge, never fail
            for k in ("extra_urls", "seed_urls"):
                first[k] = first[k] + [u for u in cfg[k] if u not in first[k]]
            continue
        seen.add(cfg["id"])
        if cfg["name"] in names:   # the database identifies a source by NAME: two entries sharing one would overwrite each other's pages
            raise RegistryError(f"sources '{names[cfg['name']]}' and '{cfg['id']}' have the same name '{cfg['name']}'; names must be unique")
        names[cfg["name"]] = cfg["id"]
        out.append(cfg)
    return out


def get_source(ident: str, path=None, profile_dir=PROFILE_DIR) -> dict:
    """Resolve `--source`: a registry id, or (legacy) a path to a single source yaml file."""
    if Path(ident).suffix in (".yaml", ".yml") and Path(ident).exists():
        return load_source(ident)
    for c in load_registry(path, profile_dir):
        if c["id"] == ident:
            return c
    raise RegistryError(f"unknown source '{ident}'. Known: {', '.join(c['id'] for c in load_registry(path, profile_dir)) or 'none'}")


def load_source(path) -> dict:
    cfg = {**DEFAULTS, **yaml.safe_load(Path(path).read_text(encoding="utf-8"))}
    if not cfg.get("name") or not cfg.get("base_url"):
        raise ValueError("source config needs name and base_url")
    if not cfg["allowed_domains"]:
        from urllib.parse import urlsplit
        cfg["allowed_domains"] = [urlsplit(cfg["base_url"]).hostname]
    return cfg
