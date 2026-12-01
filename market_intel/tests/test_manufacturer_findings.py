"""Regression tests for what the first live manufacturer test (global.toyota/en/, kia.com/worldwide/) revealed."""
from mi import summary as sm
from mi.db import connect
from mi.files import classify
from mi.urlnorm import normalize


class D:
    def __init__(self, url, via="links", kind=None):
        self.url, self.via, self.kind = url, via, kind


def test_toyota_style_tracking_parameter_does_not_create_duplicate_pages():
    base = "https://global.toyota/en/company/plant-tours/"
    assert normalize(base + "?padid=ag478_from_pickup3") == normalize(base) == base
    assert normalize(base + "?id=7&padid=x&utm_source=y") == base + "?id=7"                      # meaningful parameters stay


def test_company_reports_are_recognised_as_reports_and_brochures_stay_brochures():
    for name in ("Integrated-Report-2025.pdf", "Sustainability-Data-Book-2025.pdf", "Financial-Results-FY2026.pdf", "ESG-Factbook.pdf", "Investor-Presentation-Q2.pdf"):
        assert classify(name, None) == "report", name
    assert classify("Kia-Seltos-brochure.pdf", None) == "brochure"
    assert classify("Atto-1-4Page-BYD-Brochure-October.pdf", None) == "brochure"
    assert classify("Hilux-technical-specification.pdf", None) == "technical"


def test_a_site_that_yields_almost_nothing_is_called_out_only_when_more_was_expected():
    con = connect(":memory:")
    one = [D("https://www.kia.com/worldwide/", "seeds")]
    _, warns = sm.discover_summary(con, 1, one, expects_more=True)
    assert any("probably a JavaScript app" in w and "TAVILY_API_KEY" in w for w in warns)
    _, quiet = sm.discover_summary(con, 1, one, expects_more=False)                      # a deliberate pages-only source: nothing to warn about
    assert not any("JavaScript" in w for w in quiet)
    _, plenty = sm.discover_summary(con, 1, [D(f"https://x.com/{i}") for i in range(10)], expects_more=True)
    assert not any("JavaScript" in w for w in plenty)


def test_unmatched_brochure_noise_is_hidden_for_sources_without_any_vehicle_page():
    con = connect(":memory:")
    con.execute("INSERT INTO sources(id,name,base_url) VALUES(1,'Maker','https://m.com/')")
    line, warns = sm.extract_summary(con, 1, {"files": 0, "unmapped": 12})                # corporate PDFs of a maker with no vehicle pages
    assert "NOT matched" not in line and not any("brochure" in w for w in warns)
    con.execute("INSERT INTO extracted_records(source_id,record_type,payload,source_url,is_current) VALUES(1,'vehicle','{}','https://m.com/x',1)")
    line2, warns2 = sm.extract_summary(con, 1, {"files": 3, "unmapped": 2})
    assert "NOT matched: 2" in line2 and any("2 brochure PDF(s)" in w for w in warns2)    # still reported where it matters
