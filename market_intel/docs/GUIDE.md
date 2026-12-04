# market_intel: developer guide

Collects data from company websites, cleans and de-duplicates it, and publishes small CSV files that the whole team can use.
**You edit one list, run one command, and use the files in `datasets/`.** Distributors (local dealers) and manufacturers (global makers) are two separate tracks, section 2b.

```
registry/inbox_distributors.txt  --(python -m mi go)-->  collect -> extract -> dedupe -> clean/QA -> publish  -->  datasets/*.csv  (committed to git)
```

## 1. One-time setup (about 2 minutes)
Requires Python 3.11+. Run all commands from the `market_intel` folder.

**Windows PowerShell**
```powershell
cd <repo>\market_intel
pip install -r requirements.txt
$env:PYTHONPATH = "src"          # repeat in every new terminal
copy .env.example .env           # optional, see "Tavily key" below
```
**macOS / Linux / Git Bash**
```bash
cd <repo>/market_intel
pip install -r requirements.txt
export PYTHONPATH=src
cp .env.example .env
```
Check it works: `python -m pytest tests -q` (about 80 tests, offline, no network, no API credits).

**Tavily key (optional).** Put `TAVILY_API_KEY=...` in `.env`. It is only needed to look up a company *name*, for JavaScript-only pages,
and for `mi prices`. Never commit `.env` (it is git-ignored).
Every `go` / `run` **checks the key first** (a free call): a rejected key (HTTP 401) is reported in red/yellow and Tavily is skipped for that run, so you are never
left with silently empty results. Tavily use is capped at 900 credits per month by default (free plan = 1,000; change with `TAVILY_MONTHLY_CAP` in `.env`).
Where Tavily is used: **mapping** a site's pages (about 1 credit per 5 URLs at depth 2; each site is mapped at most once per 30 days and stays inside its `scope`),
**extracting** JavaScript-only pages (the Markdown is cleaned: images, tracking pixels and link syntax are removed before it is stored), and **looking up company names**.
Live example: mapping `global.toyota/en/` found the investor-relations, newsroom and sustainability pages (20 URLs for 4 credits).
**The key in `market_intel/.env` must be a key Tavily accepts.** An MCP connection in Claude has its own key and does *not* help the pipeline: the pipeline calls Tavily
itself, so copy the working key into `.env`. Quick free check: see the one-liner in section 7 (Troubleshooting).

## 2. The daily workflow

| Step | What to do |
|---|---|
| 1 | Add what you found to **`registry/inbox_distributors.txt`**, one per line (see below). |
| 2 | `python -m mi go` |
| 3 | Read the terminal report. Fix anything marked `!` or `?`. |
| 4 | `git add market_intel/datasets market_intel/registry/inbox_distributors.txt market_intel/registry/distributors.yaml` (and `registry/inbox_manufacturers.txt`, `registry/manufacturers.yaml` if you used that track) then commit and push. |

### What goes in `registry/inbox_distributors.txt`
```
https://www.tata.lk/                      # a website
tata.lk                                   # a bare domain works too
https://tata.lk/docs/brochure.pdf         # a page or PDF link (kept as an extra URL of its site)
Ceylon Motors                             # a company name (looked up with Tavily)
```
Don't tidy the file. These are ignored automatically: duplicates (including `www`/`http`/trailing-slash/tracking-parameter variants),
blank lines, `# comments`, emails, `ftp://` links, IP addresses, `localhost` and sites already registered.
A **name** is accepted only if the found website's domain contains a word of the name; otherwise it is reported as
`? needs a URL` and nothing is collected for it. Replace that line with the website address.

### Reading the report
In a normal terminal you get a **live progress bar** (percentage, `done/total`, elapsed time, ETA and the URL being fetched), spinners for the
stages without a count, coloured stage lines and a closing summary panel. The bars disappear when a stage ends and leave its summary line.
When output is piped to a file or CI, or you pass `--plain`, the same information is printed as plain text. The ETA is an estimate: unchanged
pages are skipped instantly while new pages take about 1.5 s each, so it can jump.
```
INBOX registry/inbox_distributors.txt: 16 line(s) -> 7 unique entries  (4 duplicate(s) ignored)
  + new source  tata_lk   https://www.tata.lk/
  ? needs a URL: 'Unknown Co' (...)
=== tata_lk  Tata  (baseline) ===
[1/6] DISCOVER  URLs found by sitemap/feed/API, how many were excluded and why
[2/6] FETCH     pages and files: new / updated / unchanged / duplicate / failed
[3/6] EXTRACT   pages by type, PDFs (with text / scanned), structured records
[4/6] DEDUPE    identical content at another URL, identical PDFs
[5/6] CLEAN/QA  rows in -> out, duplicates collapsed, rejects with reasons, spec conflicts
[6/6] PUBLISH   rows per dataset file and which files changed
DONE in 0m41s · 1 source(s) ok · 2 warning(s) · Tavily 1 calls / 1 credits · next: git add ...
```
The six stages run **for each company in turn**, and each company is cleaned and **saved to its own folder as soon as it finishes** (`[6/6] PUBLISH ... saved`), so a long run never keeps finished work waiting for the last company. Only the combined all-companies view is built once, at the very end (`=== all sources ===`, also after Ctrl+C).
| Marker | Meaning | What to do |
|---|---|---|
| `! nothing discovered` | No sitemap, feed or API answered | Run `python -m mi probe --source <id>`; add pages with `add-url`. |
| `! N of M fetches failed` | Site blocked or timed out | Re-run later. Failed fetches never overwrite good data. |
| `! N PDF(s) have no text layer` | Scanned PDFs, nothing extracted | Known limit (no OCR). |
| `! N spec conflict(s)` | Sources disagree | Filter `vehicle_specs_resolved.csv` by `status=conflict`. |
| `? needs a URL` | A name could not be matched to a site | Put its website in `registry/inbox_distributors.txt`. |
| `not available: rss, wp_rest` | The site has no feed or WordPress API | Normal, not an error. |

## 2b. Two tracks: distributors and manufacturers (separate lists, databases and data)
The pipeline runs as two independent **tracks**. They never share a list, a database or an output folder, so their data cannot mix.

| | **distributors** (default) | **manufacturers** |
|---|---|---|
| Who | Local dealers, importers and brand sites in Sri Lanka | The global makers behind the brands (Toyota Motor, BYD, Kia Corporation ...) |
| Your list | `registry/inbox_distributors.txt` | `registry/inbox_manufacturers.txt` |
| Registry | `registry/distributors.yaml` | `registry/manufacturers.yaml` |
| Database + PDFs (git-ignored) | `data/mi.sqlite`, `data/files/` | `data/manufacturers/mi.sqlite`, `data/manufacturers/files/` |
| Published data (in git) | `datasets/distributors/sources/<id>/` | `datasets/manufacturers/sources/<id>/` |
| Run it | `python -m mi go` | `python -m mi go --track manufacturers` |

Every command takes `--track <name>` (default `distributors`): `sources`, `status`, `add`, `run`, `publish`, `check`, `schedule`, `fetch-files` ...
`--db`, `--out` and `--inbox` still override the track's paths.

**How manufacturers differ** (global sites are huge, so they are bounded on purpose):
- **A deep link means "crawl below this path".** `https://global.toyota/en/` crawls only `/en/`, never the other languages or the rest of the site.
  A site root (`https://www.byd.com/`) crawls the whole site by following navigation (3 levels) and Tavily mapping; no giant sitemap downloads.
- **Page budget: 300 pages per source per run**, new and shallow pages first; the rest is picked up on the next runs (the report says `deferred by crawl budget N`).
  Change it with `max_pages:` in `registry/manufacturers.yaml`.
- **Name lookup is global** (no Sri Lanka check): `Toyota Motor Corporation` is accepted when the found domain contains a word of the name.
- **What you get:** pages, PDFs (annual / sustainability / investor reports are typed `report`, brochures `brochure`), and vehicles, specs and prices wherever a page or
  brochure states them (same automatic detection as for distributors, section 4b). Corporate sites often have few model pages: look at `combined/sources.csv` first.
- Optional master data in `registry/manufacturers.yaml` (`country`, `group`, `brands`) shows up in `sources.csv`, which also lists what was actually found per source.

**Where everything lives**
```
market_intel/
  registry/                 WHAT to collect (committed; `add`/`go` edit it)
    distributors.yaml  manufacturers.yaml     the registries, one entry per source
    inbox_distributors.txt  inbox_manufacturers.txt    <- you edit these (two people appending never conflict)
    brand_groups.yaml       brand -> parent group (marked unverified: check before relying on it)
    profiles/               hand-written extraction rules for a few sources (e.g. toyota_lk.yaml)
  data/                     LOCAL STATE, git-ignored: databases + downloaded PDFs, one folder per track. Never delete it: it is what lets a run resume.
  datasets/                 WHAT was collected
    README.md               column dictionary (committed)
    distributors/  manufacturers/      one folder per track
      sources/<source_id>/  COMMITTED: one folder per source, written only by whoever collected it:
                            vehicles.csv vehicle_specs.csv price_evidence.csv price_history.csv qa_rejects.csv pages_index.csv files_manifest.csv SOURCE.json
      combined/             GENERATED locally, git-ignored: all sources together + vehicle_specs_resolved.csv + sources.csv + brands.csv
    market_context/         Sri Lanka market data (registrations, trade, financials): not generated by the pipeline
    CATALOG.md              GENERATED locally, git-ignored: map of everything with a health note per source
  docs/                     this guide
  src/ tests/               the tool
```
**Why this layout:** everything that is committed is *one source's own files*. Two people who collect different sources change different files, so Git never
has to merge them: **no conflicts, no lost data**. The all-sources view is rebuilt from the committed folders by `python -m mi combine` (needs no database).

## 3. Command reference
Always `python -m mi <command> [target] [options]`, from the `market_intel` folder with `PYTHONPATH=src` set.
`--source <id>` picks a source from `registry/distributors.yaml`; if exactly one source is enabled it is the default, otherwise it is required
(except for `go`, `run --all`, `schedule`, `fetch-files`, `publish`, `check`, which work on all sources).

### 3.1 Run the pipeline
| Command | What it does |
|---|---|
| `python -m mi go` | **The one-command pipeline.** Reads `registry/inbox_distributors.txt` -> registers new sites -> collects from every enabled source -> extract -> dedupe -> clean/QA -> publish `datasets/`. |
| `python -m mi go --dry-run` | Reads the inbox and registers new entries, then only *probes* each source. Collects and publishes nothing. |
| `python -m mi go --inbox other.txt` | Use another list file instead of `registry/inbox_distributors.txt`. |
| `python -m mi run --all` | Same pipeline as `go`, without reading the inbox (uses `registry/distributors.yaml` as it is). |
| `python -m mi run --source <id>` | Full pipeline for one source. Picks `baseline` the first time, `monitor` afterwards. |
| `python -m mi run --source <id> --dry-run` | Probe only (see `probe`). |
| `python -m mi schedule` | Repeats the full pipeline for all enabled sources every `interval_min` minutes (default 180), quietly. Ctrl+C to stop. `--source <id>` limits it to one source. |

Output options for `go` and `run`: `--plain` (no colours/bars/spinners), `-q` (warnings and the final line only), `-v` (every URL outcome),
`--with-text` (also write `page_text.jsonl`, about 0.4 MB, to `datasets/`).

### 3.2 See what you have
| Command | What it does |
|---|---|
| `python -m mi sources` | Table of all sources: id, name, enabled, #urls, pages, files, records, last success. |
| `python -m mi status` | The `sources` table plus the last run per source and the `datasets/` row counts. |
| `python -m mi report --source <id>` | Run history for a source (new / updated / unchanged / duplicates / failed per run) and Tavily usage. |
| `python -m mi audit --source <id>` | Completeness audit: pages found by only one discovery method, every exclusion with its reason. |

### 3.3 Add or manage places
| Command | What it does |
|---|---|
| `python -m mi add https://site.lk/` | Add a website to `registry/distributors.yaml`. |
| `python -m mi add "Company Name"` | Look the name up with Tavily (1 credit), list candidates, save one after you confirm. Without a terminal prompt use `--yes N` (candidate number). Needs `TAVILY_API_KEY`. |
| `python -m mi add <url> --name "Display Name" --kind distributor` | Add with an explicit name; `--kind` is `official_company` (default), `distributor`, `marketplace` or `news`. |
| `python -m mi add-url <url> --source <id>` | Add one page or PDF to an existing source (also approves that domain for fetching). |
| `python -m mi probe --source <id>` | Read-only reconnaissance: robots.txt, sitemap, feeds, WordPress API, JavaScript-only warning, estimated URL count. Downloads only robots.txt, sitemaps/feeds and the home page. |
| `python -m mi enable <id>` / `python -m mi disable <id>` | Include/exclude a source from `go`, `run --all` and `schedule`. |

### 3.4 Lower-level steps (normally you don't need these: `go` runs them in order)
| Command | What it does |
|---|---|
| `python -m mi baseline --source <id>` | First full crawl of one source (about 1.5 s per request). Prints raw stats and the run report. |
| `python -m mi monitor --source <id>` | Incremental crawl: unchanged pages are not downloaded again. |
| `python -m mi specs --source <id>` | Extract specs from the downloaded brochure PDFs of a vehicle source into the database. |
| `python -m mi prices --source <id>` | Search third-party price evidence for each vehicle model. **Spends Tavily credits**, so it is never part of `go`. Needs `TAVILY_API_KEY`. |
| `python -m mi qa` | Quality rules only: flags out-of-range specs and bad prices into the `qa_rejects` table. |
| `python -m mi publish` | QA + cleaning -> writes the folders of the sources THIS machine collected (`datasets/<track>/sources/<id>/`) and rebuilds `combined/`. Other sources' folders are never touched. `--with-text` adds page text. |
| `python -m mi combine` | Rebuild `combined/` (all sources together, resolved specs, `sources.csv`) and `CATALOG.md` from the committed folders. **Run it after every `git pull`.** Needs no database. |
| `python -m mi catalog` | Rewrite `datasets/CATALOG.md` only. |
| `python -m mi check` | Verify every source folder still matches its `SOURCE.json` (catches hand edits and partial commits) and report files left by an old version of the tool. |
| `python -m mi fetch-files` | Re-download the PDFs listed in `datasets/files_manifest.csv` into `data/files/` and verify each sha256. `--source <id>` for one source. |

### 3.5 Options (all commands)
| Option | Meaning | Default |
|---|---|---|
| `--source <id>` | Which source (id from `registry/distributors.yaml`) | the only enabled source |
| `--all` | `run`: every enabled source | off |
| `--dry-run` | `run` / `go`: probe only, collect nothing | off |
| `--plain` | `run` / `go`: plain text, no colours, bars or spinners | off (pretty on a terminal) |
| `-q`, `--quiet` | `run` / `go`: warnings + final line only | off |
| `-v`, `--verbose` | `run` / `go`: print every URL outcome | off |
| `--with-text` | `run` / `go` / `publish`: also write `page_text.jsonl` | off |
| `--limit <N>` | `run` / `go`: **test mode**, process at most N pages and N files per source (discovery still runs fully). Combine with `--db <tmp>/db.sqlite --out <tmp>/ds` to test without touching real data. | off |
| `--inbox <file>` | `go`: list file to read | `registry/inbox_distributors.txt` |
| `--name <text>` | `add`: display name | derived from the domain |
| `--kind <kind>` | `add` / `go`: `official_company`, `distributor`, `marketplace`, `news` | `official_company` |
| `--yes <N>` | `add "Name"`: accept search candidate N without prompting | ask |
| `--db <path>` | Database file | `data/mi.sqlite` |
| `--out <folder>` | Folder for the published CSVs | the track's: `datasets/distributors/` or `datasets/manufacturers/` |
| `--track <name>` | `distributors` or `manufacturers`: selects the list, registry, database and output folder | `distributors` |
| `-h`, `--help` | Show all options | |

### 3.6 Exit codes (for scripts and CI)
`0` success | `1` a source failed, `check` found a mismatch, or `fetch-files` had failures | `2` bad config/arguments, unknown source, or a run already active | `3` `add "Name"` saved nothing (needs confirmation or no match).

### 3.7 Recipes (copy and paste)
```powershell
# First time on a new machine
cd <repo>/market_intel; pip install -r requirements.txt; $env:PYTHONPATH = "src"
python -m pytest tests -q                       # sanity check (offline)
python -m mi sources                            # what we collect from
python -m mi go --dry-run                       # look first: nothing is collected

# Normal day: add finds to registry/inbox_distributors.txt, then
python -m mi go
git add datasets registry/inbox_distributors.txt registry/distributors.yaml; git commit -m "Update collected data"; git push sandbox <branch>

# Add a single site quickly, without the inbox
python -m mi add https://www.example.lk/
python -m mi probe --source example_lk
python -m mi run --source example_lk

# Add a brochure or model page you found by hand
python -m mi add-url https://www.example.lk/docs/city.pdf --source example_lk
python -m mi run --source example_lk

# Only refresh one source, quietly, for a log file
python -m mi run --source toyota_lk --plain -q > run.log

# Rebuild the CSVs from the database without crawling
python -m mi publish
python -m mi check

# New teammate: get the shared data and (optionally) the PDFs
git pull
python -m mi check
python -m mi fetch-files

# Something looks wrong with one source
python -m mi probe --source <id>
python -m mi report --source <id>
python -m mi audit --source <id>
python -m mi run --source <id> -v               # every URL outcome with its reason

# Leave it running unattended (re-collects and re-publishes every 3 hours)
python -m mi schedule
```

## 4. What you get: `datasets/<track>/`
Small, cleaned, deterministic CSVs. Re-running on unchanged data gives an **empty git diff**.

**Committed, one folder per source: `sources/<source_id>/`** (only that source's rows; `source_id` is in every row)

| File | Use it for |
|---|---|
| `vehicles.csv` | One row per model page found. |
| `vehicle_specs.csv` | Specs with the PDF, page and sentence each value came from. |
| `price_evidence.csv` | Prices with source and date; ranges keep low and high. |
| `qa_rejects.csv` | Records excluded and why. Nothing is silently dropped. |
| `pages_index.csv`, `files_manifest.csv` | Coverage: every URL and PDF seen (with sha256). |
| `SOURCE.json` | Row counts and hashes of this source's files, so hand edits are detected. |

**Generated by `python -m mi combine` (or `go`), git-ignored: `combined/`** (the same tables for all sources together, plus)

| File | Use it for |
|---|---|
| `vehicle_specs_resolved.csv` | **Start here for analysis.** One row per model and spec across all sources, with `status` agreed / resolved / conflict. |
| `sources.csv` | The master list: who, kind, country, brands found, and how many pages / files / vehicles / specs / prices each source has (shows gaps). |

Column meanings, cleaning rules and known caveats: [`datasets/README.md`](datasets/README.md). `datasets/CATALOG.md` (generated) maps everything.

**Cleaning applied automatically:** text normalised, exact duplicates collapsed, out-of-range values and hire/rental "prices" rejected,
conflicting specs flagged (never guessed), price ranges kept, site-wide disclaimer text removed (per source).

## 4b. How vehicles, specs and prices are found (all sources, automatically)
No per-site setup is needed. For every page a source collects, the pipeline decides whether it is a **vehicle page** and, if so, writes one row to `vehicles.csv`:
- **Accepted when** the page states at least 3 different hard specs (engine cc, kW/hp, Nm, kWh, range, fuel tank, seats ...), **or** its URL is a model-detail URL
  (`/product/x`, `/vehicle/x`, `/models/x` ...) and it states at least one spec or links a brochure, **or** it links a brochure whose file name carries the model
  name (`Kia-EV5.pdf` for "EV5"). Dealer pages are mostly marketing text, so the brochure PDF is often the real source of specs.
- **Never accepted:** home pages, index pages, services, blog/news posts (by page type or URL), headlines, and pages where the brand cannot be identified.
- **Brand** comes from `registry/distributors.yaml`, else the page title, the URL, or the domain (`mazdalanka.lk` is Mazda). If it cannot be determined the page is skipped.
- **Model name** is cleaned from the title (`KIA Carnival 1.6L TURBO HYBRID` becomes `Carnival`); a generic title falls back to the URL (`/models/macan/` is `Macan`).
- **Price** only if the page states one between Rs 1 M and 150 M; with several, the lowest is used and `price_note` says so. Nothing is ever estimated.
- **Specs** are read from the brochure PDFs and carry the PDF, page number and the sentence they came from. A brochure is matched to a model when the vehicle page
  links it (high confidence) or the model's identifying words appear in the file name (medium; trim words like "Dynamic"/"Premium" are ignored).
  A brochure that fits several models, or none, is **not** attached to a guess: the run reports `brochures NOT matched: N`.
- **Charger ratings are separate:** `charging_kw` (on-board / DC charger) is never mixed into `power_kw` (motor).
- **Known limits:** scanned PDFs without a text layer give no specs (no OCR); a brochure covering many variants yields several values per spec (`conflict` /
  `resolved` rows); variant pages of one model (Atto 1 Dynamic / Premium) get separate keys.

- **A distributor that sells one brand but never says so on its pages** (Sathosa Motors sells Isuzu): set `brand: Isuzu` on the source in `registry/distributors.yaml` **before its first run**;
  without it those pages are skipped rather than guessed. Pages that name the brand (title, URL or domain) need nothing.
- **Improvements reach data you already collected.** The extractor has a version; when it changes, each source's stored pages are re-read **once** on the next run
  (one request per page, even if the page itself did not change), so a teammate's older database fills in without any manual step. Test runs (`--limit`) and
  crawl-budget runs do not finish that pass, so it simply continues on the next run.

**Check a new site quickly:** `python -m mi run --source <id> --limit 15 --db <tmp>/db.sqlite --out <tmp>/ds`, then open `<tmp>/ds/combined/vehicles.csv`.

## 5. What is and isn't in git
| In git (share) | Local only (git-ignored) |
|---|---|
| `inbox*.txt`, `registry/distributors.yaml`, `registry/manufacturers.yaml`, `datasets/`, all code and tests | `data/` (raw SQLite databases and PDFs, one folder per track), `.env`, `exports/` |

A teammate who pulls gets the cleaned data immediately. The raw DB and PDFs are regenerable: `go` rebuilds the DB, `fetch-files` restores PDFs.

## 5b. Working as a team: no conflicts, no lost data
Every developer has their own database and publishes only **the sources they collected**. Because each source has its own folder, `git pull` and `git merge` never
conflict on data, and nobody can overwrite anybody else's source.

**Routine (every time):**
1. `git pull` (or `git fetch` + merge; never resolve data files by hand).
2. `python -m mi combine`: rebuild the all-sources view from what you just pulled (no database needed).
3. Add your finds to `registry/inbox_distributors.txt`, run `python -m mi go`.
4. `git add market_intel/datasets market_intel/registry/inbox_distributors.txt market_intel/registry/distributors.yaml`, commit, push.

**The rules that make it safe**
- **One collector per source.** The only way to get a data conflict is two people publishing the *same* source from different databases. Agree who owns which
  source (e.g. split `registry/inbox_distributors.txt` by brand); the other person just pulls.
- **You only write the sources you collected successfully on your machine.** A source you only partly collected (interrupted, failed) never overwrites the committed one.
  The PUBLISH line says what happened: `wrote 2 source folder(s) (kia_lk, honda_lk) | ... | 31 other source folder(s) left exactly as committed`.
- **`inbox*.txt`, `registry/distributors.yaml`, `registry/manufacturers.yaml` merge automatically** (`merge=union` in `.gitattributes`): two people adding different lines keep both. If both
  register the same site the entry appears twice and the tool merges it silently.
- **Generated files are never committed** (`combined/`, `CATALOG.md` are git-ignored), because they would change on every publish and conflict.
- **A big drop is flagged:** if one of your source files loses more than half of its rows you get a `! ... shrank from N to M rows` warning. Don't commit until you know why.
- **Ctrl+C is safe.** Every company is saved the moment it finishes, so the ones already done are kept. The interrupted company is recorded as `interrupted`
  (never as a success), and the same command continues next time.
- **Never "Sync Changes"/pull a branch whose history was rewritten**, and never edit `datasets/` by hand: `python -m mi check` flags hand edits.
- **Vehicles, specs and prices are detected automatically** on every source (section 4b). They are only as good as what the site publishes: check `quality_flags` and the
  `status` of `vehicle_specs_resolved.csv` before using a number.

## 6. Rules and limits
- **Be polite.** One request every 1.5 s per site, robots.txt respected, only allowed domains, private/local addresses blocked. Don't weaken these.
- **`name` in `registry/distributors.yaml` is the database key**: it must be unique and renaming a source starts a fresh baseline.
- **Auto mode doesn't follow links.** A site with no sitemap, feed or WordPress API yields only the URLs you list; add its key pages.
- **Vehicle detection is automatic but conservative** (section 4b). Switch it off for a source with `extract: []` in `registry/distributors.yaml`. Toyota keeps its hand-tuned profile in `config/sources/toyota_lk.yaml`.
- Don't hand-edit `datasets/*.csv`; regenerate with `go` (or `python -m mi publish`). Run `check` if unsure.
- Before pushing code changes: `python -m pytest tests -q` must pass. Tests never use real API keys or the network.
- Chatbot/RAG is out of scope; the collector's job is accurate, complete, clean data.

## 7. Troubleshooting
| Symptom | Fix |
|---|---|
| `ModuleNotFoundError: mi` | Set `PYTHONPATH=src` in this terminal (see setup). |
| `ModuleNotFoundError: rich` / `fitz` / ... | `pip install -r requirements.txt`. Without `rich` the output simply falls back to plain text. |
| `error: pass --source <id>` | More than one source is enabled: use `--source <id>`, or use `go` / `run --all`. |
| `add "Name"` shows candidates but saves nothing | Not an interactive terminal: add `--yes 1` (candidate number), or put the website in `registry/inbox_distributors.txt`. |
| `needs TAVILY_API_KEY` | Add the key to `.env`, or use the website URL instead of a name. |
| `skipped: another run is active` | A previous run is still going; a crashed run's lock frees itself after 2 hours. |
| `check` reports a mismatch | Someone edited `datasets/` by hand: re-run `python -m mi go`. |
| Garbled characters (`â€“`) in PowerShell | Only display; the files are valid UTF-8. Open them in VS Code. |
| Source returns almost nothing | Probably JavaScript-rendered: set a valid `TAVILY_API_KEY`, or add the site's key pages with `add-url`. |
| `Tavily REJECTED the API key (HTTP 401)` | The key in `.env` is invalid or revoked. Create a new one at https://app.tavily.com and replace the value. |
| Check the Tavily key without spending credits | `python -c "from mi import cli; from mi.tavily import Tavily; from mi.db import connect; import tempfile; cli.load_env(); t=Tavily(connect(tempfile.mkdtemp()+'/t.sqlite')); print(t.verify()[1])"` prints `Tavily key accepted: N of 1000 credits used` or `REJECTED`. "missing API key" from Tavily means no key was sent; "missing or invalid" means the key reached Tavily and was refused. |
| `N URL(s) ... robots.txt forbids bots` | The site tells crawlers not to fetch those URLs. We obey it. (A CDN that answers `403 AccessDenied` for robots.txt just has no robots.txt and is crawled.) |
| Want a quick safe trial of a site | `python -m mi run --source <id> --limit 10 --db $TMP/db.sqlite --out $TMP/ds` (use any temp folder). |

**How much a source collects ("everything we can find").** Auto mode combines: sitemap, WordPress API, RSS, **following the site's own navigation links**
(2 levels, up to 30 pages), Tavily site mapping (when the key is valid), and every URL you list. On the first live test, `kia.lk` went from the 13 pages
listed in the inbox to 524 discovered URLs.

## 8. Where the code is
`src/mi/`: `cli.py` (commands) · `inbox.py` (inbox parsing) · `registry.py` + `config.py` (registry/distributors.yaml) · `runner.py` + `summary.py` (pipeline + report) ·
`pipeline.py`, `discover.py`, `http.py`, `safety.py` (crawling) · `datasets/publish.py`, `qa.py`, `restore.py` (cleaning + output) · `probe.py`.
Add a new source type of structured data in `extract.py`; tune one site in `config/sources/<profile>.yaml`. More detail: [`README.md`](README.md).


## Stopping, restarting and not collecting twice

- **Finished sources are skipped.** A source that completed fully within the last **30 days** is not touched when you run `go` again (no requests, no Tavily credits). The terminal shows `skip <id> ...` and counts it as ALREADY FRESH.
- **A stopped run continues.** If you press Ctrl+C, close the terminal or the machine crashes, the next `go` carries on from the pages already stored instead of discovering the site again. It only does so for 72 hours; after that it starts that source fresh.
- **A killed run does not block you.** A run silent for 15 minutes counts as dead and is taken over automatically.
- **An improved extractor re-reads everything once.** After a `git pull` that changes how pages are read, sources are NOT skipped even if recent, so old pages benefit from the improvement.
- **Overrides:** `--fresh` starts every source from the beginning; `--window HOURS` changes the 30-day window for one run; `fresh_hours:` in a registry entry changes it for one source.
- Unchanged pages are still skipped inside a run, and a price that changes is **added** to `price_history.csv`, never overwritten.


## Run it anywhere (any device, any time)
Nothing here depends on one person's laptop. Pick the part that fits the device:

| What | Command (from `market_intel/`, `PYTHONPATH=src`) | Needs | Notes |
|---|---|---|---|
| Free public APIs: OpenStreetMap charging stations / car dealers, World Bank indicators, UN Comtrade (latest year) | `python -m mi enrich` (or `enrich osm,worldbank,comtrade`) | internet only, no keys, no Tavily credits | Safe to repeat: only missing rows are added; one failing API never stops the others. Also runs on GitHub: **Actions -> Refresh public data -> Run workflow** (monthly too) and opens a PR. |
| Website scraping (brands, dealers, ikman stock) | `python -m mi go` / `go --track resellers` / `go --track manufacturers` | a device the sites accept; Tavily key for JS-only pages | Resumable. Ikman ad pages are read in batches of `detail_cap` (1500) per run, vehicle categories only; ads read by an older parser are re-read once automatically (`DETAIL_REV`). Repeat the run until `with fuel` / `with model` in `CATALOG.md` stops growing. |
| Scanned brochures (OCR) | nothing extra: `go` does it | `pip install -r requirements.txt` (includes `rapidocr-onnxruntime`) | After specs are built, a PDF without a text layer is read page by page (cached in `data/ocr_cache/`), status `ok_ocr`. Without the package they stay `no_text_layer`. On a device that did not download the PDFs: `python -m mi fetch-files`, then `python -m mi specs --source <id>`, then `python -m mi publish`. |
| Refresh the map of everything | `python -m mi combine` then `python -m mi catalog` | the committed shards | `enrich` does both. `datasets/CATALOG.md` lists every table (distributors, resellers, manufacturers, market_context) with row counts and empty columns. |

Rule of thumb: collect on whichever device works, `git pull`, run `python -m mi enrich` (or just `combine` + `catalog`), and read `CATALOG.md` to see what is still thin.
