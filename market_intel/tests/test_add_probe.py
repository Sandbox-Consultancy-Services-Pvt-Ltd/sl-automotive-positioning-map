import httpx
import pytest

from conftest import HOST, cfg, make_pdf, page_html
from mi import registry
from mi.config import RegistryError, build_source_cfg, load_registry
from mi.discover import seeds
from mi.pipeline import Pipeline
from mi.probe import format_probe, probe

BASE = "# keep me\nsources:\n  - id: acme_lk\n    name: Acme\n    urls: [https://acme.lk/]\n"


@pytest.fixture
def reg(tmp_path):
    p = tmp_path / "sources.yaml"
    p.write_text(BASE, encoding="utf-8")
    return p, tmp_path


def ids(p, prof):
    return [c["id"] for c in load_registry(p, prof)]


# ---------------- registry editing
def test_add_source_appends_text_validates_and_keeps_comments(reg):
    p, prof = reg
    sid = registry.add_source("https://www.tata.lk/", name="Tata Motors Lanka", kind="distributor", path=p, profile_dir=prof)
    assert sid == "tata_lk" and ids(p, prof) == ["acme_lk", "tata_lk"]
    new = load_registry(p, prof)[1]
    assert new["name"] == "Tata Motors Lanka" and new["source_type"] == "distributor" and new["allowed_domains"] == ["tata.lk"]
    assert "# keep me" in p.read_text(encoding="utf-8")
    with pytest.raises(RegistryError, match="already in source 'acme_lk'"):
        registry.add_source("https://acme.lk", path=p, profile_dir=prof)           # same site, normalised
    assert registry.id_from_url("https://acme.lk/", {"acme_lk"}) == "acme_lk_2"


def test_add_with_colliding_default_name_gets_host_as_name_not_a_corrupt_registry(reg):
    p, prof = reg
    registry.add_source("https://acme.com/", path=p, profile_dir=prof)            # default name "Acme" is already taken by acme_lk
    names = [c["name"] for c in load_registry(p, prof)]
    assert names == ["Acme", "acme.com"]
    with pytest.raises(RegistryError, match="same name"):
        registry.add_source("https://acme.net/", name="Acme", path=p, profile_dir=prof)   # explicit clash is refused and rolled back
    assert len(load_registry(p, prof)) == 2


def test_bad_add_leaves_file_untouched(reg):
    p, prof = reg
    before = p.read_text(encoding="utf-8")
    with pytest.raises(RegistryError, match="private"):
        registry.add_source("http://192.168.0.9/", path=p, profile_dir=prof)
    assert p.read_text(encoding="utf-8") == before


def test_add_extra_url_new_block_inline_and_dedupe(reg):
    p, prof = reg
    assert registry.add_extra_url("acme_lk", "https://cdn.acme.lk/a.pdf", p, prof) is True
    assert registry.add_extra_url("acme_lk", "https://cdn.acme.lk/b.pdf", p, prof) is True      # appended to existing block
    assert registry.add_extra_url("acme_lk", "https://cdn.acme.lk/a.pdf?utm_source=x", p, prof) is False   # duplicate after normalising
    c = load_registry(p, prof)[0]
    assert c["extra_urls"] == ["https://cdn.acme.lk/a.pdf", "https://cdn.acme.lk/b.pdf"] and "cdn.acme.lk" in c["allowed_domains"]
    p.write_text(BASE.replace("urls: [https://acme.lk/]", "urls: [https://acme.lk/]\n    extra_urls: [https://acme.lk/x]"), encoding="utf-8")
    assert registry.add_extra_url("acme_lk", "https://acme.lk/y", p, prof)                       # inline list converted
    assert load_registry(p, prof)[0]["extra_urls"] == ["https://acme.lk/x", "https://acme.lk/y"]
    with pytest.raises(RegistryError, match="unknown source"):
        registry.add_extra_url("ghost", "https://acme.lk/z", p, prof)


def test_candidates_drop_social_and_used_car_sites_and_rank_official_first():
    res = [{"url": "https://www.facebook.com/tata", "title": "fb", "score": 0.99},
           {"url": "https://riyasewana.com/x", "title": "used", "score": 0.9},
           {"url": "https://www.tatamotors.lk/about", "title": "Tata Motors Lanka", "score": 0.5},
           {"url": "https://www.tatamotors.lk/cars", "title": "Cars", "score": 0.6},
           {"url": "https://randomblog.com/tata", "title": "blog", "score": 0.7}]
    c = registry.candidates_from_search(res, "Tata Motors Lanka")
    assert [x["host"] for x in c] == ["tatamotors.lk", "randomblog.com"] and c[0]["url"] == "https://www.tatamotors.lk/"


# ---------------- seeds discovery: a site with NO sitemap still works
def test_seeds_helper_marks_pdfs():
    d = seeds(["https://a.lk/x?utm_source=1", "https://a.lk/b.pdf"])
    assert [(x.url, x.kind, x.via) for x in d] == [("https://a.lk/x", None, "seeds"), ("https://a.lk/b.pdf", "pdf", "seeds")]


def test_profile_less_site_seeds_start_urls_but_profiled_site_does_not(tmp_path):
    a = build_source_cfg({"id": "a_lk", "urls": ["https://a.lk/", "https://a.lk/p"], "extra_urls": ["https://a.lk/f.pdf"]})
    assert a["seed_urls"] == ["https://a.lk/f.pdf", "https://a.lk/", "https://a.lk/p"] and a["discovery"][-1] == "seeds"
    (tmp_path / "t.yaml").write_text("min_delay: 2\n", encoding="utf-8")
    b = build_source_cfg({"id": "b_lk", "urls": ["https://b.lk/"], "profile": "t"}, tmp_path)
    assert b["seed_urls"] == [] and "seeds" not in b["discovery"]                                # legacy behaviour untouched


def test_pipeline_collects_seeded_page_and_pdf_without_any_sitemap(con, site, tmp_path):
    site.pages = {"/only/": page_html("Only Page", "No sitemap lists this page but it is long enough to count as content for the cleaner.")}
    site.lastmod = {}
    site.pdfs = {"/docs/spec.pdf": make_pdf("Seeded brochure text")}
    c = cfg(discovery=["seeds"], seed_urls=[HOST + "/only/", HOST + "/docs/spec.pdf"])
    stats = Pipeline(con, c, site.fetcher(), None, data_dir=tmp_path).run()
    assert con.execute("SELECT COUNT(*) FROM source_pages WHERE status='active'").fetchone()[0] == 1
    assert con.execute("SELECT COUNT(*) FROM dataset_files WHERE is_current=1").fetchone()[0] == 1
    assert stats.get("new") == 1 and stats.get("new_file") == 1


# ---------------- probe
def test_probe_reports_counts_without_fetching_site_pages(site):
    c = cfg(seed_urls=[HOST + "/extra/"], discovery=["sitemap", "seeds"], id="fake", min_chars=50)
    r = probe(c, site.fetcher())
    assert r["sitemap_urls"] == 4 and r["seed_urls"] == 1 and r["unique_urls"] == 5 and r["wp_rest"] is False
    assert site.hits == ["/"]                                   # only the home page was downloaded, none of the site's other pages
    assert "PROBE fake" in format_probe(r) and "no problems detected" in format_probe(r)


def test_probe_warns_on_js_only_home(site):
    site.pages = {"/": "<html><head><title>App</title></head><body><main><h1>App</h1></main></body></html>"}
    r = probe(cfg(id="fake"), site.fetcher())
    assert any("JavaScript" in w for w in r["warnings"])


def test_probe_warns_when_nothing_discoverable_and_home_unreachable(site):
    site.pages = {}
    r = probe(cfg(id="fake"), site.fetcher())
    txt = " ".join(r["warnings"])
    assert "no sitemap" in txt and "not fetchable" in txt


# ---------------- name -> candidates -> confirm (CLI, fake Tavily)
def run_cli(monkeypatch, tmp_path, args, results, tty=False):
    from mi import cli, config
    reg = tmp_path / "sources.yaml"
    reg.write_text(BASE, encoding="utf-8")
    monkeypatch.setattr(config, "REGISTRY_PATH", reg)
    monkeypatch.setattr(registry, "REGISTRY_PATH", reg)
    monkeypatch.setattr(config, "PROFILE_DIR", tmp_path)
    monkeypatch.setenv("TAVILY_API_KEY", "k")
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(200, json={"results": results, "usage": {"credits": 1}})

    orig = cli.Tavily
    monkeypatch.setattr(cli, "Tavily", lambda con: orig(con, transport=httpx.MockTransport(handler), api_key="k"))
    monkeypatch.setattr("sys.stdin.isatty", lambda: tty, raising=False)
    rc = cli.main(args + ["--db", str(tmp_path / "t.sqlite")])
    return rc, reg, calls


RES = [{"url": "https://www.tatamotors.lk/", "title": "Tata Motors Lanka", "score": 0.6}, {"url": "https://www.facebook.com/t", "title": "fb", "score": 0.9}]


def test_add_by_name_requires_confirmation(monkeypatch, tmp_path, capsys):
    rc, reg, calls = run_cli(monkeypatch, tmp_path, ["add", "Tata Motors Lanka"], RES)
    out = capsys.readouterr().out
    assert rc == 3 and "tatamotors.lk" in out and "facebook" not in out and "--yes N" in out
    assert "tata" not in reg.read_text(encoding="utf-8") and len(calls) == 1          # nothing saved, one search


def test_add_by_name_with_yes_saves_and_logs_credits(monkeypatch, tmp_path):
    rc, reg, _ = run_cli(monkeypatch, tmp_path, ["add", "Tata Motors Lanka", "--yes", "1", "--kind", "distributor"], RES)
    assert rc == 0 and "tatamotors_lk" in reg.read_text(encoding="utf-8")
    import sqlite3
    row = sqlite3.connect(tmp_path / "t.sqlite").execute("SELECT endpoint,credits FROM api_calls").fetchone()
    assert tuple(row) == ("search", 1)


def test_add_by_name_without_api_key_explains_alternative(monkeypatch, tmp_path, capsys):
    from mi import cli
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.setattr(cli, "Tavily", lambda con: type("T", (), {"enabled": False})())
    monkeypatch.setattr("mi.config.REGISTRY_PATH", tmp_path / "x.yaml")
    assert cli.main(["add", "Some Company", "--db", str(tmp_path / "t.sqlite")]) == 2
    assert "TAVILY_API_KEY" in capsys.readouterr().err
