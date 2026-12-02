"""Resume / skip decisions: what to do with a source when the pipeline is started again.

  skip    the source finished completely inside the freshness window: nothing to do (no requests, no Tavily credits).
  resume  the last run was cut off (Ctrl+C, crash, closed terminal) or stopped at the crawl budget: keep going from the pages already
          stored, WITHOUT discovering the site again. Pages stay fetched/hashed per page, so only the missing ones are visited.
  run     first time, or the last complete run is older than the window: a normal run (discover, then fetch what is new or changed).

Everything is read from the `runs` table, nothing new is stored. `force=True` (`--fresh`) always means run."""
import json
from datetime import datetime, timedelta, timezone

DEFAULT_WINDOW_HOURS = 720         # 30 days: a source that finished completely within this many hours is skipped when the pipeline restarts
RESUME_HORIZON_HOURS = 72          # an unfinished run older than this is not continued: the site may have changed, discover again


def _dt(s):
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def last_run(con, source_name):
    return con.execute("SELECT r.* FROM runs r JOIN sources s ON s.id=r.source_id WHERE s.name=? ORDER BY r.id DESC LIMIT 1", (source_name,)).fetchone()


def is_complete(row) -> bool:
    """A finished run that looked at everything: not a --limit test, nothing left for the next run because of the crawl budget."""
    if row is None or row["status"] != "ok":
        return False
    try:
        st = json.loads(row["stats_json"] or "{}")
    except ValueError:
        return False
    return not st.get("limited") and not st.get("budget_deferred")


def _extractor_changed(row) -> bool:
    """True when the last run was made by an older (or unknown) extractor: every source type, profile or automatic. Old runs have no marker."""
    from mi.vehicle_auto import EXTRACTOR_VERSION
    try:
        return json.loads(row["stats_json"] or "{}").get("extractor") != EXTRACTOR_VERSION
    except ValueError:
        return True


def ago(delta: timedelta) -> str:
    m = int(delta.total_seconds() // 60)
    return f"{m} min" if m < 90 else f"{m // 60} h" if m < 60 * 48 else f"{m // 1440} days"


def decide(con, cfg, window_hours=None, force=False, now=None):
    """-> (action, reason) with action in skip | resume | run."""
    if force:
        return "run", "--fresh: started from the beginning"
    now = now or datetime.now(timezone.utc)
    window = window_hours if window_hours is not None else cfg.get("fresh_hours", DEFAULT_WINDOW_HOURS)
    row = last_run(con, cfg["name"])
    if row is None:
        return "run", "first run"
    started, finished = _dt(row["started_at"]), _dt(row["finished_at"])
    if is_complete(row) and finished and now - finished < timedelta(hours=window) and not cfg.get("limit"):
        if _extractor_changed(row):      # an improved extractor must reach pages that have not changed: never skip those sources
            return "run", "the extractor was improved since this source was collected: pages are re-read once"
        return "skip", f"finished {ago(now - finished)} ago, inside the {window:g} h freshness window"
    has_pages = con.execute("SELECT 1 FROM source_pages p JOIN sources s ON s.id=p.source_id WHERE s.name=? AND p.status IN ('active','error') LIMIT 1",
                            (cfg["name"],)).fetchone()
    unfinished = row["status"] in ("interrupted", "failed", "running") or (row["status"] == "ok" and not is_complete(row))
    if unfinished and has_pages and started and now - started < timedelta(hours=RESUME_HORIZON_HOURS) and not cfg.get("limit"):
        why = {"interrupted": "was interrupted", "failed": "failed", "running": "did not finish"}.get(row["status"], "stopped at the crawl budget")
        return "resume", f"last run {why} {ago(now - started)} ago: continuing from the stored pages"
    return "run", "last complete run is older than the window" if finished else "no usable previous run"
