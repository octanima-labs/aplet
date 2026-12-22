from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Literal

import copy
import json
import platformdirs
import os
import platform
import re
import shlex
import shutil
import signal
import struct
import subprocess
import sys
import threading
import tuning
import warnings
import yaml
from confease import DEF, SYS, USR, Confease, ConfeaseWarning, KeyedList

from .patterns import parse_pattern


PACKAGE_DIR: Path = Path(__file__).parent
RESOURCE_DIR: Path = PACKAGE_DIR / 'resources'
LOG_FILE_NAME = 'aplet.log'
#: Variables the standalone launcher (PyApp) sets for Aplet itself. ``PYAPP``
#: holds the executable's location; commands Aplet runs never see them.
LAUNCHER_ENV_VARS: tuple[str, ...] = ('PYAPP', 'PYAPP_COMMAND_NAME')
_launcher_executable: Path | None = None


def aplet_version() -> str | None:
    """Return the installed Aplet version, or ``None`` when Aplet runs from an uninstalled source tree."""
    from importlib import metadata

    try:
        return metadata.version('aplet')
    except metadata.PackageNotFoundError:
        return None


def _executable_from(value: str | None) -> Path | None:
    if not value:
        return None
    candidate = Path(value)
    return candidate if candidate.is_file() else None


def standalone_executable() -> Path | None:
    """Return the standalone executable that started Aplet, or ``None`` for a Python package installation.

    The standalone launcher names its own location in the ``PYAPP``
    environment variable. :func:`detach_launcher_environment` remembers that
    location before removing the variable, so the answer stays the same after it.
    """
    if _launcher_executable is not None:
        return _launcher_executable
    return _executable_from(os.environ.get('PYAPP'))


def detach_launcher_environment() -> None:
    """Remove the standalone launcher's variables (:data:`LAUNCHER_ENV_VARS`) from this process's environment.

    Every command Aplet runs inherits the environment, so after this call
    those commands see the user's environment as if Aplet were a Python
    package; tools that are themselves standalone executables (such as Hatch)
    then behave as when the user runs them. The executable's location stays
    available through :func:`standalone_executable`. Call it once at startup,
    before running any command.
    """
    global _launcher_executable
    _launcher_executable = standalone_executable()
    for name in LAUNCHER_ENV_VARS:
        os.environ.pop(name, None)


def log_dir() -> Path:
    """Return the user log directory, which holds ``aplet.log`` and the ``sessions`` directory.

    It is the platform's user log directory for ``aplet`` (``platformdirs``),
    such as ``~/.local/state/aplet/log`` on Linux.
    """
    return platformdirs.user_log_path('aplet')


def log_file() -> Path:
    """Return the diagnostic log file that every command writes."""
    return log_dir().joinpath(LOG_FILE_NAME)


def configure_logging(level: str = 'INFO', stream=None, *, console: bool = True, force: bool = False) -> None:
    """Configure file and console logging.

    The diagnostic log goes to :func:`log_file`.

    Args:
        level: Root log level name.
        stream: Console stream; ``None`` keeps the default (stdout). Pass
            ``sys.stderr`` when stdout must carry only machine-readable output.
        console: ``False`` installs no console handler, for full-screen front
            ends (the TUI) that show messages themselves; the diagnostic log
            is written as usual.
        force: Replace the handlers a previous call installed.
    """
    path = log_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    options = {'force': True} if force else {}
    tuning.basicConfig(
        filename=str(path),
        console=console,
        level=level,
        max_bytes='10 MB',
        backup_count=3,
        stream=stream,
        **options,
    )


def get_logger(name: str):
    return tuning.getLogger(name)


def error_text(exc: BaseException) -> str:
    """Return the message of ``exc`` ready to log.

    Aplet's errors start with ``[-] `` so they read well when raised; the
    logger adds its own level marker, so log messages drop that prefix.
    """
    return str(exc).removeprefix('[-] ')


class Display:
    ANSI_RESET = '\033[0m'
    ANSI_BOLD = '\033[1m'
    ANSI_BOLD_GREEN = '\033[1;92m'
    ANSI_DIM = '\033[90m'
    ANSI_RED = '\033[91m'
    ANSI_KEY = '\033[92m'
    ANSI_VALUE = '\033[96m'
    ANSI_SPECIAL = '\033[93m'
    ANSI_WARNING = '\033[95m'

    @staticmethod
    def supports_color() -> bool:
        return sys.stdout.isatty() and 'NO_COLOR' not in os.environ

    @staticmethod
    def apply(text: str, color: str, *, force: bool = False) -> str:
        if not force and not Display.supports_color():
            return text
        return f"{color}{text}{Display.ANSI_RESET}"

    @staticmethod
    def color_key(text: str, *, force: bool = False) -> str:
        return Display.apply(text, Display.ANSI_KEY, force=force)

    @staticmethod
    def color_value(text: str, *, force: bool = False) -> str:
        return Display.apply(text, Display.ANSI_VALUE, force=force)

    @staticmethod
    def color_special(text: str, *, force: bool = False) -> str:
        return Display.apply(text, Display.ANSI_SPECIAL, force=force)

    @staticmethod
    def color_warning(text: str, *, force: bool = False) -> str:
        """Color text that needs attention but is not an error, such as a manager to install first."""
        return Display.apply(text, Display.ANSI_WARNING, force=force)

    @staticmethod
    def color_dim(text: str, *, force: bool = False) -> str:
        return Display.apply(text, Display.ANSI_DIM, force=force)

    @staticmethod
    def color_red(text: str, *, force: bool = False) -> str:
        return Display.apply(text, Display.ANSI_RED, force=force)

    @staticmethod
    def bold(text: str, *, force: bool = False) -> str:
        return Display.apply(text, Display.ANSI_BOLD, force=force)

    @staticmethod
    def bold_green(text: str, *, force: bool = False) -> str:
        return Display.apply(text, Display.ANSI_BOLD_GREEN, force=force)

    @staticmethod
    def print_list(*args) -> None:
        if len(args) == 0:
            print('<empty list>')
            return
        if len(args) == 1 and isinstance(args[0], list):
            values = args[0]
        else:
            values = list(args)
        for ind, val in enumerate(values, 1):
            print(f"{ind:>3d}. {val}")


HAS_LIBYAML: bool = bool(getattr(yaml, '__with_libyaml__', False))
"""Whether PyYAML's C parser (libyaml) is available. :class:`Yaml` reads it on
every call, so tests can set it to ``False`` to force the pure-Python parser."""

_MERGE_TAG = 'tag:yaml.org,2002:merge'


@dataclass(frozen=True)
class Duplicate:
    """A key repeated inside one YAML mapping.

    Attributes:
        path: Keys leading to the mapping that repeats the key, from the
            document root; ``()`` for the root mapping. Sequence items are
            given by their index.
        key: The repeated key, as constructed (``'apt'``, ``1``...).
        lines: 1-based line of every occurrence of the key, in file order.
    """

    path: tuple
    key: object
    lines: tuple[int, ...]


@dataclass(frozen=True)
class YamlDocument:
    """A parsed YAML document, with the keys it repeats and the lines of its apps.

    Attributes:
        data: The plain data, as ``yaml.safe_load`` returns it (the last of
            repeated keys wins).
        duplicates: Every key repeated inside a mapping, in file order. Merge
            keys (``<<``) are not reported.
        app_lines: For each key of the top-level ``apps`` mapping, as text,
            the 1-based line of every definition; empty when the document has
            no ``apps`` mapping.
    """

    data: object
    duplicates: tuple[Duplicate, ...] = ()
    app_lines: dict[str, list[int]] = field(default_factory=dict)

    def duplicates_under(self, path: tuple) -> list[Duplicate]:
        """Return the duplicates inside the node at ``path``, such as ``('apps', 'docker')``.

        A key repeated in the mapping that holds ``path`` (for example a
        second ``docker`` under ``apps``) is not inside it and is left out.
        """
        path = tuple(path)
        return [duplicate for duplicate in self.duplicates if duplicate.path[:len(path)] == path]


class Yaml:
    """Aplet's single entry point for parsing YAML.

    Every reader uses PyYAML's safe loader on its C parser when
    :data:`HAS_LIBYAML` is true, and on the pure-Python parser otherwise; both
    yield the same data. When the C parser rejects the text, the text is
    parsed again with the pure-Python parser so the error reads the same
    (with its source excerpt) wherever Aplet runs.
    """

    @staticmethod
    def _loaders() -> list[type]:
        """Return the loader classes to try, fastest first."""
        if HAS_LIBYAML and hasattr(yaml, 'CSafeLoader'):
            return [yaml.CSafeLoader, yaml.SafeLoader]
        return [yaml.SafeLoader]

    @classmethod
    def _parse(cls, text: str, parse):
        """Run ``parse(loader_class)``; on a YAML error from the C parser, run it again with the pure-Python one."""
        loaders = cls._loaders()
        try:
            return parse(loaders[0])
        except yaml.YAMLError:
            if len(loaders) == 1:
                raise
        return parse(loaders[-1])

    @classmethod
    def loads(cls, text: str):
        """Parse ``text`` like ``yaml.safe_load``: the last of repeated keys wins.

        Raises:
            yaml.YAMLError: The text is not valid YAML; the message is the
                pure-Python parser's.
        """
        return cls._parse(text, lambda loader: yaml.load(text, Loader=loader))

    @classmethod
    def load(cls, path: str | Path):
        """Read the UTF-8 file at ``path`` and parse it with :meth:`loads`.

        Raises:
            OSError: The file cannot be read.
            UnicodeDecodeError: The file is not UTF-8.
            yaml.YAMLError: The file is not valid YAML.
        """
        return cls.loads(Path(path).read_text(encoding='utf-8'))

    @classmethod
    def compose(cls, text: str):
        """Return the node tree of ``text`` (``yaml.compose``), or ``None`` for an empty document.

        Nodes carry their start and end marks (0-based line and column), which
        editors use to locate entries in the text without reformatting it.

        Raises:
            yaml.YAMLError: The text is not valid YAML.
        """
        def compose(loader_class):
            loader = loader_class(text)
            try:
                return loader.get_single_node()
            finally:
                loader.dispose()

        return cls._parse(text, compose)

    @classmethod
    def document(cls, text: str) -> YamlDocument:
        """Parse ``text`` into a :class:`YamlDocument` in a single pass.

        The node tree is composed first, walked to record repeated keys and
        the lines of the ``apps`` entries, and then constructed into the same
        data :meth:`loads` returns.

        Raises:
            yaml.YAMLError: The text is not valid YAML.
        """
        return cls._parse(text, lambda loader: cls._document(text, loader))

    @classmethod
    def _document(cls, text: str, loader_class: type) -> YamlDocument:
        loader = loader_class(text)
        try:
            node = loader.get_single_node()
            if node is None:
                return YamlDocument(None)
            duplicates: list[Duplicate] = []
            cls._walk(loader, node, (), duplicates, set())
            app_lines = cls._app_lines(loader, node)
            data = loader.construct_document(node)
        finally:
            loader.dispose()
        duplicates.sort(key=lambda duplicate: duplicate.lines)
        return YamlDocument(data, tuple(duplicates), app_lines)

    @staticmethod
    def _key(loader, node):
        """Return the constructed value of a scalar key node, or ``None`` when it is not a hashable scalar."""
        if not isinstance(node, yaml.ScalarNode):
            return None
        try:
            value = loader.construct_object(node)
            hash(value)
        except (yaml.YAMLError, TypeError):
            return (node.tag, node.value)
        return value

    @classmethod
    def _walk(cls, loader, node, path: tuple, duplicates: list[Duplicate], seen: set[int]) -> None:
        """Record the repeated keys of every mapping under ``node``; aliased nodes are walked once."""
        if id(node) in seen:
            return
        seen.add(id(node))
        if isinstance(node, yaml.SequenceNode):
            for index, item in enumerate(node.value):
                cls._walk(loader, item, (*path, index), duplicates, seen)
            return
        if not isinstance(node, yaml.MappingNode):
            return
        lines: dict[object, list[int]] = {}
        for key_node, value_node in node.value:
            if key_node.tag == _MERGE_TAG:
                continue
            key = cls._key(loader, key_node)
            if key is not None:
                lines.setdefault(key, []).append(key_node.start_mark.line + 1)
            cls._walk(loader, value_node, (*path, key), duplicates, seen)
        duplicates.extend(
            Duplicate(path, key, tuple(key_lines)) for key, key_lines in lines.items() if len(key_lines) > 1
        )

    @classmethod
    def _app_lines(cls, loader, root) -> dict[str, list[int]]:
        """Return the 1-based lines of each key of the top-level ``apps`` mapping (the last ``apps`` key wins)."""
        if not isinstance(root, yaml.MappingNode):
            return {}
        apps = None
        for key_node, value_node in root.value:
            if cls._key(loader, key_node) == 'apps':
                apps = value_node
        if not isinstance(apps, yaml.MappingNode):
            return {}
        lines: dict[str, list[int]] = {}
        for key_node, _ in apps.value:
            if key_node.tag != _MERGE_TAG:
                lines.setdefault(str(cls._key(loader, key_node)), []).append(key_node.start_mark.line + 1)
        return lines


class CommandError(subprocess.CalledProcessError):
    """A command exited with a non-zero status.

    Its text names the command, the exit status, and the last non-empty line
    the command printed (stderr first, then stdout), so a failure explains
    itself without the full output, which the session log keeps.

    Attributes:
        last_line: Last non-empty output line, or ``None`` when the command
            printed nothing.
    """

    def __init__(self, returncode: int, cmd, output=None, stderr=None, display: str | None = None):
        super().__init__(returncode, cmd, output=output, stderr=stderr)
        self.display = display if display is not None else (cmd if isinstance(cmd, str) else shlex.join(cmd))
        self.last_line = self._last_line(stderr) or self._last_line(output)

    @staticmethod
    def _last_line(text) -> str | None:
        if not text:
            return None
        if isinstance(text, bytes):
            text = text.decode(errors='replace')
        lines = [line.strip() for line in str(text).splitlines() if line.strip()]
        return lines[-1] if lines else None

    def __str__(self) -> str:
        command = ' '.join(self.display.split()) if '\n' in self.display else self.display
        if len(command) > 200:
            command = command[:197] + '...'
        text = f"$ {command} exited with status {self.returncode}"
        if self.last_line:
            text += f": {self.last_line}"
        return text


class _OutputReader:
    """Reads one pipe of a running command, line by line, and reports each line to the run.

    A carriage return without a line break (a progress bar redrawing itself)
    replaces the pending line instead of ending it, so only the final state of
    a redrawn line is reported.
    """

    def __init__(self, pipe, stream: str, encoding: str, run, command_id: int):
        import codecs

        self._pipe = pipe
        self._stream = stream
        self._run = run
        self._id = command_id
        self._decoder = codecs.getincrementaldecoder(encoding)(errors='replace')
        self.chunks: list[str] = []
        self._pending = ''
        self.thread = threading.Thread(target=self._read, daemon=True)

    def start(self) -> None:
        self.thread.start()

    def _read(self) -> None:
        try:
            while True:
                data = self._pipe.read1(65536) if hasattr(self._pipe, 'read1') else self._pipe.read(65536)
                if not data:
                    break
                self._feed(self._decoder.decode(data))
            self._feed(self._decoder.decode(b'', final=True))
        except (OSError, ValueError):
            pass
        finally:
            if self._pending:
                self._line(self._pending)
                self._pending = ''

    def _feed(self, text: str) -> None:
        if not text:
            return
        text = text.replace('\r\n', '\n')
        self.chunks.append(text)
        buffer = self._pending + text
        *complete, self._pending = buffer.split('\n')
        for line in complete:
            self._line(line)
        if '\r' in self._pending:
            self._pending = self._pending.rsplit('\r', 1)[-1]

    def _line(self, line: str) -> None:
        if '\r' in line:
            line = line.rstrip('\r').rsplit('\r', 1)[-1]
        if self._run is not None:
            from . import session

            self._run.emit(session.OutputLine(id=self._id, stream=self._stream, text=line))

    def text(self) -> str:
        return ''.join(self.chunks)


class Shell:
    @staticmethod
    def quote(value: str) -> str:
        """Quote ``value`` as one argument for the shell :meth:`run` uses.

        POSIX quoting serves both ``bash`` and ``/bin/sh``; Windows quoting
        suits PowerShell.
        """
        if platform.system() == 'Windows':
            return "'" + value.replace("'", "''") + "'"
        return shlex.quote(value)

    @staticmethod
    def console_encoding() -> str | None:
        """Return the encoding of command output: ``oem`` on Windows, ``None`` (the locale's) elsewhere.

        Windows PowerShell writes in the console's OEM code page (cp850 on a
        Spanish system), not UTF-8.
        """
        return 'oem' if platform.system() == 'Windows' else None

    @staticmethod
    def run(cmd: str, **kwargs) -> subprocess.CompletedProcess:
        """Run ``cmd`` in the host's shell and return its result.

        On POSIX hosts the shell is ``bash`` when it is on the ``PATH``,
        otherwise ``/bin/sh`` (stock Alpine Linux ships no ``bash``); it is
        looked up on each call. On Windows it is PowerShell.

        The command is detached from the user's standard input (``input=``
        data is still delivered through a pipe), and both output streams are
        read line by line: each line is reported to the active run (see
        :mod:`aplet.session`) and also returned, stdout and stderr apart, so
        callers can parse them. Commands started inside
        :func:`aplet.session.read_only` are reported as read-only checks.

        Args:
            cmd: Command or multi-line script.
            check: Raise :class:`CommandError` on a non-zero exit status (default).
            timeout: Seconds to wait before killing the command; with
                ``start_new_session``, the processes it started are killed too.
            input: Text written to the command's standard input.
            capture_output: ``False`` leaves the output on the terminal,
                unread and unreported.
            start_new_session: Run the command in its own process group,
                which an interrupt stops as a whole. POSIX only: on Windows
                an interrupt stops the command itself, as without this option.

        Raises:
            CommandError: The command failed and ``check`` is true.
            subprocess.TimeoutExpired: The command outlived ``timeout``.
            KeyboardInterrupt: The user interrupted; the command was stopped.
        """
        if platform.system() == 'Windows':
            popen_args = ['powershell.exe', '-NoProfile', '-Command', cmd]
        else:
            popen_args = cmd
            kwargs.setdefault('shell', True)
            if 'executable' not in kwargs:
                kwargs['executable'] = 'bash' if shutil.which('bash') else '/bin/sh'
        return Shell.execute(popen_args, display=cmd, **kwargs)

    @staticmethod
    def run_args(args: list[str], *, display: str | None = None, **kwargs) -> subprocess.CompletedProcess:
        """Run the program ``args`` without a shell, with the same reporting and options as :meth:`run`.

        Args:
            display: How the command appears in logs and errors; defaults to
                ``args`` joined as a shell command.
        """
        return Shell.execute(list(args), display=display or shlex.join(args), **kwargs)

    @staticmethod
    def start(popen_args, *, display: str, input=None, **kwargs) -> '_StartedCommand':
        """Start a command whose output is read and reported as :meth:`run` does; the caller waits for it.

        Use it when the caller manages the wait itself (custom timeouts or
        process-tree shutdown); :meth:`execute` covers the usual case.
        """
        from . import session

        kwargs.pop('text', None)
        kwargs.pop('encoding', None)
        kwargs.pop('errors', None)
        kwargs.setdefault('stdin', subprocess.PIPE if input is not None else subprocess.DEVNULL)
        kwargs['stdout'] = subprocess.PIPE
        kwargs['stderr'] = subprocess.PIPE
        session.raise_if_cancelled()
        run = session.current()
        command_id = run.next_command_id() if run is not None else 0
        if run is not None:
            run.emit(session.CommandStarted(id=command_id, command=display, kind=session.command_kind()))
        process = subprocess.Popen(popen_args, **kwargs)
        return _StartedCommand(process, display, input, run, command_id)

    @staticmethod
    def execute(popen_args, *, display: str, **kwargs) -> subprocess.CompletedProcess:
        """Run ``popen_args`` (``subprocess.Popen`` arguments), report it, and return its result.

        See :meth:`run` for the options and exceptions.
        """
        capture_output = kwargs.pop('capture_output', True)
        check = kwargs.pop('check', True)
        timeout = kwargs.pop('timeout', None)
        input_data = kwargs.pop('input', None)
        if not capture_output:
            from . import session

            kwargs.setdefault('stdin', subprocess.DEVNULL)
            kwargs.pop('text', None)
            session.raise_if_cancelled()
            process = subprocess.Popen(popen_args, text=True, **kwargs)
            try:
                returncode = _wait_cancellable(process, timeout, session.current())
            except KeyboardInterrupt:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                raise
            if check and returncode != 0:
                raise CommandError(returncode, process.args, display=display)
            return subprocess.CompletedProcess(process.args, returncode, None, None)
        # Windows has no process groups to signal (no os.killpg).
        use_process_group = kwargs.get('start_new_session') is True and hasattr(os, 'killpg')
        started = Shell.start(popen_args, display=display, input=input_data, **kwargs)
        process = started.process
        try:
            started.wait(timeout=timeout)
        except KeyboardInterrupt:
            if use_process_group:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            else:
                process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                if use_process_group:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                else:
                    process.kill()
                process.wait()
            started.finish()
            raise
        except subprocess.TimeoutExpired as exc:
            if kwargs.get('start_new_session') is True:
                _kill_process_tree(process, use_process_group)
            process.kill()
            process.wait()
            result = started.finish()
            exc.output = result.stdout
            exc.stderr = result.stderr
            raise
        result = started.finish()
        if check and result.returncode != 0:
            raise CommandError(
                result.returncode, result.args, output=result.stdout, stderr=result.stderr, display=display
            )
        return result


class _StartedCommand:
    """A command started by :meth:`Shell.start` whose output is being read."""

    def __init__(self, process: subprocess.Popen, display: str, input_data, run, command_id: int):
        import time

        self.process = process
        self.display = display
        self._run = run
        self._id = command_id
        self._started = time.monotonic()
        self._finished: subprocess.CompletedProcess | None = None
        encoding = Shell.console_encoding() or _locale_encoding()
        self._readers = [
            _OutputReader(process.stdout, 'stdout', encoding, run, command_id),
            _OutputReader(process.stderr, 'stderr', encoding, run, command_id),
        ]
        for reader in self._readers:
            reader.start()
        if input_data is not None and process.stdin is not None:
            writer = threading.Thread(target=self._write_input, args=(input_data,), daemon=True)
            writer.start()

    def _write_input(self, data) -> None:
        try:
            if isinstance(data, str):
                data = data.encode(Shell.console_encoding() or _locale_encoding(), errors='replace')
            self.process.stdin.write(data)
            self.process.stdin.close()
        except (OSError, ValueError):
            pass

    def wait(self, timeout: float | None = None) -> int:
        """Wait for the command to exit; see ``subprocess.Popen.wait``.

        Raises ``KeyboardInterrupt`` as soon as the run the command belongs
        to is cancelled (see :meth:`aplet.session.Run.cancel`), so the caller
        stops the command as it does on Ctrl+C.
        """
        return _wait_cancellable(self.process, timeout, self._run)

    def finish(self) -> subprocess.CompletedProcess:
        """Collect the output once the process has exited, report the end, and return the result."""
        import time

        if self._finished is not None:
            return self._finished
        for reader in self._readers:
            reader.thread.join(timeout=5)
        returncode = self.process.poll()
        if self._run is not None:
            from . import session

            self._run.emit(session.CommandFinished(
                id=self._id, returncode=returncode, duration=time.monotonic() - self._started
            ))
        self._finished = subprocess.CompletedProcess(
            self.process.args, returncode, self._readers[0].text(), self._readers[1].text()
        )
        return self._finished


def _kill_process_tree(process: subprocess.Popen, use_process_group: bool) -> None:
    """Kill ``process`` and the processes it started: its process group on POSIX, ``taskkill /T`` on Windows.

    Commands that outlive their time limit may have started programs that
    keep the output pipes open; killing only the shell would leave them running.
    """
    if use_process_group:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    elif platform.system() == 'Windows':
        subprocess.run(
            ['taskkill', '/T', '/F', '/PID', str(process.pid)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )


#: Seconds between checks for a cancelled run while a command runs.
CANCEL_POLL_SECONDS = 0.1


def _wait_cancellable(process: subprocess.Popen, timeout: float | None, run) -> int:
    """Wait for ``process`` like ``Popen.wait``, raising ``KeyboardInterrupt`` once ``run`` is cancelled."""
    import time

    if run is None:
        return process.wait(timeout=timeout)
    deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        if run.cancelled:
            raise KeyboardInterrupt()
        remaining = None if deadline is None else deadline - time.monotonic()
        if remaining is not None and remaining <= 0:
            raise subprocess.TimeoutExpired(process.args, timeout)
        step = CANCEL_POLL_SECONDS if remaining is None else min(CANCEL_POLL_SECONDS, remaining)
        try:
            return process.wait(timeout=step)
        except subprocess.TimeoutExpired:
            continue


def _locale_encoding() -> str:
    import locale

    return locale.getpreferredencoding(False) or 'utf-8'


ELF_MAGIC = b'\x7fELF'
ELF_PT_INTERP = 3
# Offsets of e_phoff, e_phentsize/e_phnum, p_offset, and p_filesz, and the word format, per ELF class.
_ELF_LAYOUT = {
    1: {'phoff': 28, 'phsizes': 42, 'p_offset': 4, 'p_filesz': 16, 'word': 'I'},
    2: {'phoff': 32, 'phsizes': 54, 'p_offset': 8, 'p_filesz': 32, 'word': 'Q'},
}


def elf_interpreter(data: bytes) -> str | None:
    """Return the program interpreter (``PT_INTERP``) named by the ELF image at the start of ``data``.

    Handles 32- and 64-bit images in either byte order. ``data`` may hold
    only the beginning of a file, as long as it covers the ELF header, the
    program headers, and the interpreter path.

    Returns:
        The interpreter path, such as ``/lib/ld-musl-x86_64.so.1``, or
        ``None`` when ``data`` is not ELF, is truncated, or declares no
        interpreter (a static executable).
    """
    if len(data) < 16 or data[:4] != ELF_MAGIC:
        return None
    layout = _ELF_LAYOUT.get(data[4])
    order = {1: '<', 2: '>'}.get(data[5])
    if layout is None or order is None:
        return None
    word = order + layout['word']
    try:
        (phoff,) = struct.unpack_from(word, data, layout['phoff'])
        phentsize, phnum = struct.unpack_from(order + 'HH', data, layout['phsizes'])
        for index in range(phnum):
            header = phoff + index * phentsize
            (p_type,) = struct.unpack_from(order + 'I', data, header)
            if p_type != ELF_PT_INTERP:
                continue
            (offset,) = struct.unpack_from(word, data, header + layout['p_offset'])
            (size,) = struct.unpack_from(word, data, header + layout['p_filesz'])
            raw = data[offset:offset + size]
            if size == 0 or len(raw) < size:
                return None
            return raw.split(b'\0', 1)[0].decode('utf-8', errors='replace') or None
    except struct.error:
        return None
    return None


class Platform:
    # (PATH, managers found on it) from the last detect_package_managers() scan.
    _detected_managers: tuple[str, tuple[str, ...]] | None = None
    # (C library,) found by host_libc(); None until it first runs on Linux.
    _libc: tuple[Literal['glibc', 'musl'] | None] | None = None
    #: The shell whose ELF interpreter tells the system C library (see :meth:`host_libc`).
    SYSTEM_SHELL = Path('/bin/sh')
    #: Bytes of :attr:`SYSTEM_SHELL` read to find its interpreter.
    ELF_PROBE_BYTES = 4096
    PACKAGE_MANAGERS = {
        'apt': 'Debian/Ubuntu/Kali',
        'dnf': 'Fedora/RHEL/CentOS',
        'yum': 'RHEL/CentOS (Older)',
        'pacman': 'Arch/Manjaro',
        'yay': 'Arch/Manjaro (AUR)',
        'zypper': 'openSUSE',
        'apk': 'Alpine/postmarketOS/Wolfi',
        'brew': 'macOS (Homebrew)',
        'choco': 'Windows (Chocolatey)',
        'scoop': 'Windows (Scoop)',
        'winget': 'Windows (WinGet)',
        'flatpak': 'Flatpak',
        'snap': 'Snap',
        'npm': 'npm',
        'pip': 'pip',
        'pipx': 'pipx',
        'cargo': 'cargo',
    }
    INSTALLER_ALIASES = {
        'windows': 'win',
        'archlinux': 'arch',
    }
    VALID_INSTALLER_TOKENS = {
        'linux',
        'ubuntu',
        'debian',
        'arch',
        'manjaro',
        'centos',
        'fedora',
        'rhel',
        'opensuse',
        'kali',
        'alpine',
        'glibc',
        'musl',
        'macos',
        'win',
    }
    #: C library tokens: a Linux host matches the one of its system C library.
    LIBC_TOKENS = {'glibc', 'musl'}
    LINUX_DISTRO_TOKENS = {
        'ubuntu',
        'debian',
        'arch',
        'manjaro',
        'centos',
        'fedora',
        'rhel',
        'opensuse',
        'kali',
        'alpine',
    }

    @classmethod
    def detect_package_managers(cls, announce: bool = True) -> list[str] | None:
        """Return the known package managers on ``PATH``, or ``None`` when there is none.

        The result is remembered with the ``PATH`` it was found on: later
        calls look again only when ``PATH`` changed or after
        :meth:`forget_package_managers` (called whenever Aplet changes the
        host), so the many availability checks of one command scan once.
        """
        path = os.environ.get('PATH', '')
        cached = cls._detected_managers
        if cached is not None and cached[0] == path:
            found = list(cached[1])
        else:
            found = [cmd for cmd in cls.PACKAGE_MANAGERS if shutil.which(cmd)]
            cls._detected_managers = (path, tuple(found))
        if announce:
            get_logger(__name__).debug(f"Package managers found: {', '.join(found)}")
        return found if found else None

    @classmethod
    def forget_package_managers(cls) -> None:
        """Make the next :meth:`detect_package_managers` call look at ``PATH`` again."""
        cls._detected_managers = None

    @classmethod
    def normalize_installer_token(cls, token: str) -> str:
        normalized = cls.INSTALLER_ALIASES.get(token.lower(), token.lower())
        if normalized not in cls.VALID_INSTALLER_TOKENS:
            raise ValueError(f"[-] Unknown installer platform token '{token}'")
        return normalized

    @classmethod
    def maybe_normalize_installer_token(cls, token: str) -> str | None:
        normalized = cls.INSTALLER_ALIASES.get(token.lower(), token.lower())
        return normalized if normalized in cls.VALID_INSTALLER_TOKENS else None

    @classmethod
    def installer_tokens(cls, name: str) -> list[str]:
        """Return the platform tokens of an installer, uninstaller, post-install, or probe key.

        The key is split on ``_`` and each token is normalized through
        :attr:`INSTALLER_ALIASES`. Tokens combine with OR: the key applies on a
        host that matches any of them (see :meth:`host_install_tokens`).
        Distribution tokens (:attr:`LINUX_DISTRO_TOKENS`) and C library tokens
        (:attr:`LIBC_TOKENS`) combine with each other and with OS tokens, as in
        ``glibc_macos`` or ``musl_arch``, but not with ``linux``, which already
        covers every Linux host.

        Raises:
            ValueError: The key is empty, has an unknown token, or mixes
                ``linux`` with a distribution or C library token.
        """
        tokens = [cls.normalize_installer_token(token) for token in name.split('_') if token]
        if not tokens:
            raise ValueError(f"[-] Invalid installer name '{name}'")
        if 'linux' in tokens:
            if any(token in cls.LINUX_DISTRO_TOKENS for token in tokens):
                raise ValueError(f"[-] Installer '{name}' cannot mix 'linux' with Linux distro-specific tokens")
            if any(token in cls.LIBC_TOKENS for token in tokens):
                raise ValueError(f"[-] Installer '{name}' cannot mix 'linux' with C library tokens")
        return tokens

    @classmethod
    def os_release(cls) -> dict[str, str]:
        """Return the host's freedesktop OS release data.

        Returns:
            The parsed ``os-release`` key/value pairs, or an empty mapping when
            the host provides no such file (non-Linux hosts, minimal containers).
        """
        try:
            return dict(platform.freedesktop_os_release())
        except OSError:
            return {}

    @classmethod
    def locate_package_managers(cls) -> dict[str, str | None]:
        """Return every supported package manager mapped to its resolved executable path.

        Covers the names in :attr:`PACKAGE_MANAGERS` plus ``gitnest``. Managers that
        are not found on ``PATH`` map to ``None``.
        """
        names = [*cls.PACKAGE_MANAGERS, 'gitnest']
        return {name: shutil.which(name) for name in names}

    @classmethod
    def user_tool_dirs(cls) -> list[Path]:
        """Return the per-user directories where bootstrapped package managers usually land.

        On every platform this is ``~/.local/bin`` (pip's user scheme on POSIX
        and pipx's app directory) and cargo's ``bin`` directory under
        ``CARGO_HOME`` (default ``~/.cargo``), where rustup puts ``cargo`` and
        ``cargo install`` puts crates. On POSIX hosts it adds pyenv's ``bin``
        and ``shims`` directories under ``PYENV_ROOT`` (default ``~/.pyenv``).
        On Windows it adds pyenv-win's ``bin`` and ``shims`` directories and
        every per-user Python ``Scripts`` directory under ``%APPDATA%\\Python``.
        The directories may not exist; see :meth:`extend_process_path`.
        """
        home = Path.home()
        cargo_home = Path(os.environ.get('CARGO_HOME') or home.joinpath('.cargo')).expanduser()
        dirs = [home.joinpath('.local', 'bin'), cargo_home.joinpath('bin')]
        if platform.system() == 'Windows':
            pyenv_win = home.joinpath('.pyenv', 'pyenv-win')
            dirs += [pyenv_win.joinpath('bin'), pyenv_win.joinpath('shims')]
            appdata = os.environ.get('APPDATA')
            if appdata:
                dirs += sorted(Path(appdata).joinpath('Python').glob('*/Scripts'))
            return dirs
        pyenv_root = Path(os.environ.get('PYENV_ROOT') or home.joinpath('.pyenv')).expanduser()
        return dirs + [pyenv_root.joinpath('bin'), pyenv_root.joinpath('shims')]

    @staticmethod
    def extend_process_path(dirs: list[Path]) -> list[Path]:
        """Append each existing directory that is not on ``PATH`` yet to this process's ``PATH``.

        Only Aplet's own environment changes (and so ``shutil.which`` and the
        commands it starts); shell profiles are left untouched. Entries already
        on ``PATH`` keep their priority.

        Returns:
            The directories that were added, in order.
        """
        def key(path) -> str:
            return os.path.normcase(os.path.realpath(os.path.expanduser(str(path))))

        entries = [entry for entry in os.environ.get('PATH', '').split(os.pathsep) if entry]
        present = {key(entry) for entry in entries}
        added: list[Path] = []
        for directory in dirs:
            if not directory.is_dir() or key(directory) in present:
                continue
            entries.append(str(directory))
            present.add(key(directory))
            added.append(directory)
        if added:
            os.environ['PATH'] = os.pathsep.join(entries)
        return added

    @staticmethod
    def libc_from_interpreter(interpreter: str) -> Literal['glibc', 'musl'] | None:
        """Return the C library an ELF interpreter path belongs to, from its basename.

        ``ld-musl-*`` is musl; ``ld-linux*``, ``ld64.so.*``, and ``ld.so.*``
        are glibc. Any other name gives ``None``.
        """
        name = PurePosixPath(interpreter).name
        if name.startswith('ld-musl-'):
            return 'musl'
        if name.startswith(('ld-linux', 'ld64.so.', 'ld.so.')):
            return 'glibc'
        return None

    @classmethod
    def host_libc(cls) -> Literal['glibc', 'musl'] | None:
        """Return the system C library of a Linux host: ``'glibc'``, ``'musl'``, or ``None``.

        The answer reflects the system, not the interpreter running Aplet,
        and no command runs. It comes from the ELF interpreter of
        :attr:`SYSTEM_SHELL` (symlinks followed; see
        :meth:`libc_from_interpreter`). When the shell names no known
        interpreter (static, unreadable, or not ELF), a working
        ``os.confstr('CS_GNU_LIBC_VERSION')`` means glibc; otherwise the C
        library is unknown (``None``). Non-Linux hosts always get ``None``.
        The Linux answer is computed once per process.
        """
        if platform.system() != 'Linux':
            return None
        if cls._libc is None:
            cls._libc = (cls._detect_libc(),)
        return cls._libc[0]

    @classmethod
    def _detect_libc(cls) -> Literal['glibc', 'musl'] | None:
        try:
            with cls.SYSTEM_SHELL.open('rb') as shell:
                interpreter = elf_interpreter(shell.read(cls.ELF_PROBE_BYTES))
        except OSError:
            interpreter = None
        libc = cls.libc_from_interpreter(interpreter) if interpreter else None
        if libc is not None:
            return libc
        try:
            return 'glibc' if os.confstr('CS_GNU_LIBC_VERSION') else None
        except (AttributeError, ValueError, OSError):
            return None

    @classmethod
    def host_install_tokens(cls) -> set[str]:
        """Return the platform tokens this host matches for installer and probe keys.

        On Linux the set always contains ``linux``, every recognized token
        from the OS release ``ID`` and ``ID_LIKE`` fields, and the C library
        token (``glibc`` or ``musl``, see :meth:`host_libc`) when the C
        library is known; Windows yields ``win`` and macOS ``macos``.
        """
        system = platform.system().lower()
        if system == 'linux':
            tokens = {'linux'}
            libc = cls.host_libc()
            if libc is not None:
                tokens.add(libc)
            release_data = cls.os_release()
            id_like = release_data.get('ID_LIKE', '')
            for token in id_like.split():
                normalized = cls.maybe_normalize_installer_token(token)
                if normalized is not None:
                    tokens.add(normalized)
            distro_id = release_data.get('ID')
            if distro_id:
                normalized = cls.maybe_normalize_installer_token(distro_id)
                if normalized is not None:
                    tokens.add(normalized)
            return tokens
        if system == 'windows':
            return {'win'}
        if system == 'darwin':
            return {'macos'}
        return {system}


class Files:

    @staticmethod
    def expand_path(path: str | Path) -> Path:
        return Path(os.path.expanduser(os.path.expandvars(str(path))))

    @staticmethod
    def _expand_patch_placeholders(lines: list[str]) -> list[str]:
        """Expand ``{{cmd:...}}`` in each line (see :func:`aplet.placeholders.expand_commands`)."""
        from .placeholders import expand_commands

        return [expand_commands(line) for line in lines]

    @staticmethod
    def _nearest_existing_parent(path: Path) -> Path:
        current = path
        while not current.exists():
            if current.parent == current:
                return current
            current = current.parent
        return current

    @staticmethod
    def _can_create_directly(path: Path) -> bool:
        existing_parent = Files._nearest_existing_parent(path.parent)
        return os.access(existing_parent, os.W_OK | os.X_OK)

    @staticmethod
    def _can_patch_directly(path: Path) -> bool:
        if path.exists():
            return os.access(path, os.R_OK) and os.access(path, os.W_OK)
        return Files._can_create_directly(path)

    @staticmethod
    def _can_write_directly(path: Path) -> bool:
        if path.exists():
            return os.access(path, os.W_OK)
        return Files._can_create_directly(path)

    @staticmethod
    def _can_remove_directly(path: Path) -> bool:
        if not path.exists():
            return True
        parent = Files._nearest_existing_parent(path.parent)
        return os.access(parent, os.W_OK | os.X_OK)

    @staticmethod
    def _run_privileged_helper(payload: dict) -> None:
        """Run the file operation ``payload`` through ``python -m aplet.file_helper`` with administrator rights.

        The helper runs through the elevation tool (``sudo`` or ``doas``, see
        :func:`aplet.elevation.prefix_args`), and directly as root.

        Raises:
            PermissionError: On Windows, where Aplet cannot elevate by itself.
        """
        from . import elevation

        if platform.system() == 'Windows':
            raise PermissionError('[!] Automatic elevated file operations are not supported on Windows; run Aplet from an elevated PowerShell')

        helper_cmd = elevation.prefix_args([sys.executable, '-m', 'aplet.file_helper'])
        Shell.run_args(helper_cmd, input=json.dumps(payload), display=f"{shlex.join(helper_cmd)} ({payload['action']} {payload.get('path', '')})")

    @staticmethod
    def write_text(path: str | Path, content: str, create_parents: bool = False) -> None:
        target_path = Files.expand_path(path)
        if Files._can_write_directly(target_path):
            try:
                from . import file_helper
                file_helper.write_text_impl(target_path, content, create_parents=create_parents)
                return
            except PermissionError:
                pass
        Files._run_privileged_helper(
            {
                'action': 'write_text',
                'path': str(target_path),
                'content': content,
                'create_parents': create_parents,
            }
        )

    @staticmethod
    def remove_path(path: str | Path, missing_ok: bool = False) -> None:
        target_path = Files.expand_path(path)
        if Files._can_remove_directly(target_path):
            try:
                from . import file_helper
                file_helper.remove_path_impl(target_path, missing_ok=missing_ok)
                return
            except PermissionError:
                pass
        Files._run_privileged_helper(
            {
                'action': 'remove_path',
                'path': str(target_path),
                'missing_ok': missing_ok,
            }
        )

    @staticmethod
    def patch_file(path: str | Path, block_id: str, patch: str | list[str], app_name: str = 'PATCH') -> None:
        target_path = Files.expand_path(path)
        if isinstance(patch, str):
            lines = [patch]
        elif isinstance(patch, list) and all(isinstance(line, str) for line in patch):
            lines = list(patch)
        else:
            raise TypeError(f"Unsupported type for param 'patch' ({type(patch)})")
        lines = Files._expand_patch_placeholders(lines)
        if Files._can_patch_directly(target_path):
            try:
                from . import file_helper
                file_helper.patch_file_impl(target_path, app_name, block_id, lines)
                return
            except PermissionError:
                pass
        Files._run_privileged_helper(
            {
                'action': 'patch_file',
                'path': str(target_path),
                'app_name': app_name,
                'block_id': block_id,
                'lines': lines,
            }
        )


class Icons:
    """Bundled icon words and ``ICON_OVERRIDES`` normalization."""

    FILE = RESOURCE_DIR / 'icons.yml'
    OVERRIDE_SECTIONS = {'defaults', 'apps', 'categories', 'tags', 'keywords'}
    _WORDS: dict[str, str] | None = None

    @staticmethod
    def _normalize_override_value(value: str) -> str:
        stripped = value.strip()
        return stripped if stripped else ''

    @classmethod
    def _normalize_override_mapping(cls, section_name: str, mapping: object) -> dict[str, str]:
        if not isinstance(mapping, dict):
            raise TypeError(f"[-] Config key 'ICON_OVERRIDES.{section_name}' must be a mapping")
        normalized: dict[str, str] = {}
        for key, value in mapping.items():
            if not isinstance(key, str):
                raise TypeError(f"[-] Config key 'ICON_OVERRIDES.{section_name}' must use string keys")
            if not isinstance(value, str):
                raise TypeError(f"[-] Config key 'ICON_OVERRIDES.{section_name}.{key}' must be a string")
            normalized[key.strip().lower()] = cls._normalize_override_value(value)
        return normalized

    @classmethod
    def normalize_overrides(cls, overrides: object) -> dict[str, dict[str, str]]:
        if overrides is None:
            return {}
        if not isinstance(overrides, dict):
            raise TypeError("[-] Config key 'ICON_OVERRIDES' must be a mapping")
        normalized: dict[str, dict[str, str]] = {}
        for section_name, section_value in overrides.items():
            if not isinstance(section_name, str):
                continue
            section_key = section_name.strip().lower()
            if section_key not in cls.OVERRIDE_SECTIONS:
                continue
            normalized[section_key] = cls._normalize_override_mapping(section_key, section_value)
        return normalized

    @classmethod
    def _load_words(cls) -> dict[str, str]:
        """Read the bundled icon groups into one ``word -> icon`` map.

        Each top-level key of the icon file names a group (a label for
        editors only) holding an ``icon`` string and a ``targets`` list of
        words. Words are stripped and lower-cased.

        Raises:
            TypeError: The file or a group has the wrong shape.
            ValueError: A word is listed in more than one group.
        """
        icon_data = Yaml.load(cls.FILE) or {}
        if not isinstance(icon_data, dict):
            raise TypeError(f"[-] Icon file '{cls.FILE.name}' must contain a mapping")
        words: dict[str, str] = {}
        owners: dict[str, str] = {}
        for group, entry in icon_data.items():
            icon = entry.get('icon') if isinstance(entry, dict) else None
            targets = entry.get('targets') if isinstance(entry, dict) else None
            if not isinstance(icon, str) or not isinstance(targets, list) or not all(isinstance(t, str) for t in targets):
                raise TypeError(f"[-] Icon group '{group}' needs an 'icon' string and a 'targets' list of strings")
            for target in targets:
                word = target.strip().lower()
                if word in owners:
                    raise ValueError(f"[-] Icon word '{word}' is listed in groups '{owners[word]}' and '{group}'")
                owners[word] = str(group)
                words[word] = cls._normalize_override_value(icon)
        return words

    @classmethod
    def words(cls) -> dict[str, str]:
        """Return the bundled ``word -> icon`` map, loading it on first use."""
        if cls._WORDS is None:
            cls._WORDS = cls._load_words()
        return cls._WORDS


@dataclass(frozen=True)
class InventorySource:
    """A registered inventory source from the config file.

    Attributes:
        name: Unique source name shown to the user and recorded in install state.
        path: Resolved location of the inventory file.
        builtin: Whether the source is the inventory bundled with Aplet.
        include: App-name patterns the source is limited to, or ``None`` to
            contribute every app it defines.
        exclude: App-name patterns the source leaves out, even when
            ``include`` matches them.
        enabled: Whether the source is loaded; a disabled source contributes
            no apps but stays registered.
    """

    name: str
    path: Path
    builtin: bool = False
    include: tuple[str, ...] | None = None
    exclude: tuple[str, ...] = ()
    enabled: bool = True


class ConfigError(ValueError):
    """The config file cannot be loaded or holds settings Aplet cannot use.

    Attributes:
        path: Config file that was being loaded.
        reason: Human-readable cause, without the ``[-]`` log prefix.
    """

    def __init__(self, path: Path, reason: object):
        self.path = path
        self.reason = error_text(reason).strip()
        super().__init__(f"Invalid config file '{path}': {self.reason}")


class _Delete:
    """Marker of a setting to remove from the user config file (see :meth:`Config.save_changes`)."""

    def __repr__(self) -> str:
        return 'DELETE'


@dataclass(frozen=True)
class ConfigPreview:
    """The configuration that a set of changes would produce, without writing anything.

    Attributes:
        settings: The normalized settings, as :attr:`Config.data` would hold
            them (sources as :class:`InventorySource`, disabled ones included).
        origins: Where each editable value comes from: ``default``,
            ``system``, or ``user``. Keys are ``HIDDEN_APPS``,
            ``USER_INVENTORY.exclude``, ``PREFERENCE``,
            ``DEFAULT_PACKAGE_MANAGER``, ``ELEVATION_TOOL``, ``VERSIONS.<app>``,
            ``INVENTORY_SOURCES.<name>`` (the lowest place that declares the
            source), and ``INVENTORY_SOURCES.<name>.<field>``.
    """

    settings: dict[str, object]
    origins: dict[str, str]

    def origin(self, key: str) -> str:
        """Return the origin of ``key``; ``default`` when no place sets it."""
        return self.origins.get(key, 'default')


class _RecordingEditor:
    """Embedded editor for Confease that remembers whether the last edit was accepted.

    Confease's ``edit_file()`` returns the same value for both outcomes, so
    Aplet assigns this editor to read the outcome afterwards.
    """

    def __init__(self):
        self.outcome: str | None = None

    def edit(self, initial_text: str, *, title: str, validator=None):
        import edital

        result = edital.edit_text(initial_text, title=title, validator=validator)
        self.outcome = result.outcome
        return result


class Config:
    """Aplet configuration: built-in defaults, a system file, and the user file.

    Settings combine per key in increasing priority: :meth:`defaults`, the
    system ``config.yaml`` (``$XDG_CONFIG_DIRS``/``/etc/xdg`` on Linux and
    macOS, ``%PROGRAMDATA%`` on Windows), and the user ``config.yaml``
    (``~/.config/aplet/config.yaml`` on Linux and macOS,
    ``%LOCALAPPDATA%\\aplet\\config.yaml`` on Windows). Lists are taken whole
    from the highest-priority file that defines them, except
    ``INVENTORY_SOURCES``, whose entries combine by ``name`` (a Confease keyed
    list: a higher file may change ``include``, ``exclude`` and ``enabled``
    of a lower entry, but not its ``path``); mappings such as ``VERSIONS``
    and ``USER_INVENTORY`` combine per key. The user file holds only
    the user's overrides and is created when first saved. The user inventory
    lives next to it.

    Loading and writing go through Confease; :meth:`_normalize` holds Aplet's
    rules and is used both to interpret the loaded configuration and to reject
    edits and writes that Aplet cannot use.
    """

    APP_NAME = 'aplet'
    FILE_NAME = 'config.yaml'
    FILE: Path  # user config file; set by _bind() from Confease.path
    BUILTIN_INVENTORY_PATH = RESOURCE_DIR / 'inventory.yml'
    USER_INVENTORY_FILE_NAME = 'inventory.yml'
    BUILTIN_SOURCE = 'builtin'
    USER_LAYER = 'user'
    SOURCES_KEY = 'INVENTORY_SOURCES'
    HIDDEN_KEY = 'HIDDEN_APPS'
    VERSIONS_KEY = 'VERSIONS'
    USER_EXCLUDE_KEY = 'USER_INVENTORY.exclude'
    APP_ICONS_KEY = 'ICON_OVERRIDES.apps'
    PREFERENCE_KEY = 'PREFERENCE'
    DEFAULT_MANAGER_KEY = 'DEFAULT_PACKAGE_MANAGER'
    ELEVATION_KEY = 'ELEVATION_TOOL'
    #: Values of ``ELEVATION_TOOL``; see :mod:`aplet.elevation`.
    ELEVATION_TOOLS = ('auto', 'sudo', 'doas')
    #: Settings the TUI edits; see :meth:`user_values` and :meth:`save_changes`.
    EDITABLE_KEYS = (
        SOURCES_KEY, HIDDEN_KEY, USER_EXCLUDE_KEY, VERSIONS_KEY, PREFERENCE_KEY, DEFAULT_MANAGER_KEY, ELEVATION_KEY,
    )
    DELETE = _Delete()
    _user_file_stamp: tuple[int, int] | None = None
    SOURCE_FIELDS = ('name', 'path', 'include', 'exclude', 'enabled')
    SOURCE_NAME_PATTERN = re.compile(r'^[a-z0-9][a-z0-9_-]*$')
    OBSOLETE_INVENTORY_KEY = 'DEFAULT_INVENTORY_PATH'
    OBSOLETE_REPO_DIR_KEY = 'DEFAULT_REPO_DIR'
    REMOVED_PREFERENCE_TOKENS = {'git': 'gitnest'}
    DEFAULT_PREFERENCE = [
        'apt',
        'pacman',
        'yay',
        'yum',
        'dnf',
        'zypper',
        'apk',
        'brew',
        'choco',
        'scoop',
        'winget',
        'gitnest',
        'npm',
        'pip',
        'pipx',
        'cargo',
        'flatpak',
        'snap',
        'custom_installers',
    ]
    VALID_PREFERENCE_TOKENS = set(DEFAULT_PREFERENCE)
    ORIGIN_LABELS = {DEF: 'default', SYS: 'system', USR: 'user'}
    DEFAULT_LOG_RETENTION_DAYS = 30
    DEFAULT_OUTPUT_LINES = 10
    data: dict[str, object] = {}
    obsolete_inventory_path: str | None = None
    obsolete_repo_dir: bool = False
    load_warnings: list[str] = []
    _conf: Confease | None = None

    @classmethod
    def defaults(cls) -> dict[str, object]:
        """Return the built-in value of every setting.

        ``ICON_OVERRIDES`` declares its empty sections so their structure
        shows in the commented defaults. ``VERSIONS`` maps app names to the
        version installed when none is requested (pins); pins from the system
        and user files combine per app. ``LOG_RETENTION_DAYS`` is how many
        days session logs are kept (``null`` keeps them all), and
        ``OUTPUT_LINES`` how many output lines of the running app the live
        install display shows. ``USER_INVENTORY.exclude`` lists app patterns
        the user inventory leaves out of the catalog while keeping their
        definitions in the file. ``HIDDEN_APPS`` lists app patterns that
        listings and searches leave out without changing the catalog. Patterns
        follow :mod:`aplet.patterns` (names, ``tag:`` and ``category:``).
        ``ELEVATION_TOOL`` chooses how privileged steps elevate on POSIX
        hosts: ``auto`` (``sudo`` when installed, otherwise ``doas``),
        ``sudo``, or ``doas`` (see :mod:`aplet.elevation`).
        """
        return {
            'INVENTORY_SOURCES': [{'name': cls.BUILTIN_SOURCE, 'path': cls.BUILTIN_SOURCE}],
            'USER_INVENTORY': {'exclude': []},
            'HIDDEN_APPS': [],
            'DEFAULT_PACKAGE_MANAGER': None,
            'ELEVATION_TOOL': 'auto',
            'PREFERENCE': list(cls.DEFAULT_PREFERENCE),
            'VERSIONS': {},
            'ICON_OVERRIDES': {section: {} for section in ('defaults', 'apps', 'categories', 'tags', 'keywords')},
            'LOG_RETENTION_DAYS': cls.DEFAULT_LOG_RETENTION_DAYS,
            'OUTPUT_LINES': cls.DEFAULT_OUTPUT_LINES,
        }

    @classmethod
    def system_files(cls) -> tuple[Path, ...]:
        """Return the system config files Aplet reads, most important first."""
        conf = cls._conf if cls._conf is not None else cls._bind()
        return conf.system_paths

    @classmethod
    def _new_conf(cls) -> Confease:
        """Return a new, unloaded Confease instance over the system and user config files."""
        return Confease.for_app(
            cls.APP_NAME,
            cls.FILE_NAME,
            items=cls.defaults(),
            autoload=False,
            validator=cls._normalize,
            keyed_lists={cls.SOURCES_KEY: KeyedList('name', fixed=('path',))},
        )

    @classmethod
    def _bind(cls) -> Confease:
        """Create an unloaded Confease instance and refresh :attr:`FILE` from the environment."""
        cls._conf = cls._new_conf()
        cls.FILE = cls._conf.path
        return cls._conf

    @classmethod
    def user_inventory_path(cls) -> Path:
        """Return the fixed location of the user inventory, next to the user config file."""
        return cls.FILE.parent.joinpath(cls.USER_INVENTORY_FILE_NAME)

    @classmethod
    def is_read_only_inventory(cls, path: str | Path) -> bool:
        """Return whether ``path`` points inside Aplet's bundled resources.

        Symbolic links are resolved first, so a link to the built-in inventory
        is read-only too.
        """
        resolved = Files.expand_path(path).resolve()
        return resolved.is_relative_to(RESOURCE_DIR.resolve())

    @classmethod
    def validate_source_name(cls, name: object) -> str:
        """Return ``name`` when it is a valid, non-reserved source name.

        Raises:
            ValueError: The name is not a lowercase token or is reserved.
        """
        if not isinstance(name, str) or not cls.SOURCE_NAME_PATTERN.fullmatch(name):
            raise ValueError(
                f"[-] Invalid source name '{name}': use lowercase letters, digits, '-' or '_'"
            )
        if name == cls.USER_LAYER:
            raise ValueError(f"[-] Source name '{cls.USER_LAYER}' is reserved for the user inventory")
        return name

    @staticmethod
    def _normalize_patterns(value: object, where: str) -> tuple[str, ...]:
        """Validate a list of app patterns (see :mod:`aplet.patterns`) and return the texts as a tuple.

        Raises:
            TypeError: The value is not a list of non-empty strings.
            ValueError: A pattern has an unknown prefix, nothing after its
                prefix, or a malformed category path; the message names
                ``where``.
        """
        if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
            raise TypeError(f"[-] {where} must be a list of app patterns (non-empty strings)")
        for item in value:
            try:
                parse_pattern(item)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"[-] {where}: {error_text(exc)}") from exc
        return tuple(value)

    @classmethod
    def _normalize_source_entry(cls, entry: object) -> InventorySource:
        """Validate one combined ``INVENTORY_SOURCES`` entry and return its source.

        Raises:
            TypeError: The entry or one of its fields has the wrong type, or
                the entry has no ``path``.
            ValueError: The name is invalid, a field is unknown, ``include``
                is empty, or ``builtin`` is paired with another path or name.
        """
        if not isinstance(entry, dict):
            raise TypeError("[-] Each 'INVENTORY_SOURCES' entry must be a mapping with 'name' and 'path'")
        name = cls.validate_source_name(entry.get('name'))
        unknown = [str(key) for key in entry if key not in cls.SOURCE_FIELDS]
        if unknown:
            fields = ', '.join(f"'{key}'" for key in unknown)
            raise ValueError(
                f"[-] {fields} {'is not a valid field' if len(unknown) == 1 else 'are not valid fields'} "
                f"of inventory source '{name}' (valid fields: {', '.join(cls.SOURCE_FIELDS)})"
            )
        raw_path = entry.get('path')
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise TypeError(f"[-] Inventory source '{name}' needs a 'path'")
        is_builtin = raw_path.strip().lower() == cls.BUILTIN_SOURCE
        if is_builtin != (name == cls.BUILTIN_SOURCE):
            raise ValueError(
                f"[-] The name '{cls.BUILTIN_SOURCE}' and the path '{cls.BUILTIN_SOURCE}' "
                "always go together"
            )
        include = None
        if 'include' in entry:
            include = cls._normalize_patterns(entry['include'], f"'include' of inventory source '{name}'")
            if not include:
                raise ValueError(
                    f"[-] 'include' of inventory source '{name}' is empty: use exclude: ['*'] to leave out "
                    "every app, or remove the source"
                )
        exclude = ()
        if 'exclude' in entry:
            exclude = cls._normalize_patterns(entry['exclude'], f"'exclude' of inventory source '{name}'")
        enabled = entry.get('enabled', True)
        if not isinstance(enabled, bool):
            raise TypeError(f"[-] 'enabled' of inventory source '{name}' must be true or false")
        path = cls.BUILTIN_INVENTORY_PATH if is_builtin else Files.expand_path(raw_path)
        return InventorySource(
            name=name, path=path, builtin=is_builtin, include=include, exclude=exclude, enabled=enabled,
        )

    @classmethod
    def _normalize_user_inventory(cls, value: object) -> dict[str, list[str]]:
        """Validate ``USER_INVENTORY``: only ``exclude``, a list of app patterns (see :mod:`aplet.patterns`).

        Raises:
            TypeError: The setting is not a mapping or ``exclude`` is not a
                list of non-empty strings.
            ValueError: The setting has a field other than ``exclude``.
        """
        if value is None:
            return {'exclude': []}
        if not isinstance(value, dict):
            raise TypeError("[-] Config key 'USER_INVENTORY' must be a mapping with 'exclude'")
        unknown = [str(key) for key in value if key != 'exclude']
        if unknown:
            raise ValueError(
                f"[-] The user inventory accepts only 'exclude' in 'USER_INVENTORY', not {', '.join(unknown)}"
            )
        exclude = value.get('exclude')
        patterns = () if exclude is None else cls._normalize_patterns(exclude, "'USER_INVENTORY.exclude'")
        return {'exclude': list(patterns)}

    @classmethod
    def _normalize_sources(cls, value: object) -> list[InventorySource]:
        if value is None:
            return [InventorySource(cls.BUILTIN_SOURCE, cls.BUILTIN_INVENTORY_PATH, builtin=True)]
        if not isinstance(value, list):
            raise TypeError("[-] Config key 'INVENTORY_SOURCES' must be a list")
        sources = [cls._normalize_source_entry(entry) for entry in value]
        names = [source.name for source in sources]
        duplicates = sorted({name for name in names if names.count(name) > 1})
        if duplicates:
            raise ValueError(f"[-] Duplicate inventory source names: {', '.join(duplicates)}")
        return sources

    @classmethod
    def _normalize(cls, effective: object) -> dict[str, object]:
        """Apply Aplet's rules to the effective configuration and return the normalized settings.

        Pure function: used as Confease's validator (before edits and writes
        are saved) and by :meth:`load`. The obsolete ``DEFAULT_INVENTORY_PATH``
        and ``DEFAULT_REPO_DIR`` keys are dropped here and reported by
        :meth:`load`. A removed preference token such as ``git`` is rejected
        with the name of its replacement.

        Args:
            effective: Merged settings from defaults, the system file, and the user file.

        Returns:
            Settings with sources as :class:`InventorySource` objects (the
            entries of every file combined by name, disabled ones included),
            and validated user-inventory exclusions, preference and icons.

        Raises:
            TypeError: A setting has the wrong type.
            ValueError: A setting has a value Aplet cannot use.
        """
        if effective is None:
            effective = {}
        if not isinstance(effective, dict):
            raise TypeError(f"[-] Config file '{cls.FILE.name}' must contain a mapping")
        conf: dict[str, object] = dict(effective)
        conf.pop(cls.OBSOLETE_INVENTORY_KEY, None)
        conf.pop(cls.OBSOLETE_REPO_DIR_KEY, None)
        conf['INVENTORY_SOURCES'] = cls._normalize_sources(conf.get('INVENTORY_SOURCES'))
        conf['USER_INVENTORY'] = cls._normalize_user_inventory(conf.get('USER_INVENTORY'))
        hidden = conf.get('HIDDEN_APPS')
        conf['HIDDEN_APPS'] = [] if hidden is None else list(cls._normalize_patterns(hidden, "'HIDDEN_APPS'"))
        if conf.get('DEFAULT_PACKAGE_MANAGER'):
            conf['DEFAULT_PACKAGE_MANAGER'] = str(conf['DEFAULT_PACKAGE_MANAGER']).lower()
        conf[cls.ELEVATION_KEY] = cls._normalize_elevation_tool(conf.get(cls.ELEVATION_KEY))
        preference = conf.get('PREFERENCE')
        if preference is None:
            conf['PREFERENCE'] = list(cls.DEFAULT_PREFERENCE)
        elif isinstance(preference, list) and all(isinstance(item, str) for item in preference):
            invalid = [item for item in preference if item not in cls.VALID_PREFERENCE_TOKENS]
            if invalid:
                hints = [
                    f"'{item}' was removed, use '{cls.REMOVED_PREFERENCE_TOKENS[item]}'"
                    for item in invalid
                    if item in cls.REMOVED_PREFERENCE_TOKENS
                ]
                hint = f" ({'; '.join(hints)})" if hints else ''
                raise ValueError(f"[-] Invalid PREFERENCE entries: {', '.join(invalid)}{hint}")
            conf['PREFERENCE'] = list(preference)
        else:
            raise TypeError("[-] Config key 'PREFERENCE' must be a list of strings")
        conf['VERSIONS'] = cls._normalize_versions(conf.get('VERSIONS'))
        conf['ICON_OVERRIDES'] = Icons.normalize_overrides(conf.get('ICON_OVERRIDES'))
        conf['LOG_RETENTION_DAYS'] = cls._normalize_retention(
            conf.get('LOG_RETENTION_DAYS', cls.DEFAULT_LOG_RETENTION_DAYS)
        )
        conf['OUTPUT_LINES'] = cls._normalize_output_lines(conf.get('OUTPUT_LINES', cls.DEFAULT_OUTPUT_LINES))
        return conf

    @classmethod
    def _normalize_elevation_tool(cls, value: object) -> str:
        """Validate ``ELEVATION_TOOL``: ``auto``, ``sudo``, or ``doas``, in any case (``null`` means ``auto``)."""
        if value is None:
            return 'auto'
        text = str(value).strip().lower() if isinstance(value, str) else None
        if text not in cls.ELEVATION_TOOLS:
            raise ValueError(f"[-] {cls.ELEVATION_KEY} accepts auto, sudo, or doas (got {value!r})")
        return text

    @classmethod
    def _normalize_output_lines(cls, value: object) -> int:
        """Validate ``OUTPUT_LINES``: a positive number of lines (``null`` means the default).

        Raises:
            TypeError: The value is not an integer.
            ValueError: The value is zero or negative.
        """
        if value is None:
            return cls.DEFAULT_OUTPUT_LINES
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError("[-] Config key 'OUTPUT_LINES' must be a whole number of lines")
        if value < 1:
            raise ValueError("[-] Config key 'OUTPUT_LINES' must be at least 1")
        return value

    @staticmethod
    def _normalize_retention(value: object) -> int | None:
        """Validate ``LOG_RETENTION_DAYS``: a positive number of days, or ``None`` to keep every session log.

        Raises:
            TypeError: The value is not an integer or ``null``.
            ValueError: The value is zero or negative.
        """
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError("[-] Config key 'LOG_RETENTION_DAYS' must be a whole number of days or null")
        if value < 1:
            raise ValueError("[-] Config key 'LOG_RETENTION_DAYS' must be at least 1 (use null to keep every log)")
        return value

    @staticmethod
    def _normalize_versions(value: object) -> dict[str, str]:
        """Validate ``VERSIONS``: app name to pinned version name.

        Raises:
            TypeError: The setting is not a mapping of strings to strings.
            ValueError: An app name is empty, or a version is not a valid
                version name (non-empty, without spaces or ``@``).
        """
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise TypeError("[-] Config key 'VERSIONS' must be a mapping from app name to version")
        pins: dict[str, str] = {}
        for app_name, version in value.items():
            if not isinstance(app_name, str) or not app_name.strip():
                raise TypeError("[-] Config key 'VERSIONS' must use app names as keys")
            if not isinstance(version, str):
                raise TypeError(f"[-] Config key 'VERSIONS.{app_name}' must be a string (quote version numbers)")
            if not re.fullmatch(r'[^\s@]+', version):
                raise ValueError(f"[-] Config key 'VERSIONS.{app_name}' has invalid version {version!r}")
            pins[app_name] = version
        return pins

    @classmethod
    def version_pin(cls, app_name: str) -> str | None:
        """Return the version ``VERSIONS`` pins for ``app_name``, or ``None``."""
        return (cls.data.get('VERSIONS') or {}).get(app_name)

    @classmethod
    def _read(cls, conf: Confease, keys) -> dict[str, object]:
        """Return ``{key: conf.get(key)}`` for ``keys``, collecting system-file warnings.

        Raises:
            ConfigError: The user config file cannot be read or parsed.
        """
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always', ConfeaseWarning)
            try:
                values = {key: conf.get(key) for key in keys}
            except (OSError, ValueError, TypeError, yaml.YAMLError) as exc:
                raise ConfigError(cls.FILE, exc) from exc
        cls.load_warnings = [
            str(warning.message) for warning in caught if issubclass(warning.category, ConfeaseWarning)
        ]
        return values

    @classmethod
    def load(cls) -> dict[str, object]:
        """Load the effective configuration into :attr:`data` without creating any file.

        Warnings about unusable system files are kept in :attr:`load_warnings`,
        an obsolete ``DEFAULT_INVENTORY_PATH`` value in
        :attr:`obsolete_inventory_path`, and the presence of the obsolete
        ``DEFAULT_REPO_DIR`` key in :attr:`obsolete_repo_dir`, for the caller
        to report once logging is configured.

        Raises:
            ConfigError: The user config file is unreadable, malformed, or
                holds settings Aplet cannot use.
        """
        conf = cls._bind()
        effective = cls._read(conf, [*cls.defaults(), cls.OBSOLETE_INVENTORY_KEY, cls.OBSOLETE_REPO_DIR_KEY])
        try:
            normalized = cls._normalize(effective)
        except (ValueError, TypeError) as exc:
            raise ConfigError(cls.FILE, exc) from exc
        obsolete = effective.get(cls.OBSOLETE_INVENTORY_KEY)
        cls.obsolete_inventory_path = None if obsolete is None else str(obsolete)
        cls.obsolete_repo_dir = effective.get(cls.OBSOLETE_REPO_DIR_KEY) is not None
        cls.data.clear()
        cls.data.update(normalized)
        cls._user_file_stamp = cls._file_stamp()
        return cls.data

    @classmethod
    def _file_stamp(cls) -> tuple[int, int] | None:
        """Return the user config file's modification time and size, or ``None`` when it does not exist."""
        try:
            stat = Path(cls.FILE).stat()
        except (OSError, TypeError):
            return None
        return stat.st_mtime_ns, stat.st_size

    @classmethod
    def user_file_changed(cls) -> bool:
        """Return whether the user config file changed on disk since the last :meth:`load`.

        Aplet's own saves reload the configuration, so only changes made
        elsewhere (another program, another Aplet process) count. Long-lived
        front ends such as the TUI check it before writing, so they never
        overwrite such a change without asking.
        """
        return cls._file_stamp() != cls._user_file_stamp

    @classmethod
    def set_pin(cls, app_name: str, version: str) -> None:
        """Pin ``app_name`` to ``version`` in the user config file's ``VERSIONS``.

        Only that pin changes; other pins, settings, comments, and blank lines
        stay, and the file is created when missing. The pin replaces a system
        file's pin for the same app, as any user pin does.

        Raises:
            ValueError: ``version`` is not a valid version name, or the app
                name contains a dot, which ``VERSIONS`` keys cannot hold
                (edit the file with ``aplet conf`` instead); nothing is saved.
            TypeError: ``version`` is not a string; nothing is saved.
        """
        cls._normalize_versions({app_name: version})
        if '.' in app_name:
            raise ValueError(f"[-] Cannot pin '{app_name}' here: app names with a dot need 'aplet conf'")
        conf = cls._conf if cls._conf is not None else cls._bind()
        conf.get(cls.VERSIONS_KEY)
        try:
            conf.set(f"{cls.VERSIONS_KEY}.{app_name}", version)
            conf.save()
        except Exception:
            cls._conf = None  # drop the rejected in-memory value
            raise
        cls.load()

    @classmethod
    def obsolete_key_notes(cls) -> list[tuple[str, str, str]]:
        """Return the obsolete keys found by the last :meth:`load`, with what to tell the user.

        Returns:
            ``(key, problem, hint)`` tuples; ``f"{problem}. {hint}"`` is the
            warning other commands log.
        """
        notes: list[tuple[str, str, str]] = []
        if cls.obsolete_inventory_path is not None:
            obsolete = cls.obsolete_inventory_path
            notes.append((
                cls.OBSOLETE_INVENTORY_KEY,
                f"Config key '{cls.OBSOLETE_INVENTORY_KEY}' is no longer used (value: '{obsolete}')",
                f"Register that inventory with 'aplet inv source add NAME {obsolete}', or move it to "
                f"'{cls._display_path(cls.user_inventory_path())}', then remove the key from "
                f"'{cls._display_path(cls.FILE)}'",
            ))
        if cls.obsolete_repo_dir:
            notes.append((
                cls.OBSOLETE_REPO_DIR_KEY,
                f"Config key '{cls.OBSOLETE_REPO_DIR_KEY}' is no longer used: Aplet no longer clones "
                "repositories (release assets install through the 'gitnest' manager)",
                "Remove it with 'aplet conf'",
            ))
        return notes

    @classmethod
    def get(cls, key: str, default=None):
        return cls.data.get(key, default)

    @classmethod
    def sources(cls) -> list[InventorySource]:
        """Return the registered inventory sources, lowest priority first, disabled ones included."""
        sources = cls.data.get('INVENTORY_SOURCES')
        if sources is None:
            return cls._normalize_sources(None)
        return list(sources)

    @classmethod
    def user_inventory_exclude(cls) -> tuple[str, ...]:
        """Return the app patterns ``USER_INVENTORY.exclude`` leaves out of the user inventory."""
        user_inventory = cls.data.get('USER_INVENTORY') or {}
        return tuple(user_inventory.get('exclude') or ())

    @classmethod
    def hidden_apps(cls) -> tuple[str, ...]:
        """Return the ``HIDDEN_APPS`` patterns in effect, in order."""
        return tuple(cls.data.get('HIDDEN_APPS') or ())

    @classmethod
    def edit(cls) -> str:
        """Open the user config file in the built-in terminal editor.

        The file is opened with its exact contents even when it is invalid; a
        missing file opens with the built-in defaults as commented examples.
        Text is saved only when it is accepted and valid for Aplet.

        Returns:
            ``accepted`` or ``cancelled``.

        Raises:
            RuntimeError: No interactive terminal is available.
        """
        conf = cls._bind()
        editor = _RecordingEditor()
        conf.editor = editor
        conf.edit_file()
        return editor.outcome or 'cancelled'

    @classmethod
    def effective_settings(cls) -> list[tuple[str, object, str]]:
        """Return every setting Aplet uses with its value and origin.

        Nested settings are flattened to dotted keys; lists and empty sections
        are single entries. Each field of each ``INVENTORY_SOURCES`` entry
        other than ``name`` is its own ``INVENTORY_SOURCES.<name>.<field>``
        entry, in source priority order, with the origin of that field.
        Nothing is created or modified.

        Returns:
            ``(key, value, origin)`` tuples in default-declaration order, where
            origin is ``default``, ``system``, or ``user``.

        Raises:
            ConfigError: The user config file cannot be read or parsed.
        """
        conf = cls._bind()
        values = cls._read(conf, cls.defaults())

        def label(origin: str) -> str:
            return cls.ORIGIN_LABELS.get(origin, origin.lower())

        def leaves(prefix: str, value: object):
            if isinstance(value, dict) and value:
                for key, child in value.items():
                    yield from leaves(f"{prefix}.{key}", child)
            else:
                yield prefix, value

        settings: list[tuple[str, object, str]] = []
        for key, value in values.items():
            if key == cls.SOURCES_KEY and isinstance(value, list):
                origins = conf.element_origins(key) or {}
                for entry in value:
                    name = entry.get('name')
                    for field, field_value in entry.items():
                        if field == 'name':
                            continue
                        origin = origins.get(name, {}).get(field, DEF)
                        settings.append((f"{key}.{name}.{field}", field_value, label(origin)))
                continue
            for dotted, leaf in leaves(key, value):
                item = conf.get_item(dotted)
                origin = item.origin if item is not None else DEF
                settings.append((dotted, leaf, label(origin)))
        return settings

    @staticmethod
    def _display_path(path: Path) -> str:
        try:
            return f'~/{path.relative_to(Path.home()).as_posix()}'
        except ValueError:
            return str(path)

    @classmethod
    def _source_state(cls) -> tuple[Confease, list[InventorySource], list[dict], set[str]]:
        """Return what the source commands work from.

        Returns:
            The bound Confease instance, the combined sources, the user
            file's own ``INVENTORY_SOURCES`` entries as plain dicts (in file
            order, with every field), and the names that the built-in default
            or the system config file declare.
        """
        conf = cls._conf if cls._conf is not None else cls._bind()
        merged = cls._normalize_sources(conf.get(cls.SOURCES_KEY))
        user_entries = [dict(entry) for entry in conf.get_user(cls.SOURCES_KEY, None) or []]
        origins = conf.element_origins(cls.SOURCES_KEY) or {}
        lower = {name for name, fields in origins.items() if fields.get('name') != USR}
        return conf, merged, user_entries, lower

    @classmethod
    def _save_user_sources(cls, conf: Confease, entries: list[dict]) -> None:
        """Save ``entries`` as the user file's ``INVENTORY_SOURCES`` and reload :attr:`data`.

        Only that setting changes; other settings and comments stay, and the
        file is created when missing. An empty list removes the user's
        entries, so the sources of the other files stay in effect.

        Raises:
            confease.ConfigRejected: The resulting configuration is invalid;
                the file is unchanged.
        """
        try:
            if entries:
                conf.set(cls.SOURCES_KEY, entries)
            else:
                conf.delete(cls.SOURCES_KEY)
            conf.save()
        except Exception:
            cls._conf = None  # drop the rejected in-memory value
            raise
        cls.load()

    @classmethod
    def _save_hidden_apps(cls, conf: Confease, patterns: list[str]) -> None:
        """Save ``patterns`` as the user file's ``HIDDEN_APPS`` and reload :attr:`data`.

        Only that setting changes; other settings and comments stay. An empty
        list is written as such, so it also replaces the system file's list.
        """
        try:
            conf.set(cls.HIDDEN_KEY, patterns)
            conf.save()
        except Exception:
            cls._conf = None  # drop the rejected in-memory value
            raise
        cls.load()

    @classmethod
    def hide_patterns(cls, patterns: list[str]) -> tuple[list[str], list[str]]:
        """Add ``patterns`` to ``HIDDEN_APPS`` in the user config file.

        Starts from the list in effect (which may come from the system config
        file), so its patterns stay hidden.

        Returns:
            The patterns added, and those already in the list.

        Raises:
            ValueError: A pattern is invalid (see :mod:`aplet.patterns`);
                nothing is saved.
        """
        for pattern in patterns:
            parse_pattern(pattern)
        conf = cls._conf if cls._conf is not None else cls._bind()
        current = list(conf.get(cls.HIDDEN_KEY) or [])
        added = [pattern for pattern in dict.fromkeys(patterns) if pattern not in current]
        present = [pattern for pattern in dict.fromkeys(patterns) if pattern in current]
        if added:
            cls._save_hidden_apps(conf, [*current, *added])
        return added, present

    @classmethod
    def unhide_patterns(cls, patterns: list[str]) -> tuple[list[str], list[str]]:
        """Remove ``patterns`` from ``HIDDEN_APPS`` and save the result to the user config file.

        Returns:
            The patterns removed, and those not in the list in effect.
        """
        conf = cls._conf if cls._conf is not None else cls._bind()
        current = list(conf.get(cls.HIDDEN_KEY) or [])
        removed = [pattern for pattern in dict.fromkeys(patterns) if pattern in current]
        missing = [pattern for pattern in dict.fromkeys(patterns) if pattern not in current]
        if removed:
            cls._save_hidden_apps(conf, [pattern for pattern in current if pattern not in removed])
        return removed, missing

    @classmethod
    def _find_source(cls, sources: list[InventorySource], name: str) -> InventorySource | None:
        return next((source for source in sources if source.name == name), None)

    @classmethod
    def add_source(cls, name: str, path: str | Path | None = None) -> tuple[InventorySource, str]:
        """Register a new inventory source, or enable a disabled one.

        A new source is appended to the user file's entries, so it gets the
        highest source priority. A disabled source is enabled by writing only
        what that needs to the user file: its ``enabled`` field is dropped,
        and ``enabled: true`` is written when a lower file disables it.
        Entries of the system file and the built-in default are never copied.

        Args:
            name: Source name. ``builtin`` registers the bundled inventory
                and takes no path.
            path: Local inventory file of a new source. To enable a disabled
                source it may be omitted or repeat the source's path.

        Returns:
            The source in effect afterwards and ``registered`` or ``enabled``.

        Raises:
            ValueError: The name is invalid, reserved, or used by an enabled
                source, or the path is missing, unexpected, or differs from
                the path of the disabled source.
        """
        cls.validate_source_name(name)
        conf, merged, user_entries, _lower = cls._source_state()
        existing = cls._find_source(merged, name)
        if existing is not None:
            if existing.enabled:
                raise ValueError(f"[-] Inventory source name '{name}' is already in use")
            if path is not None:
                same = (
                    str(path).strip().lower() == cls.BUILTIN_SOURCE if existing.builtin
                    else Files.expand_path(path).resolve() == existing.path.resolve()
                )
                if not same:
                    location = cls.BUILTIN_SOURCE if existing.builtin else cls._display_path(existing.path)
                    raise ValueError(
                        f"[-] Inventory source '{name}' is registered at '{location}'; its path cannot change"
                    )
            entry = next((entry for entry in user_entries if entry.get('name') == name), None)
            if entry is not None:
                entry.pop('enabled', None)
                conf.set(cls.SOURCES_KEY, user_entries)
                if not cls._find_source(cls._normalize_sources(conf.get(cls.SOURCES_KEY)), name).enabled:
                    entry['enabled'] = True
                elif set(entry) == {'name'}:
                    user_entries.remove(entry)
            else:
                user_entries.append({'name': name, 'enabled': True})
            cls._save_user_sources(conf, user_entries)
            return cls._find_source(cls.sources(), name), 'enabled'
        if name == cls.BUILTIN_SOURCE:
            if path is not None and str(path).strip().lower() != cls.BUILTIN_SOURCE:
                raise ValueError(f"[-] Source '{cls.BUILTIN_SOURCE}' always points to the bundled inventory")
            location = cls.BUILTIN_SOURCE
        else:
            if path is None:
                raise ValueError(f"[-] Source '{name}' needs the path of an inventory file")
            location = cls._display_path(Files.expand_path(path).resolve())
        user_entries.append({'name': name, 'path': location})
        cls._save_user_sources(conf, user_entries)
        return cls._find_source(cls.sources(), name), 'registered'

    @classmethod
    def remove_source(cls, name: str) -> tuple[InventorySource, str]:
        """Unregister or disable the source called ``name``.

        A source that only the user file declares loses its entry. A source
        that the system config file or the built-in default declares is
        disabled with ``enabled: false`` in the user file; the user's other
        fields of that entry (such as filters) are kept.

        Returns:
            The source as it was and ``removed`` or ``disabled``.

        Raises:
            KeyError: No source with that name is registered.
            ValueError: The source is already disabled.
        """
        conf, merged, user_entries, lower = cls._source_state()
        source = cls._find_source(merged, name)
        if source is None:
            raise KeyError(name)
        entry = next((entry for entry in user_entries if entry.get('name') == name), None)
        if name not in lower:
            user_entries.remove(entry)
            cls._save_user_sources(conf, user_entries)
            return source, 'removed'
        if not source.enabled:
            raise ValueError(f"[-] Inventory source '{name}' is already disabled")
        if entry is None:
            user_entries.append({'name': name, 'enabled': False})
        else:
            entry['enabled'] = False
        cls._save_user_sources(conf, user_entries)
        return source, 'disabled'

    # Several settings at once (the TUI's Settings)

    @classmethod
    def user_values(cls) -> tuple[dict[str, object], set[str]]:
        """Return what the user config file sets among :attr:`EDITABLE_KEYS`, and the sources lower places declare.

        Values are copies. Keys the user file does not set are left out.
        ``INVENTORY_SOURCES`` holds the user's own entries as dicts, in file
        order, with only the fields the user file sets; ``VERSIONS`` holds the
        user's pins only, and ``ICON_OVERRIDES.apps`` the user's app icons
        only.

        Returns:
            ``(values, lower)``: the user's values by key, and the names of
            the sources that the system config file or the built-in default
            declare.
        """
        conf, _merged, user_entries, lower = cls._source_state()
        missing = object()
        values: dict[str, object] = {}
        for key in (*cls.EDITABLE_KEYS, cls.APP_ICONS_KEY):
            value = conf.get_user(key, missing)
            if value is missing:
                continue
            values[key] = copy.deepcopy(user_entries if key == cls.SOURCES_KEY else value)
        return values, lower

    @classmethod
    def _apply_changes(cls, conf: Confease, changes: dict[str, object]) -> None:
        """Apply ``changes`` to ``conf`` in memory: :attr:`DELETE` removes a key, other values replace it.

        An empty ``INVENTORY_SOURCES`` list removes the user's entries, so the
        sources of the other files stay in effect.

        Raises:
            ValueError: A key is not one of :attr:`EDITABLE_KEYS`, a
                ``VERSIONS.<app>`` key, or an ``ICON_OVERRIDES.apps.<app>``
                key, or an app name holds a dot.
        """
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', ConfeaseWarning)
            for key in cls.defaults():
                conf.get(key)  # initialize the deferred load before changing anything
        for key, value in changes.items():
            pin = key.startswith(f"{cls.VERSIONS_KEY}.")
            icon = key.startswith(f"{cls.APP_ICONS_KEY}.")
            if key not in cls.EDITABLE_KEYS and not pin and not icon:
                raise ValueError(f"[-] '{key}' cannot be changed here; edit it with 'aplet conf'")
            if pin and '.' in key[len(cls.VERSIONS_KEY) + 1:]:
                raise ValueError(f"[-] Cannot pin '{key[len(cls.VERSIONS_KEY) + 1:]}' here: app names with a dot need 'aplet conf'")
            if icon and '.' in key[len(cls.APP_ICONS_KEY) + 1:]:
                raise ValueError(
                    f"[-] Cannot set the icon of '{key[len(cls.APP_ICONS_KEY) + 1:]}' here: app names with a dot need 'aplet conf'"
                )
            if value is cls.DELETE or (key == cls.SOURCES_KEY and not value):
                conf.delete(key)
            else:
                conf.set(key, copy.deepcopy(value))

    @classmethod
    def _origins(cls, conf: Confease, settings: dict[str, object]) -> dict[str, str]:
        """Return the origins of the editable values of ``conf`` (see :class:`ConfigPreview`)."""

        def label(origin: str) -> str:
            return cls.ORIGIN_LABELS.get(origin, str(origin).lower())

        origins: dict[str, str] = {}
        for name, fields in (conf.element_origins(cls.SOURCES_KEY) or {}).items():
            for field_name, origin in fields.items():
                key = f"{cls.SOURCES_KEY}.{name}" if field_name == 'name' else f"{cls.SOURCES_KEY}.{name}.{field_name}"
                origins[key] = label(origin)
        keys = [cls.HIDDEN_KEY, cls.USER_EXCLUDE_KEY, cls.PREFERENCE_KEY, cls.DEFAULT_MANAGER_KEY, cls.ELEVATION_KEY]
        keys += [f"{cls.VERSIONS_KEY}.{app}" for app in settings.get(cls.VERSIONS_KEY) or {}]
        for key in keys:
            item = conf.get_item(key)
            if item is not None:
                origins[key] = label(item.origin)
        return origins

    @classmethod
    def preview(cls, changes: dict[str, object] | None = None) -> ConfigPreview:
        """Return the configuration that saving ``changes`` would produce, writing nothing.

        The user config file is copied to a temporary directory, ``changes``
        are saved to the copy as :meth:`save_changes` saves them to the file,
        and the copy is read back over the system config files, so a removed
        value shows the system or default value that applies again. Aplet's
        rules (:meth:`_normalize`) are then run on the result. :attr:`data`,
        the loaded configuration, and the real files are left alone.

        Args:
            changes: Changes as :meth:`save_changes` takes them.

        Raises:
            ConfigError: A config file cannot be read or parsed.
            TypeError: A resulting setting has the wrong type.
            ValueError: A resulting setting has a value Aplet cannot use; the
                message is the one ``aplet conf`` shows.
        """
        import tempfile

        def new(path: Path) -> Confease:
            return Confease(
                path, items=cls.defaults(), autoload=False,
                keyed_lists={cls.SOURCES_KEY: KeyedList('name', fixed=('path',))},
            )

        system_files = cls.system_files()
        with tempfile.TemporaryDirectory(prefix='aplet-preview-') as directory:
            copy_path = Path(directory).joinpath(cls.FILE_NAME)
            try:
                if Path(cls.FILE).is_file():
                    shutil.copyfile(cls.FILE, copy_path)
                writer = new(copy_path)
                cls._apply_changes(writer, changes or {})
                writer.save()
                conf = new(copy_path)
                with warnings.catch_warnings():
                    warnings.simplefilter('ignore', ConfeaseWarning)
                    for path in reversed(system_files):  # the first file is the most important
                        if not Path(path).is_file():
                            continue
                        try:
                            conf.load_sources(None, path)
                        except (OSError, ValueError, TypeError, yaml.YAMLError):
                            continue  # loading reports unusable system files; they are skipped here too
                    effective = {key: conf.get(key) for key in cls.defaults()}
            except (OSError, yaml.YAMLError) as exc:
                raise ConfigError(cls.FILE, exc) from exc
            settings = cls._normalize(effective)
            return ConfigPreview(settings, cls._origins(conf, settings))

    @classmethod
    def save_changes(cls, changes: dict[str, object]) -> None:
        """Write several settings to the user config file at once, then reload :attr:`data`.

        Each key is one of :attr:`EDITABLE_KEYS`, ``VERSIONS.<app>``, or
        ``ICON_OVERRIDES.apps.<app>`` (one app's icon); its
        value replaces the user file's value, and :attr:`DELETE` removes it so
        the system file or the built-in default applies again. For
        ``INVENTORY_SOURCES`` the value is the user's own entries (see
        :meth:`user_values`); entries of the system file and the built-in
        default are never copied. The combined result is validated once and
        written once; only the changed settings differ, every other setting,
        comment, and blank line stays, and the file is created when missing.

        Raises:
            confease.ConfigRejected: The resulting configuration is invalid;
                the file is unchanged.
            ValueError: A key cannot be changed here; nothing is saved.
        """
        if not changes:
            return
        conf = cls._conf if cls._conf is not None else cls._bind()
        try:
            cls._apply_changes(conf, changes)
            conf.save()
        except Exception:
            cls._conf = None  # drop the rejected in-memory values
            raise
        cls.load()


Config._bind()  # resolve Config.FILE at import; deferred loading keeps this free of I/O


class IconResolver:
    """Choose the icon of an app.

    The app's own icon comes first, then its category's, from the most
    specific segment to the broadest, then its tags', then the default; see
    :meth:`app_icon`. At each level an exact ``ICON_OVERRIDES`` match
    (``apps``, ``categories`` or ``tags``) wins over keywords. Keywords are
    the bundled words with ``ICON_OVERRIDES.keywords`` laid over them; they
    match a whole value or a word inside it, as written or as a plural of the
    listed word. A blank icon means "no icon" and ends the lookup.

    Args:
        overrides: Normalized ``ICON_OVERRIDES``; read from the config when
            omitted.
    """

    DEFAULT_APP_ICON = '📦'

    def __init__(self, overrides: dict | None = None):
        if overrides is None:
            overrides = Config.get('ICON_OVERRIDES', {})
        self._defaults = {'app': self.DEFAULT_APP_ICON}
        self._defaults.update(overrides.get('defaults', {}))
        self._app_icons = dict(overrides.get('apps', {}))
        self._category_icons = dict(overrides.get('categories', {}))
        self._tag_icons = dict(overrides.get('tags', {}))
        self._keyword_icons = dict(Icons.words())
        self._keyword_icons.update(overrides.get('keywords', {}))

    @staticmethod
    def _word_forms(word: str) -> list[str]:
        """Return ``word`` followed by the singular forms its plural may have."""
        forms = [word]
        if word.endswith('ies'):
            forms.append(word[:-3] + 'y')
        if word.endswith('s') and not word.endswith('ss'):
            forms.append(word[:-1])
        return forms

    def _keyword(self, word: str) -> tuple[bool, str | None]:
        for form in self._word_forms(word):
            if form in self._keyword_icons:
                return True, self._keyword_icons[form] or None
        return False, None

    def _normalize(self, value: str) -> str:
        return value.strip().lower()

    def _tokens(self, *values: str) -> list[str]:
        tokens: list[str] = []
        for value in values:
            if not value:
                continue
            normalized = self._normalize(value)
            tokens.extend(token for token in re.split(r'[^a-z0-9]+', normalized) if token)
        return tokens

    def _exact_override(self, mapping: dict[str, str], value: str) -> tuple[bool, str | None]:
        normalized = self._normalize(value)
        if normalized not in mapping:
            return False, None
        resolved = mapping[normalized]
        return True, resolved or None

    def _keyword_override(self, values: list[str]) -> tuple[bool, str | None]:
        for value in values:
            normalized = self._normalize(value)
            if not normalized:
                continue
            for word in (normalized, *self._tokens(normalized)):
                found, icon = self._keyword(word)
                if found:
                    return True, icon
        return False, None

    def _level(self, mapping: dict[str, str], values: list[str]) -> tuple[bool, str | None]:
        """Look ``values`` up as exact overrides in ``mapping``, then as keywords."""
        for value in values:
            found, icon = self._exact_override(mapping, value)
            if found:
                return True, icon
        return self._keyword_override(values)

    def app_icon(self, app) -> str | None:
        """Return the icon of ``app``, or ``None`` when it has none.

        The first level that matches decides:

        1. The app: ``ICON_OVERRIDES.apps`` on the name and candidate, then
           keywords on them.
        2. Its category, one segment at a time from the most specific
           (``runtimes`` in ``development > python > runtimes``) to the
           broadest: ``ICON_OVERRIDES.categories``, then keywords.
        3. Its tags: ``ICON_OVERRIDES.tags``, then keywords.
        4. ``ICON_OVERRIDES.defaults.app``, else :data:`DEFAULT_APP_ICON`.

        A blank icon at any level means "no icon" and ends the lookup.
        """
        found, icon = self._level(self._app_icons, [app.name, getattr(app, 'candidate', '') or ''])
        if found:
            return icon
        for segment in reversed(list(getattr(app, 'category', None) or [])):
            found, icon = self._level(self._category_icons, [segment])
            if found:
                return icon
        found, icon = self._level(self._tag_icons, list(getattr(app, 'tags', None) or []))
        if found:
            return icon
        return self._defaults.get('app') or None

