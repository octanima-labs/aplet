"""Elevate privileged steps through ``sudo`` or ``doas``, asking for the password once, before the run.

Tool choice (:func:`tool`): on POSIX hosts the ``ELEVATION_TOOL`` setting
picks the tool. ``auto`` (the default) uses ``sudo`` when it is installed,
otherwise ``doas``, otherwise none. ``sudo`` or ``doas`` names a tool; when
it is not installed, Aplet warns once and uses what ``auto`` chooses. Every
elevated command Aplet builds itself (package-manager commands, flatpak
system-wide commands, the privileged file helper) goes through
:func:`prefix` or :func:`prefix_args`, which add the tool. As root, on
Windows, or without a tool, they add nothing.

Ask once (:class:`ElevationSession`): a password prompt in the middle of a
run would break the live display. So when the approved plan contains a step
that runs elevated, Aplet obtains the credential right after the
confirmation and keeps it from expiring until the run ends. With ``sudo``
that is ``sudo -v``, refreshed with ``sudo -n -v``. With ``doas`` it is
``doas true``, started by Aplet itself, because OpenDoas remembers a
password per calling process. Aplet then checks that doas does not ask
again, which needs a ``persist`` or ``nopass`` rule in ``doas.conf``.
Without one, it installs nothing and names the rule to add
(:data:`DOAS_NOT_REMEMBERED`). The remembered password is renewed with
``doas true``. This applies on POSIX hosts, to a regular user with a tool
and an interactive terminal (see :func:`applies`). Elsewhere privileged
steps run as before: as root nothing asks, Windows has no such tool, and
runs without a terminal need passwordless elevation.

Which steps run elevated is a heuristic (:func:`plan_needs_elevation`):
package managers that always elevate, scripts that mention ``sudo`` or
``doas``, and ``patch_file`` targets the user cannot write. A step that
elevates another way (``pkexec``) still asks during the run.

Scripts keep writing ``sudo`` (:func:`sudo_shim`). During a run where
Aplet elevates through ``doas``, or runs as root without ``sudo``, a
private ``sudo`` comes first on ``PATH`` (see :mod:`aplet.sudo_client`). As
root it runs the command directly. With ``doas`` it runs the command through
``doas``, and so does a private ``doas``: both ask :class:`DoasBroker` to
start the real ``doas`` from Aplet's own process, because OpenDoas remembers
the password per parent process. The ``sudo`` accepts ``-u USER``, ``-s``,
``-v``, ``-n``, ``-E``, ``--preserve-env``, ``-H``, ``-k``, and ``--``. Any
other option fails with a message naming the option.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading

from . import utils as ut


#: Tools Aplet can elevate with, in the order ``auto`` tries them.
TOOLS = ('sudo', 'doas')
KEEPALIVE_SECONDS = 60
#: Seconds a ``doas true`` may take before Aplet decides that doas asks again.
DOAS_CHECK_SECONDS = 2
#: Seconds a background refresh may take before it is stopped.
DOAS_KEEPALIVE_SECONDS = 5
NOT_GRANTED = 'administrator rights were not granted'
DOAS_NOT_REMEMBERED = (
    'doas must remember the password for the whole run, but it would ask again for every step; '
    "add a 'persist' rule such as 'permit persist :wheel' to /etc/doas.conf "
    '(or to a file in /etc/doas.d/), or a nopass rule, then run Aplet again'
)
ELEVATION_WORD = re.compile(r'(?<![\w-])(?:sudo|doas)(?![\w-])')

logger = ut.get_logger(__name__)

_resolved: tuple[str, str | None] | None = None  # (setting, tool) of the last tool() call
_warned: set[str] = set()
_shim_dir: Path | None = None  # directory of the active sudo shim, left out of tool lookups
_which = shutil.which  # tool lookup (tests pin the host's tools here)


# Tool choice


def _find(name: str) -> str | None:
    """Return the path of the installed tool ``name``, ignoring the active ``sudo`` shim."""
    path = os.environ.get('PATH')
    if _shim_dir is not None and path:
        path = os.pathsep.join(entry for entry in path.split(os.pathsep) if entry != str(_shim_dir))
    return _which(name, path=path)


def installed(name: str) -> bool:
    """Return whether the elevation tool ``name`` (``sudo`` or ``doas``) is installed."""
    return _find(name) is not None


def setting() -> str:
    """Return the ``ELEVATION_TOOL`` setting in effect: ``auto``, ``sudo``, or ``doas``."""
    value = ut.Config.data.get(ut.Config.ELEVATION_KEY) or 'auto'
    return str(value).lower()


def _auto() -> str | None:
    return next((name for name in TOOLS if _find(name)), None)


def resolve(configured: str | None = None) -> tuple[str | None, str | None]:
    """Return the tool Aplet elevates with for ``configured``, and the configured tool when it is missing.

    Runs no tool and logs nothing (doctor uses it). On Windows the setting
    has no effect and both values are ``None``.

    Args:
        configured: ``auto``, ``sudo``, or ``doas``; the setting in effect
            when omitted.

    Returns:
        ``(tool, missing)``: ``sudo``, ``doas``, or ``None``; and ``sudo`` or
        ``doas`` when ``configured`` names a tool that is not installed
        (``tool`` is then what ``auto`` chooses), else ``None``.
    """
    if os.name == 'nt':
        return None, None
    configured = (configured or setting()).lower()
    if configured in TOOLS:
        if _find(configured):
            return configured, None
        return _auto(), configured
    return _auto(), None


def missing_message(missing: str, chosen: str | None) -> str:
    """Explain that the configured tool ``missing`` is not installed and what Aplet uses instead."""
    instead = f"Aplet uses {chosen} instead" if chosen else 'no sudo or doas is available'
    return f"ELEVATION_TOOL is {missing}, but {missing} is not installed; {instead}"


def tool() -> str | None:
    """Return the tool Aplet elevates with on this host: ``sudo``, ``doas``, or ``None``.

    See :func:`resolve`. A configured tool that is not installed is warned
    about once per process. The result is remembered until the setting
    changes or :func:`forget` is called.
    """
    global _resolved
    configured = setting()
    if _resolved is not None and _resolved[0] == configured:
        return _resolved[1]
    chosen, missing = resolve(configured)
    if missing is not None and missing not in _warned:
        _warned.add(missing)
        logger.warning(missing_message(missing, chosen))
    _resolved = (configured, chosen)
    return chosen


def forget() -> None:
    """Make the next :func:`tool` call look for the tools again (and warn again)."""
    global _resolved
    _resolved = None
    _warned.clear()


def _is_root() -> bool:
    return hasattr(os, 'geteuid') and os.geteuid() == 0


def _elevating_tool() -> str | None:
    """Return the tool to prefix elevated commands with, or ``None`` (Windows, root, no tool)."""
    if os.name == 'nt' or not hasattr(os, 'geteuid') or _is_root():
        return None
    return tool()


def prefix(cmd: str) -> str:
    """Return the shell command ``cmd`` run through the elevation tool.

    ``cmd`` is returned unchanged as root, on Windows, or when neither
    ``sudo`` nor ``doas`` is available; otherwise it becomes
    ``sudo CMD`` or ``doas CMD`` (see :func:`tool`).
    """
    elevating = _elevating_tool()
    return f"{elevating} {cmd}" if elevating else cmd


def prefix_args(args: list[str]) -> list[str]:
    """Return the argument list ``args`` run through the elevation tool; the list form of :func:`prefix`."""
    elevating = _elevating_tool()
    return [elevating, *args] if elevating else list(args)


def applies() -> bool:
    """Return whether Aplet should ask for the password before a run.

    True on POSIX, as a regular user, with ``sudo`` or ``doas`` available
    (see :func:`tool`), and with standard input a terminal.
    """
    if _elevating_tool() is None:
        return False
    return sys.stdin.isatty()


# Which plans run elevated


def _managers() -> dict:
    from .managers import MANAGERS

    return MANAGERS


def _elevating_manager(name: str | None) -> bool:
    manager = _managers().get(name) if name else None
    return bool(manager is not None and getattr(manager, 'REQUIRES_ELEVATION', False))


def script_needs_elevation(script) -> bool:
    """Return whether running ``script`` would run something elevated.

    True when a ``cmd`` step mentions ``sudo`` or ``doas``, a ``patch_file``
    targets a file the user cannot write, or a package-manager action uses a
    manager that always elevates.
    """
    for action in script.actions:
        payload = action.payload
        if action.type == 'cmd':
            texts = [payload] if isinstance(payload, str) else list(payload)
            if any(ELEVATION_WORD.search(text) for text in texts):
                return True
        elif action.type == 'patch_file':
            path = ut.Files.expand_path(payload['path'])
            if not ut.Files._can_patch_directly(Path(path)):
                return True
        elif _elevating_manager(action.type):
            return True
    return False


def _entry_methods_and_scripts(entry, inventory) -> tuple[list[str], list]:
    app = entry.app
    if entry.orphan is not None:
        return [entry.orphan.method], []
    if entry.request is None:  # uninstall
        app = inventory.recorded_definition(app)
        record = inventory.state.record(app.name)
        if record is not None and record.method:
            methods = [record.method]
        else:
            methods = [*app.managers, *app.uninstallers]
        return methods, [app.uninstallers[method] for method in methods if method in app.uninstallers]
    scripts = []
    if entry.method in app.installers:
        scripts.append(app.installers[entry.method])
    scripts.extend(app.post_install.values())
    scripts.extend(app.manager_post_install.get(entry.method, {}).values())
    methods = [entry.method]
    if entry.switch is not None and entry.switch.record is not None and entry.switch.record.method:
        recorded = entry.switch.record.method
        methods.append(recorded)
        if recorded in app.uninstallers:
            scripts.append(app.uninstallers[recorded])
    return methods, scripts


def plan_needs_elevation(plan, inventory) -> bool:
    """Return whether any entry of ``plan`` (an install or uninstall plan) is expected to run elevated."""
    for entry in plan.entries:
        methods, scripts = _entry_methods_and_scripts(entry, inventory)
        if any(_elevating_manager(method) for method in methods):
            return True
        if any(script_needs_elevation(script) for script in scripts):
            return True
    return False


# Session


class ElevationSession:
    """Obtains the elevation credential once and keeps it from expiring until :meth:`stop`.

    With ``sudo``: ``sudo -v`` asks on the terminal, and ``sudo -n -v``
    refreshes the credential every ``interval`` seconds. With ``doas``:
    ``doas true`` asks on the terminal, then a second ``doas true`` with
    standard input detached must finish within :data:`DOAS_CHECK_SECONDS`.
    When it does not, doas would ask again for every step: it is stopped with
    ``SIGTERM`` (so doas restores terminal echo) and the session is refused
    with :data:`DOAS_NOT_REMEMBERED`. ``doas true`` then renews the
    remembered password every ``interval`` seconds; a refresh that takes
    longer than :data:`DOAS_KEEPALIVE_SECONDS` is stopped. Every command is
    a direct child of Aplet, as OpenDoas remembers passwords per calling
    process.

    Args:
        tool: ``sudo``, ``doas``, or ``None`` (no tool: :meth:`start` fails).
        interval: Seconds between refreshes.
        popen: ``subprocess.Popen`` stand-in (for tests).

    Attributes:
        reason: Why the last :meth:`start` failed, for the run's failure
            reason; ``None`` after a success.
    """

    def __init__(self, tool: str | None, interval: float = KEEPALIVE_SECONDS, popen=subprocess.Popen):
        self.tool = tool
        self.interval = interval
        self.reason: str | None = None
        self._popen = popen
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def active(self) -> bool:
        """Whether the credential is being kept fresh."""
        return self._thread is not None

    def _call(self, args: list[str], timeout: float | None = None, **kwargs) -> int | None:
        """Run ``args``; return the exit status, or ``None`` when it outlived ``timeout`` and was stopped."""
        process = self._popen(args, **kwargs)
        try:
            return process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            return None
        except KeyboardInterrupt:
            process.terminate()
            process.wait()
            raise

    def start(self) -> bool:
        """Ask for the password on the terminal; on success, start refreshing the credential.

        Returns:
            Whether the credential was granted (and, with ``doas``,
            remembered). On failure :attr:`reason` says why.
        """
        if self.tool is None:
            self.reason = NOT_GRANTED
            return False
        logger.info(f"Some steps need administrator rights; {self.tool} may ask for your password")
        try:
            granted = self._obtain()
        except (OSError, KeyboardInterrupt):
            granted = False
        if not granted:
            self.reason = self.reason or NOT_GRANTED
            return False
        self.reason = None
        self._stop.clear()
        self._thread = threading.Thread(target=self._keepalive, name=f"aplet-{self.tool}-keepalive", daemon=True)
        self._thread.start()
        return True

    def _doas(self) -> str:
        # The real doas, never the run's wrapper: the password is remembered for Aplet only.
        return _find('doas') or 'doas'

    def _obtain(self) -> bool:
        self.reason = None
        if self.tool == 'sudo':
            return self._call(['sudo', '-v']) == 0
        if self._call([self._doas(), 'true']) != 0:
            return False
        remembered = self._call(
            [self._doas(), 'true'], timeout=DOAS_CHECK_SECONDS,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        if remembered is None:
            print(file=sys.stderr, flush=True)  # end doas's unanswered prompt line
            self.reason = DOAS_NOT_REMEMBERED
            return False
        return remembered == 0

    def _refresh(self) -> None:
        detached = {'stdin': subprocess.DEVNULL, 'stdout': subprocess.DEVNULL, 'stderr': subprocess.DEVNULL}
        if self.tool == 'sudo':
            status = self._call(['sudo', '-n', '-v'], **detached)
        else:
            status = self._call([self._doas(), 'true'], timeout=DOAS_KEEPALIVE_SECONDS, **detached)
        if status is None:
            logger.debug(f"Refreshing the {self.tool} credential took too long; stopped it")
        elif status != 0:
            logger.debug(f"Unable to refresh the {self.tool} credential")

    def _keepalive(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self._refresh()
            except OSError as exc:
                logger.debug(f"Unable to refresh the {self.tool} credential: {exc}")

    def stop(self) -> None:
        """Stop refreshing the credential (safe to call more than once)."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=DOAS_KEEPALIVE_SECONDS + 5)
            self._thread = None


def prepare_hook(inventory, session: ElevationSession):
    """Return the ``prepare`` hook for :meth:`aplet.inventory.AppInventory.install`.

    The hook obtains the credential when :func:`applies` and the plan needs
    it, and raises :class:`aplet.inventory.RunAborted` with the session's
    reason (:data:`NOT_GRANTED` or :data:`DOAS_NOT_REMEMBERED`) when it is
    not granted.
    """
    from .inventory import RunAborted

    def prepare(plan) -> None:
        if applies() and plan_needs_elevation(plan, inventory) and not session.start():
            raise RunAborted(session.reason or NOT_GRANTED)

    return prepare


# sudo in scripts


def shim_mode() -> str | None:
    """Return how ``sudo`` in scripts runs during a run: ``doas``, ``root``, or ``None`` (the host's own).

    ``doas`` when Aplet runs as a regular user and elevates through
    ``doas``; ``root`` when Aplet runs as root and ``sudo`` is not
    installed; ``None`` otherwise, and always on Windows.
    """
    if os.name == 'nt' or not hasattr(os, 'geteuid'):
        return None
    if _is_root():
        return 'root' if _find('sudo') is None else None
    return 'doas' if tool() == 'doas' else None


def _client_path() -> Path:
    return Path(__file__).resolve().with_name('sudo_client.py')


def wrapper_script(*client_args: str) -> str:
    """Return a POSIX ``sh`` wrapper that runs :mod:`aplet.sudo_client` with ``client_args`` and its own arguments."""
    # -I -S: isolated and without site; the client needs the standard library only, and starts faster.
    command = shlex.join([sys.executable, '-I', '-S', str(_client_path()), *client_args])
    return f'#!/bin/sh\n# Generated by aplet.elevation.sudo_shim() for one run; removed when it ends.\nexec {command} "$@"\n'


class DoasBroker:
    """Runs ``doas`` for the run's scripts as a child of Aplet, so doas's remembered password applies.

    OpenDoas remembers the password per parent process: a ``doas`` started
    by a shell or a script would ask again. The broker listens on the Unix
    socket ``path``; :mod:`aplet.sudo_client` connects, passes its standard
    input, output, and error, and sends its arguments for ``doas``, working
    directory, and environment (:func:`aplet.sudo_client.encode_request`),
    and receives the exit status (128 + N for signal N).
    When the client goes away, its command is terminated; :meth:`stop`
    terminates whatever still runs. On Linux only peers with Aplet's user
    ID are served.

    Args:
        path: Socket path, in a directory only the user can enter.
        doas: Absolute path of the real ``doas``.
        popen: ``subprocess.Popen`` stand-in (for tests).
    """

    def __init__(self, path: Path, doas: str, popen=subprocess.Popen):
        import socket

        self.path = path
        self.doas = doas
        self._popen = popen
        self._stop = threading.Event()
        self._processes: set[subprocess.Popen] = set()
        self._lock = threading.Lock()
        self._server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._server.bind(str(path))
        self._server.listen()
        self._server.settimeout(0.2)
        self._thread = threading.Thread(target=self._serve, name='aplet-doas-broker', daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                connection, _ = self._server.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            threading.Thread(target=self._handle, args=(connection,), name='aplet-doas-request', daemon=True).start()

    @staticmethod
    def _same_user(connection) -> bool:
        import socket
        import struct

        if not hasattr(socket, 'SO_PEERCRED'):
            return True  # the private directory keeps other users out
        credentials = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i'))
        _pid, uid, _gid = struct.unpack('3i', credentials)
        return uid == os.getuid()

    def _handle(self, connection) -> None:
        import socket

        from . import sudo_client

        fds: list[int] = []
        process = None
        with connection:
            try:
                connection.settimeout(10)
                if not self._same_user(connection):
                    logger.warning('Refused a doas request from another user')
                    return
                header, fds, _flags, _address = socket.recv_fds(connection, sudo_client.HEADER.size, 3)
                if len(header) < sudo_client.HEADER.size:
                    header += sudo_client._recv_exact(connection, sudo_client.HEADER.size - len(header))
                (size,) = sudo_client.HEADER.unpack(header)
                args, cwd, env = sudo_client.decode_request(sudo_client._recv_exact(connection, size))
                if len(fds) != 3:
                    raise ValueError('the client passed no standard streams')
                logger.debug(f"doas for a script: {shlex.join(os.fsdecode(arg) for arg in args)}")
                with self._lock:
                    if self._stop.is_set():
                        return
                    process = self._popen(
                        [os.fsencode(self.doas), *args], stdin=fds[0], stdout=fds[1], stderr=fds[2],
                        cwd=cwd or None, env=env,
                    )
                    self._processes.add(process)
                for fd in fds:
                    os.close(fd)
                fds = []
                status = self._wait(process, connection)
                if status is not None:
                    connection.sendall(sudo_client.STATUS.pack(status))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                logger.debug(f"A doas request failed: {exc}")
                try:
                    connection.sendall(sudo_client.STATUS.pack(sudo_client.FAILURE))
                except OSError:
                    pass
            finally:
                for fd in fds:
                    os.close(fd)
                if process is not None:
                    with self._lock:
                        self._processes.discard(process)

    def _wait(self, process, connection) -> int | None:
        """Wait for ``process`` and return its status; ``None`` when the client went away (it is then terminated).

        When the broker stops, the process is terminated and its status
        (128 + ``SIGTERM``) is still returned. The check interval starts at
        1 ms and doubles up to 100 ms, so short commands return at once and
        long ones cost little.
        """
        import select

        interval = 0.001
        while True:
            status = process.poll()
            if status is not None:
                return 128 - status if status < 0 else status
            if self._stop.is_set():
                _terminate(process)
                continue
            readable, _, _ = select.select([connection], [], [], interval)
            if readable and not connection.recv(1):
                _terminate(process)
                return None
            interval = min(interval * 2, 0.1)

    def stop(self) -> None:
        """Stop serving and terminate the commands still running."""
        self._stop.set()
        self._server.close()
        self._thread.join(timeout=5)
        with self._lock:
            running = list(self._processes)
        for process in running:
            _terminate(process)


def _terminate(process) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


@contextmanager
def sudo_shim() -> Iterator[Path | None]:
    """Make ``sudo`` in scripts work during a run where the host's ``sudo`` is not the tool (see :func:`shim_mode`).

    Creates a private directory (mode 0700) and puts it first on this
    process's ``PATH``, which script steps and the programs they start
    inherit. As root without ``sudo``, it holds a ``sudo`` that runs the
    command directly. On a host that elevates through ``doas``, it holds a
    ``sudo`` that translates its options for ``doas`` and a ``doas``; both
    have :class:`DoasBroker` run the real ``doas`` as Aplet's child, so the
    password asked before the run is not asked again. On exit the directory
    leaves ``PATH`` (entries added meanwhile stay), the broker stops, and the
    directory is deleted, whatever the outcome. Does nothing when
    :func:`shim_mode` is ``None``.

    Yields:
        The shim's directory, or ``None`` when no shim is needed.
    """
    global _shim_dir
    mode = shim_mode()
    doas = _find('doas') if mode == 'doas' else None
    if mode is None or (mode == 'doas' and doas is None):
        yield None
        return
    broker = None
    try:
        directory = Path(tempfile.mkdtemp(prefix='aplet-sudo-'))
    except OSError as exc:
        logger.warning(f"sudo in scripts may fail in this run: cannot write Aplet's sudo ({exc})")
        yield None
        return
    try:
        try:
            directory.chmod(0o700)
            if mode == 'doas':
                socket_path = directory.joinpath('broker.sock')
                broker = DoasBroker(socket_path, doas)
                wrappers = {'sudo': ('sudo-doas', str(socket_path)), 'doas': ('doas', str(socket_path))}
            else:
                wrappers = {'sudo': ('sudo-root',)}
            for name, client_args in wrappers.items():
                script = directory.joinpath(name)
                script.write_text(wrapper_script(*client_args), encoding='utf-8')
                script.chmod(0o700)
        except OSError as exc:
            logger.warning(f"sudo in scripts may fail in this run: cannot write Aplet's sudo ({exc})")
            yield None
            return
        os.environ['PATH'] = os.pathsep.join(filter(None, (str(directory), os.environ.get('PATH', ''))))
        _shim_dir = directory
        logger.debug(f"sudo in scripts runs {'through doas' if mode == 'doas' else 'directly as root'} ({directory})")
        try:
            yield directory
        finally:
            _shim_dir = None
            entries = [entry for entry in os.environ.get('PATH', '').split(os.pathsep) if entry != str(directory)]
            os.environ['PATH'] = os.pathsep.join(entries)
    finally:
        if broker is not None:
            broker.stop()
        shutil.rmtree(directory, ignore_errors=True)
