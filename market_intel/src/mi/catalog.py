"""datasets/CATALOG.md: a generated, deterministic map of ALL published data (every track), so nobody has to guess what is where.

Built from each track's generated combined/ view (MANIFEST.json and sources.csv); it is git-ignored, generated locally by `mi combine`/`go`."""
import csv
import json
from pathlib import Path

from mi import tracks

WHAT = {
    "sources.csv": "master list of the track's sources: who, kind, country, brands, and how much data each has (shows coverage gaps)",
    "vehicles.csv": "one row per model page found: brand, model, powertrain, price if stated, brochure links",
    "vehicle_specs_resolved.csv": "**start here for analysis**: one value per model x spec, with agreed / resolved / conflict status",
    "vehicle_specs.csv": "evidence behind the specs: PDF, page and the sentence each value came from",
    "price_history.csv": "every price ever seen per model and trim (nothing overwritten): when it was collected, the amount, current or superseded",
    "brands.csv": "who sells what: per brand, its parent group (unverified), the sources carrying it, and how many models have specs and prices",
    "price_evidence.csv": "prices found, with source, date and type (official / third-party estimate)",
    "qa_rejects.csv": "records excluded by the quality rules, with the reason (nothing is silently dropped)",
    "pages_index.csv": "every web page discovered, with status and exclusion reason",
    "files_manifest.csv": "every PDF with its sha256, so it can be re-downloaded and verified",
    "dealers.csv": "resellers track: one row per dealer per directory (name, town, district, phones as published, brands stated, category, source)",
    "dealers_merged.csv": "resellers track: the same business seen in several directories merged into one row (branches stay separate); district_basis says if it was inferred",
    "dealer_stock.csv": "resellers track: every ad a dealer lists (brand, model, year, condition, km, price, town, ad URL) with listed/delisted status and first/last seen",
    "dealer_profile.csv": "resellers track: what each dealer sells, summed up (brands, models, condition mix, price min/median/max, mileage), from its listed ads",
    "brand_claims.csv": "resellers track: brand -> distributor claims from the hand-collected sheet, cross-checked (agreed / unlinked / conflict / unverified)",
    "page_text.jsonl": "full cleaned page text (only with --with-text)",
}
ORDER = list(WHAT)


def _read(path: Path):
    return list(csv.DictReader(open(path, newline="", encoding="utf-8"))) if path.exists() else []


def health(r) -> str:
    """One-word state of a source, so empty ones stand out and say why."""
    n = lambda k: int(r.get(k) or 0)
    if not n("pages"):
        return "EMPTY: nothing collected (blocked, JavaScript-only or never run)"
    if n("ads"):
        return f"ok: {n('ads')} ads"
    if n("dealers"):
        return f"ok: {n('dealers')} dealers"
    if not n("vehicles"):
        return "no vehicles: corporate/news site, or collected by an older extractor" if n("files") else "no vehicles: no model pages found"
    if not n("spec_rows"):
        return "vehicles but no specs: no readable brochures"
    return "ok"


CONTEXT_WHAT = {
    "osm_charging_stations.csv": "EV charging stations in Sri Lanka with coordinates, operator and sockets (OpenStreetMap, ODbL; scripts/30_fetch_osm_overpass.py)",
    "osm_car_dealers.csv": "car showrooms, garages, parts and rental points with coordinates (OpenStreetMap, ODbL; scripts/30_fetch_osm_overpass.py)",
    "worldbank_indicators.csv": "macro indicators for Sri Lanka by year (World Bank API; scripts/40_fetch_worldbank_extra.py adds vehicle-demand indicators)",
    "comtrade_sl_trade_clean.csv": "UN Comtrade vehicle / tyre / battery trade by HS code and partner country (scripts/50_fetch_comtrade_2025.py adds 2025; 2018 is not reported)",
    "dmt_new_registrations_by_class_fuel_2019_2023.csv": "new registrations by vehicle class and fuel, 2019-2023 (DCS Abstract)",
    "registrations_by_brand_press_2025_2026.csv": "registrations by brand/model as reported in the press, 2025-2026",
    "registrations_monthly_press_2025_2026.csv": "monthly registration totals as reported in the press",
    "vehicle_stock_by_type_2019_2023.csv": "vehicles in use by type, 2019-2023",
    "company_financials.csv": "financial metrics of the listed distributors by fiscal year",
    "slacma_members.csv": "SLACMA component-maker members",
}


def _context_section(root: Path) -> list:
    base = root / "market_context"
    files = sorted(list((base / "processed").glob("*.csv")) + list((base / "curated").glob("*.csv")))
    if not files:
        return []
    out = ["## market_context - Sri Lanka market context (not produced by `mi`)", "",
           "Sector-level tables beside the dealer catalog. Refreshed by the scripts in `datasets/market_context/scripts/` and by hand; see its [README](market_context/README.md). "
           "Columns that are empty in every row are flagged.", "", "| file | rows | years | empty columns | what it holds |", "|---|---|---|---|---|"]
    for f in files:
        rows = _read(f)
        if f.name.startswith("cleaning_log") or f.name.startswith("dataset_"):
            kind = "documentation of how the other files were cleaned / sourced"
        else:
            kind = CONTEXT_WHAT.get(f.name) or ("columns: " + ", ".join(list(rows[0])[:6]) if rows else "")
        yc = next((c for c in ("year", "fiscal_year", "period") if rows and c in rows[0]), None)
        ys = sorted({r[yc][:4] for r in rows if r.get(yc)}) if yc else []
        empty = [c for c in (rows[0] if rows else []) if not any((r.get(c) or "").strip() for r in rows)]
        out.append(f"| `{f.parent.name}/{f.name}` | {len(rows)} | {ys[0] + '-' + ys[-1] if ys else ''} | {', '.join(empty)} | {kind} |")
    return out + [""]


def _stock_section(root: Path) -> list:
    out = []
    for f in sorted((root / "resellers" / "sources").glob("*/dealer_stock.csv")):
        rows = _read(f)
        fill = lambda c: sum(1 for r in rows if (r.get(c) or "").strip())
        if rows:
            out.append(f"| {f.parent.name} | {len(rows)} | {len({r['dealer_key'] for r in rows})} | {fill('brand')} | {fill('model')} | {fill('price_lkr')} | {fill('fuel')} | {fill('year')} |")
    if not out:
        return []
    return ["### Dealer stock (committed per source, not in `combined/`)", "",
            "| source | ads | dealers | with brand | with model | with price | with fuel | with year |", "|---|---|---|---|---|---|---|---|"] + out + [""]


def build_catalog(root: Path) -> str:
    root = Path(root)
    out = ["# Data catalog", "",
           "Generated by `python -m mi` after every publish; **do not edit**. Each track is a separate pipeline with its own list, database and folder, "
           "so the data never mixes. Column meanings: [README.md](README.md).", ""]
    for t in tracks.TRACKS.values():
        folder = root / Path(t.out).name
        mp = folder / "combined" / "MANIFEST.json"
        out += [f"## {t.name} - {t.label}", ""]
        if not mp.exists():
            out += [f"_Nothing published yet._ Add entries to `{t.inbox}` and run `python -m mi go --track {t.name}`.", ""]
            continue
        m = json.loads(mp.read_text(encoding="utf-8"))
        src = _read(folder / "combined" / "sources.csv")
        out += [f"Committed: `datasets/{folder.name}/sources/<id>/` (one folder per source) | generated here: `datasets/{folder.name}/combined/` | list: `{t.inbox}` | registry: `{t.registry}` | last data change: {m.get('generated_at', '?')} | sources: {len(src)}", "",
                "| file | rows | what it holds |", "|---|---|---|"]
        for f in sorted(m["files"], key=lambda k: ORDER.index(k) if k in ORDER else 99):
            out.append(f"| `{f}` | {m['files'][f]['rows']} | {WHAT.get(f, '')} |")
        out.append("")
        if src:
            out += ["| source | name | kind | country | brands found | pages | files | vehicles | dealers | ads | specs | prices | health |", "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
            for r in src:
                out.append(f"| {r['source_id']} | {r['name']} | {r['kind']} | {r['country'] or '-'} | {r['brands_found'].replace(';', ', ') or '-'} | "
                           f"{r['pages']} | {r['files']} | {r['vehicles']} | {r.get('dealers') or 0} | {r.get('ads') or 0} | {r['spec_rows']} | {r['price_rows']} | {health(r)} |")
            out.append("")
        if t.name == "resellers":
            out += _stock_section(root)
    out += _context_section(root)
    return "\n".join(out).rstrip() + "\n"


def write_catalog(root: Path) -> Path:
    p = Path(root) / "CATALOG.md"
    text = build_catalog(root)
    if not p.exists() or p.read_text(encoding="utf-8") != text:      # untouched file = no git noise
        p.write_text(text, encoding="utf-8", newline="\n")
    return p
