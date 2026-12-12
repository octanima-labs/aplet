"""Ask for the sudo password once, before an install or uninstall run, and keep it valid until the run ends.

A password prompt in the middle of a run would break the live display, so
when the approved plan contains a step that runs through ``sudo``, Aplet
obtains the credential right after the confirmation (:meth:`SudoSession.start`)
and refreshes it in the background until the run ends.

This applies on POSIX hosts, to a regular user with ``sudo`` available and an
interactive terminal (see :func:`applies`). Elsewhere privileged steps run as
before: as root nothing asks, Windows has no ``sudo``, and runs without a
terminal need passwordless ``sudo``.

Which steps need ``sudo`` is a heuristic (:func:`plan_needs_sudo`): package
managers that always elevate, scripts that mention ``sudo``, and
``patch_file`` targets the user cannot write. A step that elevates another
way (``pkexec``, ``doas``) still asks during the run.
"""

from pathlib import Path
import os
import re
import shutil
import subprocess
import sys
import threading

from . import utils as ut


KEEPALIVE_SECONDS = 60
NOT_GRANTED = 'administrator rights were not granted'
SUDO_WORD = re.compile(r'(?<![\w-])sudo(?![\w-])')

logger = ut.get_logger(__name__)


def applies() -> bool:
    """Return whether Aplet should ask for sudo before a run: POSIX, not root, ``sudo`` installed, stdin a terminal."""
    if os.name == 'nt' or not hasattr(os, 'geteuid') or os.geteuid() == 0:
        return False
    if shutil.which('sudo') is None:
        return False
    return sys.stdin.isatty()


def _managers() -> dict:
    from .managers import MANAGERS

    return MANAGERS


def _elevating_manager(name: str | None) -> bool:
    manager = _managers().get(name) if name else None
    return bool(manager is not None and getattr(manager, 'REQUIRES_ELEVATION', False))


def script_needs_sudo(script) -> bool:
    """Return whether running ``script`` would use ``sudo``.

    True when a ``cmd`` step mentions ``sudo``, a ``patch_file`` targets a
    file the user cannot write, or a package-manager action uses a manager
    that always elevates.
    """
    for action in script.actions:
        payload = action.payload
        if action.type == 'cmd':
            texts = [payload] if isinstance(payload, str) else list(payload)
            if any(SUDO_WORD.search(text) for text in texts):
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


def plan_needs_sudo(plan, inventory) -> bool:
    """Return whether any entry of ``plan`` (an install or uninstall plan) is expected to run through ``sudo``."""
    for entry in plan.entries:
        methods, scripts = _entry_methods_and_scripts(entry, inventory)
        if any(_elevating_manager(method) for method in methods):
            return True
        if any(script_needs_sudo(script) for script in scripts):
            return True
    return False


class SudoSession:
    """Obtains the sudo credential once and keeps it from expiring until :meth:`stop`.

    Args:
        interval: Seconds between refreshes.
        runner: ``subprocess.run`` stand-in (for tests).
    """

    def __init__(self, interval: float = KEEPALIVE_SECONDS, runner=subprocess.run):
        self.interval = interval
        self._run = runner
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def active(self) -> bool:
        """Whether the credential is being kept fresh."""
        return self._thread is not None

    def start(self) -> bool:
        """Ask for the password with ``sudo -v`` on the terminal; on success, start refreshing it.

        Returns:
            Whether the credential was granted.
        """
        logger.info('Some steps need administrator rights; sudo may ask for your password')
        try:
            granted = self._run(['sudo', '-v'], check=False).returncode == 0
        except (OSError, KeyboardInterrupt):
            granted = False
        if not granted:
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._keepalive, name='aplet-sudo-keepalive', daemon=True)
        self._thread.start()
        return True

    def _keepalive(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                result = self._run(
                    ['sudo', '-n', '-v'],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
                )
                if result.returncode != 0:
                    logger.debug('Unable to refresh the sudo credential')
            except OSError as exc:
                logger.debug(f"Unable to refresh the sudo credential: {exc}")

    def stop(self) -> None:
        """Stop refreshing the credential (safe to call more than once)."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None


def prepare_hook(inventory, sudo: SudoSession):
    """Return the ``prepare`` hook for :meth:`aplet.inventory.AppInventory.install`.

    The hook obtains the sudo credential when :func:`applies` and the plan
    needs it, and raises :class:`aplet.inventory.RunAborted` when it is not
    granted.
    """
    from .inventory import RunAborted

    def prepare(plan) -> None:
        if applies() and plan_needs_sudo(plan, inventory) and not sudo.start():
            raise RunAborted(NOT_GRANTED)

    return prepare
