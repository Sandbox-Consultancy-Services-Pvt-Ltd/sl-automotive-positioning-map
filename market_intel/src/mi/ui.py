"""Pretty terminal UI (rich): a live dashboard while a run is going, coloured stage lines, a closing summary.

Only used on a real terminal. Pipes, log files, CI and tests get the plain `summary.Console` (identical content, no escape codes).
All text is rendered as rich `Text` objects, never parsed as markup, so URLs or messages containing [brackets] print literally.

The live view shows: which source we are on (i of N) and how many are done, a progress bar for the current phase (pages / files) with
speed, ETA and how many are left, running counters (new / updated / unchanged / duplicate / excluded / failed), vehicles found so far,
the page being read and the latest finds. Finished stages print as permanent lines above it."""
import collections
import sys
import time

from mi.summary import STAGES, Console

PHASES = {"pages": "Fetching pages", "files": "Checking files"}
STAGE_STYLE = {1: "cyan", 2: "blue", 3: "magenta", 4: "yellow", 5: "green", 6: "bold green"}
COUNTERS = (("new", "NEW", "green"), ("updated", "UPDATED", "cyan"), ("unchanged", "UNCHANGED", "dim"), ("duplicate", "DUPLICATE", "yellow"),
            ("excluded", "EXCLUDED", "dim"), ("failed", "FAILED", "red"))
EVENT_BUCKET = {"new": "new", "new_file": "new", "updated": "updated", "updated_file": "updated", "unchanged": "unchanged",
                "skipped_dup": "duplicate", "excluded": "excluded", "failed": "failed", "extract_failed": "failed", "removed": "failed"}


def clock(seconds):
    s = int(max(seconds, 0))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60:02d}:{s % 60:02d}"


def make_console(quiet=False, verbose=False, plain=False, out=None):
    """RichConsole on an interactive terminal when `rich` is installed, otherwise the plain Console."""
    out = out or sys.stdout
    if not plain and getattr(out, "isatty", lambda: False)():
        try:
            return RichConsole(quiet, verbose, out)
        except ImportError:
            pass
    return Console(quiet, verbose, out)


class RichConsole(Console):
    def __init__(self, quiet=False, verbose=False, out=None, force_terminal=None):
        super().__init__(quiet, verbose, out)
        from rich.console import Console as RC
        self.rc = RC(file=out, force_terminal=force_terminal, highlight=False, soft_wrap=False)
        self._bar = self._phase = None            # _bar is the running Live view (None when stopped)
        self.t0 = time.time()
        self.n_sources, self.track, self.index, self.source_id, self.source_kind = 0, "", 0, "", ""
        self.sources_done = self.failed_sources = 0
        self.label, self.done, self.total, self.url, self.phase_t0 = "", 0, None, "", time.time()
        self.cur, self.tot = self._zero(), self._zero()
        self.finds = collections.deque(maxlen=5)
        self.vehicles = self.files_new = self.sources_skipped = 0
        self._fetcher = self._pl = None

    @staticmethod
    def _zero():
        return {k: 0 for k, _, _ in COUNTERS}

    # ---------------------------------------------------------------- run-level hooks (called by the runner)
    def plan(self, total_sources, track=""):
        self.n_sources, self.track = total_sources, track

    def source(self, index, source_id, kind):
        self.index, self.source_id, self.source_kind = index, source_id, kind
        self.cur = self._zero()
        self.label, self.done, self.total, self.url, self._fetcher, self._pl = "", 0, None, "", None, None

    def watch(self, fetcher, pipeline):
        self._fetcher, self._pl = fetcher, pipeline

    def source_done(self, ok=True):
        for k, v in self.cur.items():
            self.tot[k] += v
        self.cur = self._zero()
        if ok:
            self.sources_done += 1
        else:
            self.failed_sources += 1

    def skip(self, source_id, why):
        from rich.text import Text
        self.sources_skipped += 1
        self._print(Text.assemble(("  skip ", "bold yellow"), (f"{source_id}  ", "bold"), (why, "dim")))

    def found(self, kind, text):
        self.finds.append((kind, text))
        if kind == "vehicle":
            self.vehicles += 1

    # ---------------------------------------------------------------- live view
    def _render(self):
        from rich.console import Group
        from rich.panel import Panel
        from rich.progress_bar import ProgressBar
        from rich.spinner import Spinner
        from rich.table import Table
        from rich.text import Text
        width = max(self.rc.width, 40)
        now = time.time()
        head = Text.assemble((f" {self.track or 'collect'} ", "bold white on blue"), ("  source ", "dim"), (f"{self.index}/{self.n_sources}", "bold"),
                             ("  ", ""), (self.source_id, "bold cyan"), (f" ({self.source_kind})", "dim"),
                             ("   elapsed ", "dim"), (clock(now - self.t0), "bold"))
        grid = Table.grid(expand=True, padding=(0, 1))
        grid.add_column(width=14, no_wrap=True)
        grid.add_column(ratio=1)
        grid.add_column(no_wrap=True, justify="right")
        finished = self.sources_done + self.failed_sources + self.sources_skipped
        grid.add_row(Text("all sources", style="bold"), ProgressBar(total=max(self.n_sources, 1), completed=finished, width=None),
                     Text(f"{finished}/{self.n_sources} done"))
        if self.total:
            spent = now - self.phase_t0
            rate = self.done / spent if spent >= 2 and self.done else 0.0      # no speed or ETA guess in the first seconds
            eta = (self.total - self.done) / rate if rate > 0 else None
            tail = f"{self.done}/{self.total} {rate:.1f}/s ETA {clock(eta) if eta is not None else '--:--'}"
            grid.add_row(Text(self.label or "working", style="bold"), ProgressBar(total=self.total, completed=self.done, width=None), Text(tail))
        else:
            grid.add_row(Text((self.label or "working")[:15], style="bold"), ProgressBar(total=None, pulse=True, animation_time=now, width=None),
                         Text("working..."))
        counts = Text()
        for key, name, color in COUNTERS:
            n = self.cur[key] + self.tot[key]
            counts.append(f" {name} ", style=f"bold {color}" if n else "dim")
            counts.append(f"{n}", style="bold white" if n else "dim")
            counts.append(" ")
        extra = Text.assemble((" VEHICLES ", "bold magenta"), (f"{self.vehicles:<4}", "bold white"))
        if self._fetcher is not None:
            extra.append("  requests ", style="dim")
            extra.append(str(getattr(self._fetcher, "request_count", 0)), style="bold")
        deferred = getattr(self._pl, "budget_deferred", 0) if self._pl is not None else 0
        if deferred:
            extra.append(f"  {deferred} pages left for the next run (crawl budget)", style="yellow")
        rows = [head, grid, counts, extra]
        if self.total:
            extra.append(f"  {self.total - self.done} pages/files left in this step" if self.label in PHASES.values() else "", style="dim")
        if self.url:
            cut = max(width - 14, 20)
            rows.append(Text.assemble(("  reading ", "dim"), (self.url if len(self.url) <= cut else self.url[:cut - 1] + "…", "")))
        if self.finds:
            rows.append(Text("  latest finds", style="dim"))
            for kind, text in list(self.finds)[-3:]:
                rows.append(Text.assemble(("    + ", "green"), (f"{kind}: ", "dim"), (text[:max(width - 20, 20)], "bold")))
        spin = Table.grid(padding=(0, 1))
        spin.add_row(Spinner("dots", style="cyan"), Group(*rows))
        return Panel(spin, border_style="blue", padding=(0, 1))

    def _ensure_bar(self):
        if self._bar is None:
            from rich.live import Live
            self._bar = Live(get_renderable=self._render, console=self.rc, refresh_per_second=8, transient=True)
            self._bar.start()

    def begin(self, label):
        """Indeterminate phase (pulsing bar): discovery, extraction, cleaning."""
        if self.quiet:
            return
        self._ensure_bar()
        self._phase, self.label, self.total, self.done, self.url = None, label, None, 0, ""

    def progress(self, phase, done, total, url=""):
        if self.quiet:
            return
        self._ensure_bar()
        if self._phase != phase:
            self._phase, self.phase_t0 = phase, time.time()
        self.label, self.done, self.total, self.url = PHASES.get(phase, phase), done, max(total, 1), url

    def note(self, text):
        """Latest status while discovery is running."""
        if self._bar is not None and self._phase is None and not self.quiet:
            self.label = text[:60]

    def end(self):
        if self._bar is not None:
            self._bar.stop()
            self._bar = self._phase = None

    # ---------------------------------------------------------------- output
    def _print(self, *renderables):
        self.rc.print(*renderables)

    def say(self, text):
        if not self.quiet:
            from rich.text import Text
            self._print(Text(text))

    def header(self, text):
        if self.quiet:
            return
        from rich.rule import Rule
        from rich.text import Text
        self._print(Text(""))
        self._print(Rule(Text(text, style="bold white on blue"), style="blue"))

    def stage(self, n, name, scope, text):
        if self.quiet:
            return
        from rich.text import Text
        style = STAGE_STYLE.get(n, "cyan")
        line = Text.assemble((f"[{n}/{STAGES}] ", f"bold {style}"), (f"{name:<8} ", f"bold {style}"))
        if scope:
            line.append(scope + "  ", style="dim")
        body = Text(text)
        body.highlight_regex(r"\d[\d,.]*", "bold white")                       # make the numbers pop
        body.highlight_regex(r"\b(failed|rejected|conflicts?|duplicates?|excluded|needs OCR)\b", "yellow")
        line.append_text(body)
        self._print(line)

    def warn(self, text):
        from rich.text import Text
        self._print(Text.assemble(("  ! ", "bold yellow"), (text, "yellow")))

    def event(self, url, event, reason):
        bucket = EVENT_BUCKET.get(event)
        if bucket:
            self.cur[bucket] += 1
        if event in ("new_file", "updated_file"):
            self.files_new += 1
            self.finds.append(("file", url.rsplit("/", 1)[-1][:60]))
        if self.verbose and event != "discovered_new":
            from rich.text import Text
            color = {"new": "green", "updated": "cyan", "failed": "red", "removed": "red"}.get(event, "dim")
            self._print(Text.assemble(("      ", ""), (f"{event:<13}", color), (f" {url}", ""), (f"  ({reason})" if reason else "", "dim")))

    def report(self, text):
        """Colour the inbox report by line type (+ new, = known, - ignored, ? needs attention)."""
        from rich.text import Text
        colors = {"+": "green", "=": "dim", "-": "dim", "?": "bold yellow", "(": "dim"}
        for ln in text.splitlines():
            key = ln.strip()[:1]
            self._print(Text(ln, style=colors.get(key, "bold" if ln.startswith("INBOX") else "")))

    def final(self, text, ok=True, warnings=0):
        from rich.panel import Panel
        from rich.table import Table
        from rich.text import Text
        self.end()
        good = ok and not warnings
        title = "done" if good else ("done with warnings" if ok else "finished with problems")
        items = [(name, str(self.tot[k] + self.cur[k]), color) for k, name, color in COUNTERS]
        items += [("VEHICLES", str(self.vehicles), "magenta"), ("NEW FILES", str(self.files_new), "cyan"),
                  ("SOURCES OK", str(self.sources_done), "green"), ("ALREADY FRESH", str(self.sources_skipped), "yellow"),
                  ("FAILED", str(self.failed_sources), "red")]
        t = Table.grid(padding=(0, 2))
        for _ in range(3):                                 # three label/value pairs per row: fits 80 columns
            t.add_column(style="bold")
            t.add_column(justify="right")
        for i in range(0, len(items), 3):
            row = []
            for name, val, color in items[i:i + 3]:
                row += [Text(name, style=color), Text(val, style="bold white")]
            t.add_row(*(row + [""] * (6 - len(row))))
        t = Panel(t, title="this run, all sources", border_style="blue", expand=False)
        self._print(Text(""))
        self._print(t)
        self._print(Panel(Text(text.strip()), title=title, border_style="green" if good else ("yellow" if ok else "red"), expand=True))
