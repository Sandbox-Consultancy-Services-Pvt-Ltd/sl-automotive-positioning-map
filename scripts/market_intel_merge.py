"""Merge Praveen's market_intel distributor data into the dashboard's curated models.

Rules (kept deliberately conservative: a wrong price on a board dashboard is worse than an old one)
  * Only official distributor / brand sites (market_intel/datasets/distributors/sources/<id>/vehicles.csv).
  * Rows flagged slug_model_mismatch or duplicate_model_key are skipped (page title and model disagree).
  * A price is used only if price_type == advertised and it is between 1M and 500M LKR.
  * A price more than 2x away from its model family's median is held for review, not applied.
  * Exact brand + model match  -> the curated model's price is updated, Price_Source says where/when.
  * No match                   -> added to listedModels (shown in lists/profiles/map, never on score charts).
  * Curated scores (Comfort, Performance, ...) are never touched.
"""
from __future__ import annotations

import csv
import json
import re
import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

PRICE_MIN, PRICE_MAX = 1_000_000, 500_000_000
SKIP_FLAGS = {"slug_model_mismatch", "duplicate_model_key"}
BRAND_ALIASES = {"jaecoo": "JAECOO", "omoda": "OMODA", "haval": "GWM"}
BODY = {"suv": "SUV", "sedan": "Sedan", "hatchback": "Hatchback", "pickup": "Pickup", "van": "Van", "truck": "Truck",
        "coupe": "Coupe", "mpv": "MPV", "wagon": "Wagon", "bus": "Bus", "convertible": "Convertible"}


JUNK = re.compile(r"\b(features|gallery|variants|colou?rs?|wheelers|power products|automobiles|engine and performance"
                  r"|pre-owned|cpo|mobility|steering wheel)\b|&$", re.I)
NAME_FIX = {"Gle Suv": "GLE SUV", "Mu-x": "MU-X", "Hiace (Kdh)": "Hiace KDH", "Rav 4": "RAV4", "Land Cruiser (300)": "Land Cruiser 300",
            "AMG GT 4 Door": "AMG GT 4-door Coupé"}


def clean_model(brand: str, company: str, model: str) -> str:
    m = re.sub(r"\s+-\s+20\d\d$|\s+20\d\d$|\s+MY\s+\S+$", "", model.strip())
    m = re.sub(r"^(discover|the)\s+", "", m, flags=re.I)
    for prefix in (company, brand):
        if prefix and m.lower().startswith(prefix.lower() + " "):
            m = m[len(prefix) + 1:]
    m = re.sub(r"\s*\([^)]*\)\s*", " ", m).strip() if "(" in m and not m.startswith("(") else m
    m = re.sub(r"\s+(?:[A-Z]{1,2}|[A-Z]\+)$", "", m) if re.search(r"\s[A-Z]{1,2}$", m) and not re.search(r"\s(EV|GT)$", m) and len(m.split()) > 1 and not re.search(r"\d\s+[A-Z]{1,2}$", m) else m
    return NAME_FIX.get(m, m)


def is_junk(brand: str, model: str) -> bool:
    return bool(JUNK.search(model)) or norm(model) == norm(brand) or len(norm(model)) < 2


DISTINCT = {"cross", "sport", "evoque", "velar", "gt", "max", "coupe", "cabriolet", "ativ", "pro", "plus", "ultra", "l"}


def tokens(brand: str, model: str) -> list:
    t = re.findall(r"[a-z0-9.+]+", model.lower().replace(brand.lower(), " "))
    return [x for x in t if x not in {"haval", "suv"}]


def same_model(brand: str, a: str, b: str) -> bool:
    """'Magnite' vs 'Magnite Tekna+ 1.0 AT' -> same; 'Corolla' vs 'Corolla Cross Hybrid' -> different."""
    ta, tb = tokens(brand, a), tokens(brand, b)
    if not ta or not tb:
        return False
    short, long_ = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    if long_[:len(short)] != short and "".join(long_).startswith("".join(short)) is False:
        return False
    return not DISTINCT & set(long_[len(short):])


def lkr_mn(p: float) -> float:
    return round(p / 10_000) / 100


def norm(s: str) -> str:
    s = re.sub(r"\([^)]*\)", " ", s.lower())
    return re.sub(r"[^a-z0-9]+", "", s)


def family(model: str) -> str:
    return norm(re.sub(r"\([^)]*\)", "", model))


def powertrain(name: str, spec_keys: set, engine_cc: str, raw_tags: str = "[]") -> str:
    """From the model name first, then from which specs the brochure has. Page tags are NOT used:
    site menus mention 'plug-in hybrid' on every page, so they mislabel most models."""
    if re.search(r"\b(ev|electric)\b|\.ev\b|^e[a-z]?v?\d|ioniq", name, re.I):
        return "EV"
    if re.search(r"hybrid|plug-in|phev|dm-i", name, re.I):
        return "Hybrid"
    engine = bool(engine_cc) or bool(spec_keys & {"engine_displacement_cc", "engine_displacement_l", "fuel_tank_l"})
    electric = bool(spec_keys & {"battery_kwh", "charging_kw"})
    by_specs = "Hybrid" if electric and engine else "EV" if electric or ("range_km" in spec_keys and not engine) else "ICE" if engine else ""
    tags = set(json.loads(raw_tags or "[]"))
    by_tags = ("Hybrid" if tags & {"hybrid", "plug-in hybrid"} and tags & {"petrol", "diesel"} else
               "EV" if tags <= {"electric", "turbo"} and "electric" in tags else
               "ICE" if tags & {"petrol", "diesel"} and not tags & {"hybrid", "plug-in hybrid", "electric"} else "")
    return by_specs if by_specs and by_specs == by_tags else ""  # only when both signals agree


@dataclass
class Merged:
    models: list
    listed_models: list = field(default_factory=list)
    summary: dict = field(default_factory=dict)
    report: str = ""


def _brand(b: str) -> str:
    return BRAND_ALIASES.get(b.lower(), b)


def _distributor_for(rows, models, companies):
    """Map a source to the dashboard's Distributor name via the brands the dashboard already assigns."""
    brand_to_dist = defaultdict(set)
    for m in models:
        brand_to_dist[m["Brand"].lower()].add(m["Distributor"])
    for c in companies:
        for b in c.get("brands", []):
            if c.get("data"):
                brand_to_dist[b.lower()].add(c["data"])
    company = rows[0]["company"]
    dists = set(c["data"] for c in companies if c.get("data"))
    cw = norm(company)
    for d in dists:
        dw = norm(d.split("(")[0])
        if cw and (dw.startswith(cw) or cw.startswith(dw)):
            return d
    # otherwise: the distributor the dashboard already credits with most models of these brands
    brands = {_brand(r["brand"]).lower() for r in rows}
    votes = defaultdict(int)
    for m in models:
        if m["Brand"].lower() in brands:
            votes[m["Distributor"]] += 1
    if votes:
        return max(votes, key=votes.get)
    cands = set().union(*(brand_to_dist.get(b, set()) for b in brands))
    return next(iter(cands)) if len(cands) == 1 else company


def merge(models: list, companies: list, sources_dir: Path) -> Merged:
    models = [dict(m) for m in models]
    by_key = {(m["Brand"].lower(), norm(m["Model"])): m for m in models}
    by_family = defaultdict(list)
    for m in models:
        by_family[(m["Brand"].lower(), family(m["Model"]))].append(m)

    sources = {}
    for f in sorted(sources_dir.glob("*/vehicles.csv")):
        with open(f, encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        if rows:
            sources[f.parent.name] = rows
    spec_keys = defaultdict(set)
    for f in sources_dir.glob("*/vehicle_specs.csv"):
        with open(f, encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                spec_keys[r["model_key"]].add(r["spec_key"])

    updated, held, skipped, listed, dashboard_seen = [], [], [], [], set()
    for sid, rows in sources.items():
        dist = _distributor_for(rows, models, companies)
        fam_prices = defaultdict(list)
        for r in rows:
            try:
                p = float(r["price"]) if r["price"] and r["price_type"] == "advertised" else None
            except ValueError:
                p = None
            if p and PRICE_MIN <= p <= PRICE_MAX:
                fam_prices[(r["brand"].lower(), family(r["model"]))].append(p)

        for r in rows:
            brand = _brand(r["brand"])
            label = f"{brand} {r['model']}"
            flags = set(filter(None, r["quality_flags"].split(";")))
            name = clean_model(brand, r["company"], r["model"])
            if is_junk(brand, name) or "duplicate_model_key" in flags:
                skipped.append((sid, label, ", ".join(sorted(flags & SKIP_FLAGS)) or "not a model name"))
                continue
            price = None
            price_from = r["price_note"].startswith("lowest of")  # page lists several prices (trims): a "from" price
            if r["price"] and r["price_type"] == "advertised" and not flags & SKIP_FLAGS:
                p = round(float(r["price"]))
                fam = fam_prices.get((r["brand"].lower(), family(r["model"])), [])
                if not PRICE_MIN <= p <= PRICE_MAX:
                    skipped.append((sid, label, f"implausible price {p:,} LKR"))
                elif len(fam) >= 3 and not 0.5 <= p / statistics.median(fam) <= 2:
                    held.append((sid, label, p, statistics.median(fam)))
                else:
                    price = p
            date = (r["retrieved_at"] or "")[:10]
            key = (brand.lower(), norm(r["model"]))
            m = by_key.get(key)
            if m:
                dashboard_seen.add(id(m))
                if price is not None and not price_from:  # never overwrite a scored trim with a page's lowest price
                    new = lkr_mn(price)
                    old = m.get("Std_Price_Mn")
                    if old != new:
                        updated.append((label, old, new, sid))
                        m["Std_Price_Mn"] = new
                        m["Price_Source"] = f"Official site {r['source_url'].split('/')[2]} ({date})"
                continue
            if by_family.get((brand.lower(), family(r["model"]))) or any(
                    m["Brand"].lower() == brand.lower() and same_model(brand, name, m["Model"]) for m in models):
                skipped.append((sid, label, "trim of a model already on the dashboard"))
                continue
            listed.append({
                "Distributor": dist, "Brand": brand, "Model": name,
                "Powertrain": powertrain(r["model"], spec_keys[r["model_key"]], r["engine_displacement_cc"], r["powertrain"]), "Body_Type": BODY.get(r["body_type"].lower(), ""),
                "Std_Price_Mn": lkr_mn(price) if price else None, "PriceFrom": bool(price and price_from),
                "Engine_cc": r["engine_displacement_cc"] or None, "Torque": r["max_torque"] or None,
                "Source": r["source_url"], "Retrieved": date, "Listed": True,
            })

    best = {}
    for x in listed:
        k = (x["Brand"].lower(), norm(x["Model"]))
        y = best.get(k)
        if not y:
            best[k] = x
            continue
        several_priced = bool(x["Std_Price_Mn"] and y["Std_Price_Mn"])  # two priced trims -> show the lowest as "from"
        if x["Std_Price_Mn"] and (not y["Std_Price_Mn"] or x["Std_Price_Mn"] < y["Std_Price_Mn"]):
            y["Std_Price_Mn"], y["Source"], y["PriceFrom"] = x["Std_Price_Mn"], x["Source"], x["PriceFrom"]
        y["PriceFrom"] = y["PriceFrom"] or several_priced
        y["Body_Type"] = y["Body_Type"] or x["Body_Type"]
        y["Powertrain"] = y["Powertrain"] or x["Powertrain"]
    uniq = list(best.values())
    uniq.sort(key=lambda x: (x["Distributor"], x["Brand"], x["Model"]))

    summary = {"sources": len(sources), "rows": sum(len(r) for r in sources.values()), "pricesUpdated": len(updated),
               "listedModels": len(uniq), "heldForReview": len(held), "skipped": len(skipped),
               "matched": len(dashboard_seen)}
    L = ["# Market-intel merge report", "",
         "Generated by `scripts/build_dashboard_data.py` from `market_intel/datasets/distributors/sources/`.", "",
         "| | count |", "|---|---|"] + [f"| {k} | {v} |" for k, v in summary.items()]
    L += ["", "## Prices updated on scored models", "", "| model | old (Mn) | new (Mn) | source |", "|---|---|---|---|"]
    L += [f"| {a} | {b} | {c} | {d} |" for a, b, c, d in updated] or ["| none | | | |"]
    L += ["", "## Held for review (more than 2x from the model family median)", "", "| source | model | price LKR | family median |", "|---|---|---|---|"]
    L += [f"| {a} | {b} | {c:,} | {d:,.0f} |" for a, b, c, d in held] or ["| none | | | |"]
    L += ["", "## New models added to lists only (no scores yet)", "", "| distributor | model | price (Mn) | powertrain | body |", "|---|---|---|---|---|"]
    L += [f"| {x['Distributor']} | {x['Brand']} {x['Model']} | {('from ' if x['PriceFrom'] else '') + str(x['Std_Price_Mn'] or '-')} | {x['Powertrain'] or '-'} | {x['Body_Type'] or '-'} |" for x in uniq]
    L += ["", "## Skipped", "", "| source | model | reason |", "|---|---|---|"]
    L += [f"| {a} | {b} | {c} |" for a, b, c in skipped]
    return Merged(models, uniq, summary, "\n".join(L) + "\n")
