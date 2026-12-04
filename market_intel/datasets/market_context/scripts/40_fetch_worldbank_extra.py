"""Extra World Bank indicators for Sri Lanka relevant to vehicle demand (free API, no key). Appends to processed/worldbank_indicators.csv
(same columns: indicator, name, year, value, source); existing rows are kept, only missing (indicator, year) pairs are added."""
import csv
import json
import urllib.request
from pathlib import Path

P = Path(__file__).resolve().parent.parent / "processed" / "worldbank_indicators.csv"
EXTRA = {
    "IS.VEH.NVEH.P3": "Motor vehicles per 1,000 people", "IS.VEH.PCAR.P3": "Passenger cars per 1,000 people",
    "NY.GDP.MKTP.CD": "GDP (current USD)", "NY.GNP.PCAP.PP.CD": "GNI per capita, PPP (current intl $)", "SL.UEM.TOTL.ZS": "Unemployment (%)",
    "FR.INR.LEND": "Lending interest rate (%)", "FR.INR.RINR": "Real interest rate (%)", "SP.POP.GROW": "Population growth (%)",
    "EN.POP.DNST": "Population density (per km2)", "NE.CON.PRVT.PC.KD.ZG": "Household consumption per capita growth (%)",
    "EG.ELC.ACCS.ZS": "Access to electricity (%)", "TM.VAL.MRCH.CD.WT": "Merchandise imports (USD)", "TX.VAL.MRCH.CD.WT": "Merchandise exports (USD)",
    "BX.TRF.PWKR.CD.DT": "Workers' remittances received (USD)", "SP.POP.1564.TO.ZS": "Population ages 15-64 (%)", "NV.IND.MANF.ZS": "Manufacturing value added (% of GDP)",
    "EN.GHG.CO2.TR.MT.CE.AR5": "CO2 emissions from transport (Mt CO2e)", "IT.NET.USER.ZS": "Internet users (%)",
}


def main():
    have = {}
    rows = list(csv.DictReader(open(P, encoding="utf-8-sig")))
    for r in rows:
        have[(r["indicator"], r["year"])] = r
    added = 0
    for code, name in EXTRA.items():
        try:
            with urllib.request.urlopen(f"https://api.worldbank.org/v2/country/LKA/indicator/{code}?format=json&per_page=100&date=2005:2025", timeout=60) as r:
                d = json.loads(r.read())
        except Exception as e:
            print(code, "failed", type(e).__name__); continue
        n = 0
        for x in (d[1] if len(d) > 1 and d[1] else []):
            if x["value"] is None or (code, x["date"]) in have:
                continue
            rows.append({"indicator": code, "name": name, "year": x["date"], "value": x["value"], "source": "World Bank WDI API"}); n += 1
        print(f"{code:28s} +{n}")
        added += n
    rows.sort(key=lambda r: (r["indicator"], r["year"]))
    with open(P, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["indicator", "name", "year", "value", "source"], lineterminator="\n")
        w.writeheader(); w.writerows(rows)
    print("added", added, "total", len(rows))


if __name__ == "__main__":
    main()
