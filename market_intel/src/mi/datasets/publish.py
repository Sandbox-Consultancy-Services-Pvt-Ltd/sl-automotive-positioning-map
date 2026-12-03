"""Curated, git-friendly snapshot of what was collected  (DB -> `datasets/<track>/`).

The raw SQLite DB is never modified. `build()` derives small, cleaned, deterministic CSVs from it so that
teammates can read, diff and review the data in git. Heavy/regenerable things (PDFs, DB, page text) stay local;
each source's `files_manifest.csv` lists its PDFs with their sha256 so `mi fetch-files` can restore and verify them.

CONFLICT-FREE LAYOUT: what is committed is one folder per source (`sources/<id>/`), written only by whoever collected that
source, so two people publishing different sources change different files and Git never merges them. The all-sources view
(`combined/`) is generated from the committed shards and is git-ignored.

Determinism rules (so a re-run with unchanged data yields a zero-line git diff):
fixed column order, rows sorted by natural keys, LF line endings, no run timestamps inside the CSVs,
and MANIFEST.json keeps its old `generated_at` unless some file's content actually changed.
"""
import csv
import hashlib
import json
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from mi.datasets.dealers import curate_claims, curate_dealers, merge_dealers
from mi.datasets.stock import PROFILE_COLUMNS, STOCK_COLUMNS, attach_stock, curate_stock
from mi.datasets.specs import slug
from mi.db import now

SCHEMA_VERSION = 6   # v2: source_id column; v3: qa_rejects.source_id; v4: sources.csv; v5: per-source shards (conflict-free) + generated combined/
CONF_RANK = {"high": 2, "medium": 1, "low": 0}

COLUMNS = {
    "vehicles": ["source_id", "model_key", "brand", "company", "model", "variant", "body_type", "powertrain", "engine_displacement_cc",
                 "max_torque", "fuel_tank_l", "features", "price", "currency", "price_type", "price_note", "description",
                 "brochure_urls", "source_url", "retrieved_at", "quality_flags"],
    "vehicle_specs": ["source_id", "model_key", "spec_key", "value_text", "value_num", "unit", "confidence", "n_sources", "source_url",
                      "page", "snippet", "extracted_at"],
    "vehicle_specs_resolved": ["model_key", "spec_key", "value_text", "value_num", "unit", "status", "n_candidates", "alternatives"],
    "price_evidence": ["source_id", "model_key", "price_type", "amount_lkr", "amount_lkr_max", "is_range", "published_at", "retrieved_at", "url", "snippet"],
    "price_history": ["source_id", "model_key", "variant", "price_type", "amount_lkr", "amount_lkr_max", "currency", "basis", "observed_at",
                      "source_url", "is_current"],
    "qa_rejects": ["source_id", "dataset", "model_key", "spec_key", "value", "reason", "source_url", "snippet"],
    "pages_index": ["source_id", "url", "kind", "category", "status", "exclude_reason", "discovered_via", "first_seen", "last_modified",
                    "title", "content_hash", "n_versions"],
    "sources": ["source_id", "name", "kind", "group", "country", "brands_declared", "brands_found", "website", "enabled",
                "pages", "files", "vehicles", "spec_rows", "price_rows", "dealers", "ads"],
    "brands": ["brand", "parent_group", "group_verified", "sources", "n_models", "n_with_specs", "n_with_price"],
    "dealers": ["source_id", "dealer_key", "name", "branch", "town", "district", "address", "phones", "brands_stated", "category",
                "website", "listing_url", "source_url", "status", "observed_at"],
    "brand_claims": ["source_id", "brand", "claimed_distributor", "status", "note", "claimed_source_ids", "evidence_source_ids"],
    "dealers_merged": ["dealer_group_key", "name", "town", "district", "district_basis", "address", "phones", "brands_stated", "category", "website",
                       "n_sources", "sources", "listing_urls", "statuses", "n_ads", "top_brands", "stock_basis"],
    "dealer_stock": STOCK_COLUMNS, "dealer_profile": PROFILE_COLUMNS,
    "files_manifest": ["source_id", "source_url", "file_name", "doc_type", "title", "published_at", "reporting_period", "size", "sha256",
                       "extraction_status", "duplicate_of"],
}
# key columns used for sorting (deterministic output)
SORT_KEYS = {   # total orders (last key = source_id) so concatenating shards is deterministic
    "vehicles": ["source_url", "source_id"], "vehicle_specs": ["model_key", "spec_key", "value_text", "source_url", "page", "source_id"],
    "vehicle_specs_resolved": ["model_key", "spec_key"], "price_evidence": ["model_key", "url", "amount_lkr", "price_type", "source_id"],
    "price_history": ["model_key", "variant", "observed_at", "basis", "source_url", "amount_lkr", "source_id"],
    "qa_rejects": ["dataset", "model_key", "spec_key", "source_url", "value", "source_id"], "pages_index": ["url", "source_id"],
    "files_manifest": ["source_url", "source_id"], "sources": ["source_id"], "brands": ["brand"],
    "dealers": ["dealer_key", "source_id"], "brand_claims": ["brand", "source_id"], "dealers_merged": ["dealer_group_key", "sources"],
    "dealer_stock": ["dealer_key", "ad_id", "source_id"], "dealer_profile": ["dealer_group_key"],
}

_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f​﻿]")
_WS = re.compile(r"\s+")
# `amount` followed by a range end, e.g. "Rs 60,000,000 – 80,000,000" or "Rs 7 – 8.5 million"
_RANGE_END = re.compile(r"^\s*(?:[-–—]|to)\s*(?:Rs\.?|LKR)?\s*([\d][\d,]*(?:\.\d+)?)\s*(Mn|million|mn|M|lakhs?|lkh)?\b", re.I)
_AMOUNT = re.compile(r"(?:Rs\.?|LKR|රු\.?)\s?([\d][\d,]*(?:\.\d+)?)\s*(Mn|million|mn|M|lakhs?|lkh)?\b", re.I)


def source_ids(con, ids_by_name=None) -> dict:
    """DB source row id -> registry id (e.g. 'toyota_lk'). Falls back to the id stored in the run config, then a slug of the name."""
    out = {}
    for r in con.execute("SELECT id,name,config_json FROM sources"):
        stored = json.loads(r["config_json"] or "{}").get("id")
        out[r["id"]] = (ids_by_name or {}).get(r["name"]) or stored or re.sub(r"\W+", "_", r["name"].lower()).strip("_")
    return out


def clean_text(s):
    """Whitespace/control-char/Unicode normalisation for display text. Never changes meaning."""
    if s is None:
        return ""
    s = unicodedata.normalize("NFKC", str(s)).replace("�", " ")
    return _WS.sub(" ", _CTRL.sub("", s)).strip()


def _scale(v: float, unit: str | None) -> float:
    u = (unit or "").lower()
    if u in ("mn", "million", "m"):
        return v * 1_000_000
    if u.startswith("lakh") or u == "lkh":
        return v * 100_000
    return v


def price_range(snippet: str, amount: float):
    """If the snippet states a range starting at `amount` return its upper bound, else None. Never guesses."""
    for m in _AMOUNT.finditer(snippet or ""):
        r = _RANGE_END.match(snippet[m.end():])
        if not r:
            continue
        unit = m.group(2) or r.group(2)                 # "Rs 7 – 8.5 million": the unit is shared by both ends
        lo = _scale(float(m.group(1).replace(",", "")), unit)
        hi = _scale(float(r.group(1).replace(",", "")), unit)
        if abs(lo - amount) <= 0.5 and hi > amount:
            return hi
    return None


def _num(x):
    if x is None:
        return ""
    return repr(int(x)) if float(x).is_integer() else repr(float(x))


def _best_first(rows):
    return sorted(rows, key=lambda r: (-CONF_RANK.get(r["confidence"], 0), r["page"] or 0, r["source_url"]))


def curate_specs(con, ids=None):
    ids = ids or {}
    """Collapse exact duplicates (same model/spec/value, possibly from several PDFs) and resolve per model/spec."""
    rejected = {r[0] for r in con.execute("SELECT ref FROM qa_rejects WHERE dataset='vehicle_specs'")}
    groups = defaultdict(list)
    for r in con.execute("SELECT * FROM vehicle_specs WHERE is_current=1 ORDER BY id"):
        if str(r["id"]) in rejected:
            continue
        groups[(r["model_key"], r["spec_key"], clean_text(r["value_text"]).lower())].append(r)
    specs, by_spec = [], defaultdict(list)
    for (mk, sk, _), rows in groups.items():
        best = _best_first(rows)[0]
        rec = {"source_id": ids.get(best["source_id"], ""), "model_key": mk, "spec_key": sk, "value_text": clean_text(best["value_text"]), "value_num": _num(best["value_num"]),
               "unit": best["unit"] or "", "confidence": best["confidence"] or "", "n_sources": len({r["source_url"] for r in rows}),
               "source_url": best["source_url"], "page": best["page"] or "", "snippet": clean_text(best["snippet"]),
               "extracted_at": best["extracted_at"] or ""}
        specs.append(rec)
        by_spec[(mk, sk)].append(rec)
    return specs, resolve_specs(specs)


def resolve_specs(specs):
    """One row per model x spec: agreed / resolved (unique best by confidence then #sources) / conflict (tie, left blank)."""
    by_spec = defaultdict(list)
    for r in specs:
        by_spec[(r["model_key"], r["spec_key"])].append(r)
    n = lambda c: int(c["n_sources"] or 0)          # rows carried over from a committed CSV hold strings
    resolved = []
    for (mk, sk), cands in by_spec.items():
        rank = sorted(cands, key=lambda c: (-CONF_RANK.get(c["confidence"], 0), -n(c), c["value_text"]))
        top = rank[0]
        tie = len(rank) > 1 and (CONF_RANK.get(rank[1]["confidence"], 0), n(rank[1])) == (CONF_RANK.get(top["confidence"], 0), n(top))
        status = "agreed" if len(cands) == 1 else ("conflict" if tie else "resolved")
        alts = " | ".join(f"{c['value_text']} ({c['confidence']}, {n(c)} src)" for c in rank) if len(cands) > 1 else ""
        resolved.append({"model_key": mk, "spec_key": sk, "value_text": "" if status == "conflict" else top["value_text"],
                         "value_num": "" if status == "conflict" else top["value_num"], "unit": top["unit"], "status": status,
                         "n_candidates": len(cands), "alternatives": alts})
    return resolved


def curate_prices(con, ids=None):
    ids = ids or {}
    rejected = {r[0] for r in con.execute("SELECT ref FROM qa_rejects WHERE dataset='price_evidence'")}
    seen, out = set(), []
    for r in con.execute("SELECT * FROM price_evidence ORDER BY id"):
        if str(r["id"]) in rejected:
            continue
        amt = r["amount_lkr"]
        snip = clean_text(r["snippet"])
        key = (r["model_key"], r["url"], amt, r["price_type"])
        if key in seen:
            continue
        seen.add(key)
        hi = price_range(snip, amt) if amt else None
        out.append({"source_id": ids.get(r["source_id"], ""), "model_key": r["model_key"], "price_type": r["price_type"], "amount_lkr": _num(amt),
                    "amount_lkr_max": _num(hi), "is_range": "true" if hi else "false", "published_at": r["published_at"] or "",
                    "retrieved_at": r["retrieved_at"] or "", "url": "" if r["url"] == "none" else r["url"], "snippet": snip})
    return out


def merge_same_model(recs):
    """One row per (source, model_key): several pages of the same model (overview, features, variants) become one record. The most complete
    row is kept, its empty fields are filled from the others, and brochure links are united. Order of first appearance is preserved."""
    groups = {}
    for p in recs:
        groups.setdefault((p["source_id"], p["model_key"]), []).append(p)
    out = []
    for rows in groups.values():
        if len(rows) == 1:
            out.append(rows[0])
            continue
        rows = sorted(rows, key=lambda r: (-sum(1 for v in r.values() if v not in (None, "", [], {})), r["source_url"] or ""))
        best = dict(rows[0])
        for other in rows[1:]:
            for k, v in other.items():
                if best.get(k) in (None, "", [], {}) and v not in (None, "", [], {}):
                    best[k] = v
        best["brochure_urls"] = sorted({u for r in rows for u in (r.get("brochure_urls") or [])})
        out.append(best)
    return out


def curate_vehicles(con, ids=None, only_sid=None):
    """Vehicle rows. `only_sid` limits them to one source BEFORE boilerplate removal and duplicate-key flags, so those are per source."""
    ids = ids or {}
    recs = []
    for r in con.execute("SELECT payload,source_url,retrieved_at,source_id FROM extracted_records WHERE record_type='vehicle' AND is_current=1"):
        p = json.loads(r["payload"])
        p["source_url"], p["retrieved_at"], p["source_id"] = r["source_url"], r["retrieved_at"], ids.get(r["source_id"], "")
        p["model_key"] = slug(f"{p.get('brand') or ''} {p.get('model') or ''}")
        recs.append(p)
    if only_sid is not None:
        recs = [p for p in recs if p["source_id"] == only_sid]
    recs = merge_same_model(recs)
    # a text repeated on most vehicle rows is a site-wide disclaimer, not a description
    common = Counter(clean_text(p.get("description")) for p in recs if p.get("description"))
    boiler = {t for t, n in common.items() if t and len(recs) >= 3 and n / len(recs) > 0.5}
    key_count = Counter(p["model_key"] for p in recs)
    out = []
    for p in recs:
        flags = []
        desc = clean_text(p.get("description"))
        if desc in boiler:
            desc = ""
        if key_count[p["model_key"]] > 1:
            flags.append("duplicate_model_key")
        # URL slug vs model name (hyphens ignored: "rav4-2026" == "Rav 4 - 2026"); catches pages whose title names another model
        a = re.sub(r"[^a-z0-9]", "", (p["source_url"] or "").rstrip("/").rsplit("/", 1)[-1].lower())
        b = re.sub(r"[^a-z0-9]", "", (p.get("model") or "").lower())
        brand = re.sub(r"[^a-z0-9]", "", (p.get("brand") or "").lower())
        names = {b, brand + b}                      # slugs often carry the brand: /product/byd-atto-1-dynamic/ for model "ATTO 1 (Dynamic)"
        if a and b and not any(a.startswith(x) or x.startswith(a) for x in names):
            flags.append("slug_model_mismatch")
        row = {c: (json.dumps(p[c], ensure_ascii=False) if isinstance(p.get(c), (list, dict)) else clean_text(p.get(c)) if isinstance(p.get(c), str) else _num(p.get(c)) if isinstance(p.get(c), (int, float)) else "")
               for c in COLUMNS["vehicles"] if c not in ("description", "quality_flags")}
        row["description"], row["quality_flags"] = desc, ";".join(flags)
        out.append(row)
    return out, sorted(boiler)


def curate_price_history(con, ids=None, evidence_rows=()):
    """Every price ever seen, one row per observation: nothing is overwritten. A price that changes adds a row, the older rows stay (is_current=false).
    `vehicle_page` rows come from the stored versions of each vehicle record, `evidence` rows from the third-party price evidence.
    observed_at is the time the value was collected, so a row only appears (and the file only changes) when a price is new."""
    ids = ids or {}
    out = []
    for r in con.execute("SELECT payload,source_url,retrieved_at,source_id,is_current,price FROM extracted_records "
                         "WHERE record_type='vehicle' AND price IS NOT NULL"):
        p = json.loads(r["payload"])
        out.append({"source_id": ids.get(r["source_id"], ""), "model_key": slug(f"{p.get('brand') or ''} {p.get('model') or ''}"),
                    "variant": clean_text(p.get("variant")), "price_type": p.get("price_type") or "advertised", "amount_lkr": _num(r["price"]),
                    "amount_lkr_max": "", "currency": p.get("currency") or "LKR", "basis": "vehicle_page", "observed_at": r["retrieved_at"] or "",
                    "source_url": r["source_url"] or "", "is_current": "true" if r["is_current"] else "false"})
    for e in evidence_rows:
        if e.get("amount_lkr") in ("", None):
            continue
        out.append({"source_id": e["source_id"], "model_key": e["model_key"], "variant": "", "price_type": e["price_type"], "amount_lkr": e["amount_lkr"],
                    "amount_lkr_max": e.get("amount_lkr_max", ""), "currency": "LKR", "basis": "evidence", "observed_at": e.get("retrieved_at", ""),
                    "source_url": e.get("url", ""), "is_current": "true"})
    return out


def curate_rejects(con, ids=None):
    ids = ids or {}
    out = []
    for r in con.execute("SELECT dataset,reason,payload FROM qa_rejects"):
        p = json.loads(r["payload"] or "{}")
        out.append({"source_id": ids.get(p.get("source_id"), ""), "dataset": r["dataset"], "model_key": p.get("model_key", ""), "spec_key": p.get("spec_key", ""),
                    "value": _num(p.get("value_num")) if r["dataset"] == "vehicle_specs" else _num(p.get("amount_lkr")),
                    "reason": r["reason"], "source_url": p.get("source_url") or p.get("url") or "", "snippet": clean_text(p.get("snippet"))})
    return out


def curate_pages(con, ids=None):
    ids = ids or {}
    out = []
    for r in con.execute("""SELECT p.*, (SELECT title FROM documents d WHERE d.page_id=p.id AND d.is_current=1) title,
                            (SELECT content_hash FROM documents d WHERE d.page_id=p.id AND d.is_current=1) chash,
                            (SELECT COUNT(*) FROM documents d WHERE d.page_id=p.id) nver FROM source_pages p"""):
        out.append({"source_id": ids.get(r["source_id"], ""), "url": r["url"], "kind": r["kind"] or "", "category": r["category"] or "", "status": r["status"] or "",
                    "exclude_reason": r["exclude_reason"] or "", "discovered_via": r["discovered_via"] or "",
                    "first_seen": r["first_seen"] or "", "last_modified": r["last_modified"] or r["hint_modified"] or "",
                    "title": clean_text(r["title"]), "content_hash": r["chash"] or "", "n_versions": r["nver"] or 0})
    return out


def curate_files(con, ids=None):
    ids = ids or {}
    cur = {r["id"]: r["source_url"] for r in con.execute("SELECT id,source_url FROM dataset_files")}
    out = []
    for r in con.execute("SELECT * FROM dataset_files WHERE is_current=1"):
        st = r["extraction_status"] or ""
        dup = cur.get(int(st.split(":")[1]), "") if st.startswith("duplicate_of:") else ""
        out.append({"source_id": ids.get(r["source_id"], ""), "source_url": r["source_url"], "file_name": r["file_name"] or "", "doc_type": r["doc_type"] or "",
                    "title": clean_text(r["title"]), "published_at": r["published_at"] or "", "reporting_period": r["reporting_period"] or "",
                    "size": r["size"] or "", "sha256": r["sha256"] or "", "extraction_status": "duplicate" if dup else st, "duplicate_of": dup})
    return out


SHARD_TABLES = ("vehicles", "vehicle_specs", "price_evidence", "price_history", "qa_rejects", "pages_index", "files_manifest")
OPTIONAL_TABLES = ("dealers", "brand_claims", "dealer_stock")   # written only when a source has rows (or already has the file), so the other tracks' shards never gain empty files
UNASSIGNED = "_unassigned"      # rows whose source is unknown: only possible in legacy / test mode (owned=None), never from `go`
LEGACY_ROOT_FILES = tuple(f"{t}.csv" for t in SHARD_TABLES) + ("vehicle_specs_resolved.csv", "sources.csv", "MANIFEST.json", "page_text.jsonl")


def collected_here(con, ids_by_name=None) -> set:
    """Registry ids of the sources this machine has finished at least one successful run for (the only ones it may publish)."""
    ids = source_ids(con, ids_by_name)
    return {ids[r["id"]] for r in con.execute("SELECT id FROM sources WHERE last_success_at IS NOT NULL") if r["id"] in ids}


def sources_table(meta: list, data: dict) -> list:
    """Master list of the track's sources: registry facts + what the published tables hold for each (so coverage gaps are visible)."""
    n = {t: Counter(r.get("source_id") for r in data.get(t, [])) for t in ("pages_index", "files_manifest", "vehicles", "vehicle_specs", "price_evidence", "dealers", "dealer_stock")}
    brands = defaultdict(set)
    for v in data["vehicles"]:
        if v.get("brand"):
            brands[v["source_id"]].add(v["brand"])
    out = []
    for c in meta:
        sid = c["id"]
        out.append({"source_id": sid, "name": c["name"], "kind": c.get("source_type", ""), "group": c.get("group", ""), "country": c.get("country", ""),
                    "brands_declared": ";".join(c.get("brands") or []), "brands_found": ";".join(sorted(brands[sid])), "website": c["base_url"],
                    "enabled": "true" if c.get("enabled", True) else "false", "pages": n["pages_index"][sid], "files": n["files_manifest"][sid],
                    "vehicles": n["vehicles"][sid], "spec_rows": n["vehicle_specs"][sid], "price_rows": n["price_evidence"][sid],
                    "dealers": n["dealers"][sid], "ads": n["dealer_stock"][sid]})
    return out


def _write_csv(path: Path, name: str, rows: list) -> str:
    cols = COLUMNS[name]
    keys = SORT_KEYS[name]
    rows = sorted(rows, key=lambda r: tuple(str(r.get(k, "")) for k in keys))
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, lineterminator="\n", extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    return _sha(path)


def _sha(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _read_csv(path) -> list:
    p = Path(path)
    if not p.exists():
        return []
    with open(p, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


# ---------------------------------------------------------------------------------------------------------------------------
# Layout (conflict-free by construction): everything COMMITTED is one source's own files, so two people who collect different
# sources change different files and Git never has to merge them.
#     datasets/<track>/sources/<source_id>/{vehicles,vehicle_specs,price_evidence,qa_rejects,pages_index,files_manifest}.csv + SOURCE.json
#     datasets/<track>/combined/   all sources together + vehicle_specs_resolved.csv + sources.csv  (GENERATED locally, git-ignored)
# ---------------------------------------------------------------------------------------------------------------------------
def write_source_shard(out_dir, sid, tables: dict, meta: dict | None = None, text_rows: list | None = None) -> dict:
    """Write ONE source's files + SOURCE.json. Rewrites only what changed in content; SOURCE.json keeps its generated_at otherwise."""
    d = Path(out_dir) / "sources" / sid
    d.mkdir(parents=True, exist_ok=True)
    mp = d / "SOURCE.json"
    old = json.loads(mp.read_text(encoding="utf-8")) if mp.exists() else {}
    files = {}
    for name in SHARD_TABLES:
        rows = tables.get(name, [])
        files[f"{name}.csv"] = {"rows": len(rows), "sha256": _write_csv(d / f"{name}.csv", name, rows)}
    for name in OPTIONAL_TABLES:
        rows = tables.get(name, [])
        if rows or (d / f"{name}.csv").exists():
            files[f"{name}.csv"] = {"rows": len(rows), "sha256": _write_csv(d / f"{name}.csv", name, rows)}
    tp = d / "page_text.jsonl"
    if text_rows is not None:
        text_rows = sorted(text_rows, key=lambda r: r["url"])
        tp.write_text("".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in text_rows), encoding="utf-8", newline="\n")
        files["page_text.jsonl"] = {"rows": len(text_rows), "sha256": _sha(tp)}
    elif tp.exists():
        tp.unlink()   # a stale snapshot must not be mistaken for current data
    old_hashes = {k: v["sha256"] for k, v in old.get("files", {}).items()}
    changed = sorted(k for k, v in files.items() if old_hashes.get(k) != v["sha256"]) + sorted(k for k in old_hashes if k not in files)
    meta = meta or {}
    manifest = {"schema_version": SCHEMA_VERSION, "source_id": sid, "name": meta.get("name", old.get("name", "")),
                "kind": meta.get("source_type", old.get("kind", "")), "website": meta.get("base_url", old.get("website", "")), "files": files,
                "generated_at": now() if changed or "generated_at" not in old else old["generated_at"]}
    mp.write_text(json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    return {"changed": changed, "rows": {k: v["rows"] for k, v in files.items()}, "old_rows": {k: v["rows"] for k, v in old.get("files", {}).items()}}


def migrate_legacy(out_dir, meta_by_id: dict | None = None) -> list:
    """One-time: split the old single-file layout (all sources in vehicles.csv ...) into per-source folders, then delete the old files.
    Does nothing when sources/ already exists (then leftover root files are only reported by check())."""
    out = Path(out_dir)
    if (out / "sources").exists() or not any((out / f"{t}.csv").exists() for t in SHARD_TABLES):
        return []
    grouped = defaultdict(lambda: defaultdict(list))
    for t in SHARD_TABLES:
        for r in _read_csv(out / f"{t}.csv"):
            grouped[r.get("source_id") or UNASSIGNED][t].append(r)
    for sid, tables in sorted(grouped.items()):
        write_source_shard(out, sid, tables, (meta_by_id or {}).get(sid))
    for name in LEGACY_ROOT_FILES:
        (out / name).unlink(missing_ok=True)
    return sorted(grouped)


def _text_rows(con, db_ids) -> list:
    mark = ",".join("?" * len(db_ids)) or "NULL"
    return [{"url": r["url"], "title": clean_text(r["title"]), "content_hash": r["content_hash"], "text": r["cleaned_text"]}
            for r in con.execute(f"SELECT p.url,d.title,d.content_hash,d.cleaned_text FROM documents d JOIN source_pages p ON p.id=d.page_id "
                                 f"WHERE d.is_current=1 AND p.source_id IN ({mark})", list(db_ids))]


def publish_sources(con, out_dir, ids_by_name=None, owned=None, meta_by_id=None, with_text=False, report=None) -> dict:
    """Write the shards of the sources this machine collected (`owned`; None = every source in the database). Other sources' folders are
    never touched, so one machine can neither wipe nor conflict with another's data."""
    out = Path(out_dir)
    ids = source_ids(con, ids_by_name)
    known = set(ids.values())
    specs, _ = curate_specs(con, ids)
    evidence = curate_prices(con, ids)
    tables_all = {"vehicle_specs": specs, "price_evidence": evidence, "price_history": curate_price_history(con, ids, evidence),
                  "qa_rejects": curate_rejects(con, ids),
                  "pages_index": curate_pages(con, ids), "files_manifest": curate_files(con, ids), "dealers": curate_dealers(con, ids), "brand_claims": curate_claims(con, ids),
                  "dealer_stock": curate_stock(con, ids)}
    if owned is None:
        targets = set(known)
        if any(not r.get("source_id") for rows in tables_all.values() for r in rows) or any(not v["source_id"] for v in curate_vehicles(con, ids)[0]):
            targets.add(UNASSIGNED)
    else:
        targets = set(owned) & known
    written, changed, shrunk = [], [], []
    shard_rows, spec_rows_all = {}, []
    agg = {"specs_out": 0, "prices_out": 0, "price_ranges": 0, "vehicles_flagged": 0, "boiler": set(), "reasons": Counter(), "spec_rej": 0, "price_rej": 0}
    for sid in sorted(targets):
        key = "" if sid == UNASSIGNED else sid
        vehicles, boiler = curate_vehicles(con, ids, only_sid=key)
        tables = {"vehicles": vehicles}
        for name, rows in tables_all.items():
            tables[name] = [r for r in rows if (r.get("source_id") or "") == key]
        db_ids = [i for i, rid in ids.items() if rid == sid]
        info = write_source_shard(out, sid, tables, (meta_by_id or {}).get(sid), _text_rows(con, db_ids) if with_text else None)
        written.append(sid)
        shard_rows[sid] = info["rows"]
        spec_rows_all += tables["vehicle_specs"]
        changed += [f"{sid}/{f}" for f in info["changed"]]
        shrunk += [(f"{sid}/{f}", info["old_rows"][f], n) for f, n in info["rows"].items() if info["old_rows"].get(f, 0) >= 10 and n < info["old_rows"][f] * 0.5]
        agg["specs_out"] += len(tables["vehicle_specs"])
        agg["prices_out"] += len(tables["price_evidence"])
        agg["price_ranges"] += sum(1 for r in tables["price_evidence"] if r["is_range"] == "true")
        agg["vehicles_flagged"] += sum(1 for v in vehicles if v["quality_flags"])
        agg["boiler"] |= set(boiler)
        for r in tables["qa_rejects"]:
            agg["reasons"][re.sub(r"[-=]?\d[\d.,]*", "N", r["reason"])] += 1
            agg["spec_rej" if r["dataset"] == "vehicle_specs" else "price_rej"] += 1
    if report is not None:
        mine = [i for i, rid in ids.items() if rid in targets] or [-1]
        mark = ",".join("?" * len(mine))
        extra = " OR source_id IS NULL" if UNASSIGNED in targets else ""
        q = lambda sql: con.execute(sql, mine).fetchone()[0]
        report.update({"specs_raw": q(f"SELECT COUNT(*) FROM vehicle_specs WHERE is_current=1 AND (source_id IN ({mark}){extra})"),
                       "prices_raw": q(f"SELECT COUNT(*) FROM price_evidence WHERE (source_id IN ({mark}){extra})"),
                       "specs_rejected": agg["spec_rej"], "prices_rejected": agg["price_rej"], "specs_out": agg["specs_out"], "prices_out": agg["prices_out"],
                       "price_ranges": agg["price_ranges"], "reject_reasons": dict(agg["reasons"]), "boilerplate_blanked": len(agg["boiler"]),
                       "vehicles_flagged": agg["vehicles_flagged"], "written": written, "changed_files": changed, "shrunk": sorted(shrunk),
                       "shard_rows": shard_rows, "spec_status": dict(Counter(r["status"] for r in resolve_specs(spec_rows_all))),
                       "collected_here": sorted(owned) if owned is not None else None})
    return {"written": written, "changed": changed, "shrunk": shrunk}


def combine(out_dir, meta: list | None = None, only_ids=None, report: dict | None = None) -> dict:
    """Build `combined/` (all sources together, plus vehicle_specs_resolved.csv and sources.csv) from the COMMITTED shards only: it needs no
    database, so it works on a fresh clone after `git pull`. `meta` (registry cfgs) limits it to registered sources and adds sources.csv."""
    out = Path(out_dir)
    shards = out / "sources"
    on_disk = sorted(p.name for p in shards.iterdir() if p.is_dir()) if shards.exists() else []
    wanted = [m["id"] for m in meta] if meta is not None else on_disk
    if only_ids is not None:
        wanted = [s for s in wanted if s in set(only_ids)]
    data = {t: [] for t in SHARD_TABLES}
    for sid in wanted:
        for t in SHARD_TABLES:
            data[t] += _read_csv(shards / sid / f"{t}.csv")
    data["vehicle_specs_resolved"] = resolve_specs(data["vehicle_specs"])
    dealers = []
    for sid in wanted:
        dealers += _read_csv(shards / sid / "dealers.csv")
    claims = []
    for sid in wanted:
        claims += _read_csv(shards / sid / "brand_claims.csv")
    stock = []
    for sid in wanted:
        stock += _read_csv(shards / sid / "dealer_stock.csv")
    if dealers:                                   # only tracks that collect dealers get these files
        data["dealers"], data["dealers_merged"] = dealers, merge_dealers(dealers)
    if stock:
        data["dealer_stock"] = stock
        if dealers:
            data["dealers_merged"], data["dealer_profile"] = attach_stock(data["dealers_merged"], stock)
    if claims:
        data["brand_claims"] = claims
    if meta is not None:
        data["sources"] = sources_table(meta, data)
    from mi.brands import brands_table
    data["brands"] = brands_table(data)
    comb = out / "combined"
    comb.mkdir(parents=True, exist_ok=True)
    mpath = comb / "MANIFEST.json"
    old = json.loads(mpath.read_text(encoding="utf-8")) if mpath.exists() else {}
    files = {f"{name}.csv": {"rows": len(rows), "sha256": _write_csv(comb / f"{name}.csv", name, rows)} for name, rows in data.items()}
    for stale in comb.glob("*.csv"):
        if stale.name not in files:
            stale.unlink()
    changed = {k: v["sha256"] for k, v in old.get("files", {}).items()} != {k: v["sha256"] for k, v in files.items()}
    manifest = {"schema_version": SCHEMA_VERSION, "generated_from": wanted, "files": files,
                "generated_at": now() if changed or "generated_at" not in old else old["generated_at"],
                "specs_status": "agreed=one value; resolved=unique best by confidence then #sources; conflict=tie, value left blank, see alternatives"}
    mpath.write_text(json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    rows = {k: v["rows"] for k, v in files.items()}
    if report is not None:
        report.update({"rows": rows, "spec_status": dict(Counter(r["status"] for r in data["vehicle_specs_resolved"])), "carried": {},
                       "untouched": [s for s in wanted if s not in set(report.get("written") or [])]})
        report.setdefault("changed_files", [])
        report.setdefault("shrunk", [])
    return rows


def build(con, out_dir, source_name: str = "", with_text: bool = False, report: dict | None = None, ids_by_name: dict | None = None,
          owned: set | None = None, keep_ids: set | None = None, sources_meta: list | None = None) -> dict:
    """Publish the sources collected on this machine as per-source shards, then regenerate `combined/` from all shards.
    Returns the combined row counts per file. Call after qa.run_qa(). `report` (a dict) is filled for the terminal summary."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    meta_by_id = {m["id"]: m for m in (sources_meta or [])}
    migrate_legacy(out, meta_by_id)
    rep = report if report is not None else {}
    publish_sources(con, out, ids_by_name, owned, meta_by_id, with_text, rep)
    return combine(out, sources_meta, keep_ids if sources_meta is None else None, rep)


def check(out_dir) -> list:
    """Verify every committed shard against its SOURCE.json (catches hand edits and partial commits). Returns a list of problems."""
    out = Path(out_dir)
    shards = out / "sources"
    if not shards.exists():
        return ["nothing published yet (no sources/ folder)"]
    problems = []
    for name in LEGACY_ROOT_FILES:
        if (out / name).exists():
            problems.append(f"{name}: left at the track root by an old version of the tool; delete it (the data now lives in sources/<id>/ and combined/)")
    for d in sorted(p for p in shards.iterdir() if p.is_dir()):
        mp = d / "SOURCE.json"
        if not mp.exists():
            problems.append(f"sources/{d.name}: SOURCE.json missing")
            continue
        for fname, meta in json.loads(mp.read_text(encoding="utf-8"))["files"].items():
            p = d / fname
            if not p.exists():
                problems.append(f"sources/{d.name}/{fname}: missing")
            elif _sha(p) != meta["sha256"]:
                problems.append(f"sources/{d.name}/{fname}: content differs from SOURCE.json (hand edit? re-run `python -m mi go`)")
    return problems
