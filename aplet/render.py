"""Terminal output of install and uninstall runs.

A renderer is a run sink (see :mod:`aplet.session`) that shows the run as it
happens and ends it with a summary:

- :class:`LiveRenderer` for an interactive terminal: a progress line with a
  spinner, and above it a dim window with the latest output lines of the app
  being processed. A finished app leaves one line; a failed one also leaves
  its last output lines.
- :class:`PlainRenderer` when standard output is not a terminal: one plain
  line per event, never redrawn.
- :class:`NullRenderer` for ``--json``: shows nothing.

While a renderer is active, log records that the console handler would print
in the middle of an app are left to the renderer (warnings and errors appear
among the app's output; other records go only to the session log), and so are
the records that state an app's result: the renderer shows every finished app
itself, those decided while planning included.
"""

from collections import deque
from dataclasses import dataclass
import logging
import threading
import time

from rich.console import Console, Group
from rich.live import Live
from rich.logging import RichHandler
from rich.markup import escape
from rich.progress import BarColumn, MofNCompleteColumn, Progress, SpinnerColumn, TextColumn, TimeElapsedColumn
from rich.text import Text

from . import session
from .outcomes import CANCELLED, COMPLETED, Outcome, RunResult


GROUPS = (
    (Outcome.SUCCESS, 'Successful'),
    (Outcome.INCOMPLETE, 'Incomplete'),
    (Outcome.FAILED, 'Failed'),
    (Outcome.SKIPPED, 'Skipped'),
    (Outcome.NOT_RUN, 'Not run'),
)
MARKS = {
    Outcome.SUCCESS: ('✓', 'green'),
    Outcome.INCOMPLETE: ('!', 'yellow'),
    Outcome.FAILED: ('✗', 'red'),
    Outcome.SKIPPED: ('-', 'dim'),
    Outcome.NOT_RUN: ('·', 'dim'),
}
TITLES = {
    COMPLETED: ('[+]', 'completed', 'bold green'),
    'failed': ('[!]', 'failed', 'bold red'),
    CANCELLED: ('[-]', 'cancelled', 'bold yellow'),
}
INDENT = '    '


def _duration(seconds: float) -> str:
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:02d}:{seconds:02d}"


def _app_label(app, *, show_commands: bool) -> str:
    commands = list(app.commands or [])
    if show_commands and commands and commands != [app.name]:
        return f"{app.name}:{','.join(commands)}"
    return app.name


def format_summary(result: RunResult, *, color: bool = False) -> list[str]:
    """Return the summary lines of a finished run.

    The first line is the status (``Install completed``, ``Install failed``,
    ``Install cancelled``, or ``Uninstall …``), then the session log path,
    then one group per outcome that has apps, in the order Successful,
    Incomplete, Failed, Skipped, Not run, each with its count. Successful
    apps share one line, shown as ``APP:COMMAND,…`` when an install's
    commands differ from the app name; every other app has its own line with
    its reason.

    Args:
        result: The finished run.
        color: Return Rich markup instead of plain text.
    """
    def text(value: str) -> str:
        return escape(value) if color else value

    symbol, word, style = TITLES[result.status]
    title = f"{symbol} {result.command.capitalize()} {word}"
    lines = [f"[{style}]{escape(title)}[/{style}]" if color else title]
    if result.log_path is not None:
        lines.append(f"{INDENT}Logs: {text(str(result.log_path))}")
    if result.failure:
        lines.append(f"{INDENT}Reason: {text(result.failure)}")
    for outcome, label in GROUPS:
        apps = [app for app in result.apps if app.outcome == outcome]
        if not apps:
            continue
        heading = f"{label} [{len(apps)}]:"
        if color:
            _, mark_style = MARKS[outcome]
            heading = f"[{mark_style}]{escape(heading)}[/{mark_style}]"
        if outcome == Outcome.SUCCESS:
            names = ' '.join(_app_label(app, show_commands=result.command == 'install') for app in apps)
            lines.append(f"{INDENT}{heading} {text(names)}")
            continue
        lines.append(f"{INDENT}{heading}")
        lines.extend(f"{INDENT * 2}{text(app.name)}: {text(app.reason or str(app.outcome))}" for app in apps)
    return lines


PLAIN_MARKS = {
    Outcome.SUCCESS: '[+]',
    Outcome.INCOMPLETE: '[-]',
    Outcome.FAILED: '[!]',
    Outcome.SKIPPED: '[-]',
    Outcome.NOT_RUN: '[-]',
}


def finished_line(result, seconds: float | None, *, color: bool = False) -> str:
    """Return the one-line record of a finished app: mark, app, duration, and the outcome and reason unless it succeeded.

    Plain lines use ASCII marks (``[+]``, ``[-]``, ``[!]``) so any log or console encoding can show them.
    """
    outcome = Outcome(result.outcome)
    duration = f" ({_duration(seconds)})" if seconds is not None else ''
    detail = ''
    if outcome != Outcome.SUCCESS:
        detail = f" {outcome}" + (f": {result.reason}" if result.reason else '')
    if not color:
        return f"{PLAIN_MARKS[outcome]} {result.name}{duration}{detail}"
    mark, style = MARKS[outcome]
    return f"[{style}]{mark}[/{style}] {escape(result.name)}[dim]{duration}[/dim]{escape(detail)}"


def command_lines(command: str) -> list[str]:
    """Return a command as shown on screen: ``$ FIRST LINE`` and the next lines of a script, indented."""
    first, *rest = command.rstrip('\n').split('\n') or ['']
    return [f"$ {first}", *(f"  {line}" for line in rest)]


def action_lines(action: str, params: dict) -> list[str]:
    """Return a built-in action as shown on screen: its name, then each parameter.

    Multi-line values, and ``content`` always, are shown as an indented block after ``KEY: |``.
    """
    lines = [action]
    for key, value in params.items():
        value = str(value).rstrip('\n')
        if '\n' in value or key == 'content':
            lines.append(f"{key}: |")
            lines.extend(f"  {line}" for line in value.split('\n'))
        else:
            lines.append(f"{key}: {value}")
    return lines


@dataclass
class Options:
    """What a renderer shows.

    Attributes:
        verbose: Keep every output line on screen, read-only checks included.
        quiet: Show no commands or command output.
        lines: Height of the live output window.
    """

    verbose: bool = False
    quiet: bool = False
    lines: int = 10


class _ConsoleFilter(logging.Filter):
    """Keeps log records of a running app out of the console handler; the renderer shows them instead."""

    def __init__(self, renderer: 'Renderer'):
        super().__init__()
        self._renderer = renderer

    def filter(self, record: logging.LogRecord) -> bool:
        if self._renderer.app_running or getattr(record, 'aplet_result', False):
            return False
        if self._renderer.options.quiet and record.levelno < logging.WARNING:
            return False
        return True


def console_handlers() -> list[RichHandler]:
    """Return the Rich console handlers attached to the root logger."""
    return [handler for handler in logging.getLogger().handlers if isinstance(handler, RichHandler)]


class Renderer(session.Sink):
    """Shared behaviour of the terminal renderers: event bookkeeping and the console filter.

    Args:
        command: ``install`` or ``uninstall``.
        options: What to show.
    """

    color = False

    def __init__(self, command: str, options: Options | None = None):
        self.command = command
        self.options = options or Options()
        self.app_running = False
        self.current: str | None = None
        self.planned: set[str] = set()
        self.total = 0
        self.done = 0
        self._started_at: dict[str, float] = {}
        self._reads: set[int] = set()
        self._filter = _ConsoleFilter(self)
        for handler in console_handlers():
            handler.addFilter(self._filter)

    # What subclasses implement

    def header(self, targets: tuple[str, ...]) -> None:
        """Show the plan header."""

    def warning(self, lines: tuple[str, ...]) -> None:
        """Show the provider uninstall warning after the plan header, before the confirmation."""

    def app_started(self, event: session.AppStarted) -> None:
        """An app of the plan started."""

    def detail(self, lines: list[str], *, style: str = 'dim') -> None:
        """Show lines of the current app's activity."""

    def app_finished(self, result, seconds: float | None) -> None:
        """An app of the plan finished."""

    def run_finished(self, result: RunResult) -> None:
        """The run ended: show the summary."""

    # Event handling

    def handle(self, event: session.Event) -> None:
        if isinstance(event, session.PlanReady):
            self.planned = set(event.names)
            self.total = len(event.names)
            if event.targets:
                self.header(event.targets)
            if event.warning:
                self.warning(event.warning)
        elif isinstance(event, session.AppStarted):
            self.current = event.name
            self.app_running = True
            self._started_at[event.name] = time.monotonic()
            self.app_started(event)
        elif isinstance(event, session.CommandStarted):
            if event.kind == session.READ:
                self._reads.add(event.id)
            if self._shows(event.id):
                self.detail(command_lines(event.command))
        elif isinstance(event, session.OutputLine):
            if self._shows(event.id):
                self.detail([event.text])
        elif isinstance(event, session.ActionApplied):
            if self.app_running and not self.options.quiet:
                self.detail(action_lines(event.action, event.params))
        elif isinstance(event, session.LogRecord):
            if self.app_running and event.level in ('WARNING', 'ERROR', 'CRITICAL'):
                marker = '[-]' if event.level == 'WARNING' else '[!]'
                self.detail([f"{marker} {event.message}"], style='yellow' if event.level == 'WARNING' else 'red')
        elif isinstance(event, session.AppFinished):
            name = event.result.name
            started = self._started_at.pop(name, None)
            if name in self.planned:
                self.done += 1
            if name == self.current:
                self.app_running = False
                self.current = None
            self.app_finished(event.result, time.monotonic() - started if started is not None else None)
        elif isinstance(event, session.RunFinished):
            self.run_finished(event.result)

    def _shows(self, command_id: int) -> bool:
        if not self.app_running or self.options.quiet:
            return False
        return self.options.verbose or command_id not in self._reads

    def close(self) -> None:
        for handler in console_handlers():
            handler.removeFilter(self._filter)


class NullRenderer(session.Sink):
    """Shows nothing (``--json``)."""


class PlainRenderer(Renderer):
    """One plain line per event, for output that is not a terminal.

    Args:
        write: Prints one line; ``print`` with flushing by default.
    """

    def __init__(self, command: str, options: Options | None = None, write=None):
        super().__init__(command, options)
        self._write = write or (lambda line: print(line, flush=True))

    def header(self, targets: tuple[str, ...]) -> None:
        self._write(f"[*] Targets ({len(targets)}): {' '.join(targets)}")

    def warning(self, lines: tuple[str, ...]) -> None:
        for line in lines:
            self._write(f"    {line.strip()}" if line.startswith(' ') else f"[!] {line}")

    def app_started(self, event: session.AppStarted) -> None:
        via = f" via {event.method}" if event.method else ''
        self._write(f"[*] {event.label}{via}")

    def detail(self, lines: list[str], *, style: str = 'dim') -> None:
        for line in lines:
            self._write(line)

    def app_finished(self, result, seconds: float | None) -> None:
        self._write(finished_line(result, seconds))

    def run_finished(self, result: RunResult) -> None:
        for line in format_summary(result):
            self._write(line)


class _LiveView:
    """The live region: the output window above the progress line."""

    def __init__(self, renderer: 'LiveRenderer'):
        self._renderer = renderer

    def __rich__(self):
        renderer = self._renderer
        with renderer.lock:
            window = list(renderer.window)
        lines = [Text(line, style=style, no_wrap=True, overflow='ellipsis') for line, style in window]
        return Group(*lines, renderer.progress)


class LiveRenderer(Renderer):
    """Live progress for an interactive terminal (see the module documentation).

    The live display starts with the first app, so the confirmation and
    password prompts happen before it.

    Args:
        console: Console the display and the log records share.
        auto_refresh: Redraw on a timer (disabled in tests).
    """

    color = True

    def __init__(self, command: str, options: Options | None = None, *, console: Console, auto_refresh: bool = True):
        super().__init__(command, options)
        self.console = console
        self.lock = threading.RLock()
        self.window: deque[tuple[str, str]] = deque(maxlen=self.options.lines)
        self.progress = Progress(
            SpinnerColumn(),
            TextColumn('Installing' if command == 'install' else 'Removing'),
            BarColumn(),
            MofNCompleteColumn(),
            TimeElapsedColumn(),
            TextColumn('{task.fields[label]}'),
            console=console,
            auto_refresh=False,
        )
        self._task = None
        self._live: Live | None = None
        self._auto_refresh = auto_refresh
        self._saved_consoles: list[tuple[RichHandler, Console]] = []

    def print(self, markup: str) -> None:
        """Print a permanent line above the live region."""
        self.console.print(markup, highlight=False, soft_wrap=False)

    def _start(self) -> None:
        if self._live is not None:
            return
        self._task = self.progress.add_task('', total=max(self.total, 1), label='')
        self.progress.update(self._task, completed=self.done)
        for handler in console_handlers():
            self._saved_consoles.append((handler, handler.console))
            handler.console = self.console
        self._live = Live(
            _LiveView(self), console=self.console, refresh_per_second=8,
            transient=True, auto_refresh=self._auto_refresh, redirect_stdout=False, redirect_stderr=False,
        )
        self._live.start()

    def _stop(self) -> None:
        if self._live is not None:
            self._live.stop()
            self._live = None
        for handler, console in self._saved_consoles:
            handler.console = console
        self._saved_consoles = []

    def refresh(self) -> None:
        if self._live is not None:
            self._live.refresh()

    def header(self, targets: tuple[str, ...]) -> None:
        self.print(f"[cyan][*][/cyan] Targets ({len(targets)}): {escape(' '.join(targets))}")

    def warning(self, lines: tuple[str, ...]) -> None:
        for line in lines:
            if line.startswith(' '):
                self.print(f"    [yellow]{escape(line.strip())}[/yellow]")
            else:
                self.print(f"[bold yellow][!] {escape(line)}[/bold yellow]")

    def app_started(self, event: session.AppStarted) -> None:
        self._start()
        with self.lock:
            self.window.clear()
        self.progress.update(self._task, label=event.label)
        self.refresh()

    def detail(self, lines: list[str], *, style: str = 'dim') -> None:
        if self.options.verbose:
            for line in lines:
                self.print(f"[{style}]{escape(line)}[/{style}]")
            return
        with self.lock:
            self.window.extend((line, style) for line in lines)

    def app_finished(self, result, seconds: float | None) -> None:
        if result.name not in self.planned:
            self.print(finished_line(result, seconds, color=True))  # decided while planning
            return
        self._start()
        self.print(finished_line(result, seconds, color=True))
        with self.lock:
            kept = list(self.window) if result.outcome in (Outcome.FAILED, Outcome.INCOMPLETE) else []
            self.window.clear()
        for line, style in kept:
            self.print(f"  [{style}]│ {escape(line)}[/{style}]")
        self.progress.update(self._task, completed=self.done, label='')
        self.refresh()

    def run_finished(self, result: RunResult) -> None:
        self._stop()
        for line in format_summary(result, color=True):
            self.print(line)

    def close(self) -> None:
        self._stop()
        super().close()


def choose(command: str, *, json: bool, options: Options, console: Console | None = None) -> session.Sink:
    """Return the renderer for this run: none with ``--json``, live on a terminal, plain otherwise."""
    if json:
        return NullRenderer()
    console = console or Console(highlight=False)
    if console.is_terminal:
        return LiveRenderer(command, options, console=console)
    return PlainRenderer(command, options)
