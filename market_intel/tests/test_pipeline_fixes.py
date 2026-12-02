"""Defects found in the data audit: each has a test."""
from mi import extract
from mi.datasets.prices import parse_amounts
from mi.datasets.publish import merge_same_model
from mi.vehicle_auto import NEWS_URL, clean_model_name, extract_vehicle_auto, name_from_url


def test_price_noise_is_rounded():
    assert parse_amounts("Rs. 8.19 Mn")[0] == 8190000.0


def test_bare_small_amount_is_not_a_price():
    assert extract._price("Rs. 100 per day") is None and extract._price("Rs. 500") is None
    assert extract._price("Rs. 23.5 Mn") == 23500000.0


def test_subpages_fold_into_the_parent_model():
    assert name_from_url("https://x.lk/tata-curvv/features/") == "Tata Curvv"
    assert name_from_url("https://x.lk/models/curvv/gallery") == "Curvv"
    assert clean_model_name("Features | Tata Motors", "Tata") is None
    assert clean_model_name("Certified Pre-Owned (CPO) | Kia", "Kia") is None


def test_corporate_pages_are_not_vehicles():
    for p in ("/ir/library/", "/newsroom/x/", "/sustainability/report/", "/corporate/overview/"):
        assert NEWS_URL.search(p)
    assert not NEWS_URL.search("/en/models/camry/")


TXT = "Engine 1998 cc Power 110 kW Torque 250 Nm. Price Rs. 12.5 Mn"


def test_manufacturer_pages_carry_no_price():
    out = extract_vehicle_auto("Maker", "Toyota", "https://x.com/models/camry/", "Camry", TXT, [], prices=False)
    assert out and out[0].price is None and out[0].price_type == "not_published"
    out = extract_vehicle_auto("Dealer", "Toyota", "https://x.lk/models/camry/", "Camry", TXT, [])
    assert out[0].price == 12500000.0


def test_same_model_pages_merge():
    a = {"source_id": "s", "model_key": "tata-curvv", "source_url": "u1", "model": "Curvv", "engine_displacement_cc": None, "brochure_urls": ["a.pdf"]}
    b = {"source_id": "s", "model_key": "tata-curvv", "source_url": "u2", "model": "Curvv", "engine_displacement_cc": 1497, "brochure_urls": ["b.pdf"]}
    c = {"source_id": "t", "model_key": "tata-curvv", "source_url": "u3", "model": "Curvv", "brochure_urls": []}
    out = merge_same_model([a, b, c])
    assert len(out) == 2
    m = next(r for r in out if r["source_id"] == "s")
    assert m["engine_displacement_cc"] == 1497 and m["brochure_urls"] == ["a.pdf", "b.pdf"]


def test_trim_words_become_the_variant_without_changing_the_model():
    from mi.vehicle_auto import variant_of
    assert variant_of("ATTO 1 Dynamic") == "Dynamic" and variant_of("Atto 3 Evo Advanced") == "Evo Advanced"
    assert variant_of("Corolla Cross") is None and variant_of("Premium") is None and variant_of("") is None
    out = extract_vehicle_auto("BYD Lanka", "BYD", "https://x.lk/product/byd-atto-1-dynamic/", "BYD ATTO 1 Dynamic", TXT, [])
    assert out[0].model == "ATTO 1 Dynamic" and out[0].variant == "Dynamic"
