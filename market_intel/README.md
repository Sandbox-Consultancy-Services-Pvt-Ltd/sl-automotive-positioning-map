# market_intel — generic incremental web-data collector

> **New here? Read [GUIDE.md](GUIDE.md)**: setup, every command, how to read the report, troubleshooting.
>
> A third track, **resellers** (dealer / showroom directories: `registry/resellers.yaml`, `python -m mi go --track resellers`, `python -m mi seed-resellers <xlsx> --track resellers`), is described at the end of [datasets/README.md](datasets/README.md).
>
> Two separate tracks: **distributors** (local dealers; `inbox.txt`, `python -m mi go`) and **manufacturers** (global makers; `inbox_manufacturers.txt`, `python -m mi go --track manufacturers`).
> Published data is one folder per source (`datasets/distributors/sources/<id>/`, `datasets/manufacturers/sources/<id>/`), so two people collecting different sources never get a Git conflict.
> After every `git pull` run `python -m mi combine` to rebuild the all-sources view (`combined/`, `CATALOG.md`: generated, git-ignored).

Collects accurate, versioned data from websites into SQLite (`data/mi.sqlite`, git-ignored). First source: Toyota Lanka.
**What is shared in git:** only the small cleaned snapshot in [`datasets/`](datasets/README.md) (~150 KB, with a data dictionary). The raw DB and the ~250 MB of PDFs stay local and are regenerable.
Chatbot/RAG is **out of scope**; `content_blocks` stores heading-level, hashed, chunk-ready text so RAG can be added later.

## How it keeps cost and noise low
1. **Free discovery**: sitemap → WordPress REST (every post type, paginated, + PDF media) → RSS. Tavily Map only if configured.
2. **Hints decide what to fetch** (sitemap `lastmod`, REST `modified`, ETag/304, HEAD size) — **content SHA-256 decides if it changed**.
3. Only the page's **main content** is hashed (menus/footers ignored), so boilerplate edits never create versions.
4. Unchanged run ⇒ zero page downloads (one cheap HEAD per hint-less file). Every `verify_interval_hours` pages are re-fetched anyway as a safety net.
5. **Tavily** (optional, `TAVILY_API_KEY`) is a batched fallback only for pages that return thin/JS-only content; every call + credits (`include_usage`) is logged in `api_calls`.

## The simple way: one list, one command
1. Put everything you find in **[`inbox.txt`](inbox.txt)**, one per line: websites, page/PDF links, or company names. No need to tidy it
   (duplicates, `www`/`http` differences, tracking params, e-mails, notes and junk are ignored automatically).
2. Run (from `market_intel/`):
```powershell
$env:PYTHONPATH = "src"
python -m mi go
```
`go` reads the inbox, registers only what is new, collects from every enabled source, cleans, de-duplicates and writes the final data to
**`datasets/`** (the only thing you commit). Re-running is safe: known entries are skipped and unchanged pages are not downloaded again.
A company **name** is looked up with Tavily (needs `TAVILY_API_KEY`) and accepted only if the site's domain contains a word of the name;
otherwise it is listed as `needs a URL` and never guessed. Real report for a deliberately messy list:
```
INBOX inbox.txt: 16 line(s) -> 7 unique entries  (4 duplicate(s) ignored)
  + new source  tata_lk                  https://www.tata.lk/
  + new source  ceylonmotors_lk          https://www.ceylonmotors.lk/
      (name 'Ceylon Motors' -> https://www.ceylonmotors.lk/)
  + 3 extra page/PDF URL(s) added
  = already known: toyota_lk, Toyota Lanka
  - ignored line 8 'contact: info@tata.lk': not a website or a company name
  - ignored line 12 'ftp://old.lk/file': unsupported link type ftp://
  - ignored line 13 'http://192.168.1.4/admin': not a website or a company name
  - ignored line 14 'localhost:8000': not a website or a company name
  - ignored line 15 '-----': not a website or a company name
  ? needs a URL: 'Unknown Co' (no website whose domain matches the name: add its URL (closest: random-blog.com))
```

## Step by step (optional, for finer control)
```bash
cd market_intel
pip install -r requirements.txt
set PYTHONPATH=src                          # PowerShell: $env:PYTHONPATH="src"

python -m mi sources                        # 1. what we collect from (sources.yaml)
python -m mi add https://example.lk/        # 2. add a website   (or: python -m mi add "Company Name"  -> Tavily lookup, you confirm)
python -m mi add-url https://example.lk/brochure.pdf --source example_lk   #    add one page / PDF you found by hand
python -m mi probe --source example_lk      # 3. look first: robots, sitemap, feeds, JS-only warning (downloads no site pages)
python -m mi run --source example_lk        # 4. collect -> extract -> dedupe -> clean/QA -> publish, with a live report  (--all = every enabled source)
python -m mi status                         # last run per source + dataset sizes
git add market_intel/datasets && git commit # 5. share: the CSV diff shows exactly what changed
```
`run` flags: `--dry-run` (probe only) · `-q` (warnings + final line) · `-v` (every URL outcome) · `--with-text` (also write page text, ~0.4 MB).
`run` picks `baseline` the first time and `monitor` afterwards; unchanged data means zero page downloads and an empty git diff.

### What the terminal shows
Real output from the offline test site (5 pages, 1 PDF, 2 pages with identical content); a real site just has bigger numbers:
```
=== fake  Fake Shop  (baseline) ===
[1/6] DISCOVER sitemap 5 → 5 unique URLs (0 found by >1 method, 0 PDFs listed; more are found via page links) · excluded 1 (login 1) · not available: rss, wp_rest
[2/6] FETCH    pages new 3 · duplicate 1  |  files new 1  |  10 HTTP requests
[3/6] EXTRACT  pages by type: general 3 · vehicle 1  |  PDFs 1: 1 with text  |  records: vehicle 1
[4/6] DEDUPE   same URL via several methods 0 · pages with identical content at another URL 1 · identical PDFs 0  (each kept once; the alias is remembered)

=== all sources ===
[5/6] CLEAN/QA specs 0→0 (0 duplicates collapsed, 0 rejected) · prices 0→0 (0 rejected, 0 ranges kept) · spec conflicts 0, auto-resolved 0
[6/6] PUBLISH  datasets/  vehicles 1 · specs_resolved 0 · specs 0 · prices 0 · rejects 0 · pages 5 · files 1  →  changed: files_manifest.csv, pages_index.csv, price_evidence.csv, qa_rejects.csv, vehicle_specs.csv, vehicle_specs_resolved.csv, vehicles.csv

DONE in 0m00s · 1 source(s) ok · 0 warning(s) · Tavily 0 calls / 0 credits · next: git add market_intel/datasets && git commit
```
Problems are printed as `! warning` lines (nothing discovered, >10% failed fetches, scanned PDFs, spec conflicts…), also in `-q` mode.
Nothing is dropped silently: excluded URLs keep their reason, rejected rows go to `datasets/qa_rejects.csv`, duplicates are counted per layer.

### Add a place / company
Everything lives in **[`sources.yaml`](sources.yaml)** (one entry per website; edit by hand or with `mi add`). Fields: `id`, `name`, `kind`
(`official_company | distributor | marketplace | news`), `urls`, `extra_urls`, `extract: [vehicle]` (optional structured extractor), `profile`
(optional tuning file `config/sources/<profile>.yaml`: exclude patterns, category rules), `enabled`.
A site with no profile runs in auto mode (sitemap + RSS + WordPress API when present, plus your `urls` as seeds). **Structured specs/prices exist
only for vehicles** (`extract: [vehicle]`); other sites still produce cleaned pages, PDFs and the page/file indexes. New extractors go in `src/mi/extract.py`.
`mi add "Name"` costs 1 Tavily search, lists candidates (social / used-car sites filtered out) and saves **only after you confirm**
(`--yes N` for scripts; without a terminal it never saves unconfirmed). Hosts are validated (http/https, no private addresses) and every fetch
still passes the domain allowlist, SSRF check and robots.txt.

### Other commands
```bash
python -m mi baseline | monitor | report | audit | schedule   # lower-level steps (single source), schedule = loop every interval_min
python -m mi specs | prices                                    # prices spends Tavily credits, so it is not part of `run`
python -m mi qa | publish | check | fetch-files                # QA only | clean+write datasets/ | verify datasets/ | restore PDFs (per-source allowlist)
python -m pytest tests -q                                      # 80 tests on a fake site (no network)
```
Notes: `name` in `sources.yaml` is the database key (unique; renaming starts a fresh baseline). Auto mode does **not** follow links: a site with no sitemap/RSS/WordPress API yields only the URLs you list (`probe` warns). `schedule` runs the same full pipeline unattended.
Never commit `data/` or `.env` (copy `.env.example` to `.env` for the optional Tavily key). `datasets/` is the only thing shared: see [datasets/README.md](datasets/README.md).

## Database (SQLite, unique constraints make ingestion idempotent)
`sources` · `source_pages` (UQ source+url; hints, etag, hash, status, miss_count) · `documents` (UQ page+version; history kept, `change_summary` diff)
· `document_aliases` (same content at another URL → provenance kept, no duplicate doc) · `content_blocks` · `dataset_files` (UQ url+sha256, versions)
· `extracted_records` (validated JSON; price/price_type/observed_at; never invented) · `runs` (unique active-run lock, stale-lock recovery)
· `url_events` (every URL gets an outcome + reason) · `api_calls` (Tavily usage).

## Safety
Domain allowlist, SSRF block (private/loopback/link-local, re-checked on every redirect), robots.txt, per-host delay, timeouts,
retry with exponential backoff (5xx/timeouts only), failed fetches never overwrite the last good version.
