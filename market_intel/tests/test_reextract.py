import pytest

from conftest import HOST, cfg, make_pdf, page_html
from mi import registry, vehicle_auto
from mi.config import load_registry
from mi.pipeline import Pipeline
from mi.vehicle_auto import infer_brand

SPEC = "Engine 1,498 cc petrol. Maximum torque 144 Nm @ 4,500 rpm. Power 84 kW. 6 airbags. 5 seats. Rs. 7,250,000."


# ---------------- brands of the newly added sites
@pytest.mark.parametrize("title,url,want", [
    ("Tank 300", "https://www.gwmsrilanka.lk/vehicles/tank-300", "GWM"),            # host starts with 'gwm'
    ("ORA 5", "https://www.gwmsrilanka.lk/vehicles/ora-5", "GWM"),
    ("S07", "https://deepal.lk/models/s07/", "Deepal"),
    ("JMEV EVEASY", "https://gsevo.com/vehicles/jmev-eveasy/", "JMEV"),
    ("MG4 Urban", "https://mgsrilanka.lk/models/mg4-urban-ev", "MG"),                # a digit right after the brand is fine
    ("Torrex EVX", "https://microcars.lk/electrified/torrex-evx/", "Torrex"),
    ("Higer KLQ6126BQR", "https://microcars.lk/coaches/higer-klq6126bqr/", "Higer"),
    ("Dost", "https://lal.lk/trucks/dost/", "Ashok Leyland"),                        # Lanka Ashok Leyland: the host label is the evidence
    ("Defender 90", "https://www.landrover.lk/defender/27my/defender-90/overview", "Land Rover"),
    ("Taigun", "https://www.volkswagen.lk/en/models/taigun.html", "Volkswagen"),
    ("D-MAX", "https://www.sathosamotorsplc.com/d-max.php", None),                    # nothing on the page names Isuzu: must come from the registry
    ("Some Car", "https://microcars.lk/sedans-hatchbacks/unknown/", None),            # 'Micro Cars' is the distributor, not a brand
])
def test_brand_inference_for_the_new_sites(title, url, want):
    assert infer_brand(None, title, url) == want


def test_set_field_edits_the_registry_text_and_keeps_it_valid(tmp_path):
    p = tmp_path / "sources.yaml"
    p.write_text("# keep\nsources:\n  - id: sathosa_com\n    name: Sathosa\n    urls: [https://www.sathosamotorsplc.com/d-max.php]\n    scope: \"/\"\n", encoding="utf-8")
    registry.set_field("sathosa_com", "brand", "Isuzu", p, tmp_path)
    c = load_registry(p, tmp_path)[0]
    assert c["brand"] == "Isuzu" and "# keep" in p.read_text(encoding="utf-8")
    registry.set_field("sathosa_com", "brand", "Isuzu Motors", p, tmp_path)           # replaced in place, not duplicated
    assert p.read_text(encoding="utf-8").count("brand:") == 1 and load_registry(p, tmp_path)[0]["brand"] == "Isuzu Motors"
    with pytest.raises(Exception, match="unknown source"):
        registry.set_field("ghost", "brand", "X", p, tmp_path)


# ---------------- stored pages are re-read once after an extractor upgrade
def zeta_site(site):
    site.pages = {"/": page_html("Home", "Welcome to the shop, the official distributor of the Zeta."),
                  "/models/zeta/": page_html("Zeta", SPEC + " Download the brochure.")}
    site.lastmod = {}
    site.pdfs = {}


def vehicles(con):
    return con.execute("SELECT COUNT(*) FROM extracted_records WHERE record_type='vehicle' AND is_current=1").fetchone()[0]


def run(con, site, tmp_path, **kw):
    c = cfg(brand="Fake", discovery=["sitemap"], extractors={"*": "vehicle"}, category_rules=[], **kw)
    pl = Pipeline(con, c, site.fetcher(), None, data_dir=tmp_path)
    pl.run()
    return pl


def test_pages_collected_by_an_older_extractor_are_re_read_once_even_if_unchanged(con, site, tmp_path, monkeypatch):
    zeta_site(site)
    monkeypatch.setattr(vehicle_auto, "EXTRACTOR_VERSION", "old")
    monkeypatch.setattr("mi.pipeline.extract_vehicle_auto", lambda *a, **k: None)      # the OLD extractor found nothing
    run(con, site, tmp_path)
    assert vehicles(con) == 0
    pages = con.execute("SELECT COUNT(*) FROM documents").fetchone()[0]

    monkeypatch.undo()                                                                  # a better extractor ships (new version)
    monkeypatch.setattr(vehicle_auto, "EXTRACTOR_VERSION", "new")
    site.hits.clear()
    pl = run(con, site, tmp_path)
    assert pl.reextract is True and vehicles(con) == 1                                  # found now, though no page changed
    assert con.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == pages       # no new document versions were created
    assert len(site.hits) >= pages                                                      # each page was fetched once to be re-read

    site.hits.clear()
    pl2 = run(con, site, tmp_path)
    assert pl2.reextract is False and site.hits == [] and vehicles(con) == 1            # done: the next run downloads nothing


def test_an_incomplete_pass_does_not_mark_the_source_as_upgraded(con, site, tmp_path, monkeypatch):
    zeta_site(site)
    monkeypatch.setattr(vehicle_auto, "EXTRACTOR_VERSION", "old")
    run(con, site, tmp_path)
    monkeypatch.setattr(vehicle_auto, "EXTRACTOR_VERSION", "new")
    run(con, site, tmp_path, limit=1)                                                   # test-mode run: only one page looked at
    assert con.execute("SELECT value FROM meta WHERE key LIKE 'extractor:%'").fetchone()[0] == "old"
    assert run(con, site, tmp_path).reextract is True                                   # still pending ...
    assert con.execute("SELECT value FROM meta WHERE key LIKE 'extractor:%'").fetchone()[0] == "new"   # ... until a complete run


def test_a_brand_new_source_is_not_flagged_for_re_reading(con, site, tmp_path):
    zeta_site(site)
    pl = run(con, site, tmp_path)
    assert pl.reextract is False and vehicles(con) == 1                                 # nothing stored yet, so nothing to re-read


def test_toyota_style_sources_without_auto_detection_are_never_re_read(con, site, tmp_path):
    zeta_site(site)
    c = cfg(discovery=["sitemap"], extractors={"vehicle": "vehicle"})
    Pipeline(con, c, site.fetcher(), None, data_dir=tmp_path).run()
    pl = Pipeline(con, c, site.fetcher(), None, data_dir=tmp_path)
    pl.run()
    assert pl.reextract is False


def test_a_new_source_is_recorded_so_its_second_run_does_not_re_read_anything(con, site, tmp_path):
    zeta_site(site)
    run(con, site, tmp_path)
    assert con.execute("SELECT value FROM meta WHERE key LIKE 'extractor:%'").fetchone()[0] == vehicle_auto.EXTRACTOR_VERSION
    site.hits.clear()
    assert run(con, site, tmp_path).reextract is False and site.hits == []


def test_budgeted_partial_runs_of_an_up_to_date_source_never_trigger_re_reading(con, site, tmp_path):
    body = lambda t: page_html(t, f"{t}. " + SPEC)
    site.pages = {f"/p{i}/": body(f"Zeta {i}") for i in range(6)}
    site.lastmod = {}
    for _ in range(3):
        pl = run(con, site, tmp_path, max_pages=2)                                      # 2 pages per run, 6 in total
        assert pl.reextract is False
