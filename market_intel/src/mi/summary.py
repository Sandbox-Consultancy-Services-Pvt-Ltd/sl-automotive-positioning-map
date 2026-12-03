"""Terminal report for `mi run`: what was found, fetched, extracted, duplicated, rejected and published.

Everything here is derived from the DB / the objects the pipeline already produces; nothing is estimated. Functions return
plain strings so they can be unit-tested; `Console` only decides what is printed (quiet / normal / verbose)."""
import re
import sys
from urllib.parse import urlsplit
from collections import Counter

STAGES = 6
DOT = " · "


def counts(d, order=None, skip_zero=True) -> str:
    keys = order or sorted(d, key=lambda k: -d[k])
    return DOT.join(f"{k} {d[k]}" for k in keys if d.get(k) or not skip_zero) or "none"


def short_reason(r: str | None) -> str:
    r = re.sub(r"^pattern\s*", "", r or "unknown")
    r = re.sub(r"[\\^$()?]|\[\?&\]", "", r)
    return r.strip("/ ")[:28] or "unknown"


def is_file_event(event, reason) -> bool:
    reason = reason or ""
    return event in ("new_file", "updated_file") or reason.startswith("file") or bool(re.match(r"v\d+ ", reason))


class Console:
    """quiet: only warnings + final line | normal: one line per stage | verbose: also every per-URL outcome."""

    def __init__(self, quiet=False, verbose=False, out=None):
        self.quiet, self.verbose, self.out = quiet, verbose, out or sys.stdout

    def say(self, text):
        if not self.quiet:
            print(text, file=self.out, flush=True)

    def stage(self, n, name, scope, text):
        self.say(f"[{n}/{STAGES}] {name:<8} {scope + '  ' if scope else ''}{text}")

    def warn(self, text):
        print(f"  ! {text}", file=self.out, flush=True)

    def event(self, url, event, reason):
        if self.verbose and event not in ("discovered_new",):
            print(f"      {event:<13} {url}  {('(' + reason + ')') if reason else ''}", file=self.out, flush=True)

    def final(self, text, ok=True, warnings=0):
        print(text, file=self.out, flush=True)

    # --- hooks used by the pretty console; no-ops here so plain/log output is unchanged
    def plan(self, total_sources, track=""):
        pass

    def source(self, index, source_id, kind):
        pass

    def watch(self, fetcher, pipeline):
        pass

    def found(self, kind, text):
        pass

    def skip(self, source_id, why):
        self.say(f"=== {source_id}: skipped, {why} ===")

    def source_done(self, ok=True):
        pass

    def header(self, text):
        self.say("")
        self.say(f"=== {text} ===")

    def report(self, text):
        print(text, file=self.out, flush=True)

    def begin(self, label):
        pass

    def end(self):
        pass

    def progress(self, phase, done, total, url=""):
        pass

    def note(self, text):
        pass


# ------------------------------------------------------------------ stage 1
def discover_summary(con, sid, discovered, errors=(), expects_more=False):
    """-> (line, warnings)"""
    methods = Counter(m for d in discovered for m in d.via.split(","))
    multi = sum(1 for d in discovered if "," in d.via)
    pdfs = sum(1 for d in discovered if d.kind == "pdf" or d.url.lower().split("?")[0].endswith(".pdf"))
    excl = Counter(short_reason(r["exclude_reason"]) for r in con.execute(
        "SELECT exclude_reason FROM source_pages WHERE source_id=? AND status='excluded'", (sid,)))
    by = ", ".join(f"{m} {n}" for m, n in sorted(methods.items(), key=lambda x: -x[1])) or "no method returned anything"
    line = f"{by} → {len(discovered)} unique URLs ({multi} found by >1 method, {pdfs} PDFs listed; more are found via page links)"
    if excl:
        line += f" · excluded {sum(excl.values())} ({', '.join(f'{k} {v}' for k, v in excl.most_common(3))})"
    warns, na = [], []
    for e in errors:   # a 404 on an optional entry point (no feed / not WordPress) is normal, not a problem
        if re.search(r"http (401|403|404)", e) and e.startswith(("sitemap ", "rss ", "wp_rest")):
            na.append("wp_rest (some private post types)" if e.startswith("wp_rest") and not e.startswith("wp_rest types") else e.split()[0].rstrip(":"))
        else:
            warns.append(f"discovery: {e}")
    if na:
        line += f" · not available: {', '.join(sorted(set(na)))}"
    if not discovered:
        warns.insert(0, "nothing discovered: no sitemap/feed/API answered and no seed URLs. Try `mi probe`, or add pages with `mi add-url`.")
    elif expects_more and len(discovered) <= 3:
        warns.insert(0, f"only {len(discovered)} URL(s) found although the whole site was searched: it is probably a JavaScript app or blocks crawlers. "
                        "A valid TAVILY_API_KEY can map and extract such sites; otherwise list its key pages by hand.")
    return line, warns[:4]


# ------------------------------------------------------------------ stage 2
def fetch_summary(con, run_id, http_requests=None, deferred=0):
    pages, files, removed, robots = Counter(), Counter(), 0, Counter()
    for r in con.execute("SELECT event,reason,url FROM url_events WHERE run_id=?", (run_id,)):
        e, why, url = r["event"], r["reason"], r["url"]
        if e in ("discovered_new", "excluded"):
            continue
        if e == "removed":
            removed += 1
        elif "blocked by robots.txt" in (why or ""):
            robots[urlsplit(url).hostname or "?"] += 1
        elif is_file_event(e, why):
            files[{"new_file": "new", "updated_file": "updated", "skipped_dup": "duplicate"}.get(e, e)] += 1
        else:
            pages[{"skipped_dup": "duplicate"}.get(e, e)] += 1
    order = ["new", "updated", "unchanged", "duplicate", "failed", "extract_failed"]
    line = f"pages {counts(pages, order) if pages else 'none fetched'}  |  files {counts(files, order) if files else 'none'}"
    if removed:
        line += f"  |  removed {removed}"
    if robots:
        line += f"  |  blocked by robots.txt {sum(robots.values())}"
    if deferred:
        line += f"  |  deferred by crawl budget {deferred}"
    if http_requests is not None:
        line += f"  |  {http_requests} HTTP requests"
    warns = []
    if robots:
        warns.append(f"{sum(robots.values())} URL(s) were not downloaded because the site's robots.txt forbids bots "
                     f"({', '.join(f'{h} {n}' for h, n in robots.most_common(3))}). We respect robots.txt; ask the site owner or add the data by hand.")
    total = sum(pages.values()) + sum(files.values())
    failed = pages["failed"] + files["failed"]
    if failed and total and failed / total > 0.1:
        warns.append(f"{failed} of {total} fetches failed ({failed * 100 // total}%): see `mi report` / `url_events`; failed fetches never overwrite good data.")
    return line, warns


# ------------------------------------------------------------------ stage 3
def extract_summary(con, sid, spec_stats=None):
    cats = {r[0] or "general": r[1] for r in con.execute(
        "SELECT category,COUNT(*) FROM source_pages WHERE source_id=? AND status='active' GROUP BY 1", (sid,))}
    files = Counter()
    for r in con.execute("SELECT extraction_status FROM dataset_files WHERE source_id=? AND is_current=1", (sid,)):
        st = r[0] or "?"
        files["duplicate" if st.startswith("duplicate_of") else st] += 1
    recs = {r[0]: r[1] for r in con.execute("SELECT record_type,COUNT(*) FROM extracted_records WHERE source_id=? AND is_current=1 GROUP BY 1", (sid,))}
    dealers = con.execute("SELECT COUNT(*) FROM dealers WHERE source_id=? AND is_current=1", (sid,)).fetchone()[0]
    if dealers:
        recs["dealer"] = dealers
    ads = con.execute("SELECT COUNT(*) FROM dealer_stock WHERE source_id=? AND is_current=1 AND status='listed'", (sid,)).fetchone()[0]
    if ads:
        recs["ads"] = ads
    specs = con.execute("SELECT COUNT(*) FROM vehicle_specs WHERE source_id=? AND is_current=1", (sid,)).fetchone()[0]
    if specs:
        recs["specs"] = specs
    pdf = f"{files.get('ok', 0)} with text" + (f" / {files['no_text_layer']} scanned (no text layer, needs OCR)" if files.get("no_text_layer") else "")
    line = f"pages by type: {counts(cats)}  |  PDFs {sum(files.values())}: {pdf}  |  records: {counts(recs)}"
    warns = []
    if spec_stats and recs.get("vehicle"):   # brochure matching only means something for a source that has vehicle pages
        line += f"  |  brochures matched to a model: {spec_stats['files']}" + (f", NOT matched: {spec_stats['unmapped']}" if spec_stats["unmapped"] else "")
        if spec_stats["unmapped"]:
            warns.append(f"{spec_stats['unmapped']} brochure PDF(s) could not be matched to a vehicle page, so no specs were taken from them "
                         "(add the model page to the inbox, or the file name must contain the model name).")
    vehicles = recs.get("vehicle", 0)
    pages_n = sum(cats.values())
    exp = con.execute("SELECT value FROM meta WHERE key=?", (f"expected_items:{sid}",)).fetchone()
    if dealers and exp and int(exp[0]) - dealers > max(2, int(exp[0]) * 0.02):    # the directory states its own total: anything short of it is reported, never hidden
        warns.append(f"completeness: the directory lists {exp[0]} dealers but {dealers} were extracted ({int(exp[0]) - dealers} missing): see `mi report` / url_events.")
    if "vehicle" not in recs and not dealers and not ads and pages_n >= 20:
        warns.append(f"{pages_n} pages collected but no vehicle pages recognised: this site may list specs only inside PDFs or JavaScript widgets.")
    if files.get("no_text_layer"):
        warns.append(f"{files['no_text_layer']} PDF(s) have no text layer, so nothing was extracted from them (OCR not enabled).")
    return line, warns


# ------------------------------------------------------------------ stage 4
def dedupe_summary(con, sid, discovered=None):
    same = con.execute("SELECT COUNT(*) FROM document_aliases a JOIN source_pages p ON p.id=a.page_id WHERE p.source_id=?", (sid,)).fetchone()[0]
    pdf = con.execute("SELECT COUNT(*) FROM dataset_files WHERE source_id=? AND is_current=1 AND extraction_status LIKE 'duplicate_of%'", (sid,)).fetchone()[0]
    parts = {"same URL via several methods": sum(1 for d in discovered if "," in d.via) if discovered else None,
             "pages with identical content at another URL": same, "identical PDFs": pdf}
    return DOT.join(f"{k} {v}" for k, v in parts.items() if v is not None) + "  (each kept once; the alias is remembered)"


# ------------------------------------------------------------------ stages 5-6 (global)
def clean_summary(rep: dict):
    """-> (line, warnings) from publish.build(report=...)."""
    sp, pr = rep["spec_status"], []
    dup = rep["specs_raw"] - rep["specs_rejected"] - rep["specs_out"]
    bits = [f"specs {rep['specs_raw']}→{rep['specs_out']} ({max(dup, 0)} duplicates collapsed, {rep['specs_rejected']} rejected)",
            f"prices {rep['prices_raw']}→{rep['prices_out']} ({rep['prices_rejected']} rejected, {rep['price_ranges']} ranges kept)"]
    if rep["reject_reasons"]:
        bits.append("rejected for: " + ", ".join(f"{k} {v}" for k, v in sorted(rep["reject_reasons"].items(), key=lambda x: -x[1])))
    bits.append(f"spec conflicts {sp.get('conflict', 0)}, auto-resolved {sp.get('resolved', 0)}")
    if rep["boilerplate_blanked"]:
        bits.append(f"site-wide disclaimer removed ({rep['boilerplate_blanked']})")
    warns = []
    for name, old, new in rep.get("shrunk", []):
        warns.append(f"{name} shrank from {old} to {new} rows. If that is not intended, this machine probably has an incomplete database: "
                     "rows of sources it did not collect are kept, but its own sources lost data.")
    if sp.get("conflict"):
        warns.append(f"{sp['conflict']} spec conflict(s) need a human decision: filter vehicle_specs_resolved.csv by status=conflict.")
    if rep["vehicles_flagged"]:
        warns.append(f"{rep['vehicles_flagged']} vehicle row(s) carry quality_flags (see datasets/README.md).")
    return DOT.join(bits), warns


def source_publish_summary(rep: dict, sid: str, out_dir):
    """The PUBLISH line for ONE source, printed as soon as that source is finished and saved."""
    n = (rep.get("shard_rows") or {}).get(sid, {})
    names = {"vehicles.csv": "vehicles", "vehicle_specs.csv": "specs", "price_evidence.csv": "prices", "qa_rejects.csv": "rejects",
             "pages_index.csv": "pages", "files_manifest.csv": "files"}
    line = f"{out_dir}sources/{sid}/  saved: " + DOT.join(f"{label} {n[f]}" for f, label in names.items() if f in n)
    ch = [c.split("/", 1)[1] for c in rep.get("changed_files") or []]
    return line + (f"  \u2192  changed: {', '.join(ch)}" if ch else "  \u2192  no changes (git diff will be empty)")


def publish_summary(rep: dict, out_dir):
    rows = rep["rows"]
    names = {"vehicles.csv": "vehicles", "vehicle_specs_resolved.csv": "specs_resolved", "vehicle_specs.csv": "specs", "price_evidence.csv": "prices",
             "qa_rejects.csv": "rejects", "pages_index.csv": "pages", "files_manifest.csv": "files", "sources.csv": "sources"}
    written = rep.get("written") or []
    line = f"{out_dir}  wrote {len(written)} source folder(s)" + (f" ({', '.join(written[:4])}{', ...' if len(written) > 4 else ''})" if written else "")
    line += "  |  all sources combined: " + DOT.join(f"{n} {rows[f]}" for f, n in names.items() if f in rows)
    untouched = rep.get("untouched") or []
    if untouched:
        line += f"  |  {len(untouched)} other source folder(s) left exactly as committed (collected by others)"
    ch = rep.get("changed_files") or []
    shown = ", ".join(ch[:5]) + (f", +{len(ch) - 5} more" if len(ch) > 5 else "")
    return line + (f"  \u2192  changed: {shown}" if ch else "  \u2192  no changes (git diff will be empty)")
