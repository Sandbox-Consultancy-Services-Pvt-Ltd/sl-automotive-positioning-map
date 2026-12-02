# datasets/: published data (committed, generated)

Two independent tracks, each in its own folder, never mixed: `distributors/` (local dealers and brand sites in Sri Lanka) and `manufacturers/` (the global makers).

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
