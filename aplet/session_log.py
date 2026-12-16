"""Session audit log: one plain-text file per install or uninstall run.

Every line starts with a timestamp (ISO 8601, milliseconds, UTC offset) and a
tag that says what the line records:

=======  ==============================================================
RUN      Aplet version, command line, platform tokens, administrator rights
PLAN     One planned app or decided target per line
ANSWER   How the plan was approved or refused
APP      An app started: label, role, and method
EXEC     A command that changes the system (``$ COMMAND``)
READ     A read-only check (``$ COMMAND``)
OUT      A line the command printed on stdout
ERR      A line the command printed on stderr
EXIT     Exit status and duration of the command
ACTION   A built-in action with its parameters (``patch_file``)
LOG      A message Aplet logged (warnings, errors, progress)
RESULT   An app's outcome and reason
END      The run's status
=======  ==============================================================

Files live in ``<user log directory>/sessions`` (see :func:`sessions_dir`),
are readable only by their owner on POSIX hosts, and hide the values of the
forge token variables. Files older than ``LOG_RETENTION_DAYS`` are deleted
when a new run starts.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
import os
import re
import sys

from . import session
from . import utils as ut


TOKEN_VARIABLES = ('GH_TOKEN', 'GITHUB_TOKEN', 'GITLAB_TOKEN')
MASK = '***'
ANSI_PATTERN = re.compile(r'\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07')
TAG_WIDTH = 6

logger = ut.get_logger(__name__)


def sessions_dir() -> Path:
    """Return the directory that holds the session logs."""
    return ut.log_dir().joinpath('sessions')


def prune(directory: Path, retention_days: int | None, *, now: datetime | None = None) -> list[Path]:
    """Delete session logs in ``directory`` last modified more than ``retention_days`` days ago.

    ``None`` keeps every log. Files that cannot be deleted are reported at
    debug level and left in place.

    Returns:
        The deleted files.
    """
    if retention_days is None or not directory.is_dir():
        return []
    limit = (now or datetime.now()).timestamp() - timedelta(days=retention_days).total_seconds()
    deleted: list[Path] = []
    for path in directory.glob('*.log'):
        try:
            if path.is_file() and path.stat().st_mtime < limit:
                path.unlink()
                deleted.append(path)
        except OSError as exc:
            logger.debug(f"Unable to delete old session log '{path}': {exc}")
    return deleted


_NAME_PATTERN = re.compile(
    r'^(?P<time>\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2})_(?P<command>[a-z]+)(?:-(?P<index>\d+))?\.log$'
)


@dataclass(frozen=True)
class SessionLogInfo:
    """A session log file, as listed by :func:`list_logs`.

    Attributes:
        path: The log file.
        started: Start time of the run, from the file name.
        command: ``install`` or ``uninstall``.
    """

    path: Path
    started: datetime
    command: str


def list_logs(directory: Path | None = None) -> list[SessionLogInfo]:
    """Return the session logs in ``directory`` (:func:`sessions_dir` by default), newest first.

    Files whose name does not follow the session log pattern are left out. A
    missing directory gives an empty list. Runs started in the same second
    (``…_install-2.log``) are ordered by their index.
    """
    directory = directory or sessions_dir()
    found: list[tuple[datetime, int, SessionLogInfo]] = []
    try:
        paths = list(directory.glob('*.log')) if directory.is_dir() else []
    except OSError:
        paths = []
    for path in paths:
        match = _NAME_PATTERN.match(path.name)
        if match is None:
            continue
        try:
            started = datetime.strptime(match['time'], '%Y-%m-%dT%H-%M-%S')
        except ValueError:
            continue
        index = int(match['index'] or 1)
        found.append((started, index, SessionLogInfo(path, started, match['command'])))
    found.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [info for _, _, info in found]


def _open_new(directory: Path, stem: str):
    """Create ``stem.log`` (or ``stem-2.log``…) exclusively, readable only by its owner, and open it."""
    directory.mkdir(parents=True, exist_ok=True)
    for index in range(1, 1000):
        name = f"{stem}.log" if index == 1 else f"{stem}-{index}.log"
        path = directory.joinpath(name)
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            continue
        return path, os.fdopen(fd, 'w', encoding='utf-8', newline='\n', buffering=1)
    raise FileExistsError(f"[-] Too many session logs named '{stem}' in '{directory}'")


class SessionLogSink(session.Sink):
    """Writes the events of a run to a session log file (see the module documentation).

    Args:
        path: File the sink writes.
        stream: Open text stream for ``path``.
        secrets: Values to replace with ``***``.
    """

    def __init__(self, path: Path, stream, secrets: list[str] | None = None):
        self.path = path
        self._stream = stream
        self._secrets = sorted({value for value in (secrets or []) if value}, key=len, reverse=True)

    @classmethod
    def create(
        cls,
        command: str,
        *,
        directory: Path | None = None,
        retention_days: int | None = None,
        now: datetime | None = None,
    ) -> 'SessionLogSink':
        """Delete expired logs, then create the log file for a new ``command`` run.

        Args:
            command: ``install`` or ``uninstall``; part of the file name.
            directory: Where the logs live; :func:`sessions_dir` by default.
            retention_days: Age limit for older logs; ``None`` keeps them all.
            now: Start time of the run (for tests).
        """
        directory = directory or sessions_dir()
        now = now or datetime.now()
        prune(directory, retention_days, now=now)
        path, stream = _open_new(directory, f"{now:%Y-%m-%dT%H-%M-%S}_{command}")
        secrets = [os.environ.get(name, '') for name in TOKEN_VARIABLES]
        return cls(path, stream, [value for value in secrets if len(value) >= 8])

    def _clean(self, text: str) -> str:
        text = ANSI_PATTERN.sub('', str(text))
        for secret in self._secrets:
            text = text.replace(secret, MASK)
        return text

    def _write(self, event: session.Event, tag: str, text: str = '') -> None:
        stamp = event.time.isoformat(timespec='milliseconds')
        lines = self._clean(text).split('\n') or ['']
        for line in lines:
            self._stream.write(f"{stamp} {tag.ljust(TAG_WIDTH)} {line}".rstrip() + '\n')

    def handle(self, event: session.Event) -> None:
        """Write ``event`` as one or more tagged lines."""
        if isinstance(event, session.RunStarted):
            admin = 'yes' if event.admin else 'no'
            started = 'tui, as' if event.origin == 'tui' else 'argv:'
            self._write(event, 'RUN', (
                f"aplet {event.version} | {started} {' '.join(event.argv) or event.command} | "
                f"platform: {' '.join(event.platform_tokens) or 'unknown'} | admin: {admin}"
            ))
        elif isinstance(event, session.PlanReady):
            for line in event.lines or ('(nothing to do)',):
                self._write(event, 'PLAN', line)
        elif isinstance(event, session.PlanAnswered):
            self._write(event, 'ANSWER', f"{'approved' if event.approved else 'not approved'} ({event.answer})")
        elif isinstance(event, session.AppStarted):
            via = f" via {event.method}" if event.method else ''
            self._write(event, 'APP', f"{event.label} ({event.role}){via}")
        elif isinstance(event, session.CommandStarted):
            self._write(event, 'READ' if event.kind == session.READ else 'EXEC', f"$ {event.command}")
        elif isinstance(event, session.OutputLine):
            self._write(event, 'ERR' if event.stream == 'stderr' else 'OUT', event.text)
        elif isinstance(event, session.CommandFinished):
            code = 'stopped' if event.returncode is None else str(event.returncode)
            self._write(event, 'EXIT', f"{code} ({event.duration:.2f}s)")
        elif isinstance(event, session.ActionApplied):
            self._write(event, 'ACTION', event.action)
            for key, value in event.params.items():
                value = str(value)
                if '\n' in value.rstrip('\n'):
                    self._write(event, 'ACTION', f"{key}: |")
                    self._write(event, 'ACTION', '\n'.join(f"  {line}" for line in value.rstrip('\n').split('\n')))
                else:
                    self._write(event, 'ACTION', f"{key}: {value.rstrip()}")
        elif isinstance(event, session.LogRecord):
            self._write(event, 'LOG', f"{event.level} {event.message}")
        elif isinstance(event, session.AppFinished):
            result = event.result
            reason = f": {result.reason}" if result.reason else ''
            self._write(event, 'RESULT', f"{result.name} {result.outcome}{reason}")
        elif isinstance(event, session.RunFinished):
            self._write(event, 'END', event.result.status)

    def close(self) -> None:
        try:
            self._stream.close()
        except OSError:
            pass


def platform_tokens() -> tuple[str, ...]:
    """Return the install tokens of this host, sorted, for the log header."""
    try:
        return tuple(sorted(ut.Platform.host_install_tokens()))
    except Exception:
        return ()


def is_admin() -> bool:
    """Return whether Aplet runs as root or as a Windows administrator."""
    if hasattr(os, 'geteuid'):
        return os.geteuid() == 0
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def argv() -> tuple[str, ...]:
    """Return the command line Aplet was started with, without the program name."""
    return tuple(sys.argv[1:])
