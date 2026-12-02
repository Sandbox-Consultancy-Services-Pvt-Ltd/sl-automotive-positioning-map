"""A manufacturer crawl must not spend its budget on investor relations and annual reports (seen live: 600+ Toyota IR PDFs, 0 vehicles)."""
import re

from mi import scope
from mi.config import load_registry


def excluded(url):
    return any(re.search(p, url) for p in scope.MAKER_EXCLUDES)


def test_corporate_pages_and_reports_from_the_live_run_are_excluded():
    for u in ("https://global.toyota/pages/global_toyota/ir/library/business-report/116_business-report_en.pdf",
              "https://global.toyota/pages/global_toyota/ir/library/September_20_2007_forecast_e.pdf",
              "https://global.toyota/pages/global_toyota/sustainability/report/sustainability/2023_001_integrated_cn.pdf",
              "https://global.toyota/en/newsroom/corporate/12345.html", "https://www.byd.com/en/investors/", "https://x.com/en/company/history"):
        assert excluded(u), u


def test_vehicle_pages_and_brochures_are_kept_and_come_first():
    for u in ("https://global.toyota/en/vehicles/camry/", "https://www.byd.com/en/car/atto3", "https://x.com/pdf/camry-brochure.pdf",
              "https://x.com/assets/Atto-3-spec-sheet.pdf"):
        assert not excluded(u), u
    assert scope.file_priority("https://x.com/a/atto3-brochure.pdf") < scope.file_priority("https://x.com/a/random.pdf")


def test_only_manufacturers_get_the_filters_and_the_file_cap(tmp_path):
    reg = tmp_path / "r.yaml"
    reg.write_text("sources:\n  - id: m_com\n    name: Maker\n    kind: manufacturer\n    urls: [https://m.com/en/]\n"
                   "  - id: d_lk\n    name: Dealer\n    urls: [https://d.lk/]\n", encoding="utf-8")
    maker, dealer = load_registry(reg, tmp_path)
    assert maker["max_files"] == scope.DEFAULT_MAX_FILES and maker["exclude_patterns"] == scope.MAKER_EXCLUDES
    assert not dealer.get("max_files") and dealer["exclude_patterns"] == []


def test_file_cap_defers_the_rest_and_corporate_files_are_never_fetched(con, site, tmp_path, monkeypatch):
    import mi.files
    from conftest import cfg
    from mi.discover import Disc
    from mi.pipeline import Pipeline
    seen = {}
    monkeypatch.setattr(mi.files.FileProcessor, "run", lambda self, cands: seen.update(cands))
    c = cfg(max_files=2, exclude_patterns=scope.MAKER_EXCLUDES)
    pl = Pipeline(con, c, site.fetcher(), None, data_dir=tmp_path)
    pl.sid = pl._source_id()
    urls = ["https://shop.test/a/random.pdf", "https://shop.test/ir/annual-report.pdf", "https://shop.test/a/camry-brochure.pdf",
            "https://shop.test/a/atto3-spec.pdf", "https://shop.test/a/other.pdf"]
    pl.process_files([Disc(u, "pdf", "pdf") for u in urls])
    assert sorted(seen) == ["https://shop.test/a/atto3-spec.pdf", "https://shop.test/a/camry-brochure.pdf"]   # brochures first, capped at 2
    assert pl.files_deferred == 2                                                                              # random.pdf, other.pdf wait for next run
