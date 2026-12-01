from mi.datasets.qa import run_qa
from mi.datasets.publish import build
from mi.datasets.prices import parse_amounts


def test_parse_amounts_units_and_floor():
    assert parse_amounts("Special price LKR 11.95 Mn for 100 vehicles") == [11_950_000.0]
    assert parse_amounts("Rs. 8,650,000 only; fee Rs. 5,000") == [8_650_000.0]
    assert parse_amounts("Rs 25 lakhs") == [2_500_000.0]


def test_qa_rejects_out_of_range_and_publish_excludes_them(con, tmp_path):
    con.execute("INSERT INTO vehicle_specs(model_key,source_url,page,spec_key,value_text,value_num,unit,file_id) VALUES('m','u',1,'airbags','40',40,'count',1)")
    con.execute("INSERT INTO vehicle_specs(model_key,source_url,page,spec_key,value_text,value_num,unit,file_id) VALUES('m','u',1,'airbags','7',7,'count',1)")
    con.execute("INSERT INTO price_evidence(model_key,url,amount_lkr,price_type) VALUES('m','u',506500,'third_party_estimate')")
    n = run_qa(con)
    assert n["spec_rejects"] == 1 and n["price_review"] == 1
    counts = build(con, tmp_path)
    assert counts["vehicle_specs.csv"] == 1 and counts["price_evidence.csv"] == 0 and counts["qa_rejects.csv"] == 2
    # nothing deleted from the source tables
    assert con.execute("SELECT COUNT(*) FROM vehicle_specs").fetchone()[0] == 2
