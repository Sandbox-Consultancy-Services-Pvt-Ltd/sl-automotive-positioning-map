# Dashboard data

The dashboard (`dashboard/index.html`) no longer holds its datasets inline. One generated file, `data/dx-data.js`, supplies the data behind the lists, profiles, map and charts:

- models, prices and pillar scores
- company profiles and financials
- photos and spec sheets
- registrations, revenue, GDP, trade and import series
- map origins

Narrative copy is still written in the page, such as the landing-page chapter stats and section subtitles.

```
dashboard/data/core/*.json          curated team data. Edit these.
market_intel/datasets/distributors/ Praveen's collected data from official distributor sites
        |
        v   python scripts/build_dashboard_data.py
dashboard/data/dx-data.js           generated bundle (window.DX). Do not edit by hand.
dashboard/data/MERGE_REPORT.md      what the market-intel merge changed and why
```

## How to update the site

1. Edit a file in `core/`, or pull new data from Praveen's collector (`git pull`).
2. Run `python scripts/build_dashboard_data.py` from the repo root.
3. Read `MERGE_REPORT.md` to see which prices changed, which models were added and what was skipped.
4. Commit `core/`, `dx-data.js` and `MERGE_REPORT.md` together.

The bundle is a plain `<script>`, so the page still works when it is opened straight from disk, not only from a web server.

## Files in `core/`

| file | used for |
|---|---|
| `models.json` | the 164 scored models (price, 6 pillar scores, specs). Used by every chart and the CEO lens |
| `companies.json` | the 28 distributor profiles |
| `company_financials.json` | CSE revenue figures for the listed distributors |
| `model_photos.json` | photo URLs per `Brand|Model` |
| `spec_sheets.json` | official spec-sheet links and the brochure facts extracted from them |
| `registrations_by_brand.json`, `market_pulse.json`, `market_leaders.json`, `press_signals.json` | Demand & Macro figures |
| `outlook.json`, `innovator_quadrant.json`, `offerings.json` | analyst outlook, quadrant scores and offering evidence shown inside company profiles |
| `oem_origins.json` | countries and brands on the Overview supply map |
| `macro_charts.json` | revenue, registrations by type, industry GDP, trade, imports by origin, SCALE strategy canvas |
| `brand_logos.json` | which logo to draw for each brand or distributor |
| `distributor_registry.json` | the verified 28-distributor registry (source record for the profiles) |

## How Praveen's data is merged (`scripts/market_intel_merge.py`)

The merge is deliberately cautious. A wrong price on a board dashboard does more harm than an old one.

- **Sources:** only official distributor and brand sites are used.
- **Rejected rows:**
  - Rows the collector flagged (`slug_model_mismatch`, `duplicate_model_key`) never set a price.
  - Prices outside 1M to 500M LKR are rejected.
  - Prices more than 2x away from their model family's median are held for review.
- **Exact match** (same brand and model as a scored model): the price is updated, and `Price_Source` names the site and date. Scores are never changed.
- **New model:** it goes into `listedModels`.
  - It appears in Company Profiles and the map model lists, marked "not scored yet".
  - When the page lists several prices, or several trims are priced, the lowest is shown as "From LKR ...".
  - It never appears on the score charts until someone scores it in `models.json`.
- **Powertrain:** for new models this is filled only when the model name says so, or when the page tags and the brochure specs agree. Otherwise it is left blank, because site menus mention "hybrid" on every page.
