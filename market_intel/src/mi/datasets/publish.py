"""Curated, git-friendly snapshot of what was collected  (DB -> `datasets/`).

The raw SQLite DB is never modified. `build()` derives small, cleaned, deterministic CSVs from it so that
teammates can read, diff and review the data in git. Heavy/regenerable things (PDFs, DB, page text) stay local;
`files_manifest.csv` lists every PDF with its sha256 so `mi fetch-files` can restore and verify them.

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

from mi.datasets.specs import slug
from mi.db import now

SCHEMA_VERSION = 2   # v2: source_id column (which registry source a row came from)
CONF_RANK = {"high": 2, "medium": 1, "low": 0}

COLUMNS = {
    "vehicles": ["source_id", "model_key", "brand", "company", "model", "variant", "body_type", "powertrain", "engine_displacement_cc",
                 "max_torque", "fuel_tank_l", "features", "price", "currency", "price_type", "price_note", "description",
                 "brochure_urls", "source_url", "retrieved_at", "quality_flags"],
    "vehicle_specs": ["source_id", "model_key", "spec_key", "value_text", "value_num", "unit", "confidence", "n_sources", "source_url",
                      "page", "snippet", "extracted_at"],
    "vehicle_specs_resolved": ["model_key", "spec_key", "value_text", "value_num", "unit", "status", "n_candidates", "alternatives"],
    "price_evidence": ["source_id", "model_key", "price_type", "amount_lkr", "amount_lkr_max", "is_range", "published_at", "retrieved_at", "url", "snippet"],
    "qa_rejects": ["dataset", "model_key", "spec_key", "value", "reason", "source_url", "snippet"],
    "pages_index": ["source_id", "url", "kind", "category", "status", "exclude_reason", "discovered_via", "first_seen", "last_modified",
                    "title", "content_hash", "n_versions"],
    "files_manifest": ["source_id", "source_url", "file_name", "doc_type", "title", "published_at", "reporting_period", "size", "sha256",
                       "extraction_status", "duplicate_of"],
}
# key columns used for sorting (deterministic output)
SORT_KEYS = {
    "vehicles": ["source_url"], "vehicle_specs": ["model_key", "spec_key", "value_text", "source_url"],
    "vehicle_specs_resolved": ["model_key", "spec_key"], "price_evidence": ["model_key", "url", "amount_lkr", "price_type"],
    "qa_rejects": ["dataset", "model_key", "spec_key", "source_url", "value"], "pages_index": ["url"],
    "files_manifest": ["source_url"],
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
    resolved = []
    for (mk, sk), cands in by_spec.items():
        rank = sorted(cands, key=lambda c: (-CONF_RANK.get(c["confidence"], 0), -c["n_sources"], c["value_text"]))
        top = rank[0]
        tie = len(rank) > 1 and (CONF_RANK.get(rank[1]["confidence"], 0), rank[1]["n_sources"]) == (CONF_RANK.get(top["confidence"], 0), top["n_sources"])
        status = "agreed" if len(cands) == 1 else ("conflict" if tie else "resolved")
        alts = " | ".join(f"{c['value_text']} ({c['confidence']}, {c['n_sources']} src)" for c in rank) if len(cands) > 1 else ""
        resolved.append({"model_key": mk, "spec_key": sk, "value_text": "" if status == "conflict" else top["value_text"],
                         "value_num": "" if status == "conflict" else top["value_num"], "unit": top["unit"], "status": status,
                         "n_candidates": len(cands), "alternatives": alts})
    return specs, resolved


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


def curate_vehicles(con, ids=None):
    ids = ids or {}
    recs = []
    for r in con.execute("SELECT payload,source_url,retrieved_at,source_id FROM extracted_records WHERE record_type='vehicle' AND is_current=1"):
        p = json.loads(r["payload"])
        p["source_url"], p["retrieved_at"], p["source_id"] = r["source_url"], r["retrieved_at"], ids.get(r["source_id"], "")
        p["model_key"] = slug(f"{p.get('brand') or ''} {p.get('model') or ''}")
        recs.append(p)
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
        if a and b and not (a.startswith(b) or b.startswith(a)):
            flags.append("slug_model_mismatch")
        row = {c: (json.dumps(p[c], ensure_ascii=False) if isinstance(p.get(c), (list, dict)) else clean_text(p.get(c)) if isinstance(p.get(c), str) else _num(p.get(c)) if isinstance(p.get(c), (int, float)) else "")
               for c in COLUMNS["vehicles"] if c not in ("description", "quality_flags")}
        row["description"], row["quality_flags"] = desc, ";".join(flags)
        out.append(row)
    return out, sorted(boiler)


def curate_rejects(con):
    out = []
    for r in con.execute("SELECT dataset,reason,payload FROM qa_rejects"):
        p = json.loads(r["payload"] or "{}")
        out.append({"dataset": r["dataset"], "model_key": p.get("model_key", ""), "spec_key": p.get("spec_key", ""),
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


def _write_csv(path: Path, name: str, rows: list) -> str:
    cols = COLUMNS[name]
    keys = SORT_KEYS[name]
    rows = sorted(rows, key=lambda r: tuple(str(r.get(k, "")) for k in keys))
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, lineterminator="\n", extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_text_jsonl(con, path: Path) -> str:
    rows = [{"url": r["url"], "title": clean_text(r["title"]), "content_hash": r["content_hash"], "text": r["cleaned_text"]}
            for r in con.execute("SELECT p.url,d.title,d.content_hash,d.cleaned_text FROM documents d JOIN source_pages p ON p.id=d.page_id WHERE d.is_current=1")]
    rows.sort(key=lambda r: r["url"])
    path.write_text("".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows), encoding="utf-8", newline="\n")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build(con, out_dir, source_name: str = "", with_text: bool = False, report: dict | None = None, ids_by_name: dict | None = None) -> dict:
    """Write the curated datasets + MANIFEST.json into out_dir. Returns {file: row_count}. Call after qa.run_qa().
    If `report` (a dict) is given it is filled with cleaning metrics (rows in/out per rule, rejects, changed files) for the terminal summary."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    ids = source_ids(con, ids_by_name)
    specs, resolved = curate_specs(con, ids)
    vehicles, boiler = curate_vehicles(con, ids)
    data = {"vehicles": vehicles, "vehicle_specs": specs, "vehicle_specs_resolved": resolved, "price_evidence": curate_prices(con, ids),
            "qa_rejects": curate_rejects(con), "pages_index": curate_pages(con, ids), "files_manifest": curate_files(con, ids)}
    files = {}
    for name, rows in data.items():
        files[f"{name}.csv"] = {"rows": len(rows), "sha256": _write_csv(out / f"{name}.csv", name, rows)}
    tp = out / "page_text.jsonl"
    if with_text:
        files["page_text.jsonl"] = {"rows": con.execute("SELECT COUNT(*) FROM documents WHERE is_current=1").fetchone()[0],
                                    "sha256": _write_text_jsonl(con, tp)}
    elif tp.exists():
        tp.unlink()   # stale snapshot must not be mistaken for current data
    mpath = out / "MANIFEST.json"
    old = json.loads(mpath.read_text(encoding="utf-8")) if mpath.exists() else {}
    old_hashes = {k: v["sha256"] for k, v in old.get("files", {}).items()}
    changed = old_hashes != {k: v["sha256"] for k, v in files.items()}
    if report is not None:
        q = lambda sql: con.execute(sql).fetchone()[0]
        reasons = Counter(re.sub(r"[-=]?\d[\d.,]*", "N", r["reason"]) for r in con.execute("SELECT reason FROM qa_rejects"))
        st = Counter(r["status"] for r in resolved)
        report.update({
            "specs_raw": q("SELECT COUNT(*) FROM vehicle_specs WHERE is_current=1"), "specs_rejected": q("SELECT COUNT(*) FROM qa_rejects WHERE dataset='vehicle_specs'"),
            "specs_out": len(specs), "spec_status": dict(st), "prices_raw": q("SELECT COUNT(*) FROM price_evidence"),
            "prices_rejected": q("SELECT COUNT(*) FROM qa_rejects WHERE dataset='price_evidence'"), "prices_out": len(data["price_evidence"]),
            "price_ranges": sum(1 for r in data["price_evidence"] if r["is_range"] == "true"), "reject_reasons": dict(reasons),
            "boilerplate_blanked": len(boiler), "vehicles_flagged": sum(1 for v in vehicles if v["quality_flags"]),
            "changed_files": sorted(k for k, v in files.items() if old_hashes.get(k) != v["sha256"]), "rows": {k: v["rows"] for k, v in files.items()}})
    manifest = {"schema_version": SCHEMA_VERSION, "source": source_name,
                "generated_at": now() if changed or "generated_at" not in old else old["generated_at"],
                "files": files,
                "notes": {"removed_boilerplate_descriptions": boiler,
                          "specs_status": "agreed=one value; resolved=unique best by confidence then #sources; conflict=tie, value left blank, see alternatives"}}
    mpath.write_text(json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    return {k: v["rows"] for k, v in files.items()}


def check(out_dir) -> list:
    """Verify tracked datasets match MANIFEST.json (detects hand edits / partial commits). Returns list of problems."""
    out = Path(out_dir)
    mp = out / "MANIFEST.json"
    if not mp.exists():
        return ["MANIFEST.json missing"]
    problems = []
    for name, meta in json.loads(mp.read_text(encoding="utf-8"))["files"].items():
        p = out / name
        if not p.exists():
            problems.append(f"{name}: missing")
        elif hashlib.sha256(p.read_bytes()).hexdigest() != meta["sha256"]:
            problems.append(f"{name}: content differs from MANIFEST (re-run `python -m mi publish`)")
    return problems
