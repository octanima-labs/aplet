"""Run events: what an install or uninstall run plans, executes, and decides.

A :class:`Run` is active while Aplet installs or uninstalls apps. Code that
executes commands or actions reports what happens as small event objects
through :func:`emit`; the run hands each event to its sinks (the session log,
terminal renderers). Without an active run, :func:`emit` does nothing, so the
same code works for library callers and read-only commands.

Events can come from worker threads (command output readers); sinks receive
them one at a time, in the order they are emitted.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
import itertools
import logging
import threading


EXEC = 'exec'
READ = 'read'


def _now() -> datetime:
    return datetime.now().astimezone()


@dataclass(frozen=True, kw_only=True)
class Event:
    """Base class of every run event; ``time`` is when it happened (local time with UTC offset)."""

    time: datetime = field(default_factory=_now)


@dataclass(frozen=True, kw_only=True)
class RunStarted(Event):
    """A run began.

    Attributes:
        command: ``install`` or ``uninstall``.
        argv: Command line as typed, without the program name; for a run
            started from the TUI, the equivalent command line.
        version: Aplet version.
        platform_tokens: Install tokens this host matches.
        admin: Whether Aplet runs with administrator rights.
        origin: ``cli``, or ``tui`` for a run started from the TUI.
    """

    command: str
    argv: tuple[str, ...] = ()
    origin: str = 'cli'
    version: str = 'unknown'
    platform_tokens: tuple[str, ...] = ()
    admin: bool = False


@dataclass(frozen=True, kw_only=True)
class PlanReady(Event):
    """The run's plan is known.

    Attributes:
        lines: One line per decided target and per planned app (for logs).
        targets: Planned apps as shown in the plan header, such as
            ``pipx[dep]`` or ``nodejs@22[upgrade 20.18.0 -> 22]``.
        names: App names of the planned apps, in plan order.
        warning: Lines of the provider uninstall warning, shown before the
            confirmation; empty when the plan has none.
    """

    lines: tuple[str, ...]
    targets: tuple[str, ...] = ()
    names: tuple[str, ...] = ()
    warning: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class PlanAnswered(Event):
    """The plan was approved or not; ``answer`` says how (``confirmed``, ``--yes``, ``declined``…)."""

    approved: bool
    answer: str


@dataclass(frozen=True, kw_only=True)
class AppStarted(Event):
    """An app of the plan started; ``label`` is ``APP`` or ``APP@VERSION``."""

    name: str
    label: str
    role: str
    method: str | None = None


@dataclass(frozen=True, kw_only=True)
class CommandStarted(Event):
    """A command started; ``kind`` is :data:`EXEC` (changes the system) or :data:`READ`."""

    id: int
    command: str
    kind: str = EXEC


@dataclass(frozen=True, kw_only=True)
class OutputLine(Event):
    """One line a command printed on ``stream`` (``stdout`` or ``stderr``), without its line break."""

    id: int
    stream: str
    text: str


@dataclass(frozen=True, kw_only=True)
class CommandFinished(Event):
    """A command ended with ``returncode`` after ``duration`` seconds (``None`` when it was stopped)."""

    id: int
    returncode: int | None
    duration: float


@dataclass(frozen=True, kw_only=True)
class ActionApplied(Event):
    """A built-in action such as ``patch_file`` ran with ``params``."""

    action: str
    params: dict


@dataclass(frozen=True, kw_only=True)
class LogRecord(Event):
    """A message Aplet logged during the run (``level`` is the level name)."""

    level: str
    message: str


@dataclass(frozen=True, kw_only=True)
class AppFinished(Event):
    """An app ended; ``result`` is its :class:`aplet.outcomes.AppResult`."""

    result: object


@dataclass(frozen=True, kw_only=True)
class RunFinished(Event):
    """The run ended; ``result`` is its :class:`aplet.outcomes.RunResult`."""

    result: object


class Sink:
    """Receives the events of a run. Subclasses override :meth:`handle` and, when needed, :meth:`close`."""

    def handle(self, event: Event) -> None:
        """Process one event."""

    def close(self) -> None:
        """Release resources at the end of the run."""


class _LogBridge(logging.Handler):
    """Turns log records into :class:`LogRecord` events of the active run."""

    def __init__(self, run: 'Run'):
        super().__init__(level=logging.INFO)
        self._run = run

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = record.getMessage()
        except Exception:
            message = str(record.msg)
        self._run.emit(LogRecord(level=record.levelname, message=message))


_CURRENT: ContextVar['Run | None'] = ContextVar('aplet_run', default=None)
_KIND: ContextVar[str] = ContextVar('aplet_command_kind', default=EXEC)


class Run:
    """An install or uninstall run that fans its events out to sinks.

    Use it as a context manager: inside the ``with`` block it is the active
    run (see :func:`current`), and log records at INFO level and above become
    :class:`LogRecord` events. Leaving the block closes every sink.

    Args:
        command: ``install`` or ``uninstall``.
        sinks: Event receivers, in delivery order.
    """

    def __init__(self, command: str, sinks: list[Sink] | None = None):
        self.command = command
        self._sinks: list[Sink] = list(sinks or [])
        self._lock = threading.RLock()
        self._ids = itertools.count(1)
        self._token = None
        self._bridge: _LogBridge | None = None
        self._emitting = threading.local()
        self._cancel = threading.Event()

    def cancel(self) -> None:
        """Ask the run to stop, as Ctrl+C does; safe to call from any thread.

        The command that is running stops, the current app ends as
        interrupted, and the apps not started yet do not run. Commands about
        to start do not start.
        """
        self._cancel.set()

    @property
    def cancelled(self) -> bool:
        """Whether :meth:`cancel` was called."""
        return self._cancel.is_set()

    def add_sink(self, sink: Sink) -> None:
        """Deliver the following events to ``sink`` too."""
        with self._lock:
            self._sinks.append(sink)

    def next_command_id(self) -> int:
        """Return a new identifier for a command of this run."""
        return next(self._ids)

    def emit(self, event: Event) -> None:
        """Hand ``event`` to every sink; a failing sink never stops the run."""
        if getattr(self._emitting, 'active', False):
            return  # a sink logged while handling an event: do not loop
        with self._lock:
            self._emitting.active = True
            try:
                for sink in self._sinks:
                    try:
                        sink.handle(event)
                    except Exception:
                        pass
            finally:
                self._emitting.active = False

    def __enter__(self) -> 'Run':
        self._token = _CURRENT.set(self)
        self._bridge = _LogBridge(self)
        logging.getLogger().addHandler(self._bridge)
        return self

    def __exit__(self, *exc_info) -> None:
        if self._bridge is not None:
            logging.getLogger().removeHandler(self._bridge)
            self._bridge = None
        if self._token is not None:
            _CURRENT.reset(self._token)
            self._token = None
        with self._lock:
            for sink in self._sinks:
                try:
                    sink.close()
                except Exception:
                    pass


def current() -> Run | None:
    """Return the active run, or ``None`` outside a run."""
    return _CURRENT.get()


def cancelled() -> bool:
    """Return whether the active run was cancelled; ``False`` outside a run."""
    run = _CURRENT.get()
    return run is not None and run.cancelled


def raise_if_cancelled() -> None:
    """Raise ``KeyboardInterrupt`` when the active run was cancelled, so the run stops as on Ctrl+C."""
    if cancelled():
        raise KeyboardInterrupt()


def emit(event: Event) -> None:
    """Report ``event`` to the active run; does nothing outside a run."""
    run = _CURRENT.get()
    if run is not None:
        run.emit(event)


def command_kind() -> str:
    """Return the kind of the commands started now: :data:`EXEC`, or :data:`READ` inside :func:`read_only`."""
    return _KIND.get()


@contextmanager
def read_only() -> Iterator[None]:
    """Mark the commands started inside the block as read-only checks (:data:`READ`)."""
    token = _KIND.set(READ)
    try:
        yield
    finally:
        _KIND.reset(token)
