"""Dealer stock: `dealer_stock.csv` (one row per ad, current version, listed or delisted) and `dealer_profile.csv` (what each dealer sells, summed up).

Shards hold the ads; the profile is generated in combined/ from them, joined to the merged dealer rows through the shop URL. A dealer whose shop
page we read but that lists no ads has a profile with n_ads_listed 0 (absence is stated, not hidden). A dealer with no stock source has no
profile row at all: the data is not there, and nothing is inferred from its name."""
import json
import re
from collections import Counter
from statistics import median

from mi.datasets.dealers import clean_text

STOCK_COLUMNS = ["source_id", "dealer_key", "ad_id", "title", "brand", "model", "trim", "year", "condition", "mileage_km", "engine_cc", "fuel", "transmission",
                 "body_type", "category", "price_lkr", "price_text", "town", "district", "posted_text", "ad_url", "source_url", "status", "first_seen",
                 "last_seen", "delisted_at", "detail_fetched", "flags"]
PROFILE_COLUMNS = ["dealer_group_key", "name", "town", "district", "stock_dealer_key", "stock_basis", "n_ads_listed", "n_ads_delisted", "brands", "top_models",
                   "condition_mix", "categories", "price_min_lkr", "price_median_lkr", "price_max_lkr", "n_priced", "mileage_median_km", "towns",
                   "detail_coverage_pct", "first_seen", "last_seen"]


def curate_stock(con, ids=None) -> list:
    ids = ids or {}
    out = []
    for r in con.execute("SELECT * FROM dealer_stock WHERE is_current=1"):
        p = json.loads(r["payload"])
        row = {k: ("" if p.get(k) is None else p[k]) for k in ("brand", "model", "trim", "year", "condition", "mileage_km", "engine_cc", "fuel", "transmission",
                                                              "body_type", "category", "price_lkr", "price_text", "town", "district", "posted_text")}
        row.update({"source_id": ids.get(r["source_id"], ""), "dealer_key": r["dealer_key"], "ad_id": r["ad_id"], "title": clean_text(p.get("title")),
                    "ad_url": r["ad_url"], "source_url": r["source_url"], "status": r["status"] or "", "first_seen": r["first_seen"] or "",
                    "last_seen": r["last_seen"] or "", "delisted_at": r["delisted_at"] or "",
                    "detail_fetched": "true" if p.get("detail_fetched") else "false", "flags": ";".join(p.get("flags") or [])})
        for k in ("brand", "model", "trim", "town", "price_text"):
            row[k] = clean_text(row[k])
        out.append(row)
    return out


def _slug(url: str) -> str:
    return re.sub(r"[?#].*$", "", url or "").rstrip("/").rsplit("/", 1)[-1]


def _mix(counter: Counter, n: int, pct=False, top=None) -> str:
    items = counter.most_common(top)
    return ";".join(f"{k}:{round(100 * v / n)}%" if pct else f"{k}:{v}" for k, v in items) if n else ""


def attach_stock(merged: list, stock: list):
    """-> (merged rows with n_ads / top_brands / stock_basis filled, dealer_profile rows). Delisted ads are counted apart, never in the mix."""
    by_dealer = {}
    for s in stock:
        by_dealer.setdefault(s["dealer_key"], []).append(s)
    profiles = []
    for m in merged:
        m.setdefault("n_ads", "")
        m.setdefault("top_brands", "")
        m.setdefault("stock_basis", "")
        keys = sorted({f"ikman:{_slug(u)}" for u in (m.get("listing_urls") or "").split(";") if "ikman.lk/en/shops/" in u})
        if not keys:
            continue
        rows = [s for k in keys for s in by_dealer.get(k, [])]
        live = [s for s in rows if s["status"] == "listed"]
        n = len(live)
        brands = Counter(s["brand"] or "(unknown)" for s in live)
        models = Counter(f"{s['brand']} {s['model']}".strip() for s in live if s["model"])
        prices = [int(s["price_lkr"]) for s in live if str(s["price_lkr"]).isdigit()]
        kms = [int(s["mileage_km"]) for s in live if str(s["mileage_km"]).isdigit()]
        m["n_ads"], m["top_brands"], m["stock_basis"] = n, _mix(brands, n, top=5), "ikman_dealer_stock"
        profiles.append({"dealer_group_key": m["dealer_group_key"], "name": m["name"], "town": m["town"], "district": m["district"], "stock_dealer_key": ";".join(keys),
                         "stock_basis": "ikman_dealer_stock", "n_ads_listed": n, "n_ads_delisted": len(rows) - n, "brands": _mix(brands, n),
                         "top_models": _mix(models, n, top=5), "condition_mix": _mix(Counter(s["condition"] or "unknown" for s in live), n, pct=True),
                         "categories": _mix(Counter(s["category"] or "unknown" for s in live), n), "price_min_lkr": min(prices) if prices else "",
                         "price_median_lkr": int(median(prices)) if prices else "", "price_max_lkr": max(prices) if prices else "", "n_priced": len(prices),
                         "mileage_median_km": int(median(kms)) if kms else "", "towns": _mix(Counter(s["town"] for s in live if s["town"]), n, top=5),
                         "detail_coverage_pct": round(100 * sum(s["detail_fetched"] == "true" for s in live) / n) if n else "",
                         "first_seen": min((s["first_seen"] for s in rows), default=""), "last_seen": max((s["last_seen"] for s in rows), default="")})
    return merged, profiles
