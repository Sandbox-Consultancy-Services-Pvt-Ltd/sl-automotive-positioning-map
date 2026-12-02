"""Generic vehicle extraction. The cases mirror what the first live run on kia.lk, hyundaisrilanka.lk, suzuki.lk, nissanlk.com, mazdalanka.lk,
euromotors.lk, hayleysmobility.com and others showed (see GUIDE.md): marketing prose pages, specs hidden in PDFs, odd titles."""
import csv
import io

import pytest

from conftest import HOST, cfg, make_pdf
from mi.config import build_source_cfg
from mi.datasets.specs import extract_page, filename_model_matches
from mi.runner import run_sources
from mi.summary import Console, extract_summary
from mi.vehicle_auto import (brochure_matches, clean_model_name, core_tokens, extract_vehicle_auto, infer_brand, name_from_url, spec_kinds)

SPEC_TEXT = ("Engine 1,498 cc petrol. Maximum torque 144 Nm @ 4,500 rpm. Power 84 kW. Fuel tank 45 L fuel tank capacity. "
             "6 airbags. 6-speed automatic. 5 seats.")


def auto(title, text="", url="https://www.kia.lk/product/x/", pdfs=(), brand=None, kind=None):
    return extract_vehicle_auto("Co", brand, url, title, text, list(pdfs), kind)


# ---------------- brand
def test_brand_priority_and_domain_hints():
    assert infer_brand("Toyota", "Kia Seltos", "https://x.lk/") == "Toyota"                                   # registry wins
    assert infer_brand(None, "Kia Seltos", "https://www.example.lk/") == "Kia"                                # title
    assert infer_brand(None, "Seltos", "https://www.example.lk/vehicles/kia-seltos/") == "Kia"                # url path
    assert infer_brand(None, "CX-5", "https://www.mazdalanka.lk/cx5-detail.html") == "Mazda"                  # domain
    assert infer_brand(None, "GLB | Sri Lanka", "https://www.mercedes-benz.lk/models/glb-x248/") == "Mercedes-Benz"
    assert infer_brand(None, "Picanto", "https://www.peroduasl.lk/") == "Perodua"
    assert infer_brand(None, "Some Model", "https://www.imagesgallery.lk/x") is None                           # 'mg' inside 'images' is not MG
    assert infer_brand(None, "Some Model", "https://www.unknown-dealer.lk/x") is None


# ---------------- names
@pytest.mark.parametrize("title,brand,want", [
    ("KIA Carnival 1.6L TURBO HYBRID", "Kia", "Carnival"), ("Tucson Hybrid", "Hyundai", "Tucson"), ("BAW E6 EV Electric Car", "BAW", "E6 EV"),
    ("Tata Nexon Car", "Tata", "Nexon"), ("YARIS CROSS", "Toyota", "Yaris Cross"), ("GLB | Sri Lanka | MB Sri Lanka", "Mercedes-Benz", "GLB"),
    ("JIMNY - Suzuki Sri Lanka", "Suzuki", "Jimny"), ("BYD ATTO 1 (Dynamic)", "BYD", "ATTO 1 (Dynamic)"),
    ("Kia Seltos Price in Sri Lanka | Kia Motors Lanka", "Kia", "Seltos"),
    ("AMW Expands Suzuki Network with New Dedicated Showroom in Kandy", "Suzuki", None),            # a headline is not a model
    ("Model overview", "Porsche", None), ("Passenger Vehicles", None, None), ("Kia", "Kia", None)])
def test_clean_model_name(title, brand, want):
    assert clean_model_name(title, brand) == want


def test_name_from_url_for_generic_titles():
    assert name_from_url("https://www.porsche.com/pap/_sri-lanka_/models/macan/configure") == "Macan"
    assert name_from_url("https://cars.tatamotors.lk/ice/punch.php") == "Punch"
    assert name_from_url("https://www.mazdalanka.lk/cx5-detail.html") == "CX5"
    assert name_from_url("https://euromotors.lk/jetour-t1.html") == "Jetour T1"
    assert name_from_url("https://x.lk/") is None
    assert name_from_url("https://cars.tatamotors.lk/ice/curvv/features.php") == "Curvv"                 # sub-page folds into its model


def test_brand_only_or_sentence_titles_fall_back_to_the_url_slug():
    # deepal.lk titles every model page just "Deepal" (brand Changan): each page must keep its own model from the slug
    for slug_, want in (("s07", "S07"), ("s05", "S05"), ("l07", "L07"), ("e07", "E07"), ("lumin", "Lumin")):
        rec, _ = auto("Deepal", SPEC_TEXT, url=f"https://deepal.lk/models/{slug_}/", brand="Changan")
        assert rec.model == want
    # a feature caption picked up as the title is a sentence, not a model
    assert clean_model_name("Multifunction sports steering wheel.", "Mercedes-Benz") is None
    rec, _ = auto("Multifunction sports steering wheel.", SPEC_TEXT, url="https://www.mercedes-benz.lk/new-models/c-class/", brand="Mercedes-Benz")
    assert rec.model == "C Class"
    assert clean_model_name("Lexus", "Toyota") is None                                                  # another brand's name only
    assert clean_model_name("Deepal S07", "Changan") == "Deepal S07"                                    # brand word + model is still a model


# ---------------- accept / reject
def test_page_with_hard_specs_is_a_vehicle_even_on_an_unusual_url():
    rec, payload = auto("Nissan Magnite", SPEC_TEXT + " Rs. 8,190,000", url="https://www.nissanlk.com/nissan-magnite/")
    assert (rec.brand, rec.model, rec.engine_displacement_cc, rec.price, rec.price_type) == ("Nissan", "Magnite", 1498, 8_190_000.0, "advertised")
    assert rec.max_torque == "144 Nm @ 4,500 rpm" and rec.fuel_tank_l == 45 and "petrol" in rec.powertrain and '"Magnite"' in payload


def test_marketing_page_is_accepted_when_it_links_a_brochure_named_after_the_model():
    prose = "Discover the new EV5. Bold design, a spacious cabin and advanced driver assistance for every journey you take with your family."
    got = auto("EV5", prose, url="https://www.kia.lk/product/ev5/", pdfs=["https://cdn.kia.lk/Brochure/Kia-EV5.pdf"])
    assert got and got[0].model == "EV5"
    mazda = auto("MAZDA CX-5", prose, url="https://www.mazdalanka.lk/cx5-detail.html",
                 pdfs=["https://www.mazdalanka.lk/assets/Brochures/2025%20MAZDA%20CX-5%20SPEC%20-%202000CC.pdf"])
    assert mazda and (mazda[0].brand, mazda[0].model) == ("Mazda", "CX-5")                                        # no /product/ in the URL needed


def test_detail_url_with_one_spec_or_one_brochure_is_enough_but_a_plain_url_is_not():
    one = "Maximum torque 350 Nm. Experience the all new model today."
    assert auto("Seltos", one, url="https://www.kia.lk/product/seltos/")
    assert auto("Seltos", "Experience it today.", url="https://www.kia.lk/product/seltos/", pdfs=["https://cdn.kia.lk/x/brochure.pdf"])
    assert auto("Seltos", one, url="https://www.kia.lk/about-seltos-story") is None
    assert auto("Seltos", "Experience it today.", url="https://www.kia.lk/product/seltos/") is None                # nothing states anything


def test_non_vehicle_pages_are_never_turned_into_vehicles():
    assert auto("Discover the Power of Movement", "Welcome to Kia Sri Lanka", url="https://www.kia.lk/") is None
    assert auto("Passenger Vehicles", "Browse our range", url="https://www.dimolanka.com/passenger-vehicles/",
                pdfs=["https://x.lk/a.pdf"]) is None                                                          # an index page, not a model
    assert auto("Kia Seltos launch", SPEC_TEXT, url="https://www.kia.lk/news/seltos-launch/") is None            # news URL
    assert auto("Kia Seltos launch", SPEC_TEXT, url="https://www.kia.lk/2026/05/seltos-launch/") is None         # dated blog URL
    assert auto("Kia Seltos", SPEC_TEXT, url="https://www.kia.lk/seltos-article", kind="post") is None           # WordPress post, not a page
    assert auto("Unknown Thing", SPEC_TEXT, url="https://www.some-dealer.lk/product/x/") is None                  # brand cannot be determined: skip, don't guess
    assert auto("Model overview", SPEC_TEXT, url="https://www.kia.lk/") is None


def test_prices_only_when_stated_and_plausible_lowest_wins():
    rec = auto("Kia Seltos", SPEC_TEXT + " Rs. 9,500,000 for GT Line, Rs. 8,200,000 for LX. Service from Rs 4,500.", url="https://www.kia.lk/product/seltos/")[0]
    assert rec.price == 8_200_000.0 and "lowest of 2" in rec.price_note
    none = auto("Kia Seltos", SPEC_TEXT, url="https://www.kia.lk/product/seltos/")[0]
    assert none.price is None and none.price_type == "not_published" and none.currency is None                    # never invented


def test_electric_and_plugin_powertrains_use_the_page_text_only():
    ev = auto("Kia EV5", "Battery 81.4kWh. Range 530 km WLTP. Power 160 kW. Torque 310 Nm.", url="https://www.kia.lk/product/ev5/")[0]
    assert "electric" in ev.powertrain and "petrol" not in ev.powertrain
    phev = auto("BYD Sealion 6", "Plug-in hybrid with 18.3 kWh battery, 1.5L engine 1,498 cc, 100 kW, 300 Nm.", url="https://x.lk/product/sealion-6/", brand="BYD")[0]
    assert phev.powertrain[0] == "plug-in hybrid"


def test_core_tokens_and_brochure_matching_ignore_brand_and_trim_words():
    assert core_tokens("ATTO 1 (Dynamic)", "BYD") == {"atto", "1"}
    assert core_tokens("Sealion 6 Premium", "BYD") == {"sealion", "6"}
    assert core_tokens("1", None) == set()                                                                         # too little to identify anything
    assert brochure_matches("ATTO 1 (Dynamic)", "BYD", ["https://x.lk/wp-content/Atto-1-4Page-BYD-Brochure-October.pdf"])
    assert not brochure_matches("ATTO 3 EVO", "BYD", ["https://x.lk/Atto-1-4Page-BYD-Brochure-October.pdf"])      # a different model's brochure


# ---------------- spec accuracy fixes found on live brochures
def test_charger_ratings_are_not_motor_power_and_range_is_read_in_both_orders():
    t = ("Maximum power 125 kW 168 kW Maximum torque 350 Nm. On Board Charger (OBC) - AC 7.4 kW single phase / 10.5 kW three phase "
         "On Board Charger (OBC) - DC Up to 350 kW. Combined energy efficiency (kWh / 100km)* 16 Co2 emissions (g/km) 0 Driving range (WLTP)* 570 km. 600 km WLTP range")
    got = [(k, v) for k, v, _, _, _ in extract_page(t)]
    assert ("power_kw", "125") in got and ("power_kw", "168") in got
    assert ("charging_kw", "10.5") in got and ("charging_kw", "350") in got and not any(k == "power_kw" and v in ("10.5", "350") for k, v in got)
    assert ("range_km", "570") in got and ("range_km", "600") in got and ("range_km", "100") not in got


def test_spec_kinds_counts_distinct_kinds():
    assert set(spec_kinds(SPEC_TEXT)) >= {"engine_displacement_cc", "power_kw", "torque_nm", "airbags", "transmission_speeds", "seating_capacity"}
    assert spec_kinds("Welcome to our showroom") == {}


# ---------------- brochure -> model matching
def test_filename_matches_the_unique_most_specific_model():
    models = {"byd-atto-1-dynamic": ("BYD", "ATTO 1 (Dynamic)"), "byd-atto-3-evo-advanced": ("BYD", "ATTO 3 EVO (Advanced)"),
              "byd-sealion-6-premium": ("BYD", "Sealion 6 Premium"), "byd-sealion-8": ("BYD", "Sealion 8")}
    f = filename_model_matches
    assert f("https://x.lk/up/Atto-1-4Page-BYD-Brochure-October.pdf", models) == ["byd-atto-1-dynamic"]
    assert f("https://x.lk/up/ATTO-3-EVO-BYD-Online-Brochure.pdf", models) == ["byd-atto-3-evo-advanced"]
    assert f("https://x.lk/up/Sealion-6-4Page-BYD-Brochure.pdf", models) == ["byd-sealion-6-premium"]
    assert f("https://x.lk/up/Sealion-8-4Page.pdf", models) == ["byd-sealion-8"]
    assert f("https://x.lk/up/Company-profile.pdf", models) == []
    assert f("https://x.lk/up/Sealion-6-Sealion-8-leaflet.pdf", models) == ["byd-sealion-6-premium", "byd-sealion-8"]   # ambiguous: caller leaves it unmatched


# ---------------- config defaults
def test_auto_mode_detects_vehicles_by_default_and_can_be_switched_off(tmp_path):
    assert build_source_cfg({"id": "a_lk", "urls": ["https://a.lk/"]})["extractors"] == {"*": "vehicle"}
    assert build_source_cfg({"id": "a_lk", "urls": ["https://a.lk/"], "extract": []})["extractors"] == {}
    assert build_source_cfg({"id": "a_lk", "urls": ["https://a.lk/p/x"], "scope": "/p/"})["extractors"] == {"*": "vehicle"}
    (tmp_path / "p.yaml").write_text("extractors: {vehicle: vehicle}\n", encoding="utf-8")
    assert build_source_cfg({"id": "b_lk", "urls": ["https://b.lk/"], "profile": "p"}, tmp_path)["extractors"] == {"vehicle": "vehicle"}   # Toyota path unchanged


# ---------------- whole pipeline, offline
def site_pages(site):
    nav = '<nav><a href="/models/zeta/">Zeta</a> <a href="/news/launch/">Launch</a></nav>'
    body = lambda title, text, extra="": (f"<html><head><title>{title}</title></head><body><header>{nav}</header><main><h1>{title}</h1><p>{text}</p>"
                                           f"<p>Padding sentence so that the page is clearly longer than the minimum number of characters the cleaner needs to see.</p>{extra}</main></body></html>")
    site.pages = {
        "/": body("Fake Motors", "Welcome to Fake Motors, the official distributor."),
        "/models/zeta/": body("Fake Zeta", SPEC_TEXT + " Rs. 7,250,000.", '<a href="/files/Fake-Zeta-brochure.pdf">Brochure</a>'),
        "/models/eta/": body("Fake Eta", "A lovely car. Download the leaflet.", '<a href="/files/Eta-leaflet.pdf">Leaflet</a>'),
        "/news/launch/": body("Fake Zeta launch", SPEC_TEXT),
    }
    site.lastmod = {}
    site.pdfs = {"/files/Fake-Zeta-brochure.pdf": make_pdf("Engine 1,498 cc. Maximum torque 144 Nm. 6 airbags. Fuel tank 45 L fuel tank. 5 seats."),
                 "/files/Eta-leaflet.pdf": make_pdf("Engine 1,197 cc. 83 kW power. 6 airbags."),
                 "/files/Company-profile.pdf": make_pdf("Annual report of Fake Motors, nothing technical here.")}


def test_pipeline_finds_vehicles_by_content_maps_brochures_and_publishes(site, tmp_path):
    site_pages(site)
    c = cfg(id="fake", brand="Fake", discovery=["links", "seeds"], link_depth=2, extractors={"*": "vehicle"}, category_rules=[], exclude_patterns=[],
            seed_urls=[HOST + "/models/eta/", HOST + "/files/Company-profile.pdf"])
    buf = io.StringIO()
    res = run_sources([c], tmp_path / "db.sqlite", tmp_path / "datasets", Console(out=buf), fetcher_factory=lambda x: site.fetcher(), registry=[c])
    out = buf.getvalue()
    vehicles = {r["model"]: r for r in csv.DictReader(open(tmp_path / "datasets" / "combined" / "vehicles.csv", encoding="utf-8"))}
    assert set(vehicles) == {"Zeta", "Eta"}                                                          # home page and the news article are not vehicles
    assert vehicles["Zeta"]["price"] == "7250000" and vehicles["Zeta"]["engine_displacement_cc"] == "1498" and vehicles["Eta"]["price"] == ""
    specs = list(csv.DictReader(open(tmp_path / "datasets" / "combined" / "vehicle_specs.csv", encoding="utf-8")))
    by_model = {}
    for s in specs:
        by_model.setdefault(s["model_key"], set()).add(s["spec_key"])
    assert {"engine_displacement_cc", "torque_nm", "airbags"} <= by_model["fake-zeta"]
    assert any(s["value_text"].replace(",", "") == "1197" for s in specs if s["model_key"] == "fake-eta")      # Eta's specs come only from its own leaflet
    assert "brochures matched to a model: 2, NOT matched: 1" in out and "could not be matched" in out    # the company profile PDF is reported, not guessed
    assert res["ok"]


def test_summary_warns_when_a_big_site_yields_no_vehicle_pages(con):
    con.execute("INSERT INTO sources(id,name,base_url) VALUES(1,'S','https://s.lk/')")
    for i in range(25):
        con.execute("INSERT INTO source_pages(source_id,url,status,category) VALUES(1,?,'active','general')", (f"https://s.lk/{i}",))
    _, warns = extract_summary(con, 1, {"files": 0, "unmapped": 0})
    assert any("no vehicle pages recognised" in w for w in warns)
