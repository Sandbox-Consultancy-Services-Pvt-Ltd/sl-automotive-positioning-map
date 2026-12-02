"""Who sells what: one row per brand across all sources of a track (generated into combined/brands.csv).

  brand, parent_group (from registry/brand_groups.yaml, unverified), group_verified, sources (which registered sites carry the brand),
  n_models, n_with_specs, n_with_price: how much we actually hold for it, so gaps are visible per brand."""
from collections import defaultdict
from pathlib import Path

import yaml

from mi import config


def load_groups(path=None) -> dict:
    """{brand lower-case: (group, verified)}; a missing or broken file simply means no groups."""
    p = Path(path) if path else Path(config.ROOT) / "registry" / "brand_groups.yaml"
    try:
        d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    verified = bool(d.get("verified"))
    return {b.lower(): (g, verified) for g, brands in (d.get("groups") or {}).items() for b in brands or []}


def brands_table(data: dict, groups: dict | None = None) -> list:
    groups = load_groups() if groups is None else groups
    specs = {r["model_key"] for r in data.get("vehicle_specs", [])}
    priced = {r["model_key"] for r in data.get("price_history", []) if r.get("amount_lkr")} | {v["model_key"] for v in data.get("vehicles", []) if v.get("price")}
    by = defaultdict(lambda: {"src": set(), "models": set()})
    for v in data.get("vehicles", []):
        if v.get("brand"):
            by[v["brand"]]["src"].add(v["source_id"])
            by[v["brand"]]["models"].add(v["model_key"])
    out = []
    for brand, d in sorted(by.items(), key=lambda kv: kv[0].lower()):
        g, ok = groups.get(brand.lower(), ("", False))
        out.append({"brand": brand, "parent_group": g, "group_verified": "true" if ok else "false", "sources": ";".join(sorted(d["src"])),
                    "n_models": len(d["models"]), "n_with_specs": len(d["models"] & specs), "n_with_price": len(d["models"] & priced)})
    return out
