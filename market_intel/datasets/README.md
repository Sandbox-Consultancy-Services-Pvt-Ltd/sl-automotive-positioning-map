# datasets/: published data (committed, generated)

Three independent tracks, each in its own folder, never mixed: `distributors/` (local importers and brand sites in Sri Lanka), `manufacturers/` (the global makers) and `resellers/` (dealer / showroom directories: who sells where; see the dealer tables at the end).

**Conflict-free layout.** What is committed is `datasets/<track>/sources/<source_id>/` (that source's own CSVs + `SOURCE.json`), written only by whoever collected the source,
so two people never edit the same file. The all-sources view is **generated locally** (`python -m mi combine`, git-ignored) into `datasets/<track>/combined/`, together with
`vehicle_specs_resolved.csv` and `sources.csv`; `datasets/CATALOG.md` is a generated map of everything. Run `python -m mi combine` after every `git pull`.
Do not edit any of it by hand: `python -m mi go` (distributors) / `python -m mi go --track manufacturers`; `python -m mi check` flags hand edits.

`sources.csv` (in `combined/`, one row per registered source): `source_id, name, kind, group, country, brands_declared` (from the registry), `brands_found` (brands of the
vehicle pages actually found), `website, enabled, pages, files, vehicles, spec_rows, price_rows` (what is published for it, so sources with no data stand out).

---
## Tables (the same columns in a source folder and in `combined/`)

Not committed (too big / regenerable): the databases (`data/`), the PDFs (`python -m mi fetch-files` restores them from each source's `files_manifest.csv`), and page text (`publish --with-text` writes a `page_text.jsonl` into each source folder). Rows carry `source_id` (the registry id, e.g. `toyota_lk`). `model_key` (e.g. `toyota-land-cruiser-300`) joins vehicles, specs and prices. `vehicle_specs_resolved.csv` (combined only) is per `model_key` across sources on purpose, so two sources disagreeing about the same model show up as a `conflict`.

| File | Grain | Use it for |
|---|---|---|
| `vehicles.csv` | one row per official model page | model list, engine cc, torque, fuel tank, brochure links |
| `vehicle_specs_resolved.csv` | **one row per model × spec** | the table to analyse; see `status` below |
| `vehicle_specs.csv` | one row per distinct model × spec × value | evidence behind the above: PDF url, page, snippet |
| `price_evidence.csv` | one row per price found | prices with source + date; **never an official price unless `price_type=official_promo`** |
| `price_history.csv` | one row per price observation | every price ever seen per model and trim, nothing overwritten: `amount_lkr`, `observed_at`, `is_current` (false = superseded), `basis` (vehicle_page or evidence) |
| `brands.csv` (combined only) | one row per brand | who sells what: parent group (unverified), sources carrying it, models with specs and prices |
| `qa_rejects.csv` | one row per excluded record | what was dropped and why (kept for review, not deleted) |
| `pages_index.csv` | one row per URL discovered | coverage: every URL with its status/exclude reason |
| `files_manifest.csv` | one row per PDF | url + sha256 so PDFs can be re-downloaded and verified |
| `SOURCE.json` | per source folder | row counts + sha256 of that source's files (hand edits are detected by `python -m mi check`) |

## Cleaning applied (raw DB is never modified)
- Whitespace / control characters / Unicode normalised in all text; rows sorted; fixed columns; LF endings (no git noise).
- Exact duplicate specs (same model/spec/value from several PDFs) collapsed → `n_sources`, best-confidence row kept.
- QA rejects: out-of-range specs, implausible prices, and **hire/rental prices** (e.g. tourist-taxi rates) are excluded and listed in `qa_rejects.csv`.
- Price ranges keep both ends: `amount_lkr` = low, `amount_lkr_max` = high, `is_range=true`.
- Site-wide disclaimer text that was in every vehicle `description` is blanked (the removed text is recorded in `MANIFEST.json`).

## `vehicle_specs_resolved.status`
- `agreed` – every source gives the same value.
- `resolved` – values differ; one has strictly higher confidence / more sources. **Check `alternatives`: different trims often differ legitimately.**
- `conflict` – tie; `value_text` is intentionally blank, candidates are in `alternatives`. Needs a human decision.

## Spec keys
Numeric specs: `engine_displacement_cc`, `engine_displacement_l`, `power_kw` (motor/engine), `power_hp`, `torque_nm`, `battery_kwh`, `range_km`, `charging_kw`
(on-board / DC charger rating, kept apart from motor power), `fuel_tank_l`, `seating_capacity`, `transmission_speeds`, `airbags`, `display_inch`, `wheel_inch`;
yes/no features are `feature:<name>`. Vehicles, specs and prices are detected automatically for every source (GUIDE.md section 4b); `vehicles.price` is only
filled when the page states a price.

## Known data caveats
- `vehicles.quality_flags = slug_model_mismatch`: toyota.lk's `/vehicle-model/ace/` page is itself titled "HIACE", so that row is keyed
  `toyota-hiace` even though it is the Ace page. Specs under `toyota-hiace` come from the Hiace brochure — don't attribute them to the Ace.
- `files_manifest.extraction_status = no_text_layer`: scanned PDFs, no specs extracted (would need OCR). `duplicate`: same bytes as `duplicate_of`.
- Prices are `third_party_estimate` unless `official_promo`; `price_type=not_published` rows mean nothing was found.

---
## Resellers track (`datasets/resellers/`)
Collected with `python -m mi go --track resellers` (registry `registry/resellers.yaml`) plus `python -m mi seed-resellers <xlsx> --track resellers` for the hand-collected sheet
(`private_notes/RawData/`, never committed). Per source (committed): `dealers.csv`, `dealer_stock.csv` (+ `brand_claims.csv` in the sheet's own folder `manual_reseller_sheet`). Generated in `combined/`: `dealers_merged.csv`, `dealer_profile.csv`.

| File | Grain | Notes |
|---|---|---|
| `dealers.csv` | one row per dealer per source (`source_id`, `dealer_key`) | the directory's own shop id / slug is the key. `phones` are normalised to `+94...` (`;`-separated, as published). `category`: `car_sales`, `car_brandnew_listed` (the directory's own "Brandnew Dealers" label, **not** proof of authorisation), `car_new_authorised` (the distributor's own site), `motorbike_3w`, `vehicle_dealer`. `status`: `listed` (seen on the directory), `seed_manual` (sheet row marked unverified), `seed_official` (sheet row from a distributor's own site). Empty = not published, never guessed |
| `dealers_merged.csv` | one row per business **and town** across sources | same name in another town = a branch, kept apart; without a town rows merge only on a shared phone. `n_sources`/`sources` keep every directory as evidence. `district_basis=inferred_from_town` means the district was filled from another row that shows that town with a district (MotorGuide gives none) |
| `dealer_stock.csv` | one row per ad a dealer lists (`source_id=ikman_dealer_stock`, `dealer_key=ikman:<shop slug>`, `ad_id`) | what the dealer SELLS. Card facts (title, km, condition `new/reconditioned/used`, engine cc, body type, category, price, town) come from the dealer's ikman shop page; brand, model, trim, year, fuel, transmission from the ad page (`detail_fetched=true`; new ads only, capped per run, so the first full run fills over a few days). `price_lkr` is empty for "Negotiable" (the text stays in `price_text`). `status`: `listed` / `delisted` (the shop was read completely and no longer lists the ad; `delisted_at`); a price change is a new version and `first_seen` is kept. `flags`: `brand_unknown`, `brand_title_mismatch`, `new_with_mileage`, `used_with_zero_km`, `year_out_of_range`, `engine_cc_out_of_range`, `price_mismatch_card_vs_ad`. Implausible prices (< Rs 100,000 or > Rs 500 M) are dropped into `qa_rejects.csv` with the reason. Seller phone numbers on ads are not stored |
| `dealer_profile.csv` | one row per dealer that has an ikman shop (generated in `combined/`) | the stock summed up: `brands` (`Toyota:12;Honda:3`), `top_models`, `condition_mix` (%), `price_min/median/max_lkr` over `n_priced` ads, `mileage_median_km`, `detail_coverage_pct`. `n_ads_listed` = 0 means the shop page was read and lists nothing. **No row = no stock source for that dealer** (Auto-Lanka shop pages list no ads), never an inferred profile. `dealers_merged.csv` gains `n_ads`, `top_brands`, `stock_basis` |
| `brand_claims.csv` | one row per brand claimed by the sheet | `agreed` (brand site is the distributor's, or its text names it) · `unlinked` (brand collected from another site; confirm by hand) · `conflict` (the sheet itself flags it: BMW, TVS) · `unverified` (no collected source shows the brand). Never auto-resolved |

Not collectable today (reasons in `registry/resellers.yaml`): Rainbowpages (Cloudflare challenge, not bypassed), automobile.lk (domain does not resolve), Lankainformation (listed URL 404), AutoStream (JavaScript-only list), AMW showroom finder (AJAX, empty in the HTML).
Volatile counters ("Views: 28013") are removed before hashing/parsing and a listing page's version is derived from its dealers' own facts, so a re-run with unchanged dealers produces an empty git diff (verified: a second full run was byte-identical, except MotorGuide's car list, which rotates by 1-2 dealers between fetches and so changes `pages_index.csv`).
Each source's `expected_items` (the directory's own "of N ads/dealers" total) is compared with what was extracted and any real shortfall is reported as a `completeness` warning. A dealer whose ikman shop page is gone (404/410) is marked `shop_gone` in `dealers.csv` and its ads are delisted; a dealer that merely vanishes from a directory listing is still not marked (it stays `listed`).
`brand_claims.csv` statuses depend on the distributors' collected page text **on the machine that ran `seed-resellers`**: without that local database (this machine has only Toyota's) brands found on a non-matching site stay `unlinked`, never `agreed`. The empty `vehicles.csv` / `vehicle_specs.csv` / `price_*.csv` files in each resellers shard are placeholders of the shared layout, not missing data.
