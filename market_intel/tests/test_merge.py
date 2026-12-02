import csv
import json
from pathlib import Path

import pytest

from conftest import cfg
from mi.datasets.publish import build, check, collected_here
from mi.datasets.qa import run_qa
from mi.db import connect
from mi.pipeline import Pipeline


def rows(path):
    return list(csv.DictReader(open(path, newline="", encoding="utf-8")))


def make_db(path, sources):
    """sources: {registry_id: dict(ok=bool, models=[...])}. Each source gets a page, a PDF, and per model a vehicle, a spec and a price."""
    con = connect(path)
    for i, (rid, s) in enumerate(sources.items(), start=1):
        con.execute("INSERT INTO sources(id,name,base_url,config_json,last_success_at) VALUES(?,?,?,?,?)",
                    (i, rid.upper(), f"https://{rid}.lk/", json.dumps({"id": rid}), "2026-12-01T00:00:00Z" if s["ok"] else None))
        con.execute("INSERT INTO source_pages(source_id,url,status,kind,category) VALUES(?,?,'active','page','general')", (i, f"https://{rid}.lk/"))
        con.execute("INSERT INTO dataset_files(source_id,source_url,file_name,sha256,size,version,is_current,extraction_status) VALUES(?,?,?,?,1,1,1,'ok')",
                    (i, f"https://{rid}.lk/b.pdf", "b.pdf", rid * 8))
        for n, mk in enumerate(s["models"], start=1):
            con.execute("INSERT INTO extracted_records(source_id,record_type,payload,source_url,retrieved_at,is_current) VALUES(?,?,?,?,?,1)",
                        (i, "vehicle", json.dumps({"brand": rid, "model": mk, "description": ""}), f"https://{rid}.lk/{mk}/", "2026-12-01T00:00:00Z"))
            con.execute("INSERT INTO vehicle_specs(source_id,model_key,source_url,page,spec_key,value_text,value_num,unit,confidence,file_id) "
                        "VALUES(?,?,?,1,'airbags','7',7,'n','high',?)", (i, f"{rid}-{mk}", f"https://{rid}.lk/b.pdf", i * 100 + n))
            con.execute("INSERT INTO price_evidence(source_id,model_key,url,amount_lkr,price_type,snippet) VALUES(?,?,?,10000000,'official_promo','Rs 10 Mn')",
                        (i, f"{rid}-{mk}", f"https://{rid}.lk/{mk}/"))
    run_qa(con)
    return con


REG = {"a", "b"}
META = lambda *ids: [{"id": i, "name": i.upper(), "source_type": "official_company", "base_url": f"https://{i}.lk/", "enabled": True} for i in ids]


def pub(con, out, owned=None, keep=REG):
    rep = {}
    build(con, out, report=rep, owned=owned, keep_ids=keep)
    return rep


def shard_bytes(out, sid):
    return {p.name: p.read_bytes() for p in (Path(out) / "sources" / sid).iterdir()}


def combined(out, name):
    return rows(Path(out) / "combined" / f"{name}.csv")


def test_collected_here_means_a_successful_run_not_just_rows(tmp_path):
    con = make_db(tmp_path / "x.sqlite", {"a": dict(ok=True, models=["m"]), "b": dict(ok=False, models=["m"])})
    assert collected_here(con) == {"a"}


def test_each_source_gets_its_own_folder_and_nothing_else_is_committed_per_run(tmp_path):
    out = tmp_path / "datasets"
    pub(make_db(tmp_path / "x.sqlite", {"a": dict(ok=True, models=["m1"]), "b": dict(ok=True, models=["m2"])}), out)
    assert sorted(p.name for p in (out / "sources").iterdir()) == ["a", "b"]
    assert sorted(p.name for p in (out / "sources" / "a").iterdir()) == sorted(
        ["SOURCE.json", "vehicles.csv", "vehicle_specs.csv", "price_evidence.csv", "price_history.csv", "qa_rejects.csv", "pages_index.csv", "files_manifest.csv"])
    assert [r["model"] for r in rows(out / "sources" / "a" / "vehicles.csv")] == ["m1"]         # only a's own rows live in a's folder


def test_publishing_from_a_partial_database_leaves_every_other_sources_files_byte_identical(tmp_path):
    """The old incident, structurally impossible now: another machine's database can only ever change the folders of sources it collected."""
    out = tmp_path / "datasets"
    pub(make_db(tmp_path / "full.sqlite", {"a": dict(ok=True, models=["m1", "m2"]), "b": dict(ok=True, models=["m3"])}), out)
    a_before = shard_bytes(out, "a")
    # a teammate's machine: knows only pages for 'a' (never finished a run) and has collected 'b' completely
    mine = make_db(tmp_path / "mine.sqlite", {"a": dict(ok=False, models=[]), "b": dict(ok=True, models=["m3", "m4"])})
    rep = pub(mine, out, owned=collected_here(mine))
    assert shard_bytes(out, "a") == a_before                                                     # untouched, down to the byte
    assert [r["model"] for r in rows(out / "sources" / "b" / "vehicles.csv")] == ["m3", "m4"]
    assert {r["source_id"] + ":" + r["model"] for r in combined(out, "vehicles")} == {"a:m1", "a:m2", "b:m3", "b:m4"}
    assert {r["model_key"] for r in combined(out, "vehicle_specs_resolved")} == {"a-m1", "a-m2", "b-m3", "b-m4"}      # re-resolved over all shards
    assert rep["written"] == ["b"] and rep["untouched"] == ["a"] and check(out) == []


def test_a_source_that_was_only_partly_collected_here_never_overwrites_the_committed_one(tmp_path):
    out = tmp_path / "datasets"
    pub(make_db(tmp_path / "full.sqlite", {"a": dict(ok=True, models=["m1", "m2", "m3"])}), out, keep={"a"})
    before = shard_bytes(out, "a")
    mine = make_db(tmp_path / "mine.sqlite", {"a": dict(ok=False, models=["m1"])})                # interrupted first crawl: 1 of 3 models
    pub(mine, out, owned=collected_here(mine), keep={"a"})
    assert shard_bytes(out, "a") == before and len(combined(out, "vehicles")) == 3


def test_sources_removed_from_the_registry_leave_the_combined_view_but_their_files_stay_in_git(tmp_path):
    out = tmp_path / "datasets"
    pub(make_db(tmp_path / "full.sqlite", {"a": dict(ok=True, models=["m1"]), "b": dict(ok=True, models=["m2"])}), out)
    build(make_db(tmp_path / "mine.sqlite", {"a": dict(ok=True, models=["m1"])}), out, owned={"a"}, sources_meta=META("a"))
    assert {r["source_id"] for r in combined(out, "vehicles")} == {"a"} and (out / "sources" / "b" / "vehicles.csv").exists()


def test_shrinking_a_collected_source_is_flagged_per_file(tmp_path):
    out = tmp_path / "datasets"
    models = [f"m{i}" for i in range(12)]
    pub(make_db(tmp_path / "full.sqlite", {"a": dict(ok=True, models=models)}), out, keep={"a"})
    rep = pub(make_db(tmp_path / "mine.sqlite", {"a": dict(ok=True, models=models[:3])}), out, owned={"a"}, keep={"a"})
    assert ("a/vehicles.csv", 12, 3) in rep["shrunk"] and ("a/vehicle_specs.csv", 12, 3) in rep["shrunk"]
    from mi.summary import clean_summary
    rep.update(spec_status=rep.get("spec_status", {}))
    assert any("a/vehicles.csv shrank from 12 to 3" in w for w in clean_summary(rep)[1])


def test_output_is_deterministic_with_zero_git_churn(tmp_path):
    out = tmp_path / "datasets"
    pub(make_db(tmp_path / "full.sqlite", {"a": dict(ok=True, models=["m1"]), "b": dict(ok=True, models=["m2"])}), out)
    mine = make_db(tmp_path / "mine.sqlite", {"a": dict(ok=True, models=["m1"]), "b": dict(ok=False, models=[])})
    snap = lambda: {p.relative_to(out).as_posix(): p.read_bytes() for p in out.rglob("*") if p.is_file()}
    pub(mine, out, owned=collected_here(mine))
    first = snap()
    rep = pub(mine, out, owned=collected_here(mine))
    assert snap() == first and rep["changed_files"] == []                                        # incl. every generated_at


def test_reject_rows_keep_their_source(tmp_path):
    con = make_db(tmp_path / "x.sqlite", {"a": dict(ok=True, models=["m"])})
    con.execute("INSERT INTO vehicle_specs(source_id,model_key,source_url,page,spec_key,value_text,value_num,unit,confidence,file_id) "
                "VALUES(1,'a-m','https://a.lk/b.pdf',1,'airbags','99',99,'n','high',999)")
    run_qa(con)
    out = tmp_path / "datasets"
    pub(con, out, owned={"a"}, keep={"a"})
    assert [r["source_id"] for r in rows(out / "sources" / "a" / "qa_rejects.csv")] == ["a"]


# ---------------- interrupted runs, live request hook
def test_ctrl_c_is_recorded_as_interrupted_and_frees_the_lock(con, site, tmp_path):
    f = site.fetcher()
    real_get = f.get

    def get(url, *a, **k):
        if "/models/" in url:
            raise KeyboardInterrupt
        return real_get(url, *a, **k)
    f.get = get
    pl = Pipeline(con, cfg(discovery=["sitemap"]), f, None, data_dir=tmp_path)
    with pytest.raises(KeyboardInterrupt):
        pl.run()
    st = con.execute("SELECT status, json_extract(stats_json,'$.error') e FROM runs").fetchone()
    assert st["status"] == "interrupted" and "KeyboardInterrupt" in st["e"]
    assert con.execute("SELECT last_success_at FROM sources").fetchone()[0] is None          # an unfinished crawl is never a 'success'
    Pipeline(con, cfg(discovery=["sitemap"]), site.fetcher(), None, data_dir=tmp_path).run()   # the lock was freed: a new run starts fine


def test_fetcher_reports_every_request_for_live_progress(site):
    f = site.fetcher()
    seen = []
    f.on_request = seen.append
    f.get("https://shop.example.test/")
    f.get("https://shop.example.test/about/")
    assert seen == ["https://shop.example.test/", "https://shop.example.test/about/"]
    assert f.request_count == 3          # the two pages + the one-time robots.txt fetch (which is not a page, so it is not announced)


def test_price_history_keeps_every_price_ever_seen(tmp_path):
    con = make_db(tmp_path / "h.sqlite", {"a": dict(ok=True, models=["m1"])})
    old = json.dumps({"brand": "a", "model": "m1", "price": 9000000, "price_type": "advertised", "currency": "LKR", "variant": "Dynamic"})
    new = json.dumps({"brand": "a", "model": "m1", "price": 9500000, "price_type": "advertised", "currency": "LKR", "variant": "Dynamic"})
    con.execute("UPDATE extracted_records SET is_current=0")
    con.execute("INSERT INTO extracted_records(source_id,record_type,payload,source_url,price,retrieved_at,is_current) VALUES(1,'vehicle',?,'https://a.lk/m1/',9000000,'2026-11-01T00:00:00Z',0)", (old,))
    con.execute("INSERT INTO extracted_records(source_id,record_type,payload,source_url,price,retrieved_at,is_current) VALUES(1,'vehicle',?,'https://a.lk/m1/',9500000,'2026-12-01T00:00:00Z',1)", (new,))
    out = tmp_path / "datasets"
    pub(con, out)
    h = rows(out / "sources" / "a" / "price_history.csv")
    pages = [r for r in h if r["basis"] == "vehicle_page"]
    assert [(r["amount_lkr"], r["is_current"], r["variant"]) for r in pages] == [("9000000", "false", "Dynamic"), ("9500000", "true", "Dynamic")]
    assert any(r["basis"] == "evidence" and r["amount_lkr"] == "10000000" for r in h)                 # third-party evidence is part of the history too


def test_brands_view_says_who_sells_what_and_how_much_we_hold(tmp_path):
    from mi.brands import brands_table
    data = {"vehicles": [{"brand": "Denza", "source_id": "byd_lk", "model_key": "denza-b5", "price": "49900000"},
                         {"brand": "Denza", "source_id": "other_lk", "model_key": "denza-b8", "price": ""}],
            "vehicle_specs": [{"model_key": "denza-b5"}], "price_history": []}
    row = brands_table(data, {"denza": ("BYD Company", False)})[0]
    assert row["brand"] == "Denza" and row["parent_group"] == "BYD Company" and row["group_verified"] == "false"
    assert row["sources"] == "byd_lk;other_lk" and (row["n_models"], row["n_with_specs"], row["n_with_price"]) == (2, 1, 1)
    assert brands_table(data, {})[0]["parent_group"] == ""
