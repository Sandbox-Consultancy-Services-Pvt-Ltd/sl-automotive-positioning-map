import io
from datetime import datetime, timezone

import httpx

from conftest import HOST, cfg, make_pdf, page_html
from mi.config import build_source_cfg
from mi.discover import links
from mi.pipeline import Pipeline
from mi.runner import run_sources
from mi.summary import Console
from mi.tavily import Tavily


def nav_page(title, hrefs):
    anchors = "".join(f'<a href="{h}">{h}</a> ' for h in hrefs)
    return (f"<html><head><title>{title}</title></head><body><header><nav>{anchors}</nav></header><main><h1>{title}</h1>"
            f"<p>{title} page with enough text to count as real content for the cleaner and the minimum length rule.</p>"
            f"<p>More descriptive text about {title} so that the page is clearly above the thin-page threshold of the pipeline.</p></main></body></html>")


def linked_site(site):
    site.pages = {
        "/": nav_page("Home", ["/models/", "/about/", "/files/brochure.pdf", "https://other.example.test/x", "/logo.png", "mailto:a@b.lk", "#top"]),
        "/models/": nav_page("Models", ["/models/zeta/", "/models/eta/"]),
        "/models/zeta/": nav_page("Zeta", ["/models/zeta/specs/"]),
        "/models/eta/": nav_page("Eta", []),
        "/models/zeta/specs/": nav_page("Zeta specs", []),
        "/about/": nav_page("About", []),
    }
    site.pdfs = {"/files/brochure.pdf": make_pdf("brochure")}
    site.lastmod = {}
    return site


def test_links_finds_pages_that_no_sitemap_lists(site):
    linked_site(site)
    errs = []
    got = links(site.fetcher(), HOST + "/", errs, ["shop.example.test"], depth=3, cap=30)
    urls = {d.url: d.kind for d in got}
    assert urls[HOST + "/models/zeta/"] is None and urls[HOST + "/models/zeta/specs/"] is None          # reached through 3 levels
    assert urls[HOST + "/files/brochure.pdf"] == "pdf"
    assert not any("other.example.test" in u or u.endswith(".png") or u.startswith("mailto") for u in urls)   # off-site, images, mailto skipped
    assert errs == [] and all(d.via == "links" for d in got)


def test_links_respects_depth_and_cap(site):
    linked_site(site)
    shallow = {d.url for d in links(site.fetcher(), HOST + "/", [], ["shop.example.test"], depth=1)}
    assert HOST + "/models/" in shallow and HOST + "/models/zeta/" not in shallow                        # depth 1 = only the home page's links
    site.hits.clear()
    links(site.fetcher(), HOST + "/", [], ["shop.example.test"], depth=3, cap=2)
    assert len(site.hits) == 2                                                                           # never fetches more than `cap` pages


def test_links_reports_an_unreachable_home_page(site):
    site.pages = {}
    errs = []
    assert links(site.fetcher(), HOST + "/", errs, ["shop.example.test"]) == []
    assert errs and errs[0].startswith("links ")


def test_pipeline_collects_linked_pages_and_pdfs_with_no_sitemap_at_all(con, site, tmp_path):
    linked_site(site)
    stats = Pipeline(con, cfg(discovery=["links"], link_depth=3, link_cap=30), site.fetcher(), None, data_dir=tmp_path).run()
    n_pages = con.execute("SELECT COUNT(*) FROM source_pages WHERE status='active'").fetchone()[0]
    assert n_pages == 5 and con.execute("SELECT COUNT(*) FROM dataset_files").fetchone()[0] == 1          # 5 html pages + the brochure PDF
    assert stats["new"] == 5


def test_limit_caps_pages_and_files_for_a_small_test_run(con, site, tmp_path):
    linked_site(site)
    Pipeline(con, cfg(discovery=["links"], link_depth=3, limit=2), site.fetcher(), None, data_dir=tmp_path).run()
    assert con.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 2


def test_auto_mode_defaults_discover_as_much_as_possible_but_profiled_and_scoped_sources_are_unchanged(tmp_path):
    auto = build_source_cfg({"id": "a_lk", "urls": ["https://a.lk/"]})
    assert auto["discovery"] == ["sitemap", "wp_rest", "rss", "links", "tavily_map", "seeds"] and auto["link_depth"] == 2 and auto["limit"] is None
    (tmp_path / "p.yaml").write_text("discovery: [sitemap, wp_rest, rss]\n", encoding="utf-8")
    prof = build_source_cfg({"id": "b_lk", "urls": ["https://b.lk/"], "profile": "p"}, tmp_path)
    assert prof["discovery"] == ["sitemap", "wp_rest", "rss"]                                             # hand-tuned profile wins (Toyota)
    scoped = build_source_cfg({"id": "c_lk", "urls": ["https://c.lk/p/x"], "scope": "/p/"})
    assert scoped["discovery"] == ["seeds"]


# ---------------- Tavily credit guard
def tav(con, **kw):
    hits = []

    def handler(req):
        hits.append(req)
        return httpx.Response(200, json={"results": ["https://a.lk/x"], "usage": {"credits": 1}})
    return Tavily(con, api_key="k", transport=httpx.MockTransport(handler), **kw), hits


def test_tavily_stops_at_the_monthly_cap_and_says_so(con):
    t, hits = tav(con, monthly_cap=10)
    first_of_month = datetime.now(timezone.utc).strftime("%Y-%m-01T00:00:01Z")
    con.execute("INSERT INTO api_calls(provider,endpoint,n_urls,credits,ok,detail,ts) VALUES('tavily','map',1,10,1,'x',?)", (first_of_month,))
    assert t.map("https://a.lk/") == [] and hits == [] and t.skipped == 1                                  # no HTTP call was made
    assert con.execute("SELECT detail FROM api_calls WHERE ok=0").fetchone()[0].startswith("skipped: monthly")


def test_last_months_credits_do_not_count_and_calls_work_below_the_cap(con):
    t, hits = tav(con, monthly_cap=10)
    con.execute("INSERT INTO api_calls(provider,endpoint,n_urls,credits,ok,detail,ts) VALUES('tavily','map',1,500,1,'x','2020-01-05T00:00:00Z')")
    assert t.month_spent() == 0 and t.map("https://a.lk/") == ["https://a.lk/x"] and len(hits) == 1
    assert t.month_spent() == 1 and t.skipped == 0


def test_run_warns_when_the_cap_blocked_tavily(site, tmp_path):
    linked_site(site)
    buf = io.StringIO()
    c = cfg(id="fake", discovery=["links", "tavily_map"], link_depth=1)

    def factory(con):
        t, _ = tav(con, monthly_cap=0)                  # cap already reached
        return t
    run_sources([c], tmp_path / "db.sqlite", tmp_path / "datasets", Console(out=buf), fetcher_factory=lambda x: site.fetcher(), tavily_factory=factory)
    assert "Tavily was skipped 1 time(s): the monthly credit cap" in buf.getvalue()
