"""Add UN Comtrade (public preview API, no key, <=500 rows per call) rows for Sri Lanka that processed/comtrade_sl_trade_clean.csv lacks:
the latest year(s) and any (hs, flow, year) listed in comtrade_missing_combinations.csv. Same columns and filter (customs C00, mode 0) as the
existing file; partner names are taken from the existing rows (unknown codes are kept with the code as the name). Re-runnable: skips what exists.
2018 is not reported by Sri Lanka at all (count 0), so it stays missing."""
import csv
import json
import sys
import time
import urllib.request
from pathlib import Path

D = Path(__file__).resolve().parent.parent / "processed"
F = D / "comtrade_sl_trade_clean.csv"
from datetime import date
YEARS = list(range(2025, date.today().year + 1))     # grows by itself; years Comtrade does not have yet simply return 0 rows
FLOW = {"Import": "M", "Export": "X"}
COLS = ["year", "flow", "hs", "partner_code", "partner", "customs", "mode", "qty", "qty_unit", "net_weight_kg", "value_usd"]


def get(url, tries=4):
    for i in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                return json.loads(r.read())
        except Exception as e:
            print("  retry", type(e).__name__, file=sys.stderr)
            time.sleep(8 * (i + 1))
    return None


def main():
    rows = list(csv.DictReader(open(F, encoding="utf-8-sig")))
    names = {r["partner_code"]: r["partner"] for r in rows}
    hs_list = sorted({r["hs"] for r in rows})
    have = {(r["hs"], r["flow"], r["year"]) for r in rows}
    todo = [(hs, fl, str(y)) for y in YEARS for hs in hs_list for fl in FLOW if (hs, fl, str(y)) not in have]
    added = 0
    for hs, fl, y in todo:
        d = get(f"https://comtradeapi.un.org/public/v1/preview/C/A/HS?reporterCode=144&period={y}&cmdCode={hs}&flowCode={FLOW[fl]}&maxrecords=500")
        time.sleep(3)
        n = 0
        for x in (d or {}).get("data", []):
            if x.get("customsCode") != "C00" or str(x.get("motCode")) != "0":
                continue
            pc = str(x["partnerCode"])
            rows.append({"year": y, "flow": fl, "hs": hs, "partner_code": pc, "partner": names.get(pc) or x.get("partnerDesc") or f"code {pc}", "customs": "C00", "mode": "0",
                         "qty": x.get("qty") if x.get("qty") is not None else "", "qty_unit": x.get("qtyUnitCode", ""), "net_weight_kg": x.get("netWgt") if x.get("netWgt") is not None else "",
                         "value_usd": x.get("primaryValue") if x.get("primaryValue") is not None else ""})
            n += 1
        print(f"{y} {fl} {hs}: +{n}")
        added += n
    rows.sort(key=lambda r: (r["year"], r["flow"], r["hs"], int(r["partner_code"])))
    with open(F, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=COLS, lineterminator="\n")
        w.writeheader(); w.writerows(rows)
    print("added", added, "total", len(rows))


if __name__ == "__main__":
    main()
