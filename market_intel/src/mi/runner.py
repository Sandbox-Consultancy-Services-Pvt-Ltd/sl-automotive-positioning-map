"""`mi run`: collect -> extract -> dedupe (per source) then clean/QA -> publish (once, all sources share datasets/)."""
import os
import time
from pathlib import Path

from mi import summary as sm
from mi.config import load_registry
from mi import tracks
from mi.catalog import write_catalog
from mi.datasets.publish import combine, publish_sources
from mi.datasets.qa import run_qa
from mi.db import connect
from mi.http import Fetcher
from mi import resume as rs
from mi.pipeline import Pipeline, RunLocked
from mi.tavily import Tavily


def make_fetcher(cfg, transport=None):
    ua = os.environ.get("MI_USER_AGENT", "SandboxMarketIntelBot/0.1")
    return Fetcher(cfg["allowed_domains"], ua, cfg["min_delay"], cfg["timeout"], cfg["retries"], transport=transport)


def has_data(con, cfg) -> bool:
    return bool(con.execute("SELECT 1 FROM source_pages p JOIN sources s ON s.id=p.source_id WHERE s.name=? LIMIT 1", (cfg["name"],)).fetchone())


def run_sources(cfgs, db, out_dir, console, publish=True, with_text=False, fetcher_factory=make_fetcher, tavily_factory=None,
                announced_tavily=False, registry=None, force=False, window_hours=None) -> dict:
    """Returns {"ok": bool, "run_ids": [...], "warnings": int, "report": {...}}. Never raises for a single bad source."""
    t0, con = time.time(), connect(db)
    run_ids, warnings, failed, report = [], 0, [], {}

    def warn(msgs):
        nonlocal warnings
        for m in msgs:
            warnings += 1
            console.warn(m)

    tav = (tavily_factory or Tavily)(con)
    if tav.enabled and hasattr(tav, "verify") and not announced_tavily:
        verdict, msg = tav.verify()                    # free call; a rejected key is switched off so nothing is wasted or silently empty
        if verdict is False:
            warn([msg + ". Continuing without Tavily (no site mapping, no JavaScript-page extraction)."])
            tav.key = ""
        elif verdict is True:
            console.say(msg)
    reg = registry if registry is not None else load_registry()      # this track's whole registry
    ids_by_name = {c["name"]: c["id"] for c in reg}
    meta_by_id = {c["id"]: c for c in reg}
    written, changed_all, interrupted, skipped = [], [], None, []
    console.plan(len(cfgs), Path(out_dir).name)
    try:
        for n, cfg in enumerate(cfgs, 1):
            kind = "monitor" if has_data(con, cfg) else "baseline"
            action, why = rs.decide(con, cfg, window_hours, force)
            if action == "skip":                       # finished recently and completely: no requests, no Tavily credits
                console.source(n, cfg["id"], "skipped")
                console.skip(cfg["id"], why)
                skipped.append(cfg["id"])
                continue
            console.source(n, cfg["id"], "resume" if action == "resume" else kind)
            if action == "resume":
                console.say(f"{cfg['id']}: {why}")
            console.header(f"{cfg['id']}  {cfg['name']}  ({'resume' if action == 'resume' else kind})")
            try:
                f = fetcher_factory(cfg)
            except Exception as e:
                warn([f"{cfg['id']} could not start: {type(e).__name__}: {e}"])
                failed.append(cfg["id"])
                console.source_done(False)
                continue
            pl = Pipeline(con, cfg, f, tav if tav.enabled else None, data_dir=Path(db).parent, kind=kind, resume=action == "resume")
            pl.on_event = console.event
            pl.on_found = console.found
            console.watch(f, pl)
            pl.on_progress = console.progress               # live bar: pages and files, with % / count / ETA
            def on_request(url, f=f, cid=cfg["id"], pl=pl):
                pl.beat()
                console.note(f"Discovering {cid}: {f.request_count} requests so far, now {url[-55:]}")
            f.on_request = on_request

            def on_stage(name, p, info, cfg=cfg):
                console.end()                               # close the spinner / bar before printing the stage line
                if name == "discover":
                    line, w = sm.discover_summary(con, p.sid, info["discovered"], p.errors,
                                              expects_more=any(m in cfg["discovery"] for m in ("links", "sitemap", "wp_rest", "tavily_map")))
                    console.stage(1, "DISCOVER", "", line)
                    warn(w)
                    p._discovered = info["discovered"]
                elif name == "files":
                    line, w = sm.fetch_summary(con, p.run_id, p.f.request_count, getattr(p, "budget_deferred", 0))
                    console.stage(2, "FETCH", "", line)
                    warn(w)
            pl.on_stage = on_stage
            console.begin(f"Discovering URLs for {cfg['id']}")
            try:
                pl.run()
            except RunLocked as e:
                warn([f"skipped {cfg['id']}: {e}"])
                failed.append(cfg["id"])
                console.source_done(False)
                continue
            except Exception as e:                      # one broken source must not stop the others
                warn([f"{cfg['id']} failed: {type(e).__name__}: {e}"])
                failed.append(cfg["id"])
                console.source_done(False)
                continue
            finally:
                f.close()
                console.end()
            run_ids.append(pl.run_id)
            console.source_done(True)
            spec_stats = None
            if "vehicle" in (cfg.get("extractors") or {}).values():
                from mi.datasets.specs import build_specs
                console.begin("Extracting specs from PDFs")
                try:
                    spec_stats = build_specs(con, pl.sid, log=lambda *a: None, aliases=cfg.get("model_aliases"))
                finally:
                    console.end()
            line, w = sm.extract_summary(con, pl.sid, spec_stats)
            console.stage(3, "EXTRACT", "", line)
            warn(w)
            console.stage(4, "DEDUPE", "", sm.dedupe_summary(con, pl.sid, getattr(pl, "_discovered", None)))
            if publish:                                     # save THIS company now: a long run (or Ctrl+C) never loses finished work
                console.begin(f"Cleaning and saving {cfg['id']}")
                try:
                    run_qa(con)
                    rep = {}
                    publish_sources(con, out_dir, ids_by_name, owned={cfg["id"]}, meta_by_id=meta_by_id, with_text=with_text, report=rep)
                finally:
                    console.end()
                line, w = sm.clean_summary(rep)
                console.stage(5, "CLEAN/QA", "", line)
                warn(w)
                console.stage(6, "PUBLISH", "", sm.source_publish_summary(rep, cfg["id"], Path(out_dir).name + "/"))
                written += rep.get("written", [])
                changed_all += rep.get("changed_files", [])
    except KeyboardInterrupt as e:                     # keep what is saved; rebuild the combined view below, then re-raise
        interrupted = e
        console.end()
    if tav.enabled and getattr(tav, "skipped", 0):
        warn([f"Tavily was skipped {tav.skipped} time(s): the monthly credit cap ({tav.monthly_cap:g}) is reached. Raise TAVILY_MONTHLY_CAP in .env to continue."])
    if publish and written:
        console.header("all sources")
        console.begin("Combining all sources")
        try:
            combine(out_dir, reg, report=report)
            if Path(out_dir).name in tracks.TRACKS:       # standard layout datasets/<track>/: refresh the catalog of all tracks
                write_catalog(Path(out_dir).parent)
        finally:
            console.end()
        report["written"], report["changed_files"] = written, changed_all
        rows = report["rows"]
        console.say("combined view (generated, not committed): " + sm.DOT.join(
            f"{label} {rows[f]}" for f, label in (("vehicles.csv", "vehicles"), ("vehicle_specs_resolved.csv", "specs_resolved"), ("vehicle_specs.csv", "specs"),
                                                  ("price_evidence.csv", "prices"), ("pages_index.csv", "pages"), ("files_manifest.csv", "files"),
                                                  ("sources.csv", "sources")) if f in rows))
    if interrupted is not None:
        raise interrupted
    calls = con.execute(f"SELECT COUNT(*) n, COALESCE(SUM(credits),0) c FROM api_calls WHERE run_id IN ({','.join('?' * len(run_ids)) or 'NULL'})",
                        run_ids).fetchone()
    secs = int(time.time() - t0)
    tail = "datasets/ is unchanged" if publish and written and not changed_all else "next: git add market_intel/datasets && git commit"
    console.final(f"\nDONE in {secs // 60}m{secs % 60:02d}s · {len(run_ids)} source(s) ok" + (f", {len(skipped)} skipped (already fresh; --fresh to redo)" if skipped else "") + (f", {len(failed)} skipped/failed ({', '.join(failed)})" if failed else "")
                  + f" · {warnings} warning(s) · Tavily {calls['n']} calls / {calls['c']} credits · {tail if publish and written else 'not published'}",
                  ok=not failed, warnings=warnings)
    return {"ok": not failed, "run_ids": run_ids, "warnings": warnings, "report": report}
