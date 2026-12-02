import io
import json

from conftest import HOST, cfg, make_pdf, page_html
from mi import summary as sm
from mi.db import connect
from mi.runner import run_sources
from mi.summary import Console


def go(tmp_path, site, cfgs=None, quiet=False, verbose=False, **kw):
    buf = io.StringIO()
    kw.setdefault("force", True)         # these tests are about re-checking; skipping and resuming have their own tests
    cfgs = cfgs or [cfg(id="fake", discovery=["sitemap"])]
    res = run_sources(cfgs, tmp_path / "db.sqlite", tmp_path / "datasets", Console(quiet, verbose, buf),
                      fetcher_factory=lambda c: site.fetcher(), **kw)
    return res, buf.getvalue()


def test_first_run_prints_all_six_stages_and_publishes(site, tmp_path):
    res, out = go(tmp_path, site)
    for tag in ("[1/6] DISCOVER", "[2/6] FETCH", "[3/6] EXTRACT", "[4/6] DEDUPE", "[5/6] CLEAN/QA", "[6/6] PUBLISH"):
        assert tag in out, out
    assert "=== fake" in out and "(baseline)" in out
    assert "sitemap 4" in out and "4 unique URLs" in out and "excluded 1" in out        # /login/ excluded with a reason, not dropped
    assert "pages new 3" in out and "files new 1" in out                                 # 3 html pages (login excluded) + brochure PDF
    assert "PDFs 1: 1 with text" in out and "records: vehicle 1" in out
    assert "DONE in" in out and "git add market_intel/datasets" in out
    assert res["ok"] and (tmp_path / "datasets" / "combined" / "MANIFEST.json").exists()


def test_second_run_is_all_unchanged_and_datasets_do_not_change(site, tmp_path):
    go(tmp_path, site)
    before = (tmp_path / "datasets" / "combined" / "MANIFEST.json").read_bytes()
    res, out = go(tmp_path, site)
    assert "(monitor)" in out and "new" not in out.split("[2/6]")[1].split("\n")[0]
    assert "no changes (git diff will be empty)" in out and "datasets/ is unchanged" in out
    assert (tmp_path / "datasets" / "combined" / "MANIFEST.json").read_bytes() == before


def test_duplicate_content_is_counted_not_stored_twice(site, tmp_path):
    same = page_html("Same", "Identical body text so the cleaned content hash matches exactly.")
    site.pages.update({"/a/": same, "/b/": same})
    _, out = go(tmp_path, site)
    assert "pages with identical content at another URL 1" in out
    assert "duplicate 1" in out.split("[2/6]")[1].split("\n")[0]
    con = connect(tmp_path / "db.sqlite")
    assert con.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == len(site.pages) - 1 - 1   # minus excluded login, minus the duplicate


def test_quiet_prints_only_final_line_and_verbose_prints_urls(site, tmp_path):
    _, q = go(tmp_path, site, quiet=True)
    assert q.strip().startswith("DONE in") and "[1/6]" not in q
    site.pages["/new/"] = page_html("New", "A freshly added page with enough text to be collected by the pipeline run.")
    _, v = go(tmp_path, site, verbose=True)
    assert "new" in v and f"{HOST}/new/" in v


def test_warnings_are_surfaced_not_buried(site, tmp_path):
    site.pages = {}
    res, out = go(tmp_path, site)
    assert "! nothing discovered" in out and "warning(s)" in out and "0 warning(s)" not in out


def test_empty_pdf_text_layer_warns_ocr(site, tmp_path):
    import pymupdf
    d = pymupdf.open()
    d.new_page()                                   # blank page: no text layer
    site.pdfs["/files/zeta.pdf"] = d.tobytes()
    _, out = go(tmp_path, site)
    assert "no text layer" in out and "needs OCR" in out


def test_one_failing_source_does_not_stop_the_others(site, tmp_path):
    def factory(c):
        if c["id"] == "bad":
            raise RuntimeError("boom")
        return site.fetcher()
    buf = io.StringIO()
    cfgs = [cfg(id="bad", name="Bad"), cfg(id="fake", discovery=["sitemap"])]
    res = run_sources(cfgs, tmp_path / "db.sqlite", tmp_path / "datasets", Console(out=buf), fetcher_factory=factory)
    out = buf.getvalue()
    assert res["ok"] is False and len(res["run_ids"]) == 1
    assert "bad could not start: RuntimeError: boom" in out and "1 source(s) ok, 1 skipped/failed (bad)" in out and (tmp_path / "datasets").exists()


def test_clean_summary_formats_dedupe_rejects_and_conflicts():
    rep = {"specs_raw": 285, "specs_rejected": 1, "specs_out": 175, "spec_status": {"agreed": 134, "resolved": 2, "conflict": 17},
           "prices_raw": 27, "prices_rejected": 2, "prices_out": 25, "price_ranges": 8, "reject_reasons": {"vehicle hire/rental price, not a purchase price": 2},
           "boilerplate_blanked": 1, "vehicles_flagged": 1}
    line, warns = sm.clean_summary(rep)
    assert "specs 285→175 (109 duplicates collapsed, 1 rejected)" in line and "prices 27→25 (2 rejected, 8 ranges kept)" in line
    assert "spec conflicts 17" in line and len(warns) == 2 and "17 spec conflict" in warns[0]


def test_short_reason_and_file_event_classifier():
    assert sm.short_reason("pattern /login") == "login"
    assert sm.short_reason("kind our_team excluded") == "kind our_team excluded" and sm.short_reason(None) == "unknown"
    assert sm.is_file_event("unchanged", "file checksum identical") and sm.is_file_event("new_file", "v1 ok") and sm.is_file_event("skipped_dup", "v1 duplicate_of:3")
    assert not sm.is_file_event("unchanged", "content hash identical") and not sm.is_file_event("skipped_dup", "same content as document 4")


def test_missing_optional_methods_are_not_warnings(site, tmp_path):
    """A non-WordPress site without a feed must not print '!' noise on every run."""
    _, out = go(tmp_path, site, cfgs=[cfg(id="fake", discovery=["sitemap", "rss", "wp_rest"])])
    assert "not available: rss, wp_rest" in out and "!" not in out
    assert "0 warning(s)" in out


def test_real_discovery_failures_still_warn_but_404_entry_points_do_not():
    errs = ["sitemap https://x.lk/sitemap_index.xml: http 500", "rss /feed/: http 404", "wp_rest types: http 404", "wp_rest post p2: bad json"]
    line, warns = sm.discover_summary(connect(":memory:"), 1, [], errs)
    assert "not available: rss, wp_rest" in line
    assert warns[0].startswith("nothing discovered") and "discovery: sitemap https://x.lk/sitemap_index.xml: http 500" in warns
    assert "discovery: wp_rest post p2: bad json" in warns and not any("404" in w for w in warns)


def test_tests_cannot_see_a_real_tavily_key():
    import os
    assert not os.environ.get("TAVILY_API_KEY")
