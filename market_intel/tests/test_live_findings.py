"""Regression tests for what the first live test run on kia.lk revealed."""
import io

import httpx

from conftest import cfg
from mi import summary as sm
from mi.db import connect
from mi.http import Fetcher
from mi.runner import run_sources
from mi.summary import Console
from mi.tavily import Tavily

BUCKET_DENIED = '<?xml version="1.0"?><Error><Code>AccessDenied</Code><Message></Message><BucketName>kia</BucketName></Error>'


def fetcher_for(robots_response, pdf=b"%PDF-1.4 x"):
    def handler(req):
        if req.url.path == "/robots.txt":
            return robots_response
        return httpx.Response(200, content=pdf, headers={"content-type": "application/pdf"})
    return Fetcher(["cdn.example.test"], "T", min_delay=0, retries=1, backoff=0, allow_private=True, transport=httpx.MockTransport(handler))


# ---------------- robots.txt on object-storage CDNs
def test_storage_bucket_access_denied_means_no_robots_txt_so_files_are_fetched():
    f = fetcher_for(httpx.Response(403, text=BUCKET_DENIED, headers={"content-type": "application/xml"}))
    assert f.get("https://cdn.example.test/Brochure/a.pdf").ok


def test_other_denials_of_robots_txt_stay_conservative():
    for resp in (httpx.Response(403, text="<html>Forbidden - bot detected</html>", headers={"content-type": "text/html"}),
                 httpx.Response(401, text="login required"),
                 httpx.Response(403, text="")):
        r = fetcher_for(resp).get("https://cdn.example.test/a.pdf")
        assert not r.ok and r.error == "blocked by robots.txt"


def test_a_real_disallow_rule_is_still_obeyed():
    f = fetcher_for(httpx.Response(200, text="User-agent: *\nDisallow: /private/\n"))
    assert f.get("https://cdn.example.test/public/a.pdf").ok
    assert f.get("https://cdn.example.test/private/a.pdf").error == "blocked by robots.txt"


# ---------------- reporting: robots-blocked is not a failure
def test_robots_blocked_urls_are_reported_separately_and_do_not_inflate_failures(tmp_path):
    con = connect(tmp_path / "t.sqlite")
    con.execute("INSERT INTO sources(id,name,base_url) VALUES(1,'S','https://s.lk/')")
    con.execute("INSERT INTO runs(id,source_id,kind,started_at,status) VALUES(1,1,'baseline','x','ok')")
    for i in range(10):
        con.execute("INSERT INTO url_events(run_id,url,event,reason,ts) VALUES(1,?,?,?,'t')",
                    (f"https://cdn.s.lk/{i}.pdf", "failed", "file: blocked by robots.txt"))
    con.execute("INSERT INTO url_events(run_id,url,event,reason,ts) VALUES(1,'https://s.lk/a','new','v1','t')")
    line, warns = sm.fetch_summary(con, 1, 12)
    assert "blocked by robots.txt 10" in line and "failed" not in line
    assert len(warns) == 1 and "robots.txt forbids bots" in warns[0] and "cdn.s.lk 10" in warns[0]
    assert not any("fetches failed" in w for w in warns)


def test_private_wordpress_post_types_are_not_a_warning():
    errs = ["wp_rest ctas p1: http 404", "wp_rest types: http 404", "rss /feed/: http 404", "wp_rest post p2: bad json"]
    line, warns = sm.discover_summary(connect(":memory:"), 1, [], errs)
    assert "wp_rest (some private post types)" in line and "rss" in line
    assert [w for w in warns if "404" in w] == []
    assert any("bad json" in w for w in warns)                      # a real problem still warns


# ---------------- Tavily key validation
def tav(handler, **kw):
    con = connect(":memory:")
    return Tavily(con, api_key="k", transport=httpx.MockTransport(handler), **kw)


def test_verify_reports_a_rejected_key_without_spending_credits_or_leaking_it():
    t = tav(lambda r: httpx.Response(401, json={"detail": {"error": "Unauthorized: missing or invalid API key."}}))
    ok, msg = t.verify()
    assert ok is False and "REJECTED" in msg and "app.tavily.com" in msg and "k" != msg
    assert t.con.execute("SELECT COUNT(*) FROM api_calls").fetchone()[0] == 0


def test_verify_accepts_a_good_key_and_reads_shared_usage():
    t = tav(lambda r: httpx.Response(200, json={"account": {"plan_usage": 120, "plan_limit": 1000}}), monthly_cap=900)
    ok, msg = t.verify()
    assert ok is True and "120 of 1000" in msg
    assert t.month_spent() == 120                                    # credits used by teammates on the same key count toward our cap


def test_verify_is_inconclusive_not_fatal_when_tavily_is_unreachable():
    def boom(req):
        raise httpx.ConnectError("down")
    ok, msg = tav(boom).verify()
    assert ok is None and "could not reach" in msg


def test_run_switches_a_rejected_key_off_and_says_so(site, tmp_path):
    calls = []

    def handler(req):
        calls.append(req.url.path)
        return httpx.Response(401, json={})
    buf = io.StringIO()
    run_sources([cfg(id="fake", discovery=["sitemap", "tavily_map"])], tmp_path / "db.sqlite", tmp_path / "datasets", Console(out=buf),
                fetcher_factory=lambda c: site.fetcher(), tavily_factory=lambda con: Tavily(con, api_key="bad", transport=httpx.MockTransport(handler)))
    out = buf.getvalue()
    assert "! Tavily REJECTED the API key" in out and "Continuing without Tavily" in out
    assert calls == ["/usage"]                                      # the free check only: map/extract/search were never attempted


def test_unresolved_name_explains_why_when_the_key_is_rejected(tmp_path):
    from mi import inbox
    p = tmp_path / "sources.yaml"
    p.write_text("sources:\n  - id: a_lk\n    name: A\n    urls: [https://a.lk/]\n", encoding="utf-8")
    rep = inbox.sync("Some Motors\n", p, tmp_path, tavily=None, no_tavily_reason="Tavily REJECTED the API key (HTTP 401)")
    assert rep["unresolved"] == [("Some Motors", "Tavily REJECTED the API key (HTTP 401)")]


def test_rejected_key_that_comes_from_an_environment_variable_says_so(tmp_path, monkeypatch):
    """A non-empty TAVILY_API_KEY environment variable beats .env, so people edit .env and nothing changes."""
    from mi import config
    (tmp_path / ".env").write_text("TAVILY_API_KEY=key-written-in-the-file\n", encoding="utf-8")
    monkeypatch.setattr(config, "ROOT", tmp_path)
    reject = lambda r: httpx.Response(401, json={"detail": {"error": "Unauthorized: missing or invalid API key."}})
    shadowed = Tavily(connect(":memory:"), api_key="a-different-key-from-the-environment", transport=httpx.MockTransport(reject))
    ok, msg = shadowed.verify()
    assert ok is False and "environment variable" in msg and "NOT from .env" in msg and "SetEnvironmentVariable" in msg
    assert "key-written-in-the-file" not in msg and "a-different-key" not in msg                       # no key is ever printed
    same = Tavily(connect(":memory:"), api_key="key-written-in-the-file", transport=httpx.MockTransport(reject))
    assert "environment variable" not in same.verify()[1]                                              # the file's own key is rejected: plain advice only
    (tmp_path / ".env").unlink()
    assert "environment variable" not in shadowed.verify()[1]                                          # no .env at all: nothing to compare with
