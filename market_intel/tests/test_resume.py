"""Restart behaviour: a finished source is skipped, an interrupted one continues without discovering again, --fresh redoes everything."""
import io
from datetime import datetime, timedelta, timezone

from conftest import cfg
from mi import resume as rs
from mi.db import connect
from mi.runner import run_sources
from mi.summary import Console


def go(tmp_path, site, **kw):
    buf = io.StringIO()
    c = cfg(id="fake", discovery=["sitemap"])
    res = run_sources([c], tmp_path / "db.sqlite", tmp_path / "datasets", Console(out=buf), fetcher_factory=lambda x: site.fetcher(), **kw)
    return res, buf.getvalue()


def test_default_window_is_one_month():
    assert rs.DEFAULT_WINDOW_HOURS == 720


def test_finished_source_is_skipped_on_restart_and_fresh_redoes_it(site, tmp_path):
    go(tmp_path, site)
    res, out = go(tmp_path, site)
    assert "skipped" in out and "freshness window" in out and "[1/6]" not in out and res["run_ids"] == []
    res, out = go(tmp_path, site, force=True)
    assert "[1/6] DISCOVER" in out and len(res["run_ids"]) == 1


def test_window_zero_means_always_run(site, tmp_path):
    go(tmp_path, site)
    res, out = go(tmp_path, site, window_hours=0)
    assert "[1/6] DISCOVER" in out


def test_interrupted_run_resumes_without_discovering(site, tmp_path):
    go(tmp_path, site)
    con = connect(tmp_path / "db.sqlite")
    con.execute("UPDATE runs SET status='interrupted', stats_json='{\"error\":\"KeyboardInterrupt\"}'")
    action, why = rs.decide(con, cfg(id="fake", name="Fake Shop"))
    assert action == "resume" and "interrupted" in why
    res, out = go(tmp_path, site)
    assert res["ok"] and "continuing from the stored pages" in out
    assert "(resume)" in out


def test_old_unfinished_run_is_not_resumed(site, tmp_path):
    go(tmp_path, site)
    con = connect(tmp_path / "db.sqlite")
    old = (datetime.now(timezone.utc) - timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    con.execute("UPDATE runs SET status='interrupted', started_at=?, finished_at=?", (old, old))
    assert rs.decide(con, cfg(id="fake", name="Fake Shop"))[0] == "run"


def test_budget_or_limit_runs_are_never_complete(site, tmp_path):
    go(tmp_path, site)
    con = connect(tmp_path / "db.sqlite")
    con.execute("UPDATE runs SET stats_json='{\"budget_deferred\": 40}'")
    assert rs.decide(con, cfg(id="fake", name="Fake Shop"))[0] == "resume"
    con.execute("UPDATE runs SET stats_json='{\"limited\": true}'")
    assert rs.decide(con, cfg(id="fake", name="Fake Shop"))[0] == "resume"


def test_dead_run_does_not_block_a_restart_for_hours(site, tmp_path):
    go(tmp_path, site)
    con = connect(tmp_path / "db.sqlite")
    stale = (datetime.now(timezone.utc) - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
    con.execute("UPDATE runs SET status='running', finished_at=NULL, heartbeat=?", (stale,))
    res, out = go(tmp_path, site)
    assert res["ok"] and "another run is active" not in out


def test_improved_extractor_is_never_skipped(site, tmp_path, monkeypatch):
    from mi import vehicle_auto
    c = cfg(id="fake", name="Fake Shop", discovery=["sitemap"])
    run_sources([c], tmp_path / "db.sqlite", tmp_path / "datasets", Console(out=io.StringIO()), fetcher_factory=lambda x: site.fetcher())
    con = connect(tmp_path / "db.sqlite")
    assert rs.decide(con, c)[0] == "skip"                                   # same extractor: skipped
    monkeypatch.setattr(vehicle_auto, "EXTRACTOR_VERSION", "next-version")
    action, why = rs.decide(con, c)
    assert action == "run" and "extractor was improved" in why


def test_runs_from_before_the_marker_are_not_skipped(site, tmp_path):
    go(tmp_path, site)
    con = connect(tmp_path / "db.sqlite")
    con.execute("UPDATE runs SET stats_json='{\"discovered\": 5}'")           # an old run: no extractor marker
    assert rs.decide(con, cfg(id="fake", name="Fake Shop"))[0] == "run"
