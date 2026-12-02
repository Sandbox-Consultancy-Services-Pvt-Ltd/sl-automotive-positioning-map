"""A long run must not keep finished companies hostage until the last one is done: each company is cleaned and SAVED as soon as it finishes."""
import csv
import io

import pytest

from conftest import cfg
from mi.runner import run_sources
from mi.summary import Console


def two_sources():
    a = cfg(id="first_lk", name="First", discovery=["sitemap"], brand="Zeta", extractors={"*": "vehicle"}, category_rules=[])
    b = cfg(id="second_lk", name="Second", discovery=["sitemap"], brand="Zeta", extractors={"*": "vehicle"}, category_rules=[])
    return a, b


def run(tmp_path, site, cfgs, factory=None, buf=None):
    buf = buf if buf is not None else io.StringIO()
    res = run_sources(cfgs, tmp_path / "db.sqlite", tmp_path / "datasets", Console(out=buf), registry=cfgs,
                      fetcher_factory=factory or (lambda c: site.fetcher()), force=True)   # these tests are about re-checking, not skipping
    return res, buf.getvalue()


def shard(tmp_path, sid, name="pages_index"):
    return tmp_path / "datasets" / "sources" / sid / f"{name}.csv"


def test_every_company_prints_all_six_stages_before_the_next_company_starts(site, tmp_path):
    a, b = two_sources()
    _, out = run(tmp_path, site, [a, b])
    i1, i2 = out.index("first_lk  First"), out.index("second_lk  Second")
    first_part = out[i1:i2]
    for tag in ("[1/6] DISCOVER", "[2/6] FETCH", "[3/6] EXTRACT", "[4/6] DEDUPE", "[5/6] CLEAN/QA", "[6/6] PUBLISH"):
        assert tag in first_part, f"{tag} is missing for the first company before the second one starts"
    assert "sources/first_lk/  saved:" in first_part and "sources/second_lk/  saved:" in out[i2:]
    assert out.index("all sources") > i2                                         # the combined view is built once, at the very end
    assert "combined view (generated, not committed)" in out


def test_a_finished_company_is_already_on_disk_when_the_next_one_starts(site, tmp_path):
    a, b = two_sources()
    seen = {}

    def factory(c):
        if c["id"] == "second_lk":
            seen["first_saved_before_second_started"] = shard(tmp_path, "first_lk").exists() and shard(tmp_path, "first_lk", "vehicles").exists()
            seen["second_not_yet"] = not shard(tmp_path, "second_lk").exists()
        return site.fetcher()
    run(tmp_path, site, [a, b], factory)
    assert seen == {"first_saved_before_second_started": True, "second_not_yet": True}


def test_ctrl_c_keeps_finished_companies_and_still_builds_the_combined_view(site, tmp_path):
    a, b = two_sources()

    def factory(c):
        f = site.fetcher()
        if c["id"] == "second_lk":
            def boom(url, *args, **kw):
                raise KeyboardInterrupt
            f.get = boom                                                         # the user presses Ctrl+C while the second company is being read
        return f
    buf = io.StringIO()
    with pytest.raises(KeyboardInterrupt):
        run(tmp_path, site, [a, b], factory, buf)
    assert shard(tmp_path, "first_lk").exists() and not shard(tmp_path, "second_lk").exists()      # first is saved, interrupted second is not
    combined = list(csv.DictReader(open(tmp_path / "datasets" / "combined" / "pages_index.csv", encoding="utf-8")))
    assert {r["source_id"] for r in combined} == {"first_lk"}                    # the combined view was rebuilt from what is saved
    import sqlite3
    status = {r[0]: r[1] for r in sqlite3.connect(tmp_path / "db.sqlite").execute("SELECT s.name, r.status FROM runs r JOIN sources s ON s.id=r.source_id")}
    assert status == {"First": "ok", "Second": "interrupted"}


def test_a_company_that_failed_is_not_published(site, tmp_path):
    a, b = two_sources()

    def factory(c):
        if c["id"] == "first_lk":
            raise RuntimeError("boom")
        return site.fetcher()
    res, out = run(tmp_path, site, [a, b], factory)
    assert res["ok"] is False and not shard(tmp_path, "first_lk").exists() and shard(tmp_path, "second_lk").exists()
    assert "first_lk could not start" in out and out.count("[6/6] PUBLISH") == 1


def test_rerunning_saves_nothing_new_and_says_so_per_company(site, tmp_path):
    a, b = two_sources()
    run(tmp_path, site, [a, b])
    _, out = run(tmp_path, site, [a, b])
    assert out.count("no changes (git diff will be empty)") == 2 and "datasets/ is unchanged" in out
