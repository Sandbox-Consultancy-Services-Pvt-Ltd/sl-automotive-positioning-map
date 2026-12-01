"""Pretty terminal UI (rich): live progress bar with % / count / elapsed / ETA, spinners, coloured stages, closing panel.

Only used on a real terminal. Pipes, log files, CI and tests get the plain `summary.Console` (identical content, no escape codes).
All text is rendered as rich `Text` objects, never parsed as markup, so URLs or messages containing [brackets] print literally."""
import sys

from mi.summary import STAGES, Console

PHASES = {"pages": "Fetching pages", "files": "Checking files"}
STAGE_STYLE = {1: "cyan", 2: "blue", 3: "magenta", 4: "yellow", 5: "green", 6: "bold green"}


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
        self._bar = self._task = self._phase = None

    # ---------------------------------------------------------------- progress bar / spinner
    def _ensure_bar(self):
        if self._bar is None:
            from rich.progress import (BarColumn, MofNCompleteColumn, Progress, SpinnerColumn, TaskProgressColumn,
                                       TextColumn, TimeElapsedColumn, TimeRemainingColumn)
            self._bar = Progress(SpinnerColumn(), TextColumn("[bold]{task.description}", markup=True), BarColumn(bar_width=None),
                                 TaskProgressColumn(), MofNCompleteColumn(), TimeElapsedColumn(), TextColumn("ETA", style="dim"),
                                 TimeRemainingColumn(), console=self.rc, transient=True, expand=True)
            self._bar.start()
            self._task = self._bar.add_task("", total=None)

    def begin(self, label):
        """Indeterminate phase (spinner + elapsed time): discovery, extraction, cleaning."""
        if self.quiet:
            return
        self._ensure_bar()
        self._phase = None
        self._bar.update(self._task, description=label, total=None, completed=0)

    def progress(self, phase, done, total, url=""):
        if self.quiet:
            return
        self._ensure_bar()
        label = PHASES.get(phase, phase)
        if self._phase != phase:
            self._phase = phase
            self._bar.reset(self._task, total=max(total, 1), completed=0)
        tail = (url[:60] + "…") if len(url) > 61 else url
        self._bar.update(self._task, description=f"{label}  {tail}", total=max(total, 1), completed=done)

    def note(self, text):
        """Update the text of the running spinner (e.g. live request count during discovery)."""
        if self._bar is not None and self._phase is None and not self.quiet:
            self._bar.update(self._task, description=text[:100])

    def end(self):
        if self._bar is not None:
            self._bar.stop()
            self._bar = self._task = self._phase = None

    # ---------------------------------------------------------------- output
    def _print(self, *renderables):
        (self._bar.console if self._bar is not None else self.rc).print(*renderables)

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
        from rich.text import Text
        self.end()
        good = ok and not warnings
        title = "done" if good else ("done with warnings" if ok else "finished with problems")
        self._print(Text(""))
        self._print(Panel(Text(text.strip()), title=title, border_style="green" if good else ("yellow" if ok else "red"), expand=True))
