import csv
import json

import httpx

from mi.datasets.publish import build, check, clean_text, price_range
from mi.datasets.qa import run_qa
from mi.datasets.restore import fetch_files
from mi.http import Fetcher


def rows(path):
    return list(csv.DictReader(open(path, newline="", encoding="utf-8")))


def add_spec(con, model, key, text, num, conf, url, page=1):
    con.execute("INSERT INTO vehicle_specs(model_key,source_url,page,spec_key,value_text,value_num,unit,confidence,file_id,snippet) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)", (model, url, page, key, text, num, "x", conf, int(url[-5]), "snip   text\n"))


def test_clean_text_normalises_whitespace_controls_and_replacement_char():
    assert clean_text("  a  b\n\tc\x00​ � d ") == "a b c d"
    assert clean_text(None) == ""


def test_price_range_parsing_is_conservative():
    assert price_range("is priced at Rs 60,000,000 – 80,000,000 in Sri Lanka", 60_000_000) == 80_000_000
    assert price_range("Rs 7 – 8.5 million | MotorGuide", 7_000_000) == 8_500_000      # shared unit
    assert price_range("Rs 8,650,000 only", 8_650_000) is None                         # single price
    assert price_range("Rs 5 - 4 million", 5_000_000) is None                          # not increasing


def test_duplicate_specs_collapse_and_conflicts_are_flagged_not_guessed(con, tmp_path):
    add_spec(con, "m", "airbags", "7", 7, "medium", "https://a/1.pdf")
    add_spec(con, "m", "airbags", "7", 7, "high", "https://a/2.pdf")       # same value, second PDF -> one row, 2 sources
    add_spec(con, "m", "seats", "5", 5, "medium", "https://a/1.pdf")
    add_spec(con, "m", "seats", "7", 7, "medium", "https://a/1.pdf")       # tie -> conflict, no value picked
    add_spec(con, "m", "wheel_inch", "17", 17, "high", "https://a/1.pdf")
    add_spec(con, "m", "wheel_inch", "18", 18, "medium", "https://a/1.pdf")  # clear winner by confidence
    run_qa(con)
    build(con, tmp_path)
    specs = rows(tmp_path / "vehicle_specs.csv")
    air = [s for s in specs if s["spec_key"] == "airbags"]
    assert len(air) == 1 and air[0]["n_sources"] == "2" and air[0]["confidence"] == "high"
    res = {r["spec_key"]: r for r in rows(tmp_path / "vehicle_specs_resolved.csv")}
    assert res["airbags"]["status"] == "agreed" and res["airbags"]["value_text"] == "7"
    assert res["seats"]["status"] == "conflict" and res["seats"]["value_text"] == "" and "5" in res["seats"]["alternatives"] and "7" in res["seats"]["alternatives"]
    assert res["wheel_inch"]["status"] == "resolved" and res["wheel_inch"]["value_text"] == "17"
    assert specs[0]["snippet"] == "snip text"
    # raw table untouched
    assert con.execute("SELECT COUNT(*) FROM vehicle_specs").fetchone()[0] == 6


def test_prices_hire_rejected_range_kept_and_context_in_rejects(con, tmp_path):
    con.execute("INSERT INTO price_evidence(model_key,url,amount_lkr,price_type,snippet) VALUES('m','https://x/a',506500,'third_party_estimate','Mini Bus Hire with driver & fuel')")
    con.execute("INSERT INTO price_evidence(model_key,url,amount_lkr,price_type,snippet) VALUES('m','https://x/b',7000000,'third_party_estimate','priced at Rs 7,000,000 – 8,500,000 in Sri Lanka')")
    con.execute("INSERT INTO price_evidence(model_key,url,amount_lkr,price_type,snippet) VALUES('n','none',NULL,'not_published','no price found')")
    run_qa(con)
    build(con, tmp_path)
    prices = {r["model_key"]: r for r in rows(tmp_path / "price_evidence.csv")}
    assert set(prices) == {"m", "n"} and prices["m"]["amount_lkr_max"] == "8500000" and prices["m"]["is_range"] == "true"
    assert prices["n"]["url"] == "" and prices["n"]["amount_lkr"] == ""
    rej = rows(tmp_path / "qa_rejects.csv")
    assert len(rej) == 1 and rej[0]["model_key"] == "m" and "hire" in rej[0]["reason"] and rej[0]["source_url"] == "https://x/a"


def test_vehicles_get_model_key_boilerplate_blanked_and_flags(con, tmp_path):
    disc = "Images are global."
    for model, slug_ in [("Hiace", "ace"), ("Corolla", "corolla"), ("Rav 4 - 2026", "rav4-2026")]:
        p = {"brand": "Toyota", "model": model, "description": disc, "features": [], "price": None}
        con.execute("INSERT INTO extracted_records(record_type,payload,source_url,retrieved_at,is_current) VALUES('vehicle',?,?,?,1)",
                    (json.dumps(p), f"https://s/vehicle-model/{slug_}/", "2026-01-01T00:00:00Z"))
    build(con, tmp_path)
    v = {r["model"]: r for r in rows(tmp_path / "vehicles.csv")}
    assert v["Hiace"]["model_key"] == "toyota-hiace" and v["Hiace"]["quality_flags"] == "slug_model_mismatch"
    assert v["Corolla"]["quality_flags"] == "" and v["Rav 4 - 2026"]["quality_flags"] == ""
    assert all(r["description"] == "" for r in v.values())
    assert json.loads((tmp_path / "MANIFEST.json").read_text())["notes"]["removed_boilerplate_descriptions"] == [disc]


def test_output_is_deterministic_and_check_detects_edits(con, tmp_path):
    add_spec(con, "b", "airbags", "7", 7, "high", "https://a/1.pdf")
    add_spec(con, "a", "airbags", "6", 6, "high", "https://a/1.pdf")
    run_qa(con)
    build(con, tmp_path)
    first = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    build(con, tmp_path)
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == first      # incl. MANIFEST generated_at: zero git churn
    assert b"\r\n" not in first["vehicle_specs.csv"]
    assert [r["model_key"] for r in rows(tmp_path / "vehicle_specs.csv")] == ["a", "b"]
    assert check(tmp_path) == []
    (tmp_path / "price_evidence.csv").write_text("hand edited\n")
    assert "price_evidence.csv" in check(tmp_path)[0]


def test_fetch_files_restores_verifies_and_skips(tmp_path):
    import hashlib
    good, evil = b"%PDF good", b"%PDF changed"
    sha = hashlib.sha256(good).hexdigest()
    sha2 = hashlib.sha256(b"%PDF other").hexdigest()

    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, content={"/g.pdf": good, "/c.pdf": evil}.get(req.url.path, b""), headers={"content-type": "application/pdf"})

    m = tmp_path / "files_manifest.csv"
    with open(m, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["source_url", "sha256", "duplicate_of"])
        w.writerows([["https://shop.example.test/g.pdf", sha, ""], ["https://shop.example.test/c.pdf", sha2, ""],
                     ["https://shop.example.test/d.pdf", sha, "https://shop.example.test/g.pdf"]])
    f = Fetcher(["shop.example.test"], "T", min_delay=0, retries=1, backoff=0, allow_private=True, transport=httpx.MockTransport(handler))
    s = fetch_files(f, m, tmp_path / "files", log=lambda *_: None)
    assert s == {"present": 0, "downloaded": 1, "duplicate_skipped": 1, "hash_mismatch": 1, "failed": 0}
    assert (tmp_path / "files" / f"{sha}.pdf").read_bytes() == good and not (tmp_path / "files" / f"{sha2}.pdf").exists()
    assert fetch_files(f, m, tmp_path / "files", log=lambda *_: None)["present"] == 1


def test_rows_carry_registry_source_id_across_two_sources(con, tmp_path):
    con.execute("INSERT INTO sources(name,base_url,config_json) VALUES('Acme Motors','https://acme.lk/','{}')")
    con.execute("INSERT INTO sources(name,base_url,config_json) VALUES('Beta Cars','https://beta.lk/','{\"id\": \"beta_lk\"}')")
    for i, (sid, url) in enumerate([(1, "https://acme.lk/a.pdf"), (2, "https://beta.lk/b.pdf")], start=1):
        con.execute("INSERT INTO vehicle_specs(source_id,model_key,source_url,page,spec_key,value_text,value_num,unit,confidence,file_id) "
                    "VALUES(?,?,?,1,'airbags','7',7,'n','high',?)", (sid, f"m{i}", url, i))
        con.execute("INSERT INTO source_pages(source_id,url,status) VALUES(?,?,'active')", (sid, url.replace(".pdf", "/")))
    run_qa(con)
    build(con, tmp_path, ids_by_name={"Acme Motors": "acme_lk"})        # registry id wins; stored id / name slug are fallbacks
    specs = {r["model_key"]: r["source_id"] for r in rows(tmp_path / "vehicle_specs.csv")}
    pages = {r["url"]: r["source_id"] for r in rows(tmp_path / "pages_index.csv")}
    assert specs == {"m1": "acme_lk", "m2": "beta_lk"} and set(pages.values()) == {"acme_lk", "beta_lk"}
<<<<<<< HEAD
    assert json.loads((tmp_path / "MANIFEST.json").read_text())["schema_version"] == 4
=======
    assert json.loads((tmp_path / "MANIFEST.json").read_text())["schema_version"] == 3
>>>>>>> dd2f7674cd5ad3cbfdeb4c2a63e7b34ecacda158


def test_fetch_files_can_be_limited_to_one_source(tmp_path):
    import hashlib
    body = b"%PDF a"
    m = tmp_path / "files_manifest.csv"
    with open(m, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["source_id", "source_url", "sha256", "duplicate_of"])
        w.writerow(["acme_lk", "https://shop.example.test/a.pdf", hashlib.sha256(body).hexdigest(), ""])
        w.writerow(["beta_lk", "https://other.example.test/b.pdf", "0" * 64, ""])
    f = Fetcher(["shop.example.test"], "T", min_delay=0, retries=1, backoff=0, allow_private=True,
                transport=httpx.MockTransport(lambda r: httpx.Response(404) if r.url.path == "/robots.txt" else httpx.Response(200, content=body)))
    s = fetch_files(f, m, tmp_path / "files", log=lambda *_: None, source_id="acme_lk")
    assert s["downloaded"] == 1 and s["failed"] == 0                    # beta's file (other domain) was never attempted


def test_slug_flag_accepts_brand_prefixed_slugs_but_still_catches_a_wrong_page_title(con, tmp_path):
    cases = [("BYD", "ATTO 1 (Dynamic)", "byd-atto-1-dynamic"), ("BYD", "DOLPHIN (Dynamic-49)", "byd-dolphin-dynamic-49"), ("Kia", "Seltos", "seltos-2026"),
             ("Toyota", "Hiace", "ace")]                                      # the real toyota.lk case: the /ace/ page is titled HIACE
    for brand, model, slug_ in cases:
        con.execute("INSERT INTO extracted_records(record_type,payload,source_url,retrieved_at,is_current) VALUES('vehicle',?,?,?,1)",
                    (json.dumps({"brand": brand, "model": model, "description": ""}), f"https://s.lk/product/{slug_}/", "2026-01-01T00:00:00Z"))
    build(con, tmp_path)
    flags = {r["model"]: r["quality_flags"] for r in rows(tmp_path / "vehicles.csv")}
    assert flags == {"ATTO 1 (Dynamic)": "", "DOLPHIN (Dynamic-49)": "", "Seltos": "", "Hiace": "slug_model_mismatch"}
