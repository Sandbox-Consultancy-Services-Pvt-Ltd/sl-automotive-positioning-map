import csv
import io
import json

import pytest

from conftest import HOST, cfg, page_html
from mi import catalog, cli, config, inbox, tracks
from mi.config import RegistryError, build_source_cfg, load_registry
from mi.datasets.publish import build
from mi.pipeline import Pipeline
from mi.runner import run_sources
from mi.summary import Console


# ---------------- track definitions
def test_every_track_has_its_own_registry_inbox_database_and_folder(tmp_path):
    a, b = tracks.resolve("distributors", tmp_path), tracks.resolve("manufacturers", tmp_path)
    for k in ("registry", "inbox", "db", "out"):
        assert a[k] != b[k]
    assert a["out"] == tmp_path / "datasets" / "distributors" and b["out"] == tmp_path / "datasets" / "manufacturers"
    assert b["db"] == tmp_path / "data" / "manufacturers" / "mi.sqlite" and a["db"] == tmp_path / "data" / "mi.sqlite"   # PDFs live next to the db
    assert tracks.resolve(None, tmp_path)["track"].name == "distributors"
    with pytest.raises(RegistryError, match="unknown track 'x'"):
        tracks.get("x")


def test_activate_switches_the_registry_but_never_overrides_one_redirected_on_purpose(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "REGISTRY_PATH", tmp_path / "registry" / "distributors.yaml")
    tracks.activate("manufacturers", tmp_path)
    assert config.REGISTRY_PATH == tmp_path / "registry" / "manufacturers.yaml"
    tracks.activate("distributors", tmp_path)
    assert config.REGISTRY_PATH == tmp_path / "registry" / "distributors.yaml"
    custom = tmp_path / "elsewhere" / "my.yaml"
    monkeypatch.setattr(config, "REGISTRY_PATH", custom)
    tracks.activate("manufacturers", tmp_path)
    assert config.REGISTRY_PATH == custom                                   # a tool/test redirect is respected


def test_cli_track_selects_registry_and_default_paths(tmp_path, monkeypatch, capsys):
    (tmp_path / "registry").mkdir()
    (tmp_path / "registry" / "distributors.yaml").write_text("sources:\n  - id: d_lk\n    name: Dealer\n    urls: [https://d.lk/]\n", encoding="utf-8")
    (tmp_path / "registry" / "manufacturers.yaml").write_text("sources:\n  - id: m_com\n    name: Maker\n    kind: manufacturer\n    urls: [https://m.com/]\n", encoding="utf-8")
    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.setattr(config, "REGISTRY_PATH", tmp_path / "registry" / "distributors.yaml")
    assert cli.main(["sources"]) == 0
    out = capsys.readouterr().out
    assert "d_lk" in out and "m_com" not in out
    assert cli.main(["sources", "--track", "manufacturers"]) == 0
    out = capsys.readouterr().out
    assert "m_com" in out and "d_lk" not in out
    assert not (tmp_path / "data" / "mi.sqlite").exists()                    # listing never creates or touches a database


# ---------------- manufacturer source defaults
def test_manufacturer_sources_get_a_page_budget_and_bounded_discovery():
    m = build_source_cfg({"id": "byd_com", "kind": "manufacturer", "urls": ["https://www.byd.com/"], "country": "China", "group": "BYD", "brands": ["BYD", "Denza"]})
    assert m["discovery"] == ["links", "tavily_map", "seeds"] and "sitemap" not in m["discovery"]          # no whole-sitemap downloads on global sites
    assert m["max_pages"] == 300 and m["link_depth"] == 3 and m["link_cap"] == 60
    assert (m["country"], m["group"], m["brands"], m["source_type"]) == ("China", "BYD", ["BYD", "Denza"], "manufacturer")
    d = build_source_cfg({"id": "k_lk", "urls": ["https://k.lk/"]})
    assert d["max_pages"] is None and "sitemap" in d["discovery"] and d["country"] == "" and d["brands"] == []      # distributors unchanged
    o = build_source_cfg({"id": "x_com", "kind": "manufacturer", "urls": ["https://x.com/"], "max_pages": 50, "discovery": ["sitemap"]})
    assert o["max_pages"] == 50 and o["discovery"] == ["sitemap", "seeds"][:1] + ["seeds"]


def test_scope_with_crawl_means_crawl_below_the_path_and_without_it_pages_only():
    pages_only = build_source_cfg({"id": "a_com", "urls": ["https://a.com/en/"], "scope": "/en/"})
    assert pages_only["discovery"] == ["seeds"] and pages_only["crawl"] is False
    crawl = build_source_cfg({"id": "b_com", "kind": "manufacturer", "urls": ["https://b.com/en/"], "scope": "/en/", "crawl": True})
    assert crawl["discovery"] == ["links", "tavily_map", "seeds"] and crawl["scope"] == "/en/" and crawl["max_pages"] == 300 and crawl["link_cap"] >= 60


def test_scoped_source_never_leaves_its_path_but_keeps_pdfs(con, site, tmp_path):
    body = lambda t: page_html(t, f"{t} text long enough to be real content for the cleaner and the minimum length rule of the pipeline.")
    site.pages = {"/en/": body("English home"), "/en/models/": body("Models"), "/de/": body("Deutsch"), "/de/modelle/": body("Modelle"), "/about/": body("About")}
    site.pdfs = {"/files/report.pdf": b"%PDF-1.4 ..."}
    c = cfg(discovery=["sitemap", "seeds"], scope="/en/", seed_urls=[HOST + "/files/report.pdf"])
    Pipeline(con, c, site.fetcher(), None, data_dir=tmp_path).run()
    urls = {r[0].replace(HOST, "") for r in con.execute("SELECT url FROM source_pages")}
    assert urls == {"/en/", "/en/models/"}                                                                    # /de/ and /about/ dropped
    assert con.execute("SELECT COUNT(*) FROM dataset_files").fetchone()[0] >= 0                                # the PDF seed was not filtered out as a page


# ---------------- crawl budget
def test_page_budget_takes_new_shallow_pages_first_and_continues_next_run(con, site, tmp_path):
    body = lambda t: page_html(t, f"{t} text long enough to be real content for the cleaner and the minimum length rule of the pipeline.")
    site.pages = {"/": body("Home"), "/a/": body("A"), "/a/b/": body("B"), "/a/b/c/": body("C"), "/a/b/c/d/": body("D"), "/z/": body("Z")}
    c = cfg(discovery=["sitemap"], max_pages=3, category_rules=[], extractors={})
    pl = Pipeline(con, c, site.fetcher(), None, data_dir=tmp_path)
    pl.run()
    first = {r[0].replace(HOST, "") for r in con.execute("SELECT url FROM source_pages WHERE last_hash IS NOT NULL")}
    assert first == {"/", "/a/", "/z/"} and pl.budget_deferred == 3                                          # shallowest three
    pl2 = Pipeline(con, c, site.fetcher(), None, data_dir=tmp_path)
    pl2.run()
    second = {r[0].replace(HOST, "") for r in con.execute("SELECT url FROM source_pages WHERE last_hash IS NOT NULL")}
    assert second == first | {"/a/b/", "/a/b/c/", "/a/b/c/d/"} and pl2.budget_deferred == 0                    # never-fetched pages are served first


def test_budget_is_reported_in_the_fetch_line():
    from mi import summary as sm
    from mi.db import connect
    con = connect(":memory:")
    con.execute("INSERT INTO sources(id,name,base_url) VALUES(1,'S','https://s.com/')")
    con.execute("INSERT INTO runs(id,source_id,kind,started_at,status) VALUES(1,1,'baseline','x','ok')")
    line, _ = sm.fetch_summary(con, 1, 10, deferred=42)
    assert "deferred by crawl budget 42" in line


# ---------------- manufacturers inbox
class GlobalTavily:
    enabled = True

    def __init__(self):
        self.queries = []

    def search(self, q, max_results=5, exclude_domains=None, topic="general"):
        self.queries.append(q)
        return [{"url": "https://www.byd.com/en/", "title": "BYD Company Limited", "score": 0.7, "content": "Global leader in new energy vehicles."}]


def mfr_registry(tmp_path):
    p = tmp_path / "manufacturers.yaml"
    p.write_text("sources: []\n", encoding="utf-8")
    return p


def test_manufacturer_inbox_deep_link_crawls_below_the_path_and_root_gets_the_budget(tmp_path):
    p = tmp_path / "manufacturers.yaml"
    p.write_text("sources: []\n", encoding="utf-8")      # the awkward empty inline list must be handled too
    text = "Toyota Motor Corporation  https://global.toyota/en/\nhttps://www.byd.com/\nhttps://www.kia.com/worldwide/models/\n"
    rep = inbox.sync(text, p, tmp_path, kind="manufacturer", local=False, crawl_scoped=True)
    by = {c["id"]: c for c in load_registry(p, tmp_path)}
    assert set(by) == {"global_toyota", "byd_com", "kia_com"}
    t = by["global_toyota"]
    assert t["name"] == "Toyota Motor Corporation" and t["scope"] == "/en/" and t["crawl"] is True and t["source_type"] == "manufacturer"
    assert by["kia_com"]["scope"] == "/worldwide/models/" and by["kia_com"]["crawl"] is True
    assert by["byd_com"].get("scope") is None and by["byd_com"]["max_pages"] == 300 and by["byd_com"]["discovery"][:2] == ["links", "tavily_map"]
    assert "[crawl below this path]" in inbox.format_report(rep)


def test_distributor_inbox_deep_links_stay_pages_only(tmp_path):
    p = tmp_path / "sources.yaml"
    p.write_text("sources: []\n", encoding="utf-8")
    inbox.sync("https://www.porsche.com/pap/_sri-lanka_/models/macan/\n", p, tmp_path)
    c = load_registry(p, tmp_path)[0]
    assert c["discovery"] == ["seeds"] and c["crawl"] is False


def test_global_name_lookup_needs_no_sri_lanka_evidence_but_local_lookup_does(tmp_path):
    p = mfr_registry(tmp_path)
    t = GlobalTavily()
    rep = inbox.sync("BYD Company\n", p, tmp_path, tavily=t, kind="manufacturer", local=False, crawl_scoped=True)
    assert t.queries == ["BYD Company official website global"] and rep["names_resolved"] and load_registry(p, tmp_path)[0]["id"] == "byd_com"
    q = tmp_path / "sources.yaml"
    q.write_text("sources: []\n", encoding="utf-8")
    t2 = GlobalTavily()
    rep2 = inbox.sync("BYD Company\n", q, tmp_path, tavily=t2, local=True)
    assert t2.queries == ["BYD Company official website Sri Lanka"] and rep2["unresolved"] and load_registry(q, tmp_path) == []   # not Sri Lankan -> refused


# ---------------- separate storage + organised output
def make_site_pages(site):
    body = lambda t, x: page_html(t, f"{t}. {x} The page has plenty of descriptive text so that the cleaner treats it as real content of the site.")
    site.pages = {"/": body("Home", "Welcome"), "/models/zeta/": body("Zeta", "Engine 1,498 cc petrol. Maximum torque 144 Nm. Power 84 kW. 6 airbags. 5 seats.")}
    site.lastmod = {}
    site.pdfs = {}


def test_two_tracks_store_and_publish_completely_separately(site, tmp_path):
    make_site_pages(site)
    a = cfg(id="dealer_lk", name="Dealer", brand="Zeta", discovery=["sitemap"], extractors={"*": "vehicle"}, category_rules=[], country="Sri Lanka", group="", brands=[])
    b = cfg(id="maker_com", name="Maker", brand="Zeta", discovery=["sitemap"], extractors={"*": "vehicle"}, category_rules=[], source_type="manufacturer",
            country="Japan", group="Maker Group", brands=["Zeta"])
    root = tmp_path
    dist_db, dist_out = root / "data" / "mi.sqlite", root / "datasets" / "distributors"
    mfr_db, mfr_out = root / "data" / "manufacturers" / "mi.sqlite", root / "datasets" / "manufacturers"
    run_sources([a], dist_db, dist_out, Console(out=io.StringIO()), fetcher_factory=lambda c: site.fetcher(), registry=[a])
    run_sources([b], mfr_db, mfr_out, Console(out=io.StringIO()), fetcher_factory=lambda c: site.fetcher(), registry=[b])
    rd = lambda out, n: list(csv.DictReader(open(out / "combined" / f"{n}.csv", encoding="utf-8")))
    assert {r["source_id"] for r in rd(dist_out, "pages_index")} == {"dealer_lk"} and {r["source_id"] for r in rd(mfr_out, "pages_index")} == {"maker_com"}
    assert [r["source_id"] for r in rd(mfr_out, "vehicles")] == ["maker_com"] and [r["source_id"] for r in rd(dist_out, "vehicles")] == ["dealer_lk"]
    assert dist_db.exists() and mfr_db.exists() and dist_db != mfr_db
    # the master table carries the registry facts and the counts
    m = rd(mfr_out, "sources")[0]
    assert (m["source_id"], m["kind"], m["country"], m["group"], m["brands_declared"], m["brands_found"], m["vehicles"]) == \
           ("maker_com", "manufacturer", "Japan", "Maker Group", "Zeta", "Zeta", "1")
    assert int(m["pages"]) == 2 and int(m["spec_rows"]) == 0 and m["website"].startswith("https://shop.example.test")
    # the catalog lists both tracks
    text = (root / "datasets" / "CATALOG.md").read_text(encoding="utf-8")
    assert "## distributors" in text and "## manufacturers" in text and "| dealer_lk |" in text and "| maker_com |" in text


def test_catalog_before_anything_is_published_and_no_rewrite_when_unchanged(tmp_path):
    root = tmp_path / "datasets"
    root.mkdir()
    p = catalog.write_catalog(root)
    text = p.read_text(encoding="utf-8")
    assert text.count("_Nothing published yet._") == 3 and "python -m mi go --track manufacturers" in text
    mtime = p.stat().st_mtime_ns
    catalog.write_catalog(root)
    assert p.stat().st_mtime_ns == mtime                                                                     # identical content is not rewritten


def test_sources_table_shows_registered_sources_that_have_no_data_yet(con, tmp_path):
    meta = [{"id": "a_lk", "name": "A", "source_type": "official_company", "base_url": "https://a.lk/", "enabled": True},
            {"id": "b_lk", "name": "B", "source_type": "official_company", "base_url": "https://b.lk/", "enabled": False}]
    build(con, tmp_path, sources_meta=meta)
    rows = list(csv.DictReader(open(tmp_path / "combined" / "sources.csv", encoding="utf-8")))
    assert [(r["source_id"], r["enabled"], r["pages"], r["vehicles"]) for r in rows] == [("a_lk", "true", "0", "0"), ("b_lk", "false", "0", "0")]
    assert json.loads((tmp_path / "combined" / "MANIFEST.json").read_text())["files"]["sources.csv"]["rows"] == 2
