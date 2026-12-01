"""Dataset QA: failing rows are written to qa_rejects (kept for review) and excluded from the published datasets; nothing is deleted."""
import json
import re

from mi.db import now

RANGES = {  # sanity bounds (value_num) per spec; outside => reject with reason
    "charging_kw": (1, 500), "engine_displacement_cc": (600, 8000), "engine_displacement_l": (0.6, 8.0), "power_kw": (30, 800),
    "power_hp": (40, 1000), "torque_nm": (60, 1500), "airbags": (1, 14), "transmission_speeds": (4, 10),
    "seating_capacity": (2, 30), "fuel_tank_l": (20, 200), "battery_kwh": (5, 200), "range_km": (50, 1500),
    "display_inch": (3, 20), "wheel_inch": (13, 24),
}
HIRE = re.compile(r"\b(hire|rental|rent a|per day|per hour|per km|with driver|driver (?:&|and) fuel|taxi|tourist)\b", re.I)  # service prices, not a purchase price
PRICE_RANGE = (1_000_000, 150_000_000)   # brand-new passenger/commercial vehicle in LKR; outside => needs review, not deleted


def run_qa(con) -> dict:
    con.execute("DELETE FROM qa_rejects")
    n = {"spec_rejects": 0, "price_review": 0, "records_missing_provenance": 0}
    for r in con.execute("SELECT id,source_id,model_key,spec_key,value_num,source_url,page,snippet FROM vehicle_specs WHERE value_num IS NOT NULL"):
        lo_hi = RANGES.get(r["spec_key"])
        if lo_hi and not (lo_hi[0] <= r["value_num"] <= lo_hi[1]):
            con.execute("INSERT INTO qa_rejects(dataset,ref,reason,payload,ts) VALUES('vehicle_specs',?,?,?,?)",
                        (str(r["id"]), f"{r['spec_key']}={r['value_num']} outside {lo_hi}", json.dumps(dict(r)), now()))
            n["spec_rejects"] += 1
    for r in con.execute("SELECT id,source_id,model_key,amount_lkr,url,price_type,snippet FROM price_evidence WHERE amount_lkr IS NOT NULL"):
        reason = None
        if HIRE.search(f"{r['url']} {(r['snippet'] or '')[:200]}"):
            reason = "vehicle hire/rental price, not a purchase price"
        elif not (PRICE_RANGE[0] <= r["amount_lkr"] <= PRICE_RANGE[1]):
            reason = f"amount {r['amount_lkr']:.0f} outside plausible new-vehicle range"
        if reason:
            con.execute("INSERT INTO qa_rejects(dataset,ref,reason,payload,ts) VALUES('price_evidence',?,?,?,?)",
                        (str(r["id"]), reason, json.dumps(dict(r)), now()))
            n["price_review"] += 1
    n["records_missing_provenance"] = con.execute("SELECT COUNT(*) FROM extracted_records WHERE source_url IS NULL OR retrieved_at IS NULL").fetchone()[0]
    return n
