"""CLI:  python -m mi <command> [--source id]   (go run status sources add add-url probe enable disable | baseline monitor report audit schedule | specs prices qa publish check fetch-files)"""
import argparse
import os
import sys
import time
from pathlib import Path

from mi import report
from mi.config import RegistryError, get_source, load_registry
from mi import tracks
from mi.catalog import write_catalog
from mi.db import connect
from mi.envfile import load_env_file
from mi.pipeline import Pipeline, RunLocked
from mi.runner import make_fetcher
from mi.ui import make_console
from mi.tavily import Tavily

ROOT = Path(__file__).resolve().parents[2]  # market_intel/


ENV_STATUS = {"found": False, "set": [], "empty": []}


def load_env():
    """Fill os.environ from market_intel/.env (tolerant of BOM, quotes, `export`, empty shell variables). See envfile.py."""
    ENV_STATUS.update(load_env_file(ROOT / ".env"))


def tavily_status(enabled: bool) -> str:
    """One line telling the user whether Tavily is usable and, if not, exactly where we looked (never prints the key)."""
    if enabled:
        return "Tavily: API key found (company names can be looked up)"
    where = ROOT / ".env"
    if not ENV_STATUS["found"]:
        why = f"{where} does not exist"
    elif "TAVILY_API_KEY" in ENV_STATUS["empty"]:
        why = f"TAVILY_API_KEY in {where} has no value"
    else:
        why = f"no TAVILY_API_KEY line in {where}"
    return f"Tavily: NO API key found ({why}; shell variable also unset). Websites work without it; company names need it."


def run_once(cfg, db_path, kind):
    con = connect(db_path)
    f = make_fetcher(cfg)
    tav = Tavily(con)
    try:
        stats = Pipeline(con, cfg, f, tav if tav.enabled else None, data_dir=Path(db_path).parent, kind=kind).run()
    finally:
        f.close()
    return con, stats


def default_source():
    on = [c["id"] for c in load_registry() if c["enabled"]]
    if len(on) != 1:
        raise RegistryError(f"pass --source <id>; enabled sources: {', '.join(on) or 'none'}")
    return on[0]


def seed_cmd(a):
    """seed-resellers <xlsx>: load the hand-collected sheet (dealers + brand->distributor claims), cross-check the claims, publish its shard."""
    from mi import seed
    from mi.config import load_registry as _load
    from mi.datasets.publish import build, collected_here
    from mi.datasets.qa import run_qa
    if a.tr.name != "resellers":
        print("error: seed-resellers belongs to the resellers track (add --track resellers)", file=sys.stderr)
        return 2
    if not a.target or not Path(a.target).exists():
        print("error: give the path to the xlsx, e.g.  python -m mi seed-resellers \"../private_notes/RawData/Sri Lanka Vehicle Resellers.xlsx\" --track resellers", file=sys.stderr)
        return 2
    reg = load_registry()
    con = connect(a.db)
    dist = tracks.resolve("distributors")
    dist_cfgs = _load(dist["registry"])
    print(seed.run_seed(con, a.target, dist["out"], dist_cfgs, dist_db=dist["db"]))
    ids_by_name = {c["name"]: c["id"] for c in reg}
    print("published:", build(con, a.out, ids_by_name=ids_by_name, owned={seed.SEED_SOURCE_ID}, keep_ids={c["id"] for c in reg}, sources_meta=reg))
    return 0


def data_cmd(a):
    """Commands on the shared datasets/ folder (all sources): qa, publish, check, fetch-files."""
    from mi.datasets.publish import build, check, collected_here, combine, migrate_legacy
    from mi.datasets.qa import run_qa
    from mi.datasets.restore import fetch_files
    reg = load_registry()
    if a.cmd == "qa":
        print(run_qa(connect(a.db)))
    elif a.cmd == "publish":     # raw DB -> QA -> cleaned, deterministic CSVs in datasets/ (the folder that is committed)
        con = connect(a.db)
        print("qa:", run_qa(con))
        ids_by_name = {c["name"]: c["id"] for c in reg}
        print("published:", build(con, a.out, source_name=", ".join(c["name"] for c in reg), with_text=a.with_text, ids_by_name=ids_by_name,
                                  owned=collected_here(con, ids_by_name), keep_ids={c["id"] for c in reg}, sources_meta=reg))
        if Path(a.out).name in tracks.TRACKS:
            write_catalog(Path(a.out).parent)
    elif a.cmd == "combine":     # all-sources view from the committed per-source folders: no database needed (run it after `git pull`)
        meta = {c["id"]: c for c in reg}
        migrate_legacy(a.out, meta)
        rows = combine(a.out, reg)
        print("combined:", rows)
        if Path(a.out).name in tracks.TRACKS:
            write_catalog(Path(a.out).parent)
    elif a.cmd == "catalog":
        print("written:", write_catalog(Path(a.out).parent))
    elif a.cmd == "check":
        problems = check(a.out)
        print("; ".join(problems) if problems else "every source folder matches its SOURCE.json")
        return 1 if problems else 0
    elif a.cmd == "fetch-files":  # each source is fetched with ITS OWN domain allowlist; --source limits it to one
        chosen = [get_source(a.source)] if a.source else reg
        if not (Path(a.out) / "combined" / "files_manifest.csv").exists():
            combine(a.out, reg)                                   # the manifest lives in the generated combined/ view
        total = {}
        for c in chosen:
            f = make_fetcher(c)
            try:
                stats = fetch_files(f, Path(a.out) / "combined" / "files_manifest.csv", Path(a.db).parent / "files", source_id=c["id"])
            finally:
                f.close()
            print(f"{c['id']}: {stats}")
            for k, v in stats.items():
                total[k] = total.get(k, 0) + v
        return 1 if total.get("failed") or total.get("hash_mismatch") else 0
    return 0


def schedule_cmd(a):
    """Unattended loop: the SAME full pipeline as `run` (collect -> clean -> publish), quiet except warnings. Ctrl+C to stop."""
    from mi.runner import run_sources
    from mi.summary import Console
    cfgs = [get_source(a.source)] if a.source else [c for c in load_registry() if c["enabled"]]
    if not cfgs:
        raise RegistryError("no enabled sources to schedule")
    every = min(c["interval_min"] for c in cfgs)
    print(f"scheduling {', '.join(c['id'] for c in cfgs)} every {every} min: full pipeline, datasets/ refreshed each time (Ctrl+C to stop)")
    while True:
        try:
            run_sources(cfgs, a.db, a.out, Console(quiet=True))
        except Exception as e:   # keep the loop alive; details are in runs / url_events
            print("run failed:", type(e).__name__, e, file=sys.stderr)
        time.sleep(every * 60)


def go_cmd(a):
    """THE command: read inbox.txt -> register new sites -> collect -> clean -> publish datasets/."""
    from mi import inbox
    path = Path(a.inbox)
    if not path.exists():
        raise RegistryError(f"{path} not found: create it and list websites / company names, one per line")
    con = connect(a.db)
    tav = Tavily(con)
    verdict, vmsg = tav.verify() if tav.enabled else (False, tavily_status(False))
    if verdict is False:
        tav.key = ""                                   # rejected or missing: do not waste calls on it this run
    rep = inbox.sync(path.read_text(encoding="utf-8"), tavily=tav if tav.enabled else None, kind=a.kind,
                     no_tavily_reason=vmsg if verdict is False else None, local=a.tr.local, crawl_scoped=a.tr.crawl_scoped)
    console = make_console(a.quiet, a.verbose, a.plain)
    if not a.quiet:
        console.report(inbox.format_report(rep, path.name))
        console.say(vmsg)
    elif verdict is False:
        console.warn(vmsg)
    a.announced_tavily = True
    a.all = True
    return run_cmd(a, console)


def run_cmd(a, console=None):
    """The one command: collect -> extract -> dedupe -> clean/QA -> publish, with a live terminal report."""
    from mi.probe import format_probe, probe
    from mi.runner import run_sources
    console = console or make_console(a.quiet, a.verbose, a.plain)
    if a.all:
        cfgs = [c for c in load_registry() if c["enabled"]]
        if not cfgs:
            raise RegistryError("no enabled sources; add one with: python -m mi add https://site.lk/")
    else:
        cfgs = [get_source(a.source or default_source())]
    for c in cfgs:
        c["limit"] = a.limit
    if a.dry_run:                                   # look, don't collect
        for c in cfgs:
            f = make_fetcher(c)
            try:
                print(format_probe(probe(c, f)))
            finally:
                f.close()
        return 0
    res = run_sources(cfgs, a.db, a.out, console, with_text=a.with_text, announced_tavily=getattr(a, "announced_tavily", False),
                      force=a.fresh, window_hours=a.window)
    return 0 if res["ok"] else 1


def registry_cmd(a):
    from mi import registry
    if a.cmd in ("enable", "disable"):
        if not a.target:
            raise RegistryError(f"usage: python -m mi {a.cmd} <source id>")
        registry.set_enabled(a.target, a.cmd == "enable")
        print(f"{a.target}: {'enabled' if a.cmd == 'enable' else 'disabled'}")
    rows, db = [], Path(a.db)
    con = connect(db) if db.exists() else None
    for c in load_registry():
        pages = files = recs = 0
        last = "never run"
        if con is not None:
            s = con.execute("SELECT id,last_success_at FROM sources WHERE name=?", (c["name"],)).fetchone()
            if s:
                pages = con.execute("SELECT COUNT(*) FROM source_pages WHERE source_id=? AND status='active'", (s["id"],)).fetchone()[0]
                files = con.execute("SELECT COUNT(DISTINCT source_url) FROM dataset_files WHERE source_id=?", (s["id"],)).fetchone()[0]
                recs = con.execute("SELECT COUNT(*) FROM extracted_records WHERE source_id=? AND is_current=1", (s["id"],)).fetchone()[0]
                last = s["last_success_at"] or "never succeeded"
        rows.append((c["id"], c["name"], "yes" if c["enabled"] else "NO", len(c["urls"]) + len(c["extra_urls"]), pages, files, recs, last))
    head = ("id", "name", "enabled", "urls", "pages", "files", "records", "last success")
    w = [max(len(str(r[i])) for r in rows + [head]) for i in range(len(head))]
    for r in [head] + rows:
        print("  ".join(str(x).ljust(w[i]) for i, x in enumerate(r)))
    if a.cmd == "status":
        import json
        if con is not None:
            for r in con.execute("SELECT s.name,r.kind,r.status,r.started_at,r.stats_json FROM runs r JOIN sources s ON s.id=r.source_id "
                                 "WHERE r.id IN (SELECT MAX(id) FROM runs GROUP BY source_id)"):
                st = json.loads(r["stats_json"] or "{}")
                print(f"last run {r['name']}: {r['kind']} {r['status']} at {r['started_at']} - "
                      + ", ".join(f"{k} {st[k]}" for k in ("new", "updated", "unchanged", "skipped_dup", "failed", "new_file") if st.get(k)))
        mp = Path(a.out) / "combined" / "MANIFEST.json"
        if mp.exists():
            m = json.loads(mp.read_text(encoding="utf-8"))
            print(f"datasets ({m['generated_at']}): " + ", ".join(f"{k[:-4]} {v['rows']}" for k, v in m["files"].items()))
        else:
            print("datasets: no combined view yet (python -m mi go to collect, or python -m mi combine after a git pull)")
    return 0


def add_cmd(a):
    """`add <url>` / `add "Company name"` (Tavily lookup + confirmation) / `add-url <url> --source id`."""
    from mi import registry
    if not a.target:
        hint = "<url> --source <id>" if a.cmd == "add-url" else '<https://site.lk/ | "Company name">'
        raise RegistryError(f"usage: python -m mi {a.cmd} {hint}")
    if a.cmd == "add-url":
        if not a.source:
            raise RegistryError("add-url needs --source <id> (see `python -m mi sources`)")
        added = registry.add_extra_url(a.source, a.target)
        print(f"{'added' if added else 'already registered'}: {a.target} -> {a.source}")
        if added:
            print(f"  domain approved for fetching: {registry.urlsplit(a.target).hostname}")
        return 0
    url = a.target
    if not url.lower().startswith(("http://", "https://")):
        url = resolve_name(a)
        if url is None:
            return 3
    sid = registry.add_source(url, name=a.name or (a.target if a.target != url else None), kind=a.kind)
    print(f"added source '{sid}' ({url}) to registry/distributors.yaml")
    print(f"next: python -m mi probe --source {sid}   then   python -m mi run --source {sid}")
    return 0


def resolve_name(a):
    """Company NAME -> candidate official websites via Tavily search (1 credit). Never saves anything unconfirmed."""
    from mi import registry
    con = connect(a.db)
    tav = Tavily(con)
    if not tav.enabled:
        raise RegistryError("looking up a name needs TAVILY_API_KEY in .env; or pass the website URL instead: python -m mi add https://site.lk/")
    res = tav.search(f"{a.target} official website" + (" Sri Lanka" if a.tr.local else " global"), max_results=10, exclude_domains=list(registry.BLOCKED_HOSTS))
    cands = registry.candidates_from_search(res, a.target)
    if not cands:
        print(f"no candidate websites found for '{a.target}'. Pass the URL instead: python -m mi add https://...")
        return None
    print(f"candidate websites for '{a.target}' (1 Tavily search used):")
    for i, c in enumerate(cands, 1):
        print(f"  {i}. {c['url']:<40} {c['title']}")
    pick = a.yes
    if pick is None:
        if not sys.stdin.isatty():
            print("not saved: re-run with --yes N to choose a candidate (never added without confirmation)")
            return None
        ans = input(f"which one is the official site? [1-{len(cands)}, Enter = none] ").strip()
        pick = int(ans) if ans.isdigit() else None
    if not pick or not 1 <= pick <= len(cands):
        print("nothing added")
        return None
    return cands[pick - 1]["url"]


ENRICH_STEPS = {   # name -> script in datasets/market_context/scripts (free public APIs: no key, no Tavily credits, safe to repeat)
    "osm": "30_fetch_osm_overpass.py", "worldbank": "40_fetch_worldbank_extra.py", "comtrade": "50_fetch_comtrade_2025.py",
}


def enrich_cmd(a):
    """`python -m mi enrich [osm,worldbank,comtrade]`: refresh the market-context tables from free public APIs, rebuild every track's combined view
    from the committed shards, and regenerate CATALOG.md. Works on any device (needs only internet); one failing API never stops the others."""
    import subprocess
    root = Path(a.out).parent                                   # .../datasets
    scripts = root / "market_context" / "scripts"
    want = [x.strip() for x in (a.target or ",".join(ENRICH_STEPS)).split(",") if x.strip()]
    bad = [w for w in want if w not in ENRICH_STEPS]
    if bad:
        print(f"error: unknown step(s) {', '.join(bad)}; choose from {', '.join(ENRICH_STEPS)}", file=sys.stderr)
        return 2
    failed = []
    for name in want:
        print(f"== enrich: {name}", flush=True)
        r = subprocess.run([sys.executable, str(scripts / ENRICH_STEPS[name])], cwd=str(scripts.parent))
        if r.returncode:
            failed.append(name)
            print(f"!! {name} failed (exit {r.returncode}); the others continue. Re-run later: python -m mi enrich {name}", flush=True)
    for t in tracks.TRACKS.values():
        if (root / Path(t.out).name / "sources").exists():
            subprocess.run([sys.executable, "-m", "mi", "combine", "--track", t.name], cwd=str(root.parent))
    print("catalog:", write_catalog(root))
    print("enrich finished" + (f"; FAILED: {', '.join(failed)}" if failed else ": all steps ok"))
    return 1 if failed else 0


def main(argv=None):
    try:
        return _main(argv)
    except KeyboardInterrupt:
        print(file=sys.stderr)
        print("Stopped (Ctrl+C). Companies that had already finished are saved; the interrupted one is recorded as interrupted. Run the same command again to continue.", file=sys.stderr)
        return 130


def _main(argv=None):
    for stream in (sys.stdout, sys.stderr):   # Windows consoles default to cp1252 and would crash on the arrows/dots used in reports
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    load_env()
    ap = argparse.ArgumentParser(prog="mi")
    ap.add_argument("cmd", choices=["baseline", "monitor", "report", "audit", "schedule", "specs", "prices", "qa", "publish", "check", "fetch-files",
                                     "sources", "enable", "disable", "add", "add-url", "probe", "run", "status", "go", "catalog", "combine", "seed-resellers", "enrich"])
    ap.add_argument("target", nargs="?", help="enable/disable: source id | add: URL or company name | add-url: URL")
    ap.add_argument("--name", help="add: display name")
    ap.add_argument("--track", default=tracks.DEFAULT, help="which pipeline: " + " | ".join(tracks.TRACKS) + " (each has its own list, database and datasets folder)")
    ap.add_argument("--kind", default=None, help="add: official_company|distributor|manufacturer|marketplace|news (default: the track's kind)")
    ap.add_argument("--inbox", default=None, help="go: the list of websites/names to collect from (default: the track's inbox)")
    ap.add_argument("--all", action="store_true", help="run: every enabled source in registry/distributors.yaml")
    ap.add_argument("--dry-run", action="store_true", help="run: probe only, collect nothing")
    ap.add_argument("--limit", type=int, metavar="N", help="run/go: TEST MODE, process at most N pages and N files per source")
    ap.add_argument("--fresh", action="store_true", help="run/go: ignore earlier progress and start every source from the beginning")
    ap.add_argument("--window", type=float, default=None, metavar="HOURS",
                    help="run/go: a source that finished completely within this many hours is skipped (default 720 = 30 days; per-source: fresh_hours)")
    ap.add_argument("--plain", action="store_true", help="run/go: plain text output (no colours, bars or spinners)")
    ap.add_argument("-q", "--quiet", action="store_true", help="run: warnings + final line only")
    ap.add_argument("-v", "--verbose", action="store_true", help="run: also print every URL outcome")
    ap.add_argument("--yes", type=int, metavar="N", help="add <name>: accept candidate N without prompting")
    ap.add_argument("--source", default=None, help="registry id from registry/distributors.yaml (default: the only enabled source)")
    ap.add_argument("--db", default=None, help="database file (default: the track's)")
    ap.add_argument("--out", default=None, help="publish/check/fetch-files: tracked datasets folder (default: the track's)")
    ap.add_argument("--with-text", action="store_true", help="publish: also write page_text.jsonl (~0.4 MB, off by default)")
    a = ap.parse_args(argv)
    try:
        paths = tracks.activate(a.track)                 # selects this track's registry; fills the defaults below
        a.tr = paths["track"]
        a.db, a.out, a.inbox, a.kind = a.db or str(paths["db"]), a.out or str(paths["out"]), a.inbox or str(paths["inbox"]), a.kind or a.tr.kind
        if a.cmd in ("sources", "enable", "disable", "status"):
            return registry_cmd(a)
        if a.cmd == "enrich":
            return enrich_cmd(a)
        if a.cmd == "seed-resellers":
            return seed_cmd(a)
        if a.cmd == "go":
            return go_cmd(a)
        if a.cmd == "run":
            return run_cmd(a)
        if a.cmd == "schedule":
            return schedule_cmd(a)
        if a.cmd in ("qa", "publish", "check", "fetch-files", "catalog", "combine"):
            return data_cmd(a)
        if a.cmd in ("add", "add-url"):
            return add_cmd(a)
        cfg = get_source(a.source or default_source())
    except RegistryError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if a.cmd in ("baseline", "monitor"):
        try:
            con, stats = run_once(cfg, a.db, a.cmd)
        except RunLocked as e:
            print(f"skipped: {e}")
            return 2
        print(stats)
        print(report.source_report(con, cfg["name"]))
    elif a.cmd == "probe":
        from mi.probe import format_probe, probe
        f = make_fetcher(cfg)
        try:
            print(format_probe(probe(cfg, f)))
        finally:
            f.close()
    elif a.cmd == "report":
        print(report.source_report(connect(a.db), cfg["name"]))
    elif a.cmd == "specs":
        from mi.datasets.specs import build_specs
        con = connect(a.db)
        sid = con.execute("SELECT id FROM sources WHERE name=?", (cfg["name"],)).fetchone()["id"]
        print(build_specs(con, sid, aliases=cfg.get("model_aliases")))
    elif a.cmd == "prices":
        import json as _j
        from mi.datasets.prices import search_prices
        from mi.datasets.specs import slug
        con = connect(a.db)
        sid = con.execute("SELECT id FROM sources WHERE name=?", (cfg["name"],)).fetchone()["id"]
        models = []
        for r in con.execute("SELECT payload FROM extracted_records WHERE source_id=? AND record_type='vehicle' AND is_current=1", (sid,)):
            p = _j.loads(r["payload"])
            name = f"{p.get('brand') or ''} {p.get('model') or ''}".replace(" - ", " ").replace("(", "").replace(")", "")
            models.append((slug(f"{p.get('brand') or ''} {p.get('model') or ''}"), " ".join(name.split())))
        tav = Tavily(con)
        if not tav.enabled:
            print("TAVILY_API_KEY not set"); return 1
        print(search_prices(con, tav, sid, models, cfg["allowed_domains"][0], official_patterns=cfg.get("official_url_patterns", [])))
    elif a.cmd == "audit":
        con = connect(a.db)
        sid = con.execute("SELECT id FROM sources WHERE name=?", (cfg["name"],)).fetchone()["id"]
        print(report.audit(con, sid))
    return 0
