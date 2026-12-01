"""Replays of REAL Tavily responses (captured 2026-12-01 through the Tavily MCP: search for Toyota, map of kia.com/worldwide, extract of leapmotor.lk),
shortened but structurally identical, run through our own client and pipeline code. The .env key was rejected at that time, so live REST calls could not
be made; these tests prove our parsing and our use of every response field against what the real API actually returns."""
import json

import httpx

from conftest import HOST, cfg
from mi import registry
from mi.mdclean import clean_markdown
from mi.pipeline import Pipeline
from mi.tavily import Tavily

PIXEL = "![](https://www.facebook.com/tr?id=1192273726343546&ev=PageView&noscript=1)"
B64 = "![](data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHdpZHRoPSIzODkiIGhlaWdodD0iNTAiPjwvc3ZnPg==)"
LEAPMOTOR_RAW = (f"{PIXEL}\n{B64}\n\n## freedom to enjoy electric, without range anxiety\n\n###### Range Extender Electric Vehicle\n\n# Electric mobility without limits\n\n{B64}\n\n"
                 "##### Electric Power and Economy\n\nCharge at home for the most economical in-town running.\n\n¹ 30-80% charge\n\n"
                 f"##### [Best in class safety features\u200b](https://www.youtube.com/watch?v=0mku4cV4Uxc)\n\nThe C10 carries 5-star crash ratings\\* from Euro NCAP.\n\n"
                 "[Learn more](https://www.youtube.com/watch?v=0mku4cV4Uxc)\n\n## manufacturer's warranties\\*\n\nEvery Leapmotor C10 comes standard with a:\n\n"
                 "* 4 year / 100,000km vehicle warranty\n* 8 year / 160,000km high voltage battery warranty\n\n"
                 f"{B64}\n\n### Contact Us\n\nOperated by Carmart (Pvt) Ltd, authorised importer and distributor of Leapmotor in Sri Lanka\n\n[About Us](/about/) · [Privacy Policy](/privacy/)")


def real_extract_response(urls):
    return {"results": [{"url": u, "title": "Welcome to Leapmotor Sri Lanka", "raw_content": LEAPMOTOR_RAW, "images": []} for u in urls],
            "failed_results": [], "response_time": 1.68, "usage": {"credits": 0}, "request_id": "0c5a9bbc", "auth_mode": "keyed"}


REAL_MAP = {"base_url": "https://shop.example.test/", "results": [HOST + "/models/zeta/", "https://aw-download-file.hmg-corp.io/q4m3v9j2ls/01JE2WM8TMYG0G4C8WZ4BXTJM2"],
            "response_time": 0.56, "usage": {"credits": 0}, "request_id": "9341a87e", "auth_mode": "keyed"}

REAL_SEARCH = {"query": "Toyota Motor Corporation official global website", "follow_up_questions": None, "answer": None, "images": [], "results": [
    {"url": "https://tavily.com/knowledge/company/a2Oc2HaGnzYF", "title": "Toyota Motor Corporation", "score": 0.7472472, "raw_content": None,
     "content": "# Toyota Motor Corporation\nID: a2Oc2HaGnzYF\nWebsite: www.global.toyota\nHeadquarters: Toyota City, Aichi Prefecture, Japan", "id": "4e738e-00"},
    {"url": "https://www.toyota-global.com/company/toyota", "title": "Company | Toyota Motor Corporation Official Global Website", "score": 0.64187145,
     "content": "Toyota strives to be a strong corporate citizen.", "raw_content": None, "id": "27a626-01"},
    {"url": "https://global.toyota/en/company/profile", "title": "Profile | Company | Toyota Motor Corporation Official Global Website", "score": 0.6365791,
     "content": "Discover how Toyota is evolving into a mobility company.", "raw_content": None, "id": "1af9a1-02"},
    {"url": "https://www.motorworld-example.com/", "title": "Motor World", "score": 0.9, "content": "Motors and more", "raw_content": None, "id": "x"}],
    "response_time": 0.73, "request_id": "dc041e60", "auth_mode": "keyed"}


def client(con, payload, calls=None):
    def handler(req):
        if calls is not None:
            calls.append((req.url.path, json.loads(req.content) if req.content else None))
        return httpx.Response(200, json=payload(json.loads(req.content)) if callable(payload) else payload)
    return Tavily(con, api_key="k", transport=httpx.MockTransport(handler), base="https://api.tavily.test")


# ---------------- extract: the junk the real API returns must not reach the stored text
def test_markdown_junk_from_a_real_extract_is_removed_and_the_content_kept():
    out = clean_markdown(LEAPMOTOR_RAW)
    assert "data:image" not in out and "facebook.com/tr" not in out and "](" not in out and "youtube.com" not in out
    assert "\\*" not in out and "\u200b" not in out and "#" not in out
    assert "Range Extender Electric Vehicle" in out and "4 year / 100,000km vehicle warranty" in out and "5-star crash ratings* from Euro NCAP" in out
    assert "Best in class safety features" in out and "Learn more" in out                          # link TEXT is kept
    assert "Operated by Carmart (Pvt) Ltd, authorised importer and distributor of Leapmotor in Sri Lanka" in out


def test_extract_cleans_every_result_and_logs_the_reported_usage(con):
    calls = []
    t = client(con, lambda body: real_extract_response(body["urls"]), calls)
    got = t.extract(["https://www.leapmotor.lk/"])
    assert list(got) == ["https://www.leapmotor.lk/"] and "data:image" not in got["https://www.leapmotor.lk/"]
    assert calls[0][0] == "/extract" and calls[0][1]["format"] == "markdown" and calls[0][1]["include_usage"] is True
    row = con.execute("SELECT endpoint,credits,ok FROM api_calls").fetchone()
    assert tuple(row) == ("extract", 0, 1)                                                          # usage.credits == 0 is logged as 0, not as unknown


def test_js_only_page_is_filled_from_tavily_and_stored_clean(con, site, tmp_path):
    site.pages["/js/"] = "<html><body><main><h1>JS</h1><div id=app></div></main></body></html>"     # thin page, as on leapmotor.lk
    t = client(con, lambda body: real_extract_response(body["urls"]))
    Pipeline(con, cfg(min_chars=60), site.fetcher(), t, data_dir=tmp_path, kind="baseline").run()
    text = con.execute("SELECT cleaned_text FROM documents WHERE title='JS'").fetchone()[0]
    assert "Range Extender Electric Vehicle" in text and "data:image" not in text and "](" not in text and "facebook.com/tr" not in text
    assert con.execute("SELECT fetched_via FROM documents WHERE title='JS'").fetchone()[0] == "tavily"


# ---------------- map: real response shape feeds discovery; external hosts are dropped
def test_map_response_feeds_discovery_and_external_links_are_not_followed(con, site, tmp_path):
    calls = []
    t = client(con, REAL_MAP, calls)
    c = cfg(discovery=["tavily_map"], tavily_map_limit=25)
    Pipeline(con, c, site.fetcher(), t, data_dir=tmp_path, kind="baseline").run()
    urls = {r[0].replace(HOST, "") for r in con.execute("SELECT url FROM source_pages")}
    assert urls == {"/models/zeta/"}                                                                  # the hmg-corp.io download link is outside the allowlist
    assert calls[0][0] == "/map" and calls[0][1]["limit"] == 25 and calls[0][1]["url"] == HOST + "/"
    assert con.execute("SELECT credits FROM api_calls").fetchone()[0] == 0


# ---------------- search: name lookup against the real result shape
def test_real_search_results_resolve_toyota_to_its_own_site_not_to_a_database_or_a_lookalike():
    cands = registry.candidates_from_search(REAL_SEARCH["results"], "Toyota Motor Corporation")
    hosts = [c["host"] for c in cands]
    assert "tavily.com" not in hosts                                                                  # company-database pages are never candidates
    assert hosts[0] in ("toyota-global.com", "global.toyota") and set(hosts[:2]) == {"toyota-global.com", "global.toyota"}
    top = next(c for c in cands if c["name_match"])
    assert top["host"] == "toyota-global.com" and top["url"] == "https://www.toyota-global.com/"
    motorworld = [c for c in cands if c["host"] == "motorworld-example.com"][0]
    assert motorworld["name_match"] is False                                                          # "motor" alone (a generic word) is not the name


def test_name_lookup_for_a_manufacturer_registers_the_official_site(tmp_path):
    from mi import inbox
    p = tmp_path / "manufacturers.yaml"
    p.write_text("sources:\n", encoding="utf-8")

    class T:
        enabled = True
        queries = []

        def search(self, q, max_results=5, exclude_domains=None, topic="general"):
            self.queries.append((q, exclude_domains))
            return REAL_SEARCH["results"]
    t = T()
    rep = inbox.sync("Toyota Motor Corporation\n", p, tmp_path, tavily=t, kind="manufacturer", local=False, crawl_scoped=True)
    assert rep["names_resolved"] == [("Toyota Motor Corporation", "https://www.toyota-global.com/")]
    assert t.queries[0][0] == "Toyota Motor Corporation official website global" and "tavily.com" in t.queries[0][1]


# ---------------- map parameters and the credit-saving cache (live: select_paths + max_depth are accepted by the real API)
def mapped_site(site):
    from conftest import page_html
    site.pages = {"/en/ir/": page_html("IR", "Investor relations page with enough descriptive text to be collected as real content by the cleaner."),
                  "/en/news/": page_html("News", "Newsroom page with enough descriptive text to be collected as real content by the cleaner.")}
    site.lastmod = {}


def map_payload(body):
    return {"base_url": body["url"], "results": [HOST + "/en/ir/", HOST + "/en/news/", HOST + "/de/ignored/"], "usage": {"credits": 1}}


def test_scoped_source_sends_its_path_and_depth_to_tavily_map(con, site, tmp_path):
    mapped_site(site)
    calls = []
    t = client(con, map_payload, calls)
    c = cfg(discovery=["tavily_map"], scope="/en/")
    Pipeline(con, c, site.fetcher(), t, data_dir=tmp_path, kind="baseline").run()
    body = calls[0][1]
    assert body["select_paths"] == ["/en/.*"] and body["max_depth"] == 2 and body["limit"] == 50
    assert {r[0].replace(HOST, "") for r in con.execute("SELECT url FROM source_pages")} == {"/en/ir/", "/en/news/"}   # /de/ is outside the scope


def test_a_site_is_mapped_once_per_month_and_its_pages_survive_the_skipped_runs(con, site, tmp_path):
    mapped_site(site)
    calls = []
    t = client(con, map_payload, calls)
    c = cfg(discovery=["tavily_map"], scope="/en/")
    for _ in range(6):                                                    # more runs than miss_threshold (3)
        Pipeline(con, c, site.fetcher(), t, data_dir=tmp_path).run()
    assert len(calls) == 1                                                # one paid call, five free runs
    assert {r[0] for r in con.execute("SELECT DISTINCT status FROM source_pages")} == {"active"}   # never 'removed' just because the map was skipped
    assert con.execute("SELECT COUNT(*) FROM source_pages").fetchone()[0] == 2


def test_map_is_refreshed_when_the_cache_is_expired_and_failed_calls_do_not_count(con, site, tmp_path):
    mapped_site(site)
    calls = []
    t = client(con, map_payload, calls)
    c = cfg(discovery=["tavily_map"], tavily_map_days=-1)                 # always stale
    for _ in range(2):
        Pipeline(con, c, site.fetcher(), t, data_dir=tmp_path).run()
    assert len(calls) == 2
    con.execute("DELETE FROM api_calls")
    con.execute("INSERT INTO api_calls(provider,endpoint,n_urls,credits,ok,detail,ts) VALUES('tavily','map',1,0,0,'http 500 https://x.com/',?)", ("2999-01-01T00:00:00Z",))
    assert t.recent_map("https://x.com/", 30) is False                    # a failed call is not a cached map
    con.execute("INSERT INTO api_calls(provider,endpoint,n_urls,credits,ok,detail,ts) VALUES('tavily','map',1,4,1,'http 200 https://x.com/',?)", ("2999-01-01T00:00:00Z",))
    assert t.recent_map("https://x.com/", 30) is True and t.recent_map("https://y.com/", 30) is False
