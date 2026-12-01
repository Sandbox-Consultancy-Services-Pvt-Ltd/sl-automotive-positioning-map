"""`mi run`: collect -> extract -> dedupe (per source) then clean/QA -> publish (once, all sources share datasets/)."""
import os
import time
from pathlib import Path

from mi import summary as sm
from mi.config import load_registry
<<<<<<< HEAD
from mi import tracks
from mi.catalog import write_catalog
=======
>>>>>>> dd2f7674cd5ad3cbfdeb4c2a63e7b34ecacda158
from mi.datasets.publish import build, collected_here
from mi.datasets.qa import run_qa
from mi.db import connect
from mi.http import Fetcher
from mi.pipeline import Pipeline, RunLocked
from mi.tavily import Tavily


def make_fetcher(cfg, transport=None):
    ua = os.environ.get("MI_USER_AGENT", "SandboxMarketIntelBot/0.1")
    return Fetcher(cfg["allowed_domains"], ua, cfg["min_delay"], cfg["timeout"], cfg["retries"], transport=transport)


def has_data(con, cfg) -> bool:
    return bool(con.execute("SELECT 1 FROM source_pages p JOIN sources s ON s.id=p.source_id WHERE s.name=? LIMIT 1", (cfg["name"],)).fetchone())


def run_sources(cfgs, db, out_dir, console, publish=True, with_text=False, fetcher_factory=make_fetcher, tavily_factory=None,
<<<<<<< HEAD
                announced_tavily=False, registry=None) -> dict:
=======
                announced_tavily=False) -> dict:
>>>>>>> dd2f7674cd5ad3cbfdeb4c2a63e7b34ecacda158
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
    for cfg in cfgs:
        kind = "monitor" if has_data(con, cfg) else "baseline"
        console.header(f"{cfg['id']}  {cfg['name']}  ({kind})")
        try:
            f = fetcher_factory(cfg)
        except Exception as e:
            warn([f"{cfg['id']} could not start: {type(e).__name__}: {e}"])
            failed.append(cfg["id"])
            continue
        pl = Pipeline(con, cfg, f, tav if tav.enabled else None, data_dir=Path(db).parent, kind=kind)
        pl.on_event = console.event
        pl.on_progress = console.progress               # live bar: pages and files, with % / count / ETA
        f.on_request = lambda url, f=f, cid=cfg["id"]: console.note(f"Discovering {cid}: {f.request_count} requests so far, now {url[-55:]}")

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
            continue
        except Exception as e:                      # one broken source must not stop the others
            warn([f"{cfg['id']} failed: {type(e).__name__}: {e}"])
            failed.append(cfg["id"])
            continue
        finally:
            f.close()
            console.end()
        run_ids.append(pl.run_id)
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
    if tav.enabled and getattr(tav, "skipped", 0):
        warn([f"Tavily was skipped {tav.skipped} time(s): the monthly credit cap ({tav.monthly_cap:g}) is reached. Raise TAVILY_MONTHLY_CAP in .env to continue."])
    if publish and run_ids:
        console.header("all sources")
        console.begin("Cleaning, de-duplicating and writing datasets")
        try:
            run_qa(con)
<<<<<<< HEAD
            reg = registry if registry is not None else load_registry()      # this track's whole registry (for sources.csv and carry-over)
            ids_by_name = {c["name"]: c["id"] for c in reg}
            build(con, out_dir, source_name=", ".join(c["name"] for c in reg), with_text=with_text, report=report, ids_by_name=ids_by_name,
                  owned=collected_here(con, ids_by_name), keep_ids={c["id"] for c in reg}, sources_meta=reg)
            if Path(out_dir).name in tracks.TRACKS:       # standard layout datasets/<track>/: refresh the catalog of all tracks
                write_catalog(Path(out_dir).parent)
=======
            reg = load_registry()
            ids_by_name = {c["name"]: c["id"] for c in reg}
            build(con, out_dir, source_name=", ".join(c["name"] for c in reg), with_text=with_text, report=report, ids_by_name=ids_by_name,
                  owned=collected_here(con, ids_by_name), keep_ids={c["id"] for c in reg})
>>>>>>> dd2f7674cd5ad3cbfdeb4c2a63e7b34ecacda158
        finally:
            console.end()
        line, w = sm.clean_summary(report)
        console.stage(5, "CLEAN/QA", "", line)
        warn(w)
        console.stage(6, "PUBLISH", "", sm.publish_summary(report, Path(out_dir).name + "/"))
    calls = con.execute(f"SELECT COUNT(*) n, COALESCE(SUM(credits),0) c FROM api_calls WHERE run_id IN ({','.join('?' * len(run_ids)) or 'NULL'})",
                        run_ids).fetchone()
    secs = int(time.time() - t0)
    tail = "datasets/ is unchanged" if report and not report["changed_files"] else "next: git add market_intel/datasets && git commit"
    console.final(f"\nDONE in {secs // 60}m{secs % 60:02d}s · {len(run_ids)} source(s) ok" + (f", {len(failed)} skipped/failed ({', '.join(failed)})" if failed else "")
                  + f" · {warnings} warning(s) · Tavily {calls['n']} calls / {calls['c']} credits · {tail if publish and run_ids else 'not published'}",
                  ok=not failed, warnings=warnings)
    return {"ok": not failed, "run_ids": run_ids, "warnings": warnings, "report": report}
