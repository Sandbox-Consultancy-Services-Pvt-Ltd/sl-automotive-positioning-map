import io
import re

from conftest import cfg
from mi.pipeline import Pipeline
from mi.runner import run_sources
from mi.summary import Console
from mi.ui import RichConsole, make_console

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def plain(s):
    return ANSI.sub("", s).replace("\r", "\n")


def test_pipeline_reports_real_progress_for_pages_and_files(con, site, tmp_path):
    calls = []
    pl = Pipeline(con, cfg(discovery=["sitemap"]), site.fetcher(), None, data_dir=tmp_path)
    pl.on_progress = lambda phase, done, total, url="": calls.append((phase, done, total, url))
    pl.run()
    pages = [c for c in calls if c[0] == "pages"]
    files = [c for c in calls if c[0] == "files"]
    assert pages and files
    assert pages[0][1] == 0 and pages[-1][1] == pages[-1][2] == pages[0][2]       # starts at 0, ends at total
    assert files[-1][1] == files[-1][2] == 1                                      # the one brochure PDF
    assert all(a[1] <= b[1] for a, b in zip(pages, pages[1:]))                    # never goes backwards


def test_make_console_is_plain_off_terminal_and_rich_on_terminal(monkeypatch):
    assert type(make_console(out=io.StringIO())) is Console                       # pipes, logs, CI
    assert type(make_console(plain=True, out=io.StringIO())) is Console
    fake_tty = io.StringIO()
    monkeypatch.setattr(fake_tty, "isatty", lambda: True)
    assert isinstance(make_console(out=fake_tty), RichConsole)
    assert type(make_console(plain=True, out=fake_tty)) is Console                # --plain always wins


def test_rich_console_runs_whole_pipeline_with_progress_and_panel(site, tmp_path):
    buf = io.StringIO()
    console = RichConsole(out=buf, force_terminal=True)
    res = run_sources([cfg(id="fake", discovery=["sitemap"])], tmp_path / "db.sqlite", tmp_path / "datasets", console,
                      fetcher_factory=lambda c: site.fetcher())
    out = plain(buf.getvalue())
    assert res["ok"]
    for tag in ("[1/6] DISCOVER", "[2/6] FETCH", "[3/6] EXTRACT", "[4/6] DEDUPE", "[5/6] CLEAN/QA", "[6/6] PUBLISH"):
        assert tag in out, out
    assert "fake  Fake Shop  (baseline)" in out and "all sources" in out
    assert "DONE in" in out and "done" in out                                     # closing panel
    assert console._bar is None                                                   # the bar never stays open


def test_rich_prints_brackets_literally_and_never_crashes_on_markup(tmp_path):
    buf = io.StringIO()
    c = RichConsole(out=buf, force_terminal=True)
    c.stage(2, "FETCH", "", "failed [red]boom[/red] https://x.lk/a[1]")
    c.warn("bad [/bold] thing")
    out = plain(buf.getvalue())
    assert "[red]boom[/red]" in out and "a[1]" in out and "bad [/bold] thing" in out


def test_rich_quiet_shows_only_warnings_and_final():
    buf = io.StringIO()
    c = RichConsole(quiet=True, out=buf, force_terminal=True)
    c.header("x")
    c.stage(1, "DISCOVER", "", "hidden")
    c.begin("hidden spinner")
    c.progress("pages", 1, 2, "u")
    c.warn("visible warning")
    c.final("DONE visible", ok=True, warnings=1)
    out = plain(buf.getvalue())
    assert "hidden" not in out and "visible warning" in out and "DONE visible" in out and "done with warnings" in out
    assert c._bar is None


def test_rich_inbox_report_keeps_every_line():
    buf = io.StringIO()
    c = RichConsole(out=buf, force_terminal=True)
    txt = "INBOX inbox.txt: 3 line(s) -> 2 unique entries\n  + new source  a_lk  https://a.lk/\n  ? needs a URL: 'X' (why)"
    c.report(txt)
    assert [l.strip() for l in plain(buf.getvalue()).splitlines() if l.strip()] == [l.strip() for l in txt.splitlines()]


def test_dashboard_counts_every_outcome_and_shows_totals(site, tmp_path):
    buf = io.StringIO()
    console = RichConsole(out=buf, force_terminal=True)
    res = run_sources([cfg(id="fake", discovery=["sitemap"])], tmp_path / "db.sqlite", tmp_path / "datasets", console,
                      fetcher_factory=lambda c: site.fetcher())
    out = plain(buf.getvalue())
    assert res["ok"] and console.sources_done == 1 and console.failed_sources == 0
    assert console.tot["new"] > 0 and console.vehicles >= 0
    assert "this run, all sources" in out and "SOURCES OK" in out and "DUPLICATE" in out


def test_event_buckets_and_live_frame_fit_80_columns():
    from rich.console import Console as RC
    buf = io.StringIO()
    c = RichConsole(out=buf, force_terminal=True)
    c.plan(33, "distributors")
    c.source(3, "toyota_lk", "baseline")
    for ev in ("new", "new", "updated", "unchanged", "skipped_dup", "failed", "excluded", "new_file"):
        c.event("https://x.lk/a.pdf", ev, "")
    c.found("vehicle", "BYD Atto 3")
    c.progress("pages", 41, 232, "https://example.lk/" + "very-long-path/" * 8)
    assert c.cur == {"new": 3, "updated": 1, "unchanged": 1, "duplicate": 1, "excluded": 1, "failed": 1}
    probe = RC(file=io.StringIO(), force_terminal=True, width=80)
    probe.print(c._render())
    frame = plain(probe.file.getvalue())
    assert all(len(line) <= 80 for line in frame.splitlines())
    for needle in ("source 3/33", "toyota_lk", "41/232", "ETA", "NEW", "DUPLICATE", "VEHICLES", "BYD Atto 3", "191 pages/files left"):
        assert needle in frame, frame
