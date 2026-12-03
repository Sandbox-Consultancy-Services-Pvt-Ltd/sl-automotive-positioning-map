"""`python -m mi seed-resellers <xlsx> --track resellers`: load the hand-collected reseller sheet.

  * `Resellers` tab  -> `dealers` rows with status `seed_manual` (so they are published and reconciled with scraped rows in the merged view)
  * `Brands` tab     -> `brand_claims` rows, each CROSS-CHECKED against what the distributors track actually collected (never trusted blindly):
        agreed      the brand's own collected site IS the claimed distributor's (source name matches), or that site's own text names the claimed distributor
        unlinked    the brand was collected from some site but nothing ties that site to the claimed distributor: a human must confirm
        conflict    the sheet itself flags the claim ("conflict", "check"): never resolved automatically
        unverified  no collected source shows this brand at all (nothing is invented)

The xlsx itself stays in private_notes/ (git-ignored); only the cleaned rows go to datasets/resellers/. Safe to re-run (upserts)."""
import csv
import json
import re
from pathlib import Path

from mi import dealer_extract as de
from mi.db import now

SEED_SOURCE_NAME = "Manual reseller sheet (hand-collected)"
SEED_SOURCE_ID = "manual_reseller_sheet"
_CAT = {"cars": "car_new_authorised", "car sales": "car_sales", "motorbikes / three-wheelers": "motorbike_3w",
        "vehicle sales": "vehicle_dealer", "vehicle dealer": "vehicle_dealer"}
_STOP = {"lanka", "motor", "motors", "company", "pvt", "ltd", "limited", "sri", "automobiles", "automobile", "auto", "the", "and"}


def _toks(s: str) -> set:
    return {t for t in re.split(r"[^a-z0-9]+", (s or "").lower()) if len(t) > 2 and t not in _STOP}


def load_sheet(xlsx: str):
    import openpyxl
    wb = openpyxl.load_workbook(xlsx, read_only=True, data_only=True)
    out = {}
    for ws in wb:
        rows = [r for r in ws.iter_rows(values_only=True)]
        if not rows:
            continue
        head = [str(h or "").strip() for h in rows[0]]
        out[ws.title] = [dict(zip(head, r)) for r in rows[1:] if any(c not in (None, "") for c in r)]
    return out


def seed_dealers(sheet_rows: list, brands: list) -> list:
    """-> [(DealerRecord, status, date_checked)]. Brands are taken from the sheet's own brand list that appear in the stated text (no free text)."""
    known = sorted({b for b in brands if b}, key=len, reverse=True)
    recs, used = [], {}
    for r in sheet_rows:
        name = de._txt(r.get("Reseller name"))
        if not name:
            continue
        stated = str(r.get("Brands (as stated)") or "")
        found = [b for b in known if re.search(rf"\b{re.escape(b)}\b", stated, re.I)]
        key = f"seed:{de.slug_key(name, r.get('Town'), r.get('District'))}"
        used[key] = used.get(key, 0) + 1
        if used[key] > 1:                                   # same name, same place twice in the sheet: keep both, never drop
            key += f"-{used[key]}"
        cat = _CAT.get(str(r.get("Category") or "").strip().lower(), "other")
        rec = de._mk(dealer_key=key, name=name, town=de._txt(r.get("Town")) or None, district=de.norm_district(r.get("District")),
                     phones=de.phones_in(str(r.get("Phone") or "")), brands_stated=found, category=cat,
                     source_url=str(r.get("Source link") or "").strip() or "private_notes/RawData",
                     listing_url=None)
        if rec:
            recs.append((rec, "seed_manual" if "unverified" in str(r.get("Status") or "").lower() else "seed_official",
                         str(r.get("Date checked") or "")))
    return recs


def distributor_evidence(distributors_dir: Path, reg_cfgs: list) -> tuple:
    """-> ({norm brand: {source_id}}, {source_id: name tokens}) from the distributors track's committed shards + registry."""
    by_brand, names = {}, {}
    for c in reg_cfgs:
        names[c["id"]] = _toks(c["name"]) | _toks(c["id"]) | _toks(c.get("brand") or "")
    src = Path(distributors_dir) / "sources"
    for d in sorted(src.iterdir()) if src.exists() else []:
        p = d / "vehicles.csv"
        if not p.exists():
            continue
        with open(p, newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                if row.get("brand"):
                    by_brand.setdefault(row["brand"].strip().lower(), set()).add(d.name)
    return by_brand, names


def names_distributor(text: str, claimed: str) -> bool:
    """True when `text` (a source's collected page text) names the claimed distributor (any '/'-separated alternative, whole words)."""
    alts = [a.strip() for a in re.split(r"/", claimed) if len(a.strip()) >= 3]
    return any(re.search(rf"(?<![A-Za-z0-9]){re.escape(a)}(?![A-Za-z0-9])", text, re.I) for a in alts)


def verify_claims(claims: list, by_brand: dict, names: dict, site_text=None) -> list:
    """`site_text(source_id) -> str` (optional) returns the collected page text of a distributors source, to confirm ownership from its own site."""
    out = []
    for c in claims:
        brand, dist, note = str(c.get("Brand") or "").strip(), str(c.get("Distributor (see distributor tab for status)") or "").strip(), ""
        if not brand:
            continue
        sheet_flag = re.findall(r"\((conflict|check)[^)]*\)", dist, re.I)
        dist_clean = re.sub(r"\s*\((conflict|check)[^)]*\)", "", dist, flags=re.I).strip()
        claimed_ids = {sid for sid, tk in names.items() if _toks(dist_clean) & tk}
        seen_on = by_brand.get(brand.lower(), set())
        if sheet_flag:
            status, note = "conflict", f"sheet flags this claim: '{sheet_flag[0]}'"
        elif seen_on & claimed_ids:
            status = "agreed"
        elif seen_on and site_text and any(names_distributor(site_text(s), dist_clean) for s in seen_on):
            status, note = "agreed", "the brand site's own text names the claimed distributor"
        elif seen_on and site_text is None:
            status, note = "unlinked", "brand collected from other site(s); ownership could not be checked here (no collected page text on this machine): confirm by hand"
        elif seen_on:
            status, note = "unlinked", "brand collected from other site(s); their collected text does not name the claimed distributor: confirm by hand"
        else:
            status, note = "unverified", ("no collected source shows this brand" + ("" if claimed_ids else "; claimed distributor has no source yet"))
        out.append({"brand": brand, "claimed_distributor": dist_clean, "status": status, "note": note,
                    "claimed_source_ids": ";".join(sorted(claimed_ids)), "evidence_source_ids": ";".join(sorted(seen_on))})
    return out


def make_site_text(dist_db, reg_cfgs):
    """Reader of a distributors source's collected text from the local distributors DB (None when this machine has no such DB)."""
    if not dist_db or not Path(dist_db).exists():
        return None
    from mi.db import connect
    dcon, name_of, cache = connect(dist_db), {c["id"]: c["name"] for c in reg_cfgs}, {}

    def site_text(sid):
        if sid not in cache:
            cache[sid] = " ".join(r[0] or "" for r in dcon.execute(
                "SELECT d.cleaned_text FROM documents d JOIN source_pages p ON p.id=d.page_id JOIN sources s ON s.id=p.source_id "
                "WHERE d.is_current=1 AND s.name=?", (name_of.get(sid, ""),)))
        return cache[sid]
    return site_text


def run_seed(con, xlsx: str, distributors_dir: Path, reg_cfgs: list, dist_db=None) -> dict:
    sheet = load_sheet(xlsx)
    if "Resellers" not in sheet:
        raise ValueError(f"{xlsx}: no 'Resellers' sheet (found {', '.join(sheet)})")
    brands = [str(r.get("Brand") or "").strip() for r in sheet.get("Brands", [])]
    con.execute("INSERT OR IGNORE INTO sources(name,base_url,source_type,enabled) VALUES(?,?,?,0)",
                (SEED_SOURCE_NAME, "https://manual-sheet.invalid/", "marketplace"))
    sid = con.execute("SELECT id FROM sources WHERE name=?", (SEED_SOURCE_NAME,)).fetchone()["id"]
    n = 0
    con.execute("BEGIN IMMEDIATE")
    try:
        for rec, status, _checked in seed_dealers(sheet["Resellers"], brands):
            rh = de.record_hash(rec)
            con.execute("UPDATE dealers SET is_current=0 WHERE source_id=? AND dealer_key=? AND content_hash<>?", (sid, rec.dealer_key, rh))
            cur = con.execute("INSERT OR IGNORE INTO dealers(source_id,dealer_key,payload,source_url,status,retrieved_at,content_hash,is_current,last_seen) "
                              "VALUES(?,?,?,?,?,?,?,1,?)", (sid, rec.dealer_key, de.payload(rec), rec.source_url, status, _checked or now(), rh, now()))
            n += cur.rowcount
            con.execute("UPDATE dealers SET is_current=1 WHERE source_id=? AND dealer_key=? AND content_hash=?", (sid, rec.dealer_key, rh))
        by_brand, names = distributor_evidence(distributors_dir, reg_cfgs)
        claims = verify_claims(sheet.get("Brands", []), by_brand, names, make_site_text(dist_db, reg_cfgs))
        con.execute("DELETE FROM brand_claims WHERE source_id=?", (sid,))      # claims are re-derived from the sheet + current evidence every time
        for c in claims:
            con.execute("INSERT INTO brand_claims(source_id,brand,claimed_distributor,status,note,claimed_source_ids,evidence_source_ids,checked_at) "
                        "VALUES(?,?,?,?,?,?,?,?)", (sid, c["brand"], c["claimed_distributor"], c["status"], c["note"], c["claimed_source_ids"],
                                                    c["evidence_source_ids"], now()))
        con.execute("UPDATE sources SET last_success_at=?, last_checked_at=? WHERE id=?", (now(), now(), sid))
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise
    from collections import Counter
    return {"dealers_new_or_changed": n, "dealers_in_sheet": len(sheet["Resellers"]), "claims": dict(Counter(c["status"] for c in claims))}
