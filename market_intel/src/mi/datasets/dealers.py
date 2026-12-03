"""Dealers: curated per-source rows (`dealers.csv`) and the cross-directory merged view (`dealers_merged.csv`, generated in combined/).

Per source, one row per (source, dealer_key); the row is the dealer's CURRENT facts (older versions stay in the database).
Merged view: the same business listed by several directories becomes one row that keeps every source as evidence. The merge key is the
normalised name plus the town (a dealer with the same name in another town is a BRANCH, so it stays a separate row; same-name rows with no
town on either side are merged only when they share a phone number). Nothing here guesses: when in doubt rows stay apart."""
import json
import re
from collections import defaultdict


_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b\ufeff]")


def clean_text(s):
    return re.sub(r"\s+", " ", _CTRL.sub("", str(s or ""))).strip()

DEALER_COLUMNS = ["source_id", "dealer_key", "name", "branch", "town", "district", "address", "phones", "brands_stated", "category",
                  "website", "listing_url", "source_url", "status", "observed_at"]
MERGED_COLUMNS = ["dealer_group_key", "name", "town", "district", "district_basis", "address", "phones", "brands_stated", "category", "website",
                  "n_sources", "sources", "listing_urls", "statuses"]

_LEGAL = re.compile(r"\b(?:pvt|private|ltd|limited|co|company|\(pvt\)|\(private\))\b\.?", re.I)


def norm_name(name: str) -> str:
    s = re.sub(r"[^\w\s]", " ", _LEGAL.sub(" ", (name or "").lower()))
    return re.sub(r"\s+", " ", s).strip()


def norm_town(town: str | None) -> str:
    t = re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", (town or "").lower())).strip()
    return re.sub(r"\b0+(\d)", r"\1", t)   # Colombo 05 == Colombo 5


def curate_dealers(con, ids=None) -> list:
    ids = ids or {}
    out = []
    for r in con.execute("SELECT * FROM dealers WHERE is_current=1"):
        p = json.loads(r["payload"])
        out.append({"source_id": ids.get(r["source_id"], ""), "dealer_key": r["dealer_key"], "name": clean_text(p.get("name")),
                    "branch": clean_text(p.get("branch")), "town": clean_text(p.get("town")), "district": clean_text(p.get("district")),
                    "address": clean_text(p.get("address")), "phones": ";".join(p.get("phones") or []),
                    "brands_stated": ";".join(p.get("brands_stated") or []), "category": p.get("category") or "",
                    "website": p.get("website") or "", "listing_url": p.get("listing_url") or "", "source_url": r["source_url"],
                    "status": r["status"] or "", "observed_at": r["retrieved_at"] or ""})
    return out


def curate_claims(con, ids=None) -> list:
    ids = ids or {}
    return [{"source_id": ids.get(r["source_id"], ""), "brand": clean_text(r["brand"]), "claimed_distributor": clean_text(r["claimed_distributor"]),
             "status": r["status"] or "", "note": clean_text(r["note"]), "claimed_source_ids": r["claimed_source_ids"] or "",
             "evidence_source_ids": r["evidence_source_ids"] or ""} for r in con.execute("SELECT * FROM brand_claims")]


def _split(v):
    return [x for x in (v or "").split(";") if x]


def merge_dealers(rows: list) -> list:
    """Group published dealer rows from all sources into one row per business-and-town (see module docstring)."""
    town_district = defaultdict(set)                        # town -> districts seen WITH that town in the data (evidence, not a guess)
    for r in rows:
        if r["town"] and r["district"]:
            town_district[norm_town(r["town"])].add(r["district"])
    groups = defaultdict(list)
    phone_index = {}
    for r in sorted(rows, key=lambda r: (r["source_id"], r["dealer_key"])):
        name, town = norm_name(r["name"]), norm_town(r["town"])
        key = f"{name}|{town}"
        if not town:                                        # no town: only merge into a same-name group when a phone number agrees
            hit = next((phone_index[(name, p)] for p in _split(r["phones"]) if (name, p) in phone_index), None)
            key = hit or f"{name}|?{r['source_id']}:{r['dealer_key']}"
        groups[key].append(r)
        for p in _split(r["phones"]):
            phone_index.setdefault((name, p), key)
    out = []
    for key, rs in groups.items():
        def union(col):
            seen = []
            for r in rs:
                for x in _split(r[col]):
                    if x not in seen:
                        seen.append(x)
            return ";".join(seen)
        first = lambda col: next((r[col] for r in rs if r[col]), "")
        cats = sorted({r["category"] for r in rs if r["category"]})
        srcs = sorted({r["source_id"] for r in rs})
        district = first("district")
        inferred = ""
        if not district:
            cands = town_district.get(norm_town(first("town")), set())
            if len(cands) == 1:
                district, inferred = next(iter(cands)), "inferred_from_town"
        out.append({"dealer_group_key": re.sub(r"[^a-z0-9]+", "-", key).strip("-") or "unknown", "name": first("name"), "town": first("town"),
                    "district": district, "district_basis": inferred, "address": first("address"), "phones": union("phones"), "brands_stated": union("brands_stated"),
                    "category": cats[0] if len(cats) == 1 else ";".join(cats), "website": first("website"), "n_sources": len(srcs),
                    "sources": ";".join(srcs), "listing_urls": ";".join(sorted({r["listing_url"] for r in rs if r["listing_url"]})),
                    "statuses": ";".join(sorted({r["status"] for r in rs if r["status"]}))})
    return sorted(out, key=lambda r: (r["dealer_group_key"], r["sources"]))
