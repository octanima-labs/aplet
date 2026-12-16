"""Install and uninstall runs shared by the CLI and the TUI.

:func:`execute` wraps one run in a :class:`aplet.session.Run`: it opens the
session log, adds the front end's sink (a renderer in the CLI, the run screen
in the TUI), reports the run's start, obtains administrator rights through the
``prepare`` hook when the plan needs them, and releases them when the run
ends. Both front ends therefore produce the same plans, outcomes, recorded
state, and session logs.
"""

from collections.abc import Callable, Iterable

from . import elevation
from . import session
from . import session_log
from . import sysinfo
from . import utils as ut
from .outcomes import RunResult


logger = ut.get_logger(__name__)

#: ``prepare`` hook factory: receives the run's sudo session and returns the
#: hook that :meth:`aplet.inventory.AppInventory.install` calls with the plan.
PrepareFactory = Callable[[elevation.SudoSession], Callable]


def execute(
    command: str,
    runner: Callable[[Callable], RunResult],
    *,
    inventory,
    sinks: Iterable[session.Sink] = (),
    argv: tuple[str, ...] | None = None,
    prepare: PrepareFactory | None = None,
    run: session.Run | None = None,
    origin: str = 'cli',
) -> RunResult:
    """Run an install or uninstall inside a session and return its result.

    The session log is written whatever happens; when it cannot be created,
    a warning says so and the run goes on without it. A ``KeyboardInterrupt``
    (Ctrl+C, or :meth:`aplet.session.Run.cancel`) ends the run as cancelled.
    The sudo credential obtained for the run is released when it ends.

    Args:
        command: ``install`` or ``uninstall``.
        runner: Called with the ``prepare`` hook inside the run; returns the
            :class:`aplet.outcomes.RunResult`.
        inventory: Inventory the run uses; the default ``prepare`` hook asks
            it which plan steps need ``sudo``.
        sinks: Front-end sinks, after the session log.
        argv: Command line recorded in the log header; defaults to the
            process's command line.
        prepare: Builds the ``prepare`` hook from the run's sudo session;
            defaults to :func:`aplet.elevation.prepare_hook`.
        run: Session to use, for callers that must reach it (to cancel it)
            before it starts; a new one by default.
        origin: ``cli``, or ``tui`` for runs started from the TUI; the log
            header names it.

    Returns:
        The run's result, with ``log_path`` set when a log was written.
    """
    all_sinks: list[session.Sink] = []
    try:
        log_sink = session_log.SessionLogSink.create(
            command, retention_days=ut.Config.data.get('LOG_RETENTION_DAYS', ut.Config.DEFAULT_LOG_RETENTION_DAYS)
        )
        all_sinks.append(log_sink)
    except OSError as exc:
        logger.warning(f"No session log for this run: {exc}")
        log_sink = None
    all_sinks.extend(sinks)
    if run is None:
        run = session.Run(command)
    for sink in all_sinks:
        run.add_sink(sink)
    sudo = elevation.SudoSession()
    make_prepare = prepare or (lambda sudo_session: elevation.prepare_hook(inventory, sudo_session))
    try:
        with run:
            session.emit(session.RunStarted(
                command=command,
                argv=session_log.argv() if argv is None else tuple(argv),
                version=sysinfo._aplet_version() or 'unknown',
                platform_tokens=session_log.platform_tokens(),
                admin=session_log.is_admin(),
                origin=origin,
            ))
            try:
                result = runner(make_prepare(sudo))
            except KeyboardInterrupt:
                logger.warning('Execution interrupted by user')
                result = RunResult(command, cancelled=True)
            result.log_path = log_sink.path if log_sink is not None else None
            session.emit(session.RunFinished(result=result))
    finally:
        sudo.stop()
    return result
