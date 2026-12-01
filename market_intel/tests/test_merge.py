import csv
import json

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


def pub(con, out, owned=None, keep=REG):
    rep = {}
    build(con, out, report=rep, owned=owned, keep_ids=keep)
    return rep


def test_collected_here_means_a_successful_run_not_just_rows(tmp_path):
    con = make_db(tmp_path / "x.sqlite", {"a": dict(ok=True, models=["m"]), "b": dict(ok=False, models=["m"])})
    assert collected_here(con) == {"a"}


def test_publish_from_a_partial_database_never_wipes_other_sources(tmp_path):
    """The real incident: a machine whose database lacks a source's vehicles/specs/prices must not delete them from the shared files."""
    out = tmp_path / "datasets"
    full = make_db(tmp_path / "full.sqlite", {"a": dict(ok=True, models=["m1", "m2"]), "b": dict(ok=True, models=["m3"])})
    pub(full, out)                                                         # committed baseline: both sources
    assert len(rows(out / "vehicles.csv")) == 3
    # a teammate's machine: knows only pages for 'a' (never finished a run) and has collected 'b' completely
    mine = make_db(tmp_path / "mine.sqlite", {"a": dict(ok=False, models=[]), "b": dict(ok=True, models=["m3", "m4"])})
    rep = pub(mine, out, owned=collected_here(mine))
    v = rows(out / "vehicles.csv")
    assert {r["source_id"] + ":" + r["model"] for r in v} == {"a:m1", "a:m2", "b:m3", "b:m4"}      # a's two vehicles survived, b refreshed
    assert {r["model_key"] for r in rows(out / "vehicle_specs.csv")} == {"a-m1", "a-m2", "b-m3", "b-m4"}
    assert {r["model_key"] for r in rows(out / "vehicle_specs_resolved.csv")} == {"a-m1", "a-m2", "b-m3", "b-m4"}   # re-resolved after merge
    assert len(rows(out / "price_evidence.csv")) == 4 and len(rows(out / "files_manifest.csv")) == 2
    assert rep["carried"]["vehicles.csv"] == 2 and rep["carried"]["vehicle_specs.csv"] == 2 and rep["shrunk"] == []
    assert check(out) == []


def test_partial_rows_for_a_source_not_collected_here_do_not_overwrite_committed_ones(tmp_path):
    out = tmp_path / "datasets"
    pub(make_db(tmp_path / "full.sqlite", {"a": dict(ok=True, models=["m1", "m2", "m3"])}), out, keep={"a"})
    mine = make_db(tmp_path / "mine.sqlite", {"a": dict(ok=False, models=["m1"])})                # interrupted first crawl: 1 of 3 models
    pub(mine, out, owned=collected_here(mine), keep={"a"})
    assert len(rows(out / "vehicles.csv")) == 3


def test_sources_removed_from_the_registry_are_dropped(tmp_path):
    out = tmp_path / "datasets"
    pub(make_db(tmp_path / "full.sqlite", {"a": dict(ok=True, models=["m1"]), "b": dict(ok=True, models=["m2"])}), out)
    mine = make_db(tmp_path / "mine.sqlite", {"a": dict(ok=True, models=["m1"])})
    pub(mine, out, owned={"a"}, keep={"a"})                                # 'b' no longer in the registry
    assert {r["source_id"] for r in rows(out / "vehicles.csv")} == {"a"}


def test_shrinking_a_collected_source_is_flagged(tmp_path):
    out = tmp_path / "datasets"
    models = [f"m{i}" for i in range(12)]
    pub(make_db(tmp_path / "full.sqlite", {"a": dict(ok=True, models=models)}), out, keep={"a"})
    mine = make_db(tmp_path / "mine.sqlite", {"a": dict(ok=True, models=models[:3])})
    rep = pub(mine, out, owned={"a"}, keep={"a"})
    assert ("vehicles.csv", 12, 3) in rep["shrunk"] and ("vehicle_specs.csv", 12, 3) in rep["shrunk"]
    from mi.summary import clean_summary
    assert any("vehicles.csv shrank from 12 to 3" in w for w in clean_summary(rep)[1])


def test_merged_output_is_deterministic(tmp_path):
    out = tmp_path / "datasets"
    pub(make_db(tmp_path / "full.sqlite", {"a": dict(ok=True, models=["m1"]), "b": dict(ok=True, models=["m2"])}), out)
    mine = make_db(tmp_path / "mine.sqlite", {"a": dict(ok=True, models=["m1"]), "b": dict(ok=False, models=[])})
    pub(mine, out, owned=collected_here(mine))
    first = {p.name: p.read_bytes() for p in out.iterdir()}
    pub(mine, out, owned=collected_here(mine))
    assert {p.name: p.read_bytes() for p in out.iterdir()} == first


def test_reject_rows_keep_their_source(tmp_path):
    con = make_db(tmp_path / "x.sqlite", {"a": dict(ok=True, models=["m"])})
    con.execute("INSERT INTO vehicle_specs(source_id,model_key,source_url,page,spec_key,value_text,value_num,unit,confidence,file_id) "
                "VALUES(1,'a-m','https://a.lk/b.pdf',1,'airbags','99',99,'n','high',999)")
    run_qa(con)
    out = tmp_path / "datasets"
    pub(con, out, owned={"a"}, keep={"a"})
    assert [r["source_id"] for r in rows(out / "qa_rejects.csv")] == ["a"]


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
