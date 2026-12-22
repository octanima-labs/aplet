from collections.abc import Hashable
from dataclasses import dataclass
from urllib.parse import quote, urlparse
from pathlib import Path
from typing import Literal, Never
import json
import shlex
import shutil
import subprocess
import tempfile
import threading
import os

import yaml

from . import elevation
from . import session
from . import utils as ut
from .versions import InstalledVersion
import re


logger = ut.get_logger(__name__)


IMPLEMENTED = {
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
    'flatpak',
    'snap',
    'npm',
    'pip',
    'pipx',
    'cargo',
}

def _select_installed_manager(
    installed_mgrs: list[str] | None, default_manager: str | None = None, *, quiet: bool = False
) -> str:
    """Return the manager Aplet uses by default among ``installed_mgrs``.

    ``default_manager`` wins when it is installed; otherwise the first
    implemented manager is used and the fallback is logged as an error, or at
    debug level with ``quiet``.

    Raises:
        RuntimeError: No implemented manager is installed.
    """
    report = logger.debug if quiet else logger.error
    if not installed_mgrs:
        raise RuntimeError(f"[!] No package manager found. Custom OS?")

    implemented_mgrs = [manager for manager in installed_mgrs if manager in IMPLEMENTED]
    if not implemented_mgrs:
        raise RuntimeError(f"[!] Incompatible package manager '{installed_mgrs[0]}'. Custom OS?")

    preferred_manager = default_manager.lower() if isinstance(default_manager, str) else None
    if preferred_manager in implemented_mgrs:
        return preferred_manager

    if preferred_manager and preferred_manager not in IMPLEMENTED:
        report(f"Configured default package manager '{default_manager}' is not implemented; using '{implemented_mgrs[0]}'")
    elif preferred_manager and preferred_manager not in installed_mgrs:
        report(f"Configured default package manager '{default_manager}' is not installed; using '{implemented_mgrs[0]}'")

    return implemented_mgrs[0]


INSTALLED_MGR: str | None = None


def usable_managers(detected: list[str] | None) -> list[str] | None:
    """Return the managers of ``detected`` that can be used, or ``None`` when none can.

    A manager found on ``PATH`` whose ``unavailable_reason()`` is set (an
    ``apk`` that does not manage the system, an outdated gitnest) is dropped.
    """
    usable = []
    for name in detected or []:
        reason_for = getattr(MANAGERS.get(name), 'unavailable_reason', None)
        if reason_for is None or reason_for() is None:
            usable.append(name)
    return usable or None


def get_installed_manager() -> str:
    """Return the manager Aplet uses by default, chosen once per process among the usable ones on ``PATH``."""
    global INSTALLED_MGR
    if INSTALLED_MGR is None:
        INSTALLED_MGR = _select_installed_manager(
            usable_managers(ut.Platform.detect_package_managers()),
            ut.Config.get('DEFAULT_PACKAGE_MANAGER'),
        )
    return INSTALLED_MGR


class DetectionCache:
    """Installed-package lists read once per command, keyed by manager name and package scope.

    A manager's list answers every install-state check of that manager and
    scope (see :meth:`_PackageManager.is_installed_target`). A manager without
    a list, or whose list could not be read, is remembered as such, so its
    checks fall back to one query per package without retrying the list.
    Anything that installs or uninstalls software calls :meth:`clear`, so the
    next check reads the lists again.

    Reads may run in prefetch worker threads. Each key has its own lock, so
    a list is read once even when two threads need it (yay reads pacman's);
    reads of different keys run in parallel.
    """

    _NO_LIST = object()
    _entries: dict[tuple[str, Hashable], object] = {}
    _key_locks: dict[tuple[str, Hashable], threading.Lock] = {}
    _answers: dict[tuple[str, Hashable], bool | None] = {}
    _versions: dict[tuple[str, Hashable], str | None] = {}
    _lock = threading.Lock()

    @classmethod
    def _lookup(cls, key: tuple[str, Hashable]) -> tuple[bool, object | None]:
        with cls._lock:
            if key not in cls._entries:
                return False, None
            value = cls._entries[key]
            return True, (None if value is cls._NO_LIST else value)

    @classmethod
    def packages(cls, manager: type['_PackageManager'], scope: Hashable = None) -> object | None:
        """Return the installed packages of ``manager`` in ``scope``, reading them on first use.

        Returns:
            The manager-specific list from :meth:`_PackageManager.read_installed`,
            or ``None`` when the manager has no list or reading it failed.
        """
        key = (manager.NAME, scope)
        found, value = cls._lookup(key)
        if found:
            return value
        with cls._lock:
            key_lock = cls._key_locks.setdefault(key, threading.Lock())
        with key_lock:
            found, value = cls._lookup(key)
            if found:
                return value
            try:
                value = manager.read_installed(scope)
            except Exception as exc:  # Any failure means "ask per package", as before this cache existed.
                logger.debug(f"Unable to list the installed {manager.NAME} packages ({exc}); checking each package instead")
                value = None
            with cls._lock:
                cls._entries[key] = cls._NO_LIST if value is None else value
        return value

    @classmethod
    def store_answers(cls, manager: type['_PackageManager'], answers: dict[Hashable, bool | None]) -> None:
        """Remember per-package answers of ``manager``, for managers without a list (see :meth:`answer`)."""
        with cls._lock:
            cls._answers.update(((manager.NAME, key), value) for key, value in answers.items())

    @classmethod
    def answer(cls, manager: type['_PackageManager'], key: Hashable) -> tuple[bool, bool | None]:
        """Return ``(found, installed)`` for the per-package answer stored for ``key``."""
        with cls._lock:
            if (manager.NAME, key) not in cls._answers:
                return False, None
            return True, cls._answers[(manager.NAME, key)]

    @classmethod
    def store_versions(cls, manager: type['_PackageManager'], versions: dict[Hashable, str | None]) -> None:
        """Remember the installed version per package of ``manager``, for managers without a list (see :meth:`version`)."""
        with cls._lock:
            cls._versions.update(((manager.NAME, key), value) for key, value in versions.items())

    @classmethod
    def version(cls, manager: type['_PackageManager'], key: Hashable) -> tuple[bool, str | None]:
        """Return ``(found, version)`` for the per-package version stored for ``key``."""
        with cls._lock:
            if (manager.NAME, key) not in cls._versions:
                return False, None
            return True, cls._versions[(manager.NAME, key)]

    @classmethod
    def is_cached(cls, manager: type['_PackageManager'], scope: Hashable = None) -> bool:
        """Return whether ``manager`` and ``scope`` were already looked up in this command."""
        with cls._lock:
            return (manager.NAME, scope) in cls._entries

    @classmethod
    def clear(cls) -> None:
        """Forget every list, gitnest's install records, and which managers are on the host.

        The next checks read the lists and scan ``PATH`` again.
        """
        with cls._lock:
            cls._entries.clear()
            cls._key_locks.clear()
            cls._answers.clear()
            cls._versions.clear()
        Gitnest.clear_cache()
        ut.Platform.forget_package_managers()


class _PackageManager:
    
    TARGET_PLARFORMS: list[str] = []
    NAME: str = None
    REQUIRES_ELEVATION: bool = False
    # Version reporting, customizable per adapter from least to most code:
    # VERSION_CMD (command), VERSION_PATTERN (regex with a 'version' group),
    # or an overridden parse_version().
    VERSION_CMD: str | None = None
    VERSION_PATTERN: re.Pattern = re.compile(r'(?<![\w.])v?(?P<version>\d+(?:\.\d+)+[\w.+~-]*)')
    VERSION_TIMEOUT: int = 5
    # When prepare() refreshes the package sources before an install:
    # 'always', 'repo_changed' (only when add_repo() reports a new or changed
    # repo), or 'never' (the manager fetches what the install needs itself).
    UPDATE_BEFORE_INSTALL: Literal['always', 'repo_changed', 'never'] = 'never'
    # Whether install_target() can install an exact version (see versioned_target()).
    SUPPORTS_VERSION: bool = False
    # Whether install_target(replace=True) moves an installed package to another
    # version, older ones included, without removing it first.
    SWITCH_IN_PLACE: bool = False
    # The packaging revision the manager appends to upstream versions (see
    # strip_revision()); None when it appends none.
    REVISION_PATTERN: re.Pattern | None = None

    @classmethod
    def _final_cmd(cls, cmd: str) -> str:
        """Return ``cmd`` as it runs: through the elevation tool for managers that need administrator rights.

        For :attr:`REQUIRES_ELEVATION` managers ``cmd`` goes through
        :func:`aplet.elevation.prefix` (``sudo`` or ``doas``, as
        ``ELEVATION_TOOL`` chooses; nothing as root or on Windows).
        """
        if cls.REQUIRES_ELEVATION:
            return elevation.prefix(cmd)
        return cmd

    @classmethod
    def _trace_cmd(cls, cmd: str, trace=None) -> None:
        message = trace(cmd) if callable(trace) else trace
        if message:
            logger.info(message)
            return
        logger.trace(f"cmd: {cmd}")

    @classmethod
    def _target_label(cls, targets) -> str:
        return ' '.join(str(target) for target in targets)

    @classmethod
    def _update_trace(cls, cmd: str) -> str:
        return f"Updating {cls.NAME} sources ({cmd})"

    @classmethod
    def _upgrade_trace(cls, cmd: str) -> str:
        return f"Upgrading {cls.NAME} packages ({cmd})"

    @classmethod
    def _install_trace(cls, targets):
        target_label = cls._target_label(targets)
        return lambda cmd: f"Installing {target_label} ({cmd})"

    @classmethod
    def _uninstall_trace(cls, targets):
        target_label = cls._target_label(targets)
        return lambda cmd: f"Removing {target_label} ({cmd})"

    @classmethod
    def _run_cmd(cls, cmd: str, *, trace=None, **kwargs):
        cmd = cls._final_cmd(cmd)
        cls._trace_cmd(cmd, trace=trace)
        return ut.Shell.run(cmd, **kwargs)

    @classmethod
    def _run_read_cmd(cls, cmd: str, **kwargs):
        """Run a command that only reads the system (reported as a read-only check)."""
        cls._trace_cmd(cmd)
        with session.read_only():
            return ut.Shell.run(cmd, **kwargs)

    @classmethod
    def _run_read_args(cls, args: list[str], **kwargs):
        """Run the program ``args`` without a shell, as a read-only check (see :meth:`_run_read_cmd`).

        The command is shown quoted as the host would (``list2cmdline`` on Windows).
        """
        display = subprocess.list2cmdline(args) if os.name == 'nt' else shlex.join(args)
        cls._trace_cmd(display)
        with session.read_only():
            return ut.Shell.run_args(args, display=display, **kwargs)

    @classmethod
    def available_on_host(cls) -> bool:
        if cls.NAME is None:
            return False
        try:
            installed = ut.Platform.detect_package_managers(announce=False)
        except TypeError:
            installed = ut.Platform.detect_package_managers()
        return cls.NAME in (installed or [])

    @classmethod
    def refresh(cls) -> None:
        """Forget anything cached about this manager on the host.

        Called after Aplet installs the manager during a bootstrap, so the
        next availability check looks at the host again. Managers without a
        cache need nothing here.
        """

    @classmethod
    def version(cls) -> str | None:
        """Return the version this package manager reports, or ``None`` when unknown.

        Runs :attr:`VERSION_CMD` (``"<NAME> --version"`` when unset) without
        elevation and with stdin closed, then delegates to
        :meth:`parse_version` with stdout followed by stderr. Never raises:
        an unavailable manager, a command that fails to start, times out
        after :attr:`VERSION_TIMEOUT` seconds, or exits non-zero, and output
        without a recognizable version all yield ``None``.
        """
        if not cls.available_on_host():
            return None
        cmd = cls.VERSION_CMD or f"{cls.NAME} --version"
        try:
            result = cls._run_read_cmd(
                cmd, check=False, timeout=cls.VERSION_TIMEOUT, stdin=subprocess.DEVNULL
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.debug(f"Unable to query {cls.NAME} version: {exc}")
            return None
        if result.returncode != 0:
            return None
        return cls.parse_version(f"{result.stdout or ''}\n{result.stderr or ''}")

    @classmethod
    def parse_version(cls, output: str) -> str | None:
        """Extract the version from the output of :attr:`VERSION_CMD`.

        Returns the ``version`` group of the first :attr:`VERSION_PATTERN`
        match, or ``None`` when nothing matches. Override this method for
        output a regular expression cannot express.
        """
        match = cls.VERSION_PATTERN.search(output or '')
        return match.group('version') if match else None

    def list_gpg() -> Never:
        """List currently installed GPG keys"""
        raise NotImplementedError

    def add_gpg(url: str) -> Never:
        """Adds a GPG key from the package manager configuration"""
        raise NotImplementedError

    def remove_gpg(target: str | int) -> Never:
        """Removes a GPG key from the package manager configuration
        target is str (to look up the gpg, or index obtained from self.list_gpg())
        """
        raise NotImplementedError

    def list_repos() -> Never:
        """Returns active repos defined in the package manager configuration"""
        raise NotImplementedError

    def add_repo(repo: str) -> Never:
        """Adds a new repo to the package manager configuartion"""
        raise NotImplementedError

    def remove_repo(target: str | int) -> Never:
        """Removes a repo from the package manager configuration
        target is str (to look up the repo, or index obtained from self.list_repos())
        """
        raise NotImplementedError

    @classmethod
    def _derive_repo_target(cls, target_mgr: dict[str, str]) -> str | None:
        return target_mgr.get('repo')

    @classmethod
    def prepare(cls, target_mgr: dict[str, str]) -> None:
        """Get the manager ready to install the app described by ``target_mgr``.

        Adds the declared GPG key and repo, then refreshes the package sources
        with :meth:`update` as :attr:`UPDATE_BEFORE_INSTALL` dictates. Never
        upgrades installed software.
        """
        if target_mgr.get('gpg'):
            cls.add_gpg(target_mgr['gpg'])
        repo_changed = bool(cls.add_repo(target_mgr['repo'])) if target_mgr.get('repo') else False
        if cls.UPDATE_BEFORE_INSTALL == 'always' or (cls.UPDATE_BEFORE_INSTALL == 'repo_changed' and repo_changed):
            cls.update()

    @classmethod
    def cleanup(cls, target_mgr: dict[str, str], remove_repo: bool = False) -> None:
        if not remove_repo:
            return
        repo_target = cls._derive_repo_target(target_mgr)
        if repo_target is None:
            logger.error("Unable to derive repo target")
            return
        cls.remove_repo(repo_target)

    @classmethod
    def update(cls) -> None:
        """Refresh the manager's package sources (indexes, databases, metadata).

        Leaves installed software unchanged. Managers without sources to
        refresh inherit this no-op.
        """

    @classmethod
    def upgrade(cls, *targets) -> Never:
        """Install newer versions of installed software.

        Upgrades everything, or only ``targets`` where the manager supports
        them. Managers without an upgrade operation raise ``NotImplementedError``.
        """
        raise NotImplementedError(f"{cls.NAME} does not support upgrade")

    def install(*targets) -> Never:
        """Runs the package manager command to install target app(s)"""
        raise NotImplementedError

    @classmethod
    def is_installed_target(cls, target_mgr: dict[str, str], candidate: str) -> bool | None:
        """Return whether the package of ``candidate`` is installed, or ``None`` when unknown.

        Answers from the manager's installed-package list for the candidate's
        scope, read once per command through :class:`DetectionCache`. Without
        such a list (the manager offers none, or reading it failed), asks the
        manager about the package itself (:meth:`_query_installed_target`).
        """
        packages = DetectionCache.packages(cls, cls.snapshot_scope(target_mgr, candidate))
        if packages is not None:
            return cls.installed_in(packages, target_mgr, candidate)
        return cls._query_installed_target(target_mgr, candidate)

    @classmethod
    def prefetch_installed(cls, entries: list[tuple[dict[str, str], str]]) -> None:
        """Read what later install-state checks of ``entries`` need, so they run no command.

        ``entries`` holds every ``(target_mgr, candidate)`` of the apps a
        listing shows for this manager and one package scope. Listings call
        it from a worker thread per manager and scope; it must only read the
        host. The default reads the scope's installed-package list.
        """
        target_mgr, candidate = entries[0]
        DetectionCache.packages(cls, cls.snapshot_scope(target_mgr, candidate))

    @classmethod
    def snapshot_scope(cls, target_mgr: dict[str, str], candidate: str) -> Hashable:
        """Return the package scope ``candidate`` lives in, such as a pip virtual environment.

        One installed-package list is read per scope. Managers with a single
        scope keep the default ``None``.
        """
        return None

    @classmethod
    def read_installed(cls, scope: Hashable = None) -> object | None:
        """Read the installed packages of ``scope`` with one command.

        Returns a manager-specific collection that :meth:`installed_in` and
        :meth:`installed_versions_in` understand, or ``None`` when the manager
        offers no such list. Lists map each package name to its installed
        version (``None`` when the manager does not tell it), so membership
        tests answer :meth:`installed_in`. Raising means the list could not be
        read; checks then ask per package.
        """
        return None

    @classmethod
    def installed_in(cls, packages: object, target_mgr: dict[str, str], candidate: str) -> bool:
        """Return whether ``candidate`` is installed according to ``packages`` from :meth:`read_installed`.

        Gives the same answer as :meth:`_query_installed_target` for the same host.
        """
        raise NotImplementedError(f"{cls.NAME} has no installed-package list")

    @classmethod
    def _query_installed_target(cls, target_mgr: dict[str, str], candidate: str) -> bool | None:
        """Ask the manager whether the package of ``candidate`` is installed, one command per package."""
        return None

    @staticmethod
    def _all_installed(names: set[str], candidate: str) -> bool:
        """Return whether every whitespace-separated package of ``candidate`` is in ``names``."""
        tokens = shlex.split(candidate)
        return bool(tokens) and all(token in names for token in tokens)

    # Installed versions

    @classmethod
    def installed_versions(cls, target_mgr: dict[str, str], candidate: str) -> list[InstalledVersion] | None:
        """Return the installed versions of ``candidate``'s packages, or ``None`` when unknown.

        Answers from the same installed-package list as
        :meth:`is_installed_target` (read once per command through
        :class:`DetectionCache`), and otherwise asks the manager
        (:meth:`_query_installed_versions`). An empty list means the packages
        are not installed.
        """
        packages = DetectionCache.packages(cls, cls.snapshot_scope(target_mgr, candidate))
        if packages is not None:
            return cls.installed_versions_in(packages, target_mgr, candidate)
        return cls._query_installed_versions(target_mgr, candidate)

    @classmethod
    def version_packages(cls, target_mgr: dict[str, str], candidate: str) -> list[str]:
        """Return the package names of ``candidate`` that get one installed-version entry each.

        The default is every whitespace-separated token that is not an option.
        """
        return [token for token in shlex.split(candidate) if not token.startswith('-')]

    @classmethod
    def package_version(cls, packages: object, target_mgr: dict[str, str], package: str) -> str | None:
        """Return the version ``packages`` (from :meth:`read_installed`) records for ``package``, or ``None``."""
        if isinstance(packages, dict):
            value = packages.get(package)
            return value if isinstance(value, str) and value else None
        return None

    @classmethod
    def strip_revision(cls, version: str) -> str:
        """Return ``version`` without the packaging revision this manager appends to upstream versions.

        The revision is the part :attr:`REVISION_PATTERN` matches at the end,
        such as Debian's ``-1ubuntu2``, an RPM release, pacman's ``-pkgrel``,
        apk's ``-rN``, or Homebrew's ``_N``. Managers without a revision
        return ``version`` unchanged. Used to compare a detected version with
        the one Aplet recorded (see :func:`aplet.versions.versions_match`).
        """
        if cls.REVISION_PATTERN is None:
            return version
        return cls.REVISION_PATTERN.sub('', version, count=1) or version

    @classmethod
    def installed_versions_in(cls, packages: object, target_mgr: dict[str, str], candidate: str) -> list[InstalledVersion]:
        """Return one active entry per package of ``candidate`` when ``packages`` holds it installed, else ``[]``."""
        if not cls.installed_in(packages, target_mgr, candidate):
            return []
        return [
            InstalledVersion(cls.NAME, package, cls.package_version(packages, target_mgr, package))
            for package in cls.version_packages(target_mgr, candidate)
        ]

    @classmethod
    def _query_installed_versions(cls, target_mgr: dict[str, str], candidate: str) -> list[InstalledVersion] | None:
        """Ask the manager about ``candidate`` when it has no list: entries without versions when installed.

        Managers that can tell the version of one package override
        :meth:`_query_package_version`.
        """
        installed = cls.is_installed_target(target_mgr, candidate)
        if installed is None:
            return None
        if not installed:
            return []
        return [
            InstalledVersion(cls.NAME, package, cls._query_package_version(target_mgr, package))
            for package in cls.version_packages(target_mgr, candidate)
        ]

    @classmethod
    def _query_package_version(cls, target_mgr: dict[str, str], package: str) -> str | None:
        """Return the installed version of one package, asking the manager; ``None`` when it cannot tell."""
        return None

    @classmethod
    def exact_version_reason(cls, target_mgr: dict) -> str | None:
        """Return why the inventory entry ``target_mgr`` cannot install an exact version, or ``None`` when it can.

        Managers without :attr:`SUPPORTS_VERSION` install only ``latest``.
        Managers override this when some of their entries cannot, such as a
        cargo entry with a Git source.
        """
        if cls.SUPPORTS_VERSION:
            return None
        return f"'{cls.NAME}' cannot install a specific version"

    @classmethod
    def _reject_version(cls, version: str | None) -> None:
        """Raise when an exact ``version`` is requested from a manager that cannot install one."""
        if version is not None and not cls.SUPPORTS_VERSION:
            raise ValueError(f"[-] {cls.NAME} cannot install a specific version")

    @classmethod
    def _single_package(cls, candidate: str) -> str:
        """Return ``candidate`` when it names one package; an exact version needs exactly one."""
        tokens = shlex.split(candidate)
        if len(tokens) != 1 or tokens[0].startswith('-'):
            raise ValueError(f"[-] {cls.NAME} can install a specific version only of a single package, not '{candidate}'")
        return tokens[0]

    @classmethod
    def versioned_target(cls, candidate: str, version: str) -> str:
        """Return the install target for exactly ``version`` of ``candidate`` (shell-quoted).

        Managers with :attr:`SUPPORTS_VERSION` override this with their own
        syntax, such as ``pkg=1.2`` for apt.

        Raises:
            ValueError: The manager cannot install a specific version, or
                ``candidate`` names more than one package.
        """
        cls._reject_version(version)
        raise NotImplementedError(f"{cls.NAME} has no exact-version syntax")

    @classmethod
    def install_replacing(cls, *targets) -> None:
        """Install ``targets`` over the installed version, older versions included.

        Managers with :attr:`SWITCH_IN_PLACE` override this when a plain
        install refuses to change an installed package's version.
        """
        cls.install(*targets)

    @classmethod
    def install_target(
        cls,
        target_mgr: dict[str, str],
        candidate: str,
        force: bool = False,
        version: str | None = None,
        replace: bool = False,
    ) -> None:
        """Install ``candidate``; exactly ``version`` when given, the newest otherwise.

        ``replace`` moves an installed package to that version, downgrades
        included (see :meth:`install_replacing`).
        """
        target = candidate if version is None else cls.versioned_target(candidate, version)
        if replace:
            cls.install_replacing(target)
        else:
            cls.install(target)
    
    def uninstall(*targets) -> Never:
        """Runs the package manager command to uninstall target app(s)"""
        raise NotImplementedError

    @classmethod
    def uninstall_target(cls, target_mgr: dict[str, str], candidate: str) -> None:
        cls.uninstall(candidate)


class Apt(_PackageManager):
        
    TARGET_PLARFORMS: list[str] = ['Ubuntu', 'Debian']
    NAME: str = 'apt'
    REQUIRES_ELEVATION: bool = True
    UPDATE_BEFORE_INSTALL = 'always'
    SUPPORTS_VERSION = True
    SWITCH_IN_PLACE = True
    # Debian revision: the text after the last '-' (1:2.47.1-1ubuntu2).
    REVISION_PATTERN = re.compile(r'-[^-]*$')
    KEYRING_DIR: Path = Path('/etc/apt/keyrings')
    SOURCES_DIR: Path = Path('/etc/apt/sources.list.d')

    def _list_files(directory: Path, pattern: str = '*') -> list[Path]:
        return sorted((path for path in directory.glob(pattern) if path.is_file()), key=lambda path: path.name)

    def _resolve_target(target: str | int, entries: list[Path], label: str) -> Path | None:
        if isinstance(target, int):
            if 1 <= target <= len(entries):
                return entries[target - 1]
        else:
            for entry in entries:
                if entry.name == target:
                    return entry
            target_path = Path(target)
            for entry in entries:
                if entry == target_path:
                    return entry
        logger.warning(f"No {label} match for '{target}'")
        return None

    def list_gpg() -> list[Path]:
        """List currently installed GPG keys"""
        gpg_files = Apt._list_files(Apt.KEYRING_DIR)
        if gpg_files:
            ut.Display.print_list([_.name for _ in gpg_files])
        else:
            ut.Display.print_list()
        return gpg_files

    def add_gpg(url: str):
        """Adds a GPG key from the package manager configuration"""
        gpg_file = Path(urlparse(url).path).stem
        Apt._run_cmd(f'install -d "{Apt.KEYRING_DIR}"')
        Apt._run_cmd(f"wget -qO - {url} | tee \"{Apt.KEYRING_DIR / f'{gpg_file}.asc'}\" > /dev/null")

    def remove_gpg(target: str | int):
        """Removes a GPG key from the package manager configuration
        target is str (to look up the gpg, or index obtained from self.list_gpg())
        """
        gpg_file = Apt._resolve_target(target, Apt._list_files(Apt.KEYRING_DIR), 'GPG key')
        if gpg_file is None:
            return
        ut.Files.remove_path(gpg_file)
        logger.success(f"Removed GPG key '{gpg_file.name}'")

    def list_repos() -> list[Path]:
        """Returns active repos defined in the package manager configuration"""
        repo_files = Apt._list_files(Apt.SOURCES_DIR, '*.sources')
        if repo_files:
            ut.Display.print_list([_.name for _ in repo_files])
        else:
            ut.Display.print_list()
        return repo_files

    def add_repo(repo: str, name: str | None = None):
        """Adds a new repo to the package manager configuartion"""
        if name is None:
            name = urlparse(re.search(r'https://[\w\.]+\.\w+', repo).group()).netloc.split('.')[-2]
        ut.Files.write_text(Apt.SOURCES_DIR / f"{name}.sources", repo, create_parents=True)


    def remove_repo(target: str | int):
        """Removes a repo from the package manager configuration
        target is str (to look up the repo, or index obtained from self.list_repos())
        """
        repo_file = Apt._resolve_target(target, Apt._list_files(Apt.SOURCES_DIR, '*.sources'), 'repo')
        if repo_file is None:
            return
        ut.Files.remove_path(repo_file)
        logger.success(f"Removed repo '{repo_file.name}'")

    def _derive_repo_target(target_mgr: dict[str, str]) -> str | None:
        repo = target_mgr.get('repo')
        if not repo:
            return None
        repo_match = re.search(r'https://[\w\.]+\.\w+', repo)
        if repo_match is None:
            return None
        name = urlparse(repo_match.group()).netloc.split('.')[-2]
        return f'{name}.sources'

    def update():
        """Refresh apt's package sources (``apt-get update``); installed packages keep their versions."""
        Apt._run_cmd("apt-get update", trace=Apt._update_trace)

    def upgrade():
        """Refresh the sources, then upgrade every installed package (``apt-get upgrade -y``)."""
        Apt.update()
        Apt._run_cmd("apt-get upgrade -y", trace=Apt._upgrade_trace)

    def install(*targets):
        """Runs the package manager install command to install target app"""
        Apt._run_cmd(f"apt-get install -y {' '.join(targets)}", trace=Apt._install_trace(targets))

    @classmethod
    def versioned_target(cls, candidate: str, version: str) -> str:
        """Return ``PKG=VERSION``, apt's exact-version syntax."""
        return ut.Shell.quote(f"{cls._single_package(candidate)}={version}")

    @classmethod
    def install_replacing(cls, *targets) -> None:
        """Install ``targets`` allowing downgrades (``apt-get install --allow-downgrades``)."""
        cls._run_cmd(f"apt-get install -y --allow-downgrades {' '.join(targets)}", trace=cls._install_trace(targets))

    def uninstall(*targets) -> None:
        """Runs the package manager command to uninstall target app(s)"""
        Apt._run_cmd(f"apt-get remove -y {' '.join(targets)}", trace=Apt._uninstall_trace(targets))

    @classmethod
    def _query_installed_target(cls, target_mgr: dict[str, str], candidate: str) -> bool | None:
        result = cls._run_read_cmd(f'dpkg-query -W -f="${{Status}}" {candidate}', check=False)
        return result.returncode == 0 and 'install ok installed' in result.stdout

    @classmethod
    def _query_package_version(cls, target_mgr: dict[str, str], package: str) -> str | None:
        """Ask ``dpkg-query -W -f='${Version}' PACKAGE`` for the installed version."""
        result = cls._run_read_cmd(f"dpkg-query -W -f='${{Version}}' {ut.Shell.quote(package)}", check=False)
        return ((result.stdout or '').strip() or None) if result.returncode == 0 else None

    @classmethod
    def read_installed(cls, scope: Hashable = None) -> dict[str, str | None]:
        """Return the installed packages, plain and architecture-qualified names, with their versions."""
        result = cls._run_read_cmd(
            "dpkg-query -W -f='${Package}\\t${binary:Package}\\t${Status}\\t${Version}\\n'", check=False
        )
        if result.returncode != 0:
            raise RuntimeError(f"dpkg-query exited with {result.returncode}")
        return cls.parse_dpkg_query(result.stdout)

    @staticmethod
    def parse_dpkg_query(output: str) -> dict[str, str | None]:
        """Return the packages whose status is ``install ok installed`` in ``dpkg-query -W`` output, with their versions.

        Each line holds ``Package``, ``binary:Package``, ``Status`` and
        ``Version``, separated by tabs; both names are kept and map to the
        version (``None`` when the line has none).
        """
        names: dict[str, str | None] = {}
        for line in (output or '').splitlines():
            fields = line.split('\t')
            if len(fields) in (3, 4) and fields[2].strip() == 'install ok installed':
                version = fields[3].strip() if len(fields) == 4 else ''
                names.update((name, version or None) for name in fields[:2] if name)
        return names

    @classmethod
    def installed_in(cls, packages: set[str], target_mgr: dict[str, str], candidate: str) -> bool:
        return cls._all_installed(packages, candidate)


class Pacman(_PackageManager):
        
    TARGET_PLARFORMS: list[str] = ['Arch']
    NAME: str = 'pacman'
    REQUIRES_ELEVATION: bool = True
    # Syncing without upgrading is a partial upgrade on Arch: only a new or
    # changed repo, which has no usable local database yet, warrants it.
    UPDATE_BEFORE_INSTALL = 'repo_changed'
    # The banner also prints the libalpm version; anchor on pacman's own.
    VERSION_PATTERN: re.Pattern = re.compile(r'Pacman v(?P<version>\S+)')
    # pkgrel: the text after the last '-' (1:2.47.1-2).
    REVISION_PATTERN = re.compile(r'-[^-]*$')
    CONF_FILE: Path = Path('/etc/pacman.conf')
    REPO_INCLUDE_FILE: Path = Path('/etc/pacman.d/aplet.conf')
    LEGACY_REPO_INCLUDE_FILE: Path = Path('/etc/pacman.d/applet.conf')
    REPO_INCLUDE_LINE: str = f'Include = {REPO_INCLUDE_FILE}'
    LEGACY_REPO_INCLUDE_LINE: str = f'Include = {LEGACY_REPO_INCLUDE_FILE}'

    def _list_key_entries() -> list[dict[str, str]]:
        entries: list[dict[str, str]] = []
        fingerprint: str | None = None
        uid: str | None = None
        for raw_line in Pacman._run_cmd('pacman-key --finger').stdout.splitlines():
            line = raw_line.strip()
            if raw_line.startswith('pub '):
                if fingerprint is not None:
                    entries.append({'fingerprint': fingerprint, 'uid': uid or fingerprint})
                fingerprint = None
                uid = None
                continue
            if fingerprint is None:
                if re.fullmatch(r'(?:[A-F0-9]{4}\s+){9}[A-F0-9]{4}', line, re.IGNORECASE):
                    fingerprint = re.sub(r'\s+', '', line).upper()
                continue
            if uid is None and line.startswith('uid'):
                uid = line.split(']', 1)[-1].strip() if ']' in line else line[3:].strip()
        if fingerprint is not None:
            entries.append({'fingerprint': fingerprint, 'uid': uid or fingerprint})
        return entries

    def _format_key_entry(entry: dict[str, str]) -> str:
        return f"{entry['uid']} <{entry['fingerprint']}>"

    def _resolve_key_target(target: str | int, entries: list[dict[str, str]]) -> dict[str, str] | None:
        if isinstance(target, int):
            if 1 <= target <= len(entries):
                return entries[target - 1]
        else:
            normalized_target = re.sub(r'\s+', '', target).upper()
            for entry in entries:
                if entry['fingerprint'] == normalized_target:
                    return entry
            if re.fullmatch(r'[A-F0-9]+', normalized_target):
                matches = [entry for entry in entries if entry['fingerprint'].endswith(normalized_target)]
                if len(matches) == 1:
                    return matches[0]
                if len(matches) > 1:
                    logger.warning(f"Ambiguous GPG key match for '{target}'")
                    return None
        logger.warning(f"No GPG key match for '{target}'")
        return None

    def _ensure_repo_include() -> bool:
        """Make ``pacman.conf`` include Aplet's repo file; return whether the include line was added."""
        if not Pacman.REPO_INCLUDE_FILE.exists():
            ut.Files.write_text(Pacman.REPO_INCLUDE_FILE, '', create_parents=True)
        conf_text = Pacman.CONF_FILE.read_text() if Pacman.CONF_FILE.exists() else ''
        include_lines = {line.strip() for line in conf_text.splitlines()}
        if Pacman.REPO_INCLUDE_LINE in include_lines:
            return False
        if conf_text and not conf_text.endswith('\n'):
            conf_text += '\n'
        conf_text += f"{Pacman.REPO_INCLUDE_LINE}\n"
        ut.Files.write_text(Pacman.CONF_FILE, conf_text)
        return True

    def _list_repo_entries() -> list[dict[str, str]]:
        entries: list[dict[str, str]] = []
        for repo_include_file in (Pacman.REPO_INCLUDE_FILE, Pacman.LEGACY_REPO_INCLUDE_FILE):
            if not repo_include_file.exists():
                continue
            entries.extend(Pacman._parse_repo_entries(repo_include_file))
        return entries

    def _parse_repo_entries(repo_include_file: Path) -> list[dict[str, str]]:
        entries: list[dict[str, str]] = []
        current_name: str | None = None
        current_lines: list[str] = []
        for line in repo_include_file.read_text().splitlines(keepends=True):
            match = re.match(r'^\s*\[([^\]]+)\]\s*$', line)
            if match:
                if current_name is not None:
                    entries.append({'name': current_name, 'repo': ''.join(current_lines).strip() + '\n', 'path': repo_include_file})
                current_name = match.group(1)
                current_lines = [line]
            elif current_name is not None:
                current_lines.append(line)
        if current_name is not None:
            entries.append({'name': current_name, 'repo': ''.join(current_lines).strip() + '\n', 'path': repo_include_file})
        return entries

    def _write_repo_entries(entries: list[dict[str, str]], repo_include_file: Path | None = None) -> None:
        if repo_include_file is None:
            repo_include_file = Pacman.REPO_INCLUDE_FILE
        content = '\n'.join(entry['repo'].rstrip('\n') for entry in entries)
        if content:
            content += '\n'
        ut.Files.write_text(repo_include_file, content, create_parents=True)

    def _write_repo_entries_by_path(entries: list[dict[str, str]]) -> None:
        for repo_include_file in (Pacman.REPO_INCLUDE_FILE, Pacman.LEGACY_REPO_INCLUDE_FILE):
            if repo_include_file == Pacman.LEGACY_REPO_INCLUDE_FILE and not repo_include_file.exists():
                continue
            Pacman._write_repo_entries(
                [entry for entry in entries if entry.get('path') == repo_include_file],
                repo_include_file,
            )

    def _resolve_repo_target(target: str | int, entries: list[dict[str, str]]) -> dict[str, str] | None:
        if isinstance(target, int):
            if 1 <= target <= len(entries):
                return entries[target - 1]
        else:
            for entry in entries:
                if entry['name'] == target:
                    return entry
        logger.warning(f"No repo match for '{target}'")
        return None

    def list_gpg() -> list[str]:
        """List currently installed GPG keys"""
        key_entries = Pacman._list_key_entries()
        if key_entries:
            ut.Display.print_list([Pacman._format_key_entry(entry) for entry in key_entries])
        else:
            ut.Display.print_list()
        return [entry['fingerprint'] for entry in key_entries]

    def _primary_fingerprints_from_key_file(key_path: Path) -> list[str]:
        result = ut.Shell.run(f'gpg --show-keys --with-colons {shlex.quote(str(key_path))}', check=False)
        if result.returncode != 0:
            return []

        fingerprints: list[str] = []
        expecting_primary_fingerprint = False
        for line in result.stdout.splitlines():
            fields = line.split(':')
            record_type = fields[0] if fields else ''
            if record_type == 'pub':
                expecting_primary_fingerprint = True
                continue
            if record_type == 'sub':
                expecting_primary_fingerprint = False
                continue
            if record_type == 'fpr' and expecting_primary_fingerprint and len(fields) > 9:
                fingerprint = fields[9].strip().upper()
                if fingerprint and fingerprint not in fingerprints:
                    fingerprints.append(fingerprint)
                expecting_primary_fingerprint = False
        return fingerprints

    def add_gpg(url: str):
        """Adds a GPG key from the package manager configuration"""
        temp_file = tempfile.NamedTemporaryFile(delete=False, suffix=Path(urlparse(url).path).suffix or '.gpg')
        temp_path = Path(temp_file.name)
        temp_file.close()
        try:
            ut.Shell.run(f'curl -fsSL "{url}" -o "{temp_path}"')
            primary_keys = Pacman._primary_fingerprints_from_key_file(temp_path)
            existing_keys = {entry['fingerprint'] for entry in Pacman._list_key_entries()} if not primary_keys else set()
            Pacman._run_cmd(f'pacman-key --add "{temp_path}"')
            if not primary_keys:
                primary_keys = sorted({entry['fingerprint'] for entry in Pacman._list_key_entries()} - existing_keys)
            if primary_keys:
                for fingerprint in primary_keys:
                    Pacman._run_cmd(f'pacman-key --lsign-key {fingerprint}')
            else:
                logger.error('Imported key but no new primary key was detected for local signing')
        finally:
            temp_path.unlink(missing_ok=True)

    def remove_gpg(target: str | int):
        """Removes a GPG key from the package manager configuration
        target is str (to look up the gpg, or index obtained from self.list_gpg())
        """
        key_entry = Pacman._resolve_key_target(target, Pacman._list_key_entries())
        if key_entry is None:
            return
        Pacman._run_cmd(f"pacman-key --delete {key_entry['fingerprint']}")
        logger.success(f"Removed GPG key '{key_entry['fingerprint']}'")

    def list_repos() -> list[str]:
        """Returns active repos defined in the package manager configuration"""
        repo_entries = Pacman._list_repo_entries()
        if repo_entries:
            ut.Display.print_list([entry['name'] for entry in repo_entries])
        else:
            ut.Display.print_list()
        return [entry['name'] for entry in repo_entries]

    def add_repo(repo: str) -> bool:
        """Add or replace a repo in Aplet's pacman include file.

        Returns ``True`` when the repo is new or its configuration changed, and
        ``False`` when an identical entry is already active (nothing is written).
        """
        repo_match = re.search(r'^\s*\[([^\]]+)\]\s*$', repo, re.MULTILINE)
        if repo_match is None:
            raise ValueError('[!] Pacman repo config must include a [repo-name] header')
        repo_entry = {'name': repo_match.group(1), 'repo': repo.strip() + '\n', 'path': Pacman.REPO_INCLUDE_FILE}
        include_added = Pacman._ensure_repo_include()
        repo_entries = Pacman._list_repo_entries()
        if not include_added and repo_entry in repo_entries:
            return False
        repo_entries = [entry for entry in repo_entries if entry['name'] != repo_entry['name']]
        repo_entries.append(repo_entry)
        Pacman._write_repo_entries_by_path(repo_entries)
        return True


    def remove_repo(target: str | int):
        """Removes a repo from the package manager configuration
        target is str (to look up the repo, or index obtained from self.list_repos())
        """
        repo_entries = Pacman._list_repo_entries()
        repo_entry = Pacman._resolve_repo_target(target, repo_entries)
        if repo_entry is None:
            return
        Pacman._write_repo_entries_by_path([
            entry for entry in repo_entries
            if entry.get('path') != repo_entry.get('path') or entry['name'] != repo_entry['name']
        ])
        logger.success(f"Removed repo '{repo_entry['name']}'")

    def _derive_repo_target(target_mgr: dict[str, str]) -> str | None:
        repo = target_mgr.get('repo')
        if not repo:
            return None
        repo_match = re.search(r'^\s*\[([^\]]+)\]\s*$', repo, re.MULTILINE)
        if repo_match is None:
            return None
        return repo_match.group(1)

    def update():
        """Refresh pacman's package databases (``pacman -Sy``); installed packages keep their versions."""
        Pacman._run_cmd("pacman -Sy --noconfirm", trace=Pacman._update_trace)

    def upgrade():
        """Refresh the databases and upgrade every installed package (``pacman -Syu``)."""
        Pacman._run_cmd("pacman -Syu --noconfirm", trace=Pacman._upgrade_trace)

    def install(*targets):
        """Runs the package manager install command to install target app"""
        Pacman._run_cmd(f"pacman -S --noconfirm --needed {' '.join(targets)}", trace=Pacman._install_trace(targets))

    def uninstall(*targets) -> Never:
        """Runs the package manager command to uninstall target app(s)"""
        Pacman._run_cmd(f"pacman -Rns --noconfirm {' '.join(targets)}", trace=Pacman._uninstall_trace(targets))

    @classmethod
    def _query_installed_target(cls, target_mgr: dict[str, str], candidate: str) -> bool | None:
        return cls._run_read_cmd(f'pacman -Q {candidate}', check=False).returncode == 0

    @classmethod
    def _query_package_version(cls, target_mgr: dict[str, str], package: str) -> str | None:
        """Ask ``pacman -Q PACKAGE`` (``NAME VERSION``) for the installed version."""
        result = cls._run_read_cmd(f'pacman -Q {ut.Shell.quote(package)}', check=False)
        fields = (result.stdout or '').split()
        return fields[1] if result.returncode == 0 and len(fields) >= 2 else None

    @classmethod
    def read_installed(cls, scope: Hashable = None) -> dict[str, str | None]:
        """Return the installed package names plus the names they provide (``pacman -Q NAME`` accepts both), with versions."""
        result = cls._run_read_cmd('LC_ALL=C pacman -Qi', check=False)
        if result.returncode != 0:
            raise RuntimeError(f"pacman -Qi exited with {result.returncode}")
        return cls.parse_query_info(result.stdout)

    @staticmethod
    def parse_query_info(output: str) -> dict[str, str | None]:
        """Return the ``Name`` and ``Provides`` names in ``pacman -Qi`` output, each with an installed version.

        A package name maps to its ``Version``; a provided name (its own
        version constraint removed) maps to the version of the package that
        provides it, unless a package has that name.

        Raises:
            ValueError: The output lists no package.
        """
        packages: dict[str, str | None] = {}
        provided: dict[str, str | None] = {}
        current = None
        key = None
        for line in (output or '').splitlines():
            if line[:1].isspace() and key == 'Provides':
                values = line.split()
            elif ':' in line and not line[:1].isspace():
                key, _, value = line.partition(':')
                key = key.strip()
                if key == 'Name':
                    current = value.strip()
                    packages[current] = None
                    continue
                if key == 'Version' and current is not None:
                    packages[current] = value.strip() or None
                    continue
                values = value.split() if key == 'Provides' else []
            else:
                continue
            for item in values:
                if item != 'None':
                    provided.setdefault(item.split('=', 1)[0], current)
        if not packages and not provided:
            raise ValueError('pacman -Qi listed no package')
        names = {name: packages.get(provider) if provider is not None else None for name, provider in provided.items()}
        names.update(packages)
        return names

    @classmethod
    def installed_in(cls, packages: set[str], target_mgr: dict[str, str], candidate: str) -> bool:
        return cls._all_installed(packages, candidate)


class Yay(_PackageManager):

    TARGET_PLARFORMS: list[str] = ['Arch']
    NAME: str = 'yay'
    # Output also carries the libalpm version; anchor on yay's own.
    VERSION_PATTERN: re.Pattern = re.compile(r'^yay v(?P<version>\S+)', re.MULTILINE)
    # pkgrel, as pacman writes it: the text after the last '-'.
    REVISION_PATTERN = re.compile(r'-[^-]*$')

    @classmethod
    def list_gpg(cls) -> list[str]:
        ut.Display.print_list()
        return []

    @classmethod
    def add_gpg(cls, url: str):
        return

    @classmethod
    def remove_gpg(cls, target: str | int):
        return

    @classmethod
    def list_repos(cls) -> list[str]:
        ut.Display.print_list()
        return []

    @classmethod
    def add_repo(cls, repo: str):
        return

    @classmethod
    def remove_repo(cls, target: str | int):
        return

    @classmethod
    def prepare(cls, target_mgr: dict[str, str]) -> None:
        return

    @classmethod
    def cleanup(cls, target_mgr: dict[str, str], remove_repo: bool = False) -> None:
        return

    @classmethod
    def update(cls):
        """Refresh the repo and AUR databases (``yay -Sy``); installed packages keep their versions."""
        cls._run_cmd('yay -Sy --noconfirm', trace=cls._update_trace)

    @classmethod
    def upgrade(cls):
        """Refresh the databases and upgrade every installed package, AUR included (``yay -Syu``)."""
        cls._run_cmd('yay -Syu --noconfirm', trace=cls._upgrade_trace)

    @classmethod
    def install(cls, *targets):
        if len(targets) == 0:
            return
        cls._run_cmd(f"yay -S --noconfirm --needed {' '.join(targets)}", trace=cls._install_trace(targets))

    @classmethod
    def install_target(
        cls, target_mgr: dict[str, str], candidate: str, force: bool = False, version: str | None = None, replace: bool = False
    ) -> None:
        cls._reject_version(version)
        cls.install(candidate)

    @classmethod
    def uninstall(cls, *targets) -> Never:
        if len(targets) == 0:
            return
        cls._run_cmd(f"yay -Rns --noconfirm {' '.join(targets)}", trace=cls._uninstall_trace(targets))

    @classmethod
    def uninstall_target(cls, target_mgr: dict[str, str], candidate: str) -> None:
        cls.uninstall(candidate)

    @classmethod
    def list_installed(cls) -> list[str]:
        result = cls._run_cmd('yay -Qq', check=False)
        names = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        if names:
            ut.Display.print_list(names)
        else:
            ut.Display.print_list()
        return names

    @classmethod
    def _query_installed_target(cls, target_mgr: dict[str, str], candidate: str) -> bool | None:
        return cls._run_cmd(f'pacman -Q {candidate}', check=False).returncode == 0

    @classmethod
    def read_installed(cls, scope: Hashable = None) -> set[str] | None:
        """Share pacman's list: yay installs into the same local package database."""
        return DetectionCache.packages(Pacman)

    @classmethod
    def installed_in(cls, packages: set[str], target_mgr: dict[str, str], candidate: str) -> bool:
        return Pacman.installed_in(packages, target_mgr, candidate)

    @classmethod
    def _query_package_version(cls, target_mgr: dict[str, str], package: str) -> str | None:
        return Pacman._query_package_version(target_mgr, package)


class _RpmRepoManager(_PackageManager):

    REQUIRES_ELEVATION: bool = True
    # RPM release: the text after the last '-' (2.47.1-1.fc41).
    REVISION_PATTERN = re.compile(r'-[^-]*$')
    REPO_DIR: Path = Path('/etc/yum.repos.d')
    REPO_FILE_PREFIX: str = 'aplet-'
    LEGACY_REPO_FILE_PREFIX: str = 'applet-'

    @classmethod
    def _list_rpm_gpg_entries(cls) -> list[dict[str, str]]:
        entries: list[dict[str, str]] = []
        query = "rpm -qa 'gpg-pubkey*' --qf '%{NAME}-%{VERSION}-%{RELEASE}\t%{SUMMARY}\n'"
        for line in cls._run_cmd(query).stdout.splitlines():
            if not line.strip():
                continue
            package, summary = (line.split('\t', 1) + [''])[:2]
            entries.append({'package': package.strip(), 'summary': summary.strip()})
        return sorted(entries, key=lambda entry: entry['package'])

    @staticmethod
    def _format_rpm_gpg_entry(entry: dict[str, str]) -> str:
        return f"{entry['package']} {entry['summary']}".rstrip()

    @classmethod
    def _resolve_rpm_gpg_target(cls, target: str | int, entries: list[dict[str, str]]) -> dict[str, str] | None:
        if isinstance(target, int):
            if 1 <= target <= len(entries):
                return entries[target - 1]
        else:
            for entry in entries:
                if entry['package'] == target:
                    return entry
        logger.warning(f"No GPG key match for '{target}'")
        return None

    @classmethod
    def _repo_file_name_from_url(cls, repo: str) -> str:
        parsed = urlparse(repo)
        repo_name = Path(parsed.path).name
        if not parsed.scheme or not repo_name:
            raise ValueError('[!] RPM repo config must be a repository URL')
        if not repo_name.endswith('.repo'):
            repo_name = f"{repo_name}.repo"
        if not repo_name.startswith(cls.REPO_FILE_PREFIX):
            repo_name = f"{cls.REPO_FILE_PREFIX}{repo_name}"
        return repo_name

    @classmethod
    def _repo_target_names(cls, target: str) -> set[str]:
        target_name = Path(target).name
        names = {target, target_name}
        if target_name.startswith(cls.REPO_FILE_PREFIX):
            names.add(f"{cls.LEGACY_REPO_FILE_PREFIX}{target_name.removeprefix(cls.REPO_FILE_PREFIX)}")
        if target_name.startswith(cls.LEGACY_REPO_FILE_PREFIX):
            names.add(f"{cls.REPO_FILE_PREFIX}{target_name.removeprefix(cls.LEGACY_REPO_FILE_PREFIX)}")
        return names

    @classmethod
    def _list_repo_files(cls) -> list[Path]:
        if not cls.REPO_DIR.exists():
            return []
        patterns = {f"{cls.REPO_FILE_PREFIX}*.repo", f"{cls.LEGACY_REPO_FILE_PREFIX}*.repo"}
        return sorted(
            {path for pattern in patterns for path in cls.REPO_DIR.glob(pattern) if path.is_file()},
            key=lambda path: path.name,
        )

    @classmethod
    def _parse_repo_sections(cls, path: Path) -> list[dict[str, str]]:
        sections: list[dict[str, str]] = []
        current_name: str | None = None
        current_lines: list[str] = []
        preamble: list[str] = []

        for line in path.read_text().splitlines(keepends=True):
            match = re.match(r'^\s*\[([^\]]+)\]\s*$', line)
            if match:
                if current_name is not None:
                    sections.append({'name': current_name, 'content': ''.join(current_lines).strip() + '\n'})
                current_name = match.group(1)
                current_lines = preamble + [line]
                preamble = []
            elif current_name is None:
                preamble.append(line)
            else:
                current_lines.append(line)

        if current_name is not None:
            sections.append({'name': current_name, 'content': ''.join(current_lines).strip() + '\n'})
        return sections

    @classmethod
    def _list_repo_entries(cls) -> list[dict[str, object]]:
        return [
            {'path': path, 'file': path.name, 'sections': cls._parse_repo_sections(path)}
            for path in cls._list_repo_files()
        ]

    @staticmethod
    def _format_repo_entry(entry: dict[str, object]) -> str:
        repo_ids = ', '.join(section['name'] for section in entry['sections'])
        return f"{entry['file']}: {repo_ids}" if repo_ids else str(entry['file'])

    @classmethod
    def _write_repo_sections(cls, path: Path, sections: list[dict[str, str]]) -> None:
        content = '\n'.join(section['content'].rstrip('\n') for section in sections)
        if content:
            content += '\n'
        ut.Files.write_text(path, content, create_parents=True)

    @classmethod
    def _resolve_repo_target(cls, target: str | int, entries: list[dict[str, object]]) -> dict[str, object] | None:
        if isinstance(target, int):
            if 1 <= target <= len(entries):
                return {'entry': entries[target - 1], 'section': None}
        else:
            target_names = cls._repo_target_names(target)
            for entry in entries:
                if entry['file'] in target_names:
                    return {'entry': entry, 'section': None}

            matches = []
            for entry in entries:
                for section in entry['sections']:
                    if section['name'] == target:
                        matches.append({'entry': entry, 'section': section})

            if len(matches) == 1:
                return matches[0]
            if len(matches) > 1:
                logger.warning(f"Ambiguous repo match for '{target}'")
                return None

        logger.warning(f"No repo match for '{target}'")
        return None

    @classmethod
    def list_gpg(cls) -> list[str]:
        """List currently installed GPG keys"""
        key_entries = cls._list_rpm_gpg_entries()
        if key_entries:
            ut.Display.print_list([cls._format_rpm_gpg_entry(entry) for entry in key_entries])
        else:
            ut.Display.print_list()
        return [entry['package'] for entry in key_entries]

    @classmethod
    def add_gpg(cls, url: str):
        """Adds a GPG key from the package manager configuration"""
        cls._run_cmd(f'rpm -v --import "{url}"')

    @classmethod
    def remove_gpg(cls, target: str | int):
        """Removes a GPG key from the package manager configuration
        target is str (to look up the gpg, or index obtained from self.list_gpg())
        """
        key_entry = cls._resolve_rpm_gpg_target(target, cls._list_rpm_gpg_entries())
        if key_entry is None:
            return
        cls._run_cmd(f"rpm -e {key_entry['package']}")
        logger.success(f"Removed GPG key '{key_entry['package']}'")

    @classmethod
    def list_repos(cls) -> list[str]:
        """Returns active repos defined in the package manager configuration"""
        repo_entries = cls._list_repo_entries()
        if repo_entries:
            ut.Display.print_list([cls._format_repo_entry(entry) for entry in repo_entries])
        else:
            ut.Display.print_list()
        return [cls._format_repo_entry(entry) for entry in repo_entries]

    @classmethod
    def add_repo(cls, repo: str):
        """Adds a new repo to the package manager configuartion"""
        repo_file = cls.REPO_DIR / cls._repo_file_name_from_url(repo)
        cls._run_cmd(f'install -d "{cls.REPO_DIR}"')
        cls._run_cmd(f'curl -fsSL "{repo}" -o "{repo_file}"')

    @classmethod
    def remove_repo(cls, target: str | int):
        """Removes a repo from the package manager configuration
        target is str (to look up the repo, or index obtained from self.list_repos())
        """
        repo_target = cls._resolve_repo_target(target, cls._list_repo_entries())
        if repo_target is None:
            return

        repo_entry = repo_target['entry']
        section = repo_target['section']
        if section is None:
            ut.Files.remove_path(repo_entry['path'])
            logger.success(f"Removed repo file '{repo_entry['file']}'")
            return

        remaining_sections = [entry for entry in repo_entry['sections'] if entry['name'] != section['name']]
        if remaining_sections:
            cls._write_repo_sections(repo_entry['path'], remaining_sections)
        else:
            ut.Files.remove_path(repo_entry['path'])
        logger.success(f"Removed repo '{section['name']}'")

    @classmethod
    def _derive_repo_target(cls, target_mgr: dict[str, str]) -> str | None:
        repo = target_mgr.get('repo')
        if not repo:
            return None
        return cls._repo_file_name_from_url(repo)

    @classmethod
    def _query_installed_target(cls, target_mgr: dict[str, str], candidate: str) -> bool | None:
        return cls._run_read_cmd(f'rpm -q {candidate}', check=False).returncode == 0

    @classmethod
    def _query_package_version(cls, target_mgr: dict[str, str], package: str) -> str | None:
        """Ask ``rpm -q --qf '%{VERSION}-%{RELEASE}' PACKAGE`` for the installed version."""
        result = cls._run_read_cmd(f"rpm -q --qf '%{{VERSION}}-%{{RELEASE}}\\n' {ut.Shell.quote(package)}", check=False)
        lines = (result.stdout or '').split()
        return lines[-1] if result.returncode == 0 and lines else None

    @classmethod
    def read_installed(cls, scope: Hashable = None) -> dict[str, str | None]:
        """Return the installed package names (``rpm -q NAME`` matches names, not provides) with their versions."""
        result = cls._run_read_cmd("rpm -qa --qf '%{NAME}\\t%{VERSION}-%{RELEASE}\\n'", check=False)
        if result.returncode != 0:
            raise RuntimeError(f"rpm -qa exited with {result.returncode}")
        return cls.parse_query_all(result.stdout)

    @staticmethod
    def parse_query_all(output: str) -> dict[str, str | None]:
        """Return ``NAME`` to ``VERSION-RELEASE`` from ``rpm -qa --qf '%{NAME}\\t%{VERSION}-%{RELEASE}\\n'`` output.

        A package installed in several versions (such as ``kernel``) keeps
        the last one listed.
        """
        names: dict[str, str | None] = {}
        for line in (output or '').splitlines():
            name, _, version = line.strip().partition('\t')
            if name:
                names[name] = version.strip() or None
        return names

    @classmethod
    def installed_in(cls, packages: set[str], target_mgr: dict[str, str], candidate: str) -> bool:
        return cls._all_installed(packages, candidate)


class Yum(_RpmRepoManager):
        
    TARGET_PLARFORMS: list[str] = ['CentOS']
    NAME: str = 'yum'
    SUPPORTS_VERSION = True

    @classmethod
    def versioned_target(cls, candidate: str, version: str) -> str:
        """Return ``PKG-VERSION``, yum's exact-version syntax."""
        return ut.Shell.quote(f"{cls._single_package(candidate)}-{version}")

    def update():
        """Refresh yum's repository metadata (``yum makecache``); installed packages keep their versions."""
        Yum._run_cmd("yum makecache", trace=Yum._update_trace)

    def upgrade():
        """Upgrade every installed package (``yum update -y``)."""
        Yum._run_cmd("yum update -y", trace=Yum._upgrade_trace)
    
    def install(*targets):
        """Runs the package manager install command to install target app"""
        Yum._run_cmd(f"yum install -y {' '.join(targets)}", trace=Yum._install_trace(targets))
    
    def uninstall(*targets) -> Never:
        """Runs the package manager command to uninstall target app(s)"""
        Yum._run_cmd(f"yum remove -y {' '.join(targets)}", trace=Yum._uninstall_trace(targets))


class Dnf(_RpmRepoManager):
        
    TARGET_PLARFORMS: list[str] = ['Fedora']
    NAME: str = 'dnf'
    SUPPORTS_VERSION = True

    @classmethod
    def versioned_target(cls, candidate: str, version: str) -> str:
        """Return ``PKG-VERSION``, dnf's exact-version syntax."""
        return ut.Shell.quote(f"{cls._single_package(candidate)}-{version}")

    def update():
        """Refresh dnf's repository metadata (``dnf makecache``); installed packages keep their versions."""
        Dnf._run_cmd("dnf makecache", trace=Dnf._update_trace)

    def upgrade():
        """Refresh the metadata and upgrade every installed package (``dnf upgrade --refresh -y``)."""
        Dnf._run_cmd("dnf upgrade --refresh -y", trace=Dnf._upgrade_trace)
    
    def install(*targets):
        """Runs the package manager install command to install target app"""
        Dnf._run_cmd(f"dnf install -y {' '.join(targets)}", trace=Dnf._install_trace(targets))
    
    def uninstall(*targets) -> None:
        """Runs the package manager command to uninstall target app(s)"""
        Dnf._run_cmd(f"dnf remove -y {' '.join(targets)}", trace=Dnf._uninstall_trace(targets))


class Zypper(_RpmRepoManager):
        
    TARGET_PLARFORMS: list[str] = ['openSUSE']
    NAME: str = 'zypper'
    REPO_DIR: Path = Path('/etc/zypp/repos.d')
    SUPPORTS_VERSION = True
    SWITCH_IN_PLACE = True

    @classmethod
    def versioned_target(cls, candidate: str, version: str) -> str:
        """Return ``PKG=VERSION``, zypper's exact-version syntax."""
        return ut.Shell.quote(f"{cls._single_package(candidate)}={version}")

    @classmethod
    def install_replacing(cls, *targets) -> None:
        """Install ``targets`` allowing older versions (``zypper install --oldpackage``)."""
        cls._run_cmd(
            f"zypper --non-interactive install --oldpackage {' '.join(targets)}", trace=cls._install_trace(targets)
        )

    def update():
        """Refresh zypper's repositories (``zypper refresh``); installed packages keep their versions."""
        Zypper._run_cmd('zypper --non-interactive refresh', trace=Zypper._update_trace)

    def upgrade():
        """Upgrade every installed package (``zypper update``)."""
        Zypper._run_cmd('zypper --non-interactive update', trace=Zypper._upgrade_trace)
    
    def install(*targets):
        """Runs the package manager install command to install target app"""
        Zypper._run_cmd(f"zypper --non-interactive install {' '.join(targets)}", trace=Zypper._install_trace(targets))
    
    def uninstall(*targets) -> None:
        """Runs the package manager command to uninstall target app(s)"""
        Zypper._run_cmd(f"zypper --non-interactive remove {' '.join(targets)}", trace=Zypper._uninstall_trace(targets))


@dataclass(frozen=True)
class ApkStatus:
    """Whether the apk on this host is usable by Aplet.

    Attributes:
        path: Resolved ``apk`` executable, or ``None`` when it is not on ``PATH``.
        version: Version reported by ``apk --version``, when known.
        reason: Why the manager is unavailable, or ``None`` when it is usable.
    """

    path: str | None
    version: str | None = None
    reason: str | None = None


class Apk(_PackageManager):
    """Install system packages through apk, the package manager of Alpine Linux and its derivatives.

    An inventory entry names one or more whitespace-separated apk packages as
    ``candidate``, or names a package provides, such as ``cmd:rg``. Every
    command passes ``--no-interactive`` (apk asks nothing, even with
    ``/etc/apk/interactive``) and ``--no-progress`` (no progress bars in the
    install display), before the applet, as apk-tools 3 expects:

    - install: ``apk --no-interactive --no-progress add PKG...``; already
      installed packages succeed, and only the requested packages and the
      dependencies apk needs for them change.
    - uninstall: ``apk --no-interactive --no-progress del PKG...``, which also
      removes the dependencies no other package needs.
    - :meth:`update`: ``apk update`` refreshes the package indexes.
    - :meth:`upgrade`: ``apk --no-interactive --no-progress upgrade [PKG...]``.

    Installs run no separate refresh: apk refreshes a missing or expired index
    by itself. Commands that change the system run through the elevation
    tool (``sudo`` or ``doas``, see :mod:`aplet.elevation`) when Aplet does
    not run as root. apk installs only ``latest``: ``apk add
    PKG=VERSION`` would pin the package in the world file for good.

    The manager is usable only where apk manages the system (an apk world
    file at :attr:`WORLD_FILE`) and apk reports apk-tools :attr:`MIN_VERSION`
    or later; an ``apk`` elsewhere (Arch and openSUSE package ``apk-tools``
    to build Alpine images) or an apk-tools 2 is found but unusable, with the
    reason (:meth:`status`). Entries declaring ``repo`` or ``gpg`` are
    invalid: adding or removing apk repositories and signing keys is not
    supported yet, while :meth:`list_repos` and :meth:`list_gpg` read the
    configured ones.
    """

    TARGET_PLARFORMS: list[str] = ['Alpine']
    NAME: str = 'apk'
    REQUIRES_ELEVATION: bool = True
    UPDATE_BEFORE_INSTALL = 'never'
    SUPPORTS_VERSION = False
    SWITCH_IN_PLACE = False
    # Package release: '-rN' (2.47.1-r0).
    REVISION_PATTERN = re.compile(r'-r\d+$')
    MIN_VERSION = (3, 0)
    OPTIONS = '--no-interactive --no-progress'
    WORLD_FILE: Path = Path('/etc/apk/world')
    REPOSITORIES_FILE: Path = Path('/etc/apk/repositories')
    REPOSITORIES_DIR: Path = Path('/etc/apk/repositories.d')
    KEYS_DIR: Path = Path('/etc/apk/keys')
    QUERY_ARGS = ('apk', 'query', '--installed', '--fields', 'name,version,provides', '--format', 'json', '*')
    _status: ApkStatus | None = None

    @classmethod
    def validate_entry(cls, entry: dict) -> None:
        """Check an ``apk`` inventory entry.

        Raises:
            ValueError: The entry declares ``repo`` or ``gpg``.
        """
        declared = [key for key in ('repo', 'gpg') if key in entry]
        if declared:
            fields = ', '.join(f"'{key}'" for key in declared)
            raise ValueError(f"[-] {fields}: apk repositories and signing keys are not supported yet")

    # Usability

    @classmethod
    def status(cls) -> ApkStatus:
        """Return, once per process, whether apk is on ``PATH``, manages this system, and is apk-tools 3 or later."""
        if cls._status is not None:
            return cls._status
        path = shutil.which(cls.NAME)
        if path is None:
            cls._status = ApkStatus(path=None, reason='apk is not installed')
            return cls._status
        if not cls.WORLD_FILE.is_file():
            cls._status = ApkStatus(path=path, reason=f"apk does not manage this system (no {cls.WORLD_FILE.as_posix()})")
            return cls._status
        version = cls._query_version()
        required = '.'.join(map(str, cls.MIN_VERSION))
        if version is None:
            reason = f"apk does not report its version; apk-tools {required} or later is required"
        elif cls._version_tuple(version) < cls.MIN_VERSION:
            reason = f"apk-tools {version} is too old; apk-tools {required} or later is required"
        else:
            reason = None
        cls._status = ApkStatus(path=path, version=version, reason=reason)
        return cls._status

    @classmethod
    def _query_version(cls) -> str | None:
        """Run ``apk --version`` and return the version it reports, or ``None`` when unreadable."""
        try:
            result = cls._run_read_cmd(
                f"{cls.NAME} --version", check=False, timeout=cls.VERSION_TIMEOUT, stdin=subprocess.DEVNULL
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.debug(f"Unable to query apk version: {exc}")
            return None
        if result.returncode != 0:
            return None
        return cls.parse_version(f"{result.stdout or ''}\n{result.stderr or ''}")

    @staticmethod
    def _version_tuple(version: str) -> tuple[int, ...]:
        numbers = re.findall(r'\d+', version.split('-', 1)[0])
        return tuple(int(number) for number in numbers[:3]) if numbers else (0,)

    @classmethod
    def available_on_host(cls) -> bool:
        return cls.status().reason is None

    @classmethod
    def unavailable_reason(cls) -> str | None:
        """Return why the manager cannot be used, or ``None`` when it can."""
        return cls.status().reason

    @classmethod
    def version(cls) -> str | None:
        """Return the apk-tools version (``3.0.8-r0``), also for an apk found but unusable."""
        return cls.status().version

    @classmethod
    def refresh(cls) -> None:
        """Forget the cached status, so apk is looked up and queried again."""
        cls._status = None

    # Repositories and keys (read-only)

    @classmethod
    def list_repos(cls) -> list[str]:
        """Return the repository lines of :attr:`REPOSITORIES_FILE` and ``REPOSITORIES_DIR/*.list``.

        Comments and blank lines are skipped.
        """
        files = [cls.REPOSITORIES_FILE]
        if cls.REPOSITORIES_DIR.is_dir():
            files += sorted(path for path in cls.REPOSITORIES_DIR.glob('*.list') if path.is_file())
        repos: list[str] = []
        for path in files:
            try:
                text = path.read_text(encoding='utf-8')
            except OSError:
                continue
            repos += [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith('#')]
        ut.Display.print_list(*([repos] if repos else []))
        return repos

    @classmethod
    def list_gpg(cls) -> list[str]:
        """Return the names of the signing key files in :attr:`KEYS_DIR`."""
        keys = sorted(path.name for path in cls.KEYS_DIR.glob('*') if path.is_file()) if cls.KEYS_DIR.is_dir() else []
        ut.Display.print_list(*([keys] if keys else []))
        return keys

    # Operations

    @classmethod
    def update(cls) -> None:
        """Refresh apk's package indexes (``apk update``); installed packages keep their versions."""
        cls._run_cmd(f"{cls.NAME} update", trace=cls._update_trace)

    @classmethod
    def upgrade(cls, *targets) -> None:
        """Upgrade every installed package, or only ``targets`` (``apk upgrade [PKG...]``)."""
        cmd = f"{cls.NAME} {cls.OPTIONS} upgrade"
        if targets:
            cmd += f" {' '.join(targets)}"
        cls._run_cmd(cmd, trace=cls._upgrade_trace)

    @classmethod
    def install(cls, *targets) -> None:
        """Add ``targets`` to the system without prompts (``apk add``)."""
        cls._run_cmd(f"{cls.NAME} {cls.OPTIONS} add {' '.join(targets)}", trace=cls._install_trace(targets))

    @classmethod
    def uninstall(cls, *targets) -> None:
        """Remove ``targets`` and the dependencies no other package needs (``apk del``)."""
        cls._run_cmd(f"{cls.NAME} {cls.OPTIONS} del {' '.join(targets)}", trace=cls._uninstall_trace(targets))

    # Installed-state detection

    @classmethod
    def _query_installed_target(cls, target_mgr: dict[str, str], candidate: str) -> bool | None:
        """Ask ``apk info -e`` whether every package of ``candidate`` is installed (exit status 0)."""
        return cls._run_read_cmd(f"{cls.NAME} info -e {candidate}", check=False).returncode == 0

    @classmethod
    def read_installed(cls, scope: Hashable = None) -> dict[str, str | None]:
        """Return the installed package names plus the names they provide (``apk query``), with versions."""
        result = cls._run_read_args(list(cls.QUERY_ARGS), check=False)
        if result.returncode != 0:
            raise RuntimeError(f"apk query exited with {result.returncode}")
        return cls.parse_query_json(result.stdout)

    @staticmethod
    def parse_query_json(output: str) -> dict[str, str | None]:
        """Return the ``name`` and ``provides`` names in ``apk query --format json`` output, with versions.

        Provided names lose their version constraint (``cmd:apk=3.0.8-r0``
        becomes ``cmd:apk``), split at the first of ``=<>~``. A package name
        maps to its ``version``; a provided name maps to the version of the
        package that provides it, unless a package has that name.

        Raises:
            ValueError: The output is not a JSON list of packages, or lists none.
        """
        try:
            document = json.loads(output or '')
        except json.JSONDecodeError as exc:
            raise ValueError(f"apk query printed no JSON: {exc}") from exc
        if not isinstance(document, list) or not all(isinstance(item, dict) for item in document):
            raise ValueError('apk query printed no list of packages')
        packages: dict[str, str | None] = {}
        provided_names: dict[str, str | None] = {}
        for item in document:
            name = item.get('name')
            version = item.get('version')
            version = version if isinstance(version, str) and version else None
            if isinstance(name, str) and name:
                packages[name] = version
            for provided in item.get('provides') or []:
                if isinstance(provided, str):
                    bare = re.split(r'[=<>~]', provided, maxsplit=1)[0]
                    if bare:
                        provided_names.setdefault(bare, version)
        if not packages and not provided_names:
            raise ValueError('apk query listed no package')
        return {**provided_names, **packages}

    @classmethod
    def installed_in(cls, packages: set[str], target_mgr: dict[str, str], candidate: str) -> bool:
        return cls._all_installed(packages, candidate)


class Brew(_PackageManager):

    TARGET_PLARFORMS: list[str] = ['macOS', 'Linux']
    NAME: str = 'brew'
    # Homebrew revision: '_N' (2.47.1_1).
    REVISION_PATTERN = re.compile(r'_\d+$')

    def _list_taps() -> list[str]:
        return sorted(line.strip() for line in Brew._run_cmd('brew tap').stdout.splitlines() if line.strip())

    def _resolve_tap_target(target: str | int, taps: list[str]) -> str | None:
        if isinstance(target, int):
            if 1 <= target <= len(taps):
                return taps[target - 1]
        else:
            for tap in taps:
                if tap == target:
                    return tap
        logger.warning(f"No repo match for '{target}'")
        return None

    def list_gpg() -> list[str]:
        """List currently installed GPG keys"""
        ut.Display.print_list()
        return []

    def add_gpg(url: str):
        """Adds a GPG key from the package manager configuration"""
        return

    def remove_gpg(target: str | int):
        """Removes a GPG key from the package manager configuration
        target is str (to look up the gpg, or index obtained from self.list_gpg())
        """
        return

    def list_repos() -> list[str]:
        """Returns active repos defined in the package manager configuration"""
        taps = Brew._list_taps()
        if taps:
            ut.Display.print_list(taps)
        else:
            ut.Display.print_list()
        return taps

    def add_repo(repo: str):
        """Adds a new repo to the package manager configuartion"""
        if not repo:
            return
        Brew._run_cmd(f'brew tap "{repo}"')

    def remove_repo(target: str | int):
        """Removes a repo from the package manager configuration
        target is str (to look up the repo, or index obtained from self.list_repos())
        """
        tap = Brew._resolve_tap_target(target, Brew._list_taps())
        if tap is None:
            return
        Brew._run_cmd(f'brew untap "{tap}"')
        logger.success(f"Removed repo '{tap}'")

    def _derive_repo_target(target_mgr: dict[str, str]) -> str | None:
        return target_mgr.get('repo')

    def update():
        """Fetch the newest Homebrew and its formula and cask lists (``brew update``); installed formulae and casks keep their versions."""
        Brew._run_cmd('brew update', trace=Brew._update_trace)

    def install(*targets):
        """Runs the package manager command to install target app(s)"""
        Brew._run_cmd(f"brew install {' '.join(targets)}", trace=Brew._install_trace(targets))

    def uninstall(*targets) -> Never:
        """Runs the package manager command to uninstall target app(s)"""
        Brew._run_cmd(f"brew uninstall {' '.join(targets)}", trace=Brew._uninstall_trace(targets))

    @classmethod
    def _query_installed_target(cls, target_mgr: dict[str, str], candidate: str) -> bool | None:
        tokens = shlex.split(candidate)
        if tokens and tokens[0] == '--cask' and len(tokens) > 1:
            return cls._run_cmd(f'brew list --cask {tokens[1]}', check=False).returncode == 0
        target = tokens[-1] if tokens else candidate
        return cls._run_cmd(f'brew list --formula {target}', check=False).returncode == 0

    @classmethod
    def read_installed(cls, scope: Hashable = None) -> dict[str, dict[str, str | None]]:
        """Return the names ``brew list`` accepts for installed formulae and casks, with their installed versions."""
        result = cls._run_read_cmd('brew info --json=v2 --installed', check=False)
        if result.returncode != 0:
            raise RuntimeError(f"brew info exited with {result.returncode}")
        return cls.parse_info_json(result.stdout)

    @staticmethod
    def parse_info_json(output: str) -> dict[str, dict[str, str | None]]:
        """Return ``{'formula': {name: version}, 'cask': {name: version}}`` from ``brew info --json=v2 --installed``.

        Formula names include full (tap-qualified) names, aliases and old
        names; cask names include full tokens and old tokens. A formula's
        version is its linked keg, otherwise the last installed version; a
        cask's is its ``installed`` version. ``None`` when brew tells none.

        Raises:
            ValueError: The output is not the expected JSON document.
        """
        data = json.loads(output or '')
        if not isinstance(data, dict):
            raise ValueError('brew info returned no JSON object')
        formulae: dict[str, str | None] = {}
        for formula in data.get('formulae') or []:
            kegs = [item.get('version') for item in formula.get('installed') or [] if isinstance(item, dict)]
            version = formula.get('linked_keg') or next((keg for keg in reversed(kegs) if keg), None)
            version = str(version) if version else None
            names = [*filter(None, (formula.get('name'), formula.get('full_name'), formula.get('oldname')))]
            names += [*(formula.get('aliases') or []), *(formula.get('oldnames') or [])]
            formulae.update((name, version) for name in names)
        casks: dict[str, str | None] = {}
        for cask in data.get('casks') or []:
            version = cask.get('installed')
            version = str(version) if version else None
            names = [*filter(None, (cask.get('token'), cask.get('full_token'))), *(cask.get('old_tokens') or [])]
            casks.update((name, version) for name in names)
        return {'formula': formulae, 'cask': casks}

    @classmethod
    def installed_in(cls, packages: dict[str, dict[str, str | None]], target_mgr: dict[str, str], candidate: str) -> bool:
        kind, target = cls._kind_and_name(candidate)
        return target in packages[kind]

    @staticmethod
    def _kind_and_name(candidate: str) -> tuple[str, str]:
        """Return ``('cask', TOKEN)`` for ``--cask TOKEN``, otherwise ``('formula', NAME)`` with the last token."""
        tokens = shlex.split(candidate)
        if tokens and tokens[0] == '--cask' and len(tokens) > 1:
            return 'cask', tokens[1]
        return 'formula', tokens[-1] if tokens else candidate

    @classmethod
    def version_packages(cls, target_mgr: dict[str, str], candidate: str) -> list[str]:
        """Return the formula or cask ``candidate`` names: one package."""
        return [cls._kind_and_name(candidate)[1]]

    @classmethod
    def installed_versions_in(cls, packages: dict[str, dict[str, str | None]], target_mgr: dict[str, str], candidate: str) -> list[InstalledVersion]:
        kind, name = cls._kind_and_name(candidate)
        if name not in packages[kind]:
            return []
        return [InstalledVersion(cls.NAME, name, packages[kind][name])]


class _WindowsPackageManager(_PackageManager):

    TARGET_PLARFORMS: list[str] = ['Windows']

    def list_gpg() -> list[str]:
        """List currently installed GPG keys"""
        ut.Display.print_list()
        return []

    def add_gpg(url: str):
        """Adds a GPG key from the package manager configuration"""
        return

    def remove_gpg(target: str | int):
        """Removes a GPG key from the package manager configuration
        target is str (to look up the gpg, or index obtained from self.list_gpg())
        """
        return

    def _resolve_named_target(target: str | int, entries: list[dict[str, str]], label: str) -> dict[str, str] | None:
        if isinstance(target, int):
            if 1 <= target <= len(entries):
                return entries[target - 1]
        else:
            for entry in entries:
                if entry['name'] == target:
                    return entry
        logger.warning(f"No {label} match for '{target}'")
        return None


class Choco(_WindowsPackageManager):

    NAME: str = 'choco'
    SUPPORTS_VERSION = True
    SWITCH_IN_PLACE = True

    @classmethod
    def versioned_target(cls, candidate: str, version: str) -> str:
        """Return ``PKG --version VERSION``, Chocolatey's exact-version syntax."""
        return f"{ut.Shell.quote(cls._single_package(candidate))} --version {ut.Shell.quote(version)}"

    @classmethod
    def install_replacing(cls, *targets) -> None:
        """Move installed packages to the given versions, downgrades included (``choco upgrade --allow-downgrade``).

        ``choco install`` refuses a package that is already installed.
        """
        Choco._run_cmd(f"choco upgrade -y {' '.join(targets)} --allow-downgrade", trace=Choco._install_trace(targets))

    def _list_sources() -> list[dict[str, str]]:
        entries: list[dict[str, str]] = []
        for line in Choco._run_cmd('choco source list --limit-output').stdout.splitlines():
            if not line.strip():
                continue
            parts = line.split('|')
            name = parts[0].strip()
            source = parts[1].strip() if len(parts) > 1 else ''
            entries.append({'name': name, 'source': source})
        return sorted(entries, key=lambda entry: entry['name'])

    def list_repos() -> list[str]:
        """Returns active repos defined in the package manager configuration"""
        sources = Choco._list_sources()
        labels = [f"{entry['name']}: {entry['source']}" if entry['source'] else entry['name'] for entry in sources]
        if labels:
            ut.Display.print_list(labels)
        else:
            ut.Display.print_list()
        return labels

    def add_repo(repo: str):
        """Adds a new repo to the package manager configuartion"""
        if not repo:
            return
        source_name = Path(urlparse(repo).path.rstrip('/')).name or urlparse(repo).netloc.split('.')[0]
        if any(entry['name'] == source_name for entry in Choco._list_sources()):
            return
        Choco._run_cmd(f'choco source add -n="{source_name}" -s="{repo}"')

    def remove_repo(target: str | int):
        """Removes a repo from the package manager configuration
        target is str (to look up the repo, or index obtained from self.list_repos())
        """
        source = Choco._resolve_named_target(target, Choco._list_sources(), 'repo')
        if source is None:
            return
        Choco._run_cmd(f"choco source remove -n=\"{source['name']}\"")
        logger.success(f"Removed repo '{source['name']}'")

    def _derive_repo_target(target_mgr: dict[str, str]) -> str | None:
        return target_mgr.get('source_name')

    @classmethod
    def prepare(cls, target_mgr: dict[str, str]) -> None:
        """Add the declared Chocolatey source when missing; choco reads sources online, so nothing is refreshed."""
        source_name = target_mgr.get('source_name')
        source_url = target_mgr.get('source_url')
        if source_name and source_url and not any(entry['name'] == source_name for entry in cls._list_sources()):
            cls._run_cmd(f'choco source add -n="{source_name}" -s="{source_url}"')

    @classmethod
    def cleanup(cls, target_mgr: dict[str, str], remove_repo: bool = False) -> None:
        if not remove_repo:
            return
        source_name = target_mgr.get('source_name')
        if not source_name:
            logger.error("Unable to derive repo target")
            return
        cls.remove_repo(source_name)

    def install(*targets):
        """Runs the package manager command to install target app(s)"""
        Choco._run_cmd(f"choco install -y {' '.join(targets)}", trace=Choco._install_trace(targets))

    def uninstall(*targets) -> Never:
        """Runs the package manager command to uninstall target app(s)"""
        Choco._run_cmd(f"choco uninstall -y {' '.join(targets)}", trace=Choco._uninstall_trace(targets))

    @classmethod
    def _query_installed_target(cls, target_mgr: dict[str, str], candidate: str) -> bool | None:
        result = cls._run_cmd(f'choco list --local-only --exact "{candidate}" --limit-output', check=False)
        if result.returncode != 0:
            return False
        return any(line.split('|', 1)[0].strip().lower() == candidate.lower() for line in result.stdout.splitlines() if line.strip())

    @classmethod
    def read_installed(cls, scope: Hashable = None) -> dict[str, str | None]:
        """Return the lower-case names of the installed packages with their versions."""
        result = cls._run_read_cmd('choco list --local-only --limit-output', check=False)
        if result.returncode != 0:
            raise RuntimeError(f"choco list exited with {result.returncode}")
        return cls.parse_limit_output(result.stdout)

    @staticmethod
    def parse_limit_output(output: str) -> dict[str, str | None]:
        """Return the lower-case package names of ``choco list --limit-output`` (``name|version`` lines) with their versions."""
        packages: dict[str, str | None] = {}
        for line in (output or '').splitlines():
            name, separator, version = line.partition('|')
            if separator and name.strip():
                packages[name.strip().lower()] = version.strip() or None
        return packages

    @classmethod
    def installed_in(cls, packages: dict[str, str | None], target_mgr: dict[str, str], candidate: str) -> bool:
        return candidate.lower() in packages

    @classmethod
    def version_packages(cls, target_mgr: dict[str, str], candidate: str) -> list[str]:
        return [candidate]

    @classmethod
    def package_version(cls, packages: object, target_mgr: dict[str, str], package: str) -> str | None:
        return super().package_version(packages, target_mgr, package.lower())


class Scoop(_WindowsPackageManager):

    NAME: str = 'scoop'

    def _list_buckets() -> list[dict[str, str]]:
        entries: list[dict[str, str]] = []
        for line in Scoop._run_cmd('scoop bucket list').stdout.splitlines():
            stripped = line.strip()
            if not stripped or stripped.lower().startswith('name') or set(stripped) <= {'-', ' '}:
                continue
            parts = stripped.split()
            name = parts[0]
            source = ' '.join(parts[1:])
            entries.append({'name': name, 'source': source})
        return sorted(entries, key=lambda entry: entry['name'])

    def list_repos() -> list[str]:
        """Returns active repos defined in the package manager configuration"""
        buckets = Scoop._list_buckets()
        labels = [f"{entry['name']}: {entry['source']}" if entry['source'] else entry['name'] for entry in buckets]
        if labels:
            ut.Display.print_list(labels)
        else:
            ut.Display.print_list()
        return labels

    def add_repo(repo: str):
        """Adds a new repo to the package manager configuartion"""
        if not repo:
            return
        if any(entry['name'] == repo for entry in Scoop._list_buckets()):
            return
        Scoop._run_cmd(f'scoop bucket add "{repo}"')

    def remove_repo(target: str | int):
        """Removes a repo from the package manager configuration
        target is str (to look up the repo, or index obtained from self.list_repos())
        """
        bucket = Scoop._resolve_named_target(target, Scoop._list_buckets(), 'repo')
        if bucket is None:
            return
        Scoop._run_cmd(f"scoop bucket rm \"{bucket['name']}\"")
        logger.success(f"Removed repo '{bucket['name']}'")

    def _derive_repo_target(target_mgr: dict[str, str]) -> str | None:
        return target_mgr.get('bucket_name')

    @classmethod
    def prepare(cls, target_mgr: dict[str, str]) -> None:
        """Add the declared bucket when missing; ``scoop install`` refreshes scoop itself when it is stale."""
        bucket_name = target_mgr.get('bucket_name')
        bucket_url = target_mgr.get('bucket_url')
        if bucket_name and any(entry['name'] == bucket_name for entry in cls._list_buckets()):
            pass
        elif bucket_name and bucket_url:
            cls._run_cmd(f'scoop bucket add "{bucket_name}" "{bucket_url}"')
        elif bucket_name:
            cls._run_cmd(f'scoop bucket add "{bucket_name}"')

    @classmethod
    def cleanup(cls, target_mgr: dict[str, str], remove_repo: bool = False) -> None:
        if not remove_repo:
            return
        bucket_name = target_mgr.get('bucket_name')
        if not bucket_name:
            logger.error("Unable to derive repo target")
            return
        cls.remove_repo(bucket_name)

    def update():
        """Fetch the newest scoop and its buckets (``scoop update``); installed apps keep their versions."""
        Scoop._run_cmd('scoop update', trace=Scoop._update_trace)

    def install(*targets):
        """Runs the package manager command to install target app(s)"""
        Scoop._run_cmd(f"scoop install {' '.join(targets)}", trace=Scoop._install_trace(targets))

    def uninstall(*targets) -> Never:
        """Runs the package manager command to uninstall target app(s)"""
        Scoop._run_cmd(f"scoop uninstall {' '.join(targets)}", trace=Scoop._uninstall_trace(targets))

    @classmethod
    def _query_installed_target(cls, target_mgr: dict[str, str], candidate: str) -> bool | None:
        return cls._run_cmd(f'scoop list {candidate}', check=False).returncode == 0

    @classmethod
    def read_installed(cls, scope: Hashable = None) -> dict[tuple[str, str], str | None]:
        """Return ``(name, bucket)`` pairs, lower-case, of the installed apps, with their versions."""
        result = cls._run_read_cmd('scoop export', check=False)
        if result.returncode != 0:
            raise RuntimeError(f"scoop export exited with {result.returncode}")
        return cls.parse_export(result.stdout)

    @staticmethod
    def parse_export(output: str) -> dict[tuple[str, str], str | None]:
        """Return ``(name, bucket)`` pairs from ``scoop export`` JSON (``apps`` entries with ``Name`` and ``Source``), with their ``Version``.

        Raises:
            ValueError: The output is not the JSON document of current Scoop versions.
        """
        data = json.loads(output or '')
        apps = data.get('apps') if isinstance(data, dict) else None
        if not isinstance(apps, list):
            raise ValueError("scoop export returned no 'apps' list")
        return {
            (str(app.get('Name') or '').lower(), str(app.get('Source') or '').lower()): (str(app['Version']) if app.get('Version') else None)
            for app in apps
            if isinstance(app, dict) and app.get('Name')
        }

    @classmethod
    def installed_in(cls, packages: dict[tuple[str, str], str | None], target_mgr: dict[str, str], candidate: str) -> bool:
        return cls._matching_app(packages, candidate) is not None

    @staticmethod
    def _matching_app(packages: dict[tuple[str, str], str | None], candidate: str) -> tuple[str, str] | None:
        """Return the ``(name, bucket)`` key of ``packages`` that ``candidate`` (``[BUCKET/]NAME``) names, or ``None``."""
        bucket, _, name = candidate.lower().rpartition('/')
        return next((key for key in packages if key[0] == name and (not bucket or key[1] == bucket)), None)

    @classmethod
    def installed_versions_in(cls, packages: dict[tuple[str, str], str | None], target_mgr: dict[str, str], candidate: str) -> list[InstalledVersion]:
        key = cls._matching_app(packages, candidate)
        if key is None:
            return []
        return [InstalledVersion(cls.NAME, candidate, packages[key])]


class WingetError(subprocess.CalledProcessError):
    """A winget command that ended with a failure exit code.

    Behaves like :class:`subprocess.CalledProcessError`, so the inventory's
    install and uninstall reporting applies, and adds the HRESULT in hex plus
    a readable reason (and, for a refused elevation, what to do about it).
    """

    def __init__(self, returncode: int, cmd: str, reason: str, output: str | None = None, stderr: str | None = None):
        super().__init__(returncode, cmd, output=output, stderr=stderr)
        self.reason = reason

    def __str__(self) -> str:
        return f"winget failed with 0x{self.returncode:08X}: {self.reason}"


class Winget(_WindowsPackageManager):
    """Install Windows apps through WinGet, the package manager that ships with Windows 10 and 11.

    An inventory entry names the exact WinGet package ID as ``candidate``
    (for example ``Git.Git``) with optional ``source`` (``winget`` when
    absent) and ``scope`` (``user`` or ``machine``). The app-level candidate is
    never used. A requested version reaches WinGet as ``--version`` (see
    ``managers.winget.versions`` in the inventory). Every call matches the ID
    exactly, runs silently without prompts, and accepts the package and source
    agreements.

    WinGet reports outcomes as HRESULT exit codes. Installs, uninstalls and
    source commands run through PowerShell, which reduces a native exit code to
    ``1``, so each ends with ``exit $LASTEXITCODE``; install-state queries run
    ``winget.exe`` directly. The code is masked to unsigned 32 bits and mapped
    to an outcome:

    - ``0``, :attr:`PACKAGE_ALREADY_INSTALLED`, and :attr:`UPDATE_NOT_APPLICABLE`
      mean the package is installed (install and upgrade succeed).
    - :attr:`REBOOT_REQUIRED_TO_FINISH` succeeds with a warning that Windows
      must restart.
    - :attr:`NO_APPLICATIONS_FOUND` from ``winget list`` means not installed.
    - Anything else raises :class:`WingetError`; :attr:`ERROR_CANCELLED` (the
      elevation prompt was declined or could not be shown) carries a hint.

    Listings ask about all their package IDs in one query through the WinGet
    PowerShell module when it is installed (:meth:`prefetch_installed`); WinGet
    queries never run concurrently, since concurrent ones return wrong answers.

    Installs run no separate source refresh: WinGet refreshes its own source
    cache. :meth:`update` refreshes it on request and :meth:`upgrade` installs
    newer versions. WinGet sources are not managed: the repo methods are
    no-ops.
    """

    NAME: str = 'winget'
    UPDATE_BEFORE_INSTALL = 'never'
    SUPPORTS_VERSION = True
    SWITCH_IN_PLACE = True
    ENTRY_KEYS = frozenset({'candidate', 'source', 'scope'})
    SCOPES = frozenset({'user', 'machine'})
    DEFAULT_SOURCE = 'winget'
    NON_INTERACTIVE = '--silent --disable-interactivity --accept-package-agreements --accept-source-agreements'

    NO_APPLICATIONS_FOUND = 0x8A150014
    UPDATE_NOT_APPLICABLE = 0x8A15002B
    PACKAGE_ALREADY_INSTALLED = 0x8A150061
    REBOOT_REQUIRED_TO_FINISH = 0x8A150109
    ERROR_CANCELLED = 0x800704C7
    INSTALLED_CODES = frozenset({0, PACKAGE_ALREADY_INSTALLED, UPDATE_NOT_APPLICABLE})
    REASONS = {
        NO_APPLICATIONS_FOUND: 'no package found with this ID',
        ERROR_CANCELLED: (
            'the installer needed administrator rights and the elevation prompt was declined or could not be shown; '
            "run Aplet from an elevated terminal, or set 'scope: user' when the package supports it"
        ),
    }

    # Entry validation

    @classmethod
    def validate_entry(cls, entry: dict) -> None:
        """Check a ``winget`` inventory entry.

        Raises:
            TypeError: ``source`` is not a string.
            ValueError: ``candidate`` is missing or empty, ``scope`` is not
                ``user`` or ``machine``, the entry uses the removed
                ``version`` key, or it has unknown keys.
        """
        if 'version' in entry:
            raise ValueError(
                "[-] 'version' is no longer supported: declare app 'versions' and 'default_version', "
                "and map them with 'managers.winget.versions' when WinGet needs another value"
            )
        unknown = sorted(set(entry) - cls.ENTRY_KEYS)
        if unknown:
            raise ValueError(f"[-] Unknown key(s): {', '.join(unknown)}; allowed: {', '.join(sorted(cls.ENTRY_KEYS))}")
        candidate = entry.get('candidate')
        if not isinstance(candidate, str) or not candidate.strip():
            raise ValueError("[-] 'candidate' is required and names the exact WinGet package ID (for example Git.Git)")
        source = entry.get('source')
        if source is not None and (not isinstance(source, str) or not source.strip()):
            raise TypeError("[-] 'source' must be a non-empty string")
        scope = entry.get('scope')
        if scope is not None and scope not in cls.SCOPES:
            raise ValueError(f"[-] 'scope' must be one of: {', '.join(sorted(cls.SCOPES))}; got '{scope}'")

    # Command execution

    @classmethod
    def _run_winget(cls, cmd: str, *, trace=None, read: bool = False) -> tuple[int, subprocess.CompletedProcess]:
        """Run a winget command; return its exit code as an unsigned 32-bit value and the result.

        ``exit $LASTEXITCODE`` makes PowerShell pass winget's own code through.
        ``trace`` sees the command without that suffix.
        """
        full_cmd = f"{cmd}; exit $LASTEXITCODE"
        if read:
            result = cls._run_read_cmd(full_cmd, check=False)
        else:
            message = trace(cmd) if callable(trace) else trace
            result = cls._run_cmd(full_cmd, trace=message, check=False)
        return result.returncode & 0xFFFFFFFF, result

    @classmethod
    def _raise(cls, code: int, cmd: str, result: subprocess.CompletedProcess) -> Never:
        raise WingetError(
            code,
            cmd,
            cls.REASONS.get(code, 'see the winget output'),
            output=result.stdout,
            stderr=result.stderr,
        )

    @classmethod
    def _run_install_like(cls, cmd: str, package_id: str, trace) -> None:
        """Run an install or upgrade; accept every exit code that leaves ``package_id`` installed."""
        code, result = cls._run_winget(cmd, trace=trace)
        if code in cls.INSTALLED_CODES:
            return
        if code == cls.REBOOT_REQUIRED_TO_FINISH:
            logger.warning(f"Windows must restart to finish installing '{package_id}'")
            return
        cls._raise(code, cmd, result)

    @classmethod
    def _run_checked(cls, cmd: str, trace) -> None:
        """Run a winget command that succeeds only with exit code ``0``."""
        code, result = cls._run_winget(cmd, trace=trace)
        if code != 0:
            cls._raise(code, cmd, result)

    @staticmethod
    def _id_args(package_id: str) -> str:
        return f"--id {ut.Shell.quote(package_id)} --exact"

    @classmethod
    def _install_one(
        cls,
        package_id: str,
        *,
        source: str | None = None,
        scope: str | None = None,
        version: str | None = None,
        force: bool = False,
    ) -> None:
        parts = [
            'winget install',
            cls._id_args(package_id),
            f"--source {ut.Shell.quote(source or cls.DEFAULT_SOURCE)}",
            cls.NON_INTERACTIVE,
        ]
        if scope:
            parts.append(f"--scope {scope}")
        if version:
            parts.append(f"--version {ut.Shell.quote(version)}")
        if force:
            parts.append('--force')
        cls._run_install_like(' '.join(parts), package_id, cls._install_trace([package_id]))

    # Install, uninstall, and installed state

    @classmethod
    def install(cls, *targets: str) -> None:
        """Install each exact WinGet package ID from the default source, one command per ID (used by actions)."""
        for target in targets:
            cls._install_one(target)

    @classmethod
    def install_target(
        cls, target_mgr: dict, candidate: str, force: bool = False, version: str | None = None, replace: bool = False
    ) -> None:
        """Install the package the ``winget`` entry names; ``force`` reinstalls it when already installed.

        ``candidate`` (the app-level candidate) is ignored: the package ID
        comes only from the entry's own ``candidate``. ``version`` installs
        that exact package version; the newest when ``None``. ``replace``
        installs over the installed version (``--force``), older ones included.
        """
        cls._install_one(
            target_mgr['candidate'],
            source=target_mgr.get('source'),
            scope=target_mgr.get('scope'),
            version=version,
            force=force or replace,
        )

    @classmethod
    def uninstall(cls, *targets: str) -> None:
        """Remove each exact WinGet package ID silently, one command per ID."""
        for target in targets:
            cls._run_checked(
                f"winget uninstall {cls._id_args(target)} --silent --disable-interactivity --accept-source-agreements",
                cls._uninstall_trace([target]),
            )

    @classmethod
    def uninstall_target(cls, target_mgr: dict, candidate: str) -> None:
        """Remove the package the ``winget`` entry names (the app-level candidate is ignored)."""
        cls.uninstall(target_mgr['candidate'])

    @classmethod
    def _query_installed_target(cls, target_mgr: dict, candidate: str) -> bool | None:
        """Return whether WinGet reports the entry's exact package ID as installed.

        Packages installed outside WinGet count when WinGet recognizes them.
        Uses the answer a listing prefetched (:meth:`prefetch_installed`) when
        there is one, otherwise asks WinGet (:meth:`_query_package_id`).
        Returns ``None`` when WinGet fails for another reason.
        """
        package_id = target_mgr['candidate']
        found, installed = DetectionCache.answer(cls, package_id)
        if found:
            return installed
        return cls._query_package_id(package_id)

    @classmethod
    def _query_package_id(cls, package_id: str) -> bool | None:
        """Ask ``winget list --id ID --exact`` whether ``package_id`` is installed.

        ``winget.exe`` runs directly, without a PowerShell wrapper, so its
        exit code arrives unchanged: ``0`` means installed,
        :attr:`NO_APPLICATIONS_FOUND` not installed, anything else ``None``.
        The installed version read from the table (:meth:`parse_list_version`)
        is stored in :class:`DetectionCache`.
        """
        args = ['winget', 'list', '--id', package_id, '--exact', '--disable-interactivity', '--accept-source-agreements']
        result = cls._run_read_args(args, check=False)
        code = result.returncode & 0xFFFFFFFF
        if code == 0:
            DetectionCache.store_versions(cls, {package_id: cls.parse_list_version(result.stdout, package_id)})
            return True
        if code == cls.NO_APPLICATIONS_FOUND:
            return False
        logger.debug(f"Unable to query winget for '{package_id}': exit code 0x{code:08X}")
        return None

    @staticmethod
    def parse_list_version(output: str | None, package_id: str) -> str | None:
        """Return the ``Version`` cell of ``package_id``'s row in ``winget list`` table output, or ``None``.

        The row is the line holding the ID as a whole word (case-insensitively);
        the version is the next word. A truncated ID (``…``) or a row without
        a following word yields ``None``.
        """
        wanted = package_id.casefold()
        for line in (output or '').splitlines():
            words = line.split()
            for index, word in enumerate(words[:-1]):
                if word.casefold() == wanted:
                    return words[index + 1]
        return None

    @classmethod
    def version_packages(cls, target_mgr: dict, candidate: str) -> list[str]:
        """Return the entry's exact package ID (the app-level candidate is ignored)."""
        return [str(target_mgr['candidate'])]

    @classmethod
    def _query_package_version(cls, target_mgr: dict, package: str) -> str | None:
        """Return the version a listing prefetched or the install check read, asking ``winget list`` otherwise."""
        found, version = DetectionCache.version(cls, package)
        if not found:
            cls._query_package_id(package)
            found, version = DetectionCache.version(cls, package)
        return version

    # Listing prefetch through the WinGet PowerShell module

    MODULE = 'Microsoft.WinGet.Client'
    # Below this many IDs, one PowerShell start plus the module load (about 2.3 s)
    # costs more than asking winget.exe about each ID (about 0.7 s each).
    BATCH_MIN_IDS = 3
    MODULE_TIMEOUT = 300

    @classmethod
    def prefetch_installed(cls, entries: list[tuple[dict, str]]) -> None:
        """Answer, before a listing's checks, whether each entry's package ID is installed.

        With :attr:`BATCH_MIN_IDS` or more unanswered IDs, asks about all of
        them in one query through the WinGet PowerShell module
        (:meth:`_query_module`). Without the module, when that query fails, or
        with fewer IDs, asks ``winget.exe`` about each ID, one at a time:
        concurrent WinGet queries return wrong answers. Answers are stored in
        :class:`DetectionCache`, where :meth:`_query_installed_target` finds them.
        """
        ids = list(dict.fromkeys(str(target_mgr['candidate']) for target_mgr, _ in entries if target_mgr.get('candidate')))
        ids = [package_id for package_id in ids if not DetectionCache.answer(cls, package_id)[0]]
        if not ids:
            return
        found = cls._query_module(ids) if len(ids) >= cls.BATCH_MIN_IDS else None
        if found is not None:
            DetectionCache.store_answers(cls, {package_id: package_id in found for package_id in ids})
            DetectionCache.store_versions(cls, found)
            return
        for package_id in ids:
            DetectionCache.store_answers(cls, {package_id: cls._query_package_id(package_id)})

    @staticmethod
    def _powershell_string(value: str) -> str:
        """Return ``value`` as a single-quoted PowerShell string literal."""
        return "'" + value.replace("'", "''") + "'"

    @classmethod
    def module_query_args(cls, ids: list[str]) -> list[str]:
        """Return the PowerShell command that prints, as a JSON array, which of ``ids`` are installed and their versions.

        Each installed ID is printed as an object with ``Id`` and ``Version``
        (the installed version, possibly empty).

        Each ID is matched exactly and case-sensitively, like
        ``winget list --id ID --exact``. Runs in ``pwsh`` when it is on
        ``PATH`` (it loads modules installed from either PowerShell edition),
        otherwise in ``powershell.exe``.
        """
        quoted = ','.join(cls._powershell_string(package_id) for package_id in ids)
        script = (
            "$ProgressPreference = 'SilentlyContinue'; "
            f"Import-Module {cls.MODULE} -ErrorAction Stop; "
            f"$found = foreach ($id in @({quoted})) {{ "
            "$package = Get-WinGetPackage -Id $id -MatchOption Equals -ErrorAction SilentlyContinue | Where-Object Id -ceq $id "
            "| Select-Object -First 1; "
            "if ($package) { [pscustomobject]@{ Id = $id; Version = [string]$package.InstalledVersion } } "
            "}; ConvertTo-Json -Compress -InputObject @($found)"
        )
        executable = 'pwsh' if shutil.which('pwsh') else 'powershell.exe'
        return [executable, '-NoProfile', '-NonInteractive', '-Command', script]

    @classmethod
    def _query_module(cls, ids: list[str]) -> dict[str, str | None] | None:
        """Ask about ``ids`` in one query through the WinGet PowerShell module.

        Returns:
            The installed IDs among ``ids`` with their versions, or ``None``
            when the module is missing, cannot be loaded, or the query fails
            in any other way.
        """
        try:
            result = cls._run_read_args(cls.module_query_args(ids), check=False, timeout=cls.MODULE_TIMEOUT)
            if result.returncode != 0:
                raise RuntimeError(f"exit code {result.returncode}: {(result.stderr or '').strip()[:200]}")
            return cls.parse_module_versions(result.stdout, ids)
        except Exception as exc:  # Any failure means asking winget.exe about each ID, as before.
            logger.debug(f"The {cls.MODULE} query failed ({exc}); asking winget about each package")
            return None

    @classmethod
    def parse_module_output(cls, output: str, ids: list[str]) -> dict[str, bool]:
        """Return whether each of ``ids`` is in the JSON array printed by :meth:`module_query_args`.

        See :meth:`parse_module_versions` for the accepted output.

        Raises:
            ValueError: The output holds no such JSON array.
        """
        found = cls.parse_module_versions(output, ids)
        return {package_id: package_id in found for package_id in ids}

    @staticmethod
    def parse_module_versions(output: str, ids: list[str]) -> dict[str, str | None]:
        """Return the installed IDs among ``ids`` in the output of :meth:`module_query_args`, with their versions.

        The last non-empty line holds a JSON array whose items are IDs or
        ``{"Id": ..., "Version": ...}`` objects; a byte-order mark and a bare
        item (one ID) are accepted. An ID without a version, or with an empty
        one, maps to ``None``. Matching is case-sensitive.

        Raises:
            ValueError: The output holds no JSON array of such items.
        """
        lines = [line.strip().lstrip('﻿') for line in (output or '').splitlines() if line.strip().lstrip('﻿')]
        if not lines:
            raise ValueError('the module query printed nothing')
        data = json.loads(lines[-1])
        if isinstance(data, str) or (isinstance(data, dict) and {'Id', 'Version'} <= data.keys()):
            data = [data]
        if not isinstance(data, list):
            raise ValueError('the module query printed no JSON array of IDs')
        found: dict[str, str | None] = {}
        for item in data:
            if isinstance(item, str):
                found[item] = None
            elif isinstance(item, dict) and isinstance(item.get('Id'), str):
                version = item.get('Version')
                found[item['Id']] = str(version) if version else None
            else:
                raise ValueError('the module query printed no JSON array of IDs')
        return {package_id: found[package_id] for package_id in ids if package_id in found}

    # Sources, upgrades, and repos

    @classmethod
    def update(cls) -> None:
        """Refresh WinGet's source data (``winget source update``); installed packages keep their versions."""
        cls._run_checked('winget source update --disable-interactivity', cls._update_trace)

    @classmethod
    def upgrade(cls, *targets: str) -> None:
        """Upgrade each exact WinGet package ID, or every package when no targets are given.

        A package with no newer version counts as upgraded.
        """
        if not targets:
            cls._run_install_like(f"winget upgrade --all {cls.NON_INTERACTIVE}", 'all packages', cls._upgrade_trace)
            return
        for target in targets:
            cls._run_install_like(f"winget upgrade {cls._id_args(target)} {cls.NON_INTERACTIVE}", target, cls._upgrade_trace)

    @classmethod
    def cleanup(cls, target_mgr: dict, remove_repo: bool = False) -> None:
        """Do nothing: WinGet sources are not managed by Aplet."""

    @classmethod
    def list_repos(cls) -> list[str]:
        """Return no repos: WinGet sources are not managed by Aplet."""
        ut.Display.print_list()
        return []

    @classmethod
    def add_repo(cls, repo: str) -> None:
        """Do nothing: WinGet sources are not managed by Aplet."""

    @classmethod
    def remove_repo(cls, target: str | int) -> None:
        """Do nothing: WinGet sources are not managed by Aplet."""


class Flatpak(_PackageManager):

    TARGET_PLARFORMS: list[str] = ['Linux']
    NAME: str = 'flatpak'
    DEFAULT_REMOTE_NAME: str = 'flathub'
    DEFAULT_REPO: str = 'https://flathub.org/repo/flathub.flatpakrepo'

    @staticmethod
    def _scope_flag(user: bool) -> str:
        return '--user' if user else '--system'

    @classmethod
    def _run_flatpak_cmd(cls, cmd: str, *, user: bool = False, mutate: bool = False, trace=None):
        """Run a flatpak command; system-wide changes (``mutate`` without ``user``) go through the elevation tool.

        See :func:`aplet.elevation.prefix`: ``sudo`` or ``doas``, nothing as
        root or on Windows.
        """
        if mutate and not user:
            cmd = elevation.prefix(cmd)
        cls._trace_cmd(cmd, trace=trace)
        return ut.Shell.run(cmd)

    @staticmethod
    def _split_columns(line: str, expected_fields: int) -> list[str]:
        parts = line.rstrip('\n').split('\t')
        if len(parts) == 1:
            parts = re.split(r'\s{2,}', line.strip(), maxsplit=expected_fields - 1)
        if len(parts) < expected_fields:
            parts.extend([''] * (expected_fields - len(parts)))
        return [part.strip() for part in parts[:expected_fields]]

    @classmethod
    def _normalize_target_mgr(
        cls,
        target_mgr: dict[str, str],
        *,
        candidate: str | None = None,
        require_candidate: bool = True,
    ) -> dict[str, object]:
        repo = target_mgr.get('repo')
        remote_name = target_mgr.get('remote_name')
        if remote_name is None:
            if repo is None or repo == cls.DEFAULT_REPO:
                remote_name = cls.DEFAULT_REMOTE_NAME
            else:
                raise ValueError("[-] Flatpak custom repo entries require 'remote_name'")
        effective_candidate = candidate if candidate is not None else target_mgr.get('candidate')
        if require_candidate and not effective_candidate:
            raise ValueError("[-] Flatpak manager entries require 'candidate'")
        return {
            'candidate': effective_candidate,
            'remote_name': remote_name,
            'repo': repo or cls.DEFAULT_REPO,
            'user': bool(target_mgr.get('user', False)),
            'no_gpg_verify': bool(target_mgr.get('no_gpg_verify', False)),
            'explicit_remote': any(key in target_mgr for key in ('remote_name', 'repo')),
        }

    @classmethod
    def _list_remote_entries(cls, user: bool = False) -> list[dict[str, str]]:
        output = cls._run_flatpak_cmd(
            f"flatpak remotes {cls._scope_flag(user)} --columns=name,url,options",
            user=user,
            mutate=False,
        ).stdout
        entries: list[dict[str, str]] = []
        for raw_line in output.splitlines():
            if not raw_line.strip():
                continue
            name, url, options = cls._split_columns(raw_line, 3)
            if name.lower() == 'name':
                continue
            entries.append({'name': name, 'url': url, 'options': options})
        return entries

    @staticmethod
    def _resolve_remote_target(target: str | int, entries: list[dict[str, str]]) -> dict[str, str] | None:
        if isinstance(target, int):
            if 1 <= target <= len(entries):
                return entries[target - 1]
        else:
            for entry in entries:
                if entry['name'] == target:
                    return entry
        logger.warning(f"No repo match for '{target}'")
        return None

    @classmethod
    def list_gpg(cls) -> list[str]:
        ut.Display.print_list()
        return []

    @classmethod
    def add_gpg(cls, url: str):
        return

    @classmethod
    def remove_gpg(cls, target: str | int):
        return

    @classmethod
    def list_repos(cls, user: bool = False) -> list[str]:
        entries = cls._list_remote_entries(user=user)
        labels = [f"{entry['name']}: {entry['url']}" if entry['url'] else entry['name'] for entry in entries]
        if labels:
            ut.Display.print_list(labels)
        else:
            ut.Display.print_list()
        return [entry['name'] for entry in entries]

    @classmethod
    def add_repo(
        cls,
        repo: str,
        name: str | None = None,
        user: bool = False,
        no_gpg_verify: bool = False,
    ):
        if not repo:
            return
        if name is None:
            if repo != cls.DEFAULT_REPO:
                raise ValueError("[-] Flatpak custom repo entries require 'remote_name'")
            name = cls.DEFAULT_REMOTE_NAME
        if any(entry['name'] == name for entry in cls._list_remote_entries(user=user)):
            return
        verify_flag = ' --no-gpg-verify' if no_gpg_verify else ''
        cls._run_flatpak_cmd(
            f'flatpak remote-add --if-not-exists {cls._scope_flag(user)}{verify_flag} {name} "{repo}"',
            user=user,
            mutate=True,
        )

    @classmethod
    def remove_repo(cls, target: str | int, user: bool = False):
        entry = cls._resolve_remote_target(target, cls._list_remote_entries(user=user))
        if entry is None:
            return
        cls._run_flatpak_cmd(
            f'flatpak remote-delete {cls._scope_flag(user)} "{entry["name"]}"',
            user=user,
            mutate=True,
        )
        logger.success(f"Removed repo '{entry['name']}'")

    @classmethod
    def list_apps(cls, user: bool = False) -> list[str]:
        output = cls._run_flatpak_cmd(
            f"flatpak list --app {cls._scope_flag(user)} --columns=application,origin,installation",
            user=user,
            mutate=False,
        ).stdout
        entries: list[dict[str, str]] = []
        for raw_line in output.splitlines():
            if not raw_line.strip():
                continue
            application, origin, installation = cls._split_columns(raw_line, 3)
            if application.lower() == 'application':
                continue
            entries.append({'application': application, 'origin': origin, 'installation': installation})
        labels = [
            f"{entry['application']} ({entry['origin'] or 'unknown'}, {entry['installation'] or ('user' if user else 'system')})"
            for entry in entries
        ]
        if labels:
            ut.Display.print_list(labels)
        else:
            ut.Display.print_list()
        return [entry['application'] for entry in entries]

    @classmethod
    def _derive_repo_target(cls, target_mgr: dict[str, str]) -> str | None:
        config = cls._normalize_target_mgr(target_mgr, require_candidate=False)
        return str(config['remote_name'])

    @classmethod
    def prepare(cls, target_mgr: dict[str, str]) -> None:
        """Add the declared remote when missing; ``flatpak install`` fetches the remote metadata it needs."""
        config = cls._normalize_target_mgr(target_mgr, require_candidate=False)
        cls.add_repo(
            str(config['repo']),
            name=str(config['remote_name']),
            user=bool(config['user']),
            no_gpg_verify=bool(config['no_gpg_verify']),
        )

    @classmethod
    def cleanup(cls, target_mgr: dict[str, str], remove_repo: bool = False) -> None:
        if not remove_repo:
            return
        config = cls._normalize_target_mgr(target_mgr, require_candidate=False)
        if not config['explicit_remote']:
            return
        cls.remove_repo(str(config['remote_name']), user=bool(config['user']))

    @classmethod
    def update(cls, user: bool = False):
        """Refresh the remotes' appstream metadata (``flatpak update --appstream``); installed apps keep their versions."""
        cmd = f"flatpak update --appstream --assumeyes --noninteractive {cls._scope_flag(user)}"
        cls._run_flatpak_cmd(cmd, user=user, mutate=True, trace=cls._update_trace)

    @classmethod
    def upgrade(cls, *targets, user: bool = False):
        """Upgrade every installed app and runtime in the scope, or only ``targets`` (``flatpak update``)."""
        cmd = f"flatpak update --assumeyes --noninteractive {cls._scope_flag(user)}"
        if targets:
            cmd = f"{cmd} {' '.join(targets)}"
        cls._run_flatpak_cmd(cmd, user=user, mutate=True, trace=cls._upgrade_trace)

    @classmethod
    def install(cls, *targets, remote_name: str = DEFAULT_REMOTE_NAME, user: bool = False):
        if len(targets) == 0:
            return
        cls._run_flatpak_cmd(
            f"flatpak install --assumeyes --noninteractive {cls._scope_flag(user)} {remote_name} {' '.join(targets)}",
            user=user,
            mutate=True,
            trace=cls._install_trace(targets),
        )

    @classmethod
    def install_target(
        cls, target_mgr: dict[str, str], candidate: str, force: bool = False, version: str | None = None, replace: bool = False
    ) -> None:
        cls._reject_version(version)
        config = cls._normalize_target_mgr(target_mgr, candidate=candidate)
        cls.install(str(config['candidate']), remote_name=str(config['remote_name']), user=bool(config['user']))

    @classmethod
    def uninstall(cls, *targets, user: bool = False) -> Never:
        if len(targets) == 0:
            return
        cls._run_flatpak_cmd(
            f"flatpak uninstall --assumeyes --noninteractive {cls._scope_flag(user)} {' '.join(targets)}",
            user=user,
            mutate=True,
            trace=cls._uninstall_trace(targets),
        )

    @classmethod
    def uninstall_target(cls, target_mgr: dict[str, str], candidate: str) -> None:
        config = cls._normalize_target_mgr(target_mgr, candidate=candidate)
        cls.uninstall(str(config['candidate']), user=bool(config['user']))

    @classmethod
    def _query_installed_target(cls, target_mgr: dict[str, str], candidate: str) -> bool | None:
        scope = cls.snapshot_scope(target_mgr, candidate)
        return cls.installed_in(cls.read_installed(scope), target_mgr, candidate)

    @classmethod
    def snapshot_scope(cls, target_mgr: dict[str, str], candidate: str) -> Hashable:
        """Return ``True`` for the user installation, ``False`` for the system one."""
        return bool(cls._normalize_target_mgr(target_mgr, candidate=candidate)['user'])

    @classmethod
    def read_installed(cls, scope: Hashable = False) -> dict[str, str | None]:
        """Return the application IDs installed in the user (``scope`` true) or system installation, with versions."""
        output = cls._run_flatpak_cmd(
            f"flatpak list --app {cls._scope_flag(bool(scope))} --columns=application,version",
            user=bool(scope),
            mutate=False,
        ).stdout
        return cls.parse_list(output)

    @staticmethod
    def parse_list(output: str | None) -> dict[str, str | None]:
        """Return application ID to version from ``flatpak list --columns=application,version`` output.

        Columns are separated by tabs; a header row is skipped, and an
        application without a version maps to ``None``.
        """
        apps: dict[str, str | None] = {}
        for line in (output or '').splitlines():
            app_id, _, version = line.strip().partition('\t')
            app_id = app_id.strip()
            if not app_id or app_id.lower() in ('application', 'application id'):
                continue
            apps[app_id] = version.strip() or None
        return apps

    @classmethod
    def installed_in(cls, packages: dict[str, str | None], target_mgr: dict[str, str], candidate: str) -> bool:
        return str(cls._normalize_target_mgr(target_mgr, candidate=candidate)['candidate']) in packages

    @classmethod
    def version_packages(cls, target_mgr: dict[str, str], candidate: str) -> list[str]:
        """Return the entry's application ID."""
        return [str(cls._normalize_target_mgr(target_mgr, candidate=candidate)['candidate'])]


class Npm(_PackageManager):

    TARGET_PLARFORMS: list[str] = ['Linux', 'macOS', 'Windows']
    NAME: str = 'npm'
    SUPPORTS_VERSION = True
    SWITCH_IN_PLACE = True

    @staticmethod
    def _global_flag(global_install: bool) -> str:
        return '-g ' if global_install else ''

    @classmethod
    def list_gpg(cls) -> list[str]:
        ut.Display.print_list()
        return []

    @classmethod
    def add_gpg(cls, url: str):
        return

    @classmethod
    def remove_gpg(cls, target: str | int):
        return

    @classmethod
    def list_repos(cls) -> list[str]:
        ut.Display.print_list()
        return []

    @classmethod
    def add_repo(cls, repo: str):
        return

    @classmethod
    def remove_repo(cls, target: str | int):
        return

    @classmethod
    def prepare(cls, target_mgr: dict[str, str]) -> None:
        return

    @classmethod
    def cleanup(cls, target_mgr: dict[str, str], remove_repo: bool = False) -> None:
        return

    @classmethod
    def upgrade(cls, *targets, global_install: bool = True):
        """Upgrade installed packages, or only ``targets`` (``npm update``); global by default."""
        cmd = f"npm update {cls._global_flag(global_install)}"
        if targets:
            cmd = f"{cmd}{' '.join(targets)}"
        cls._run_cmd(cmd.rstrip(), trace=cls._upgrade_trace)

    @classmethod
    def install(cls, *targets, global_install: bool = True):
        if len(targets) == 0:
            return
        cmd = f"npm install {cls._global_flag(global_install)}{' '.join(targets)}"
        cls._run_cmd(cmd.rstrip(), trace=cls._install_trace(targets))

    @classmethod
    def versioned_target(cls, candidate: str, version: str) -> str:
        """Return ``NAME@VERSION``; a tag or version already in ``candidate`` is replaced."""
        return ut.Shell.quote(f"{cls._installed_name(cls._single_package(candidate))}@{version}")

    @classmethod
    def install_target(
        cls,
        target_mgr: dict[str, str],
        candidate: str,
        force: bool = False,
        version: str | None = None,
        replace: bool = False,
    ) -> None:
        """Install ``candidate`` globally; exactly ``version`` (``NAME@VERSION``) when given.

        npm replaces an installed version, older ones included, so ``replace`` needs nothing more.
        """
        cls.install(candidate if version is None else cls.versioned_target(candidate, version), global_install=True)

    @classmethod
    def uninstall(cls, *targets, global_install: bool = True) -> Never:
        if len(targets) == 0:
            return
        cmd = f"npm uninstall {cls._global_flag(global_install)}{' '.join(targets)}"
        cls._run_cmd(cmd.rstrip(), trace=cls._uninstall_trace(targets))

    @classmethod
    def uninstall_target(cls, target_mgr: dict[str, str], candidate: str) -> None:
        cls.uninstall(candidate, global_install=True)

    @classmethod
    def list_installed(cls, global_install: bool = True) -> list[str]:
        cmd = f"npm ls {cls._global_flag(global_install)}--depth=0 --json"
        result = cls._run_cmd(cmd.rstrip(), check=False)
        data = json.loads(result.stdout or '{}')
        dependencies = data.get('dependencies') or {}
        names = sorted(dependencies)
        labels = [
            f"{name}@{dependencies[name].get('version')}" if dependencies[name].get('version') else name
            for name in names
        ]
        if labels:
            ut.Display.print_list(labels)
        else:
            ut.Display.print_list()
        return names

    @classmethod
    def _installed_name(cls, candidate: str) -> str:
        if candidate.startswith('@') and '@' in candidate[1:]:
            return candidate.rsplit('@', 1)[0]
        if not candidate.startswith('@') and '@' in candidate:
            return candidate.split('@', 1)[0]
        return candidate

    @classmethod
    def _query_installed_target(cls, target_mgr: dict[str, str], candidate: str) -> bool | None:
        return cls.installed_in(cls.read_installed(), target_mgr, candidate)

    @classmethod
    def read_installed(cls, scope: Hashable = None) -> dict[str, str | None]:
        """Return the names of the globally installed packages (``npm ls -g --depth=0 --json``) with their versions."""
        cmd = f"npm ls {cls._global_flag(True)}--depth=0 --json"
        result = cls._run_cmd(cmd.rstrip(), check=False)
        return cls.parse_ls_json(result.stdout)

    @staticmethod
    def parse_ls_json(output: str | None) -> dict[str, str | None]:
        """Return each ``dependencies`` name of ``npm ls --json`` output with its ``version`` (``None`` when missing)."""
        data = json.loads(output or '{}')
        dependencies = data.get('dependencies') or {}
        return {
            name: (str(info['version']) if isinstance(info, dict) and info.get('version') else None)
            for name, info in dependencies.items()
        }

    @classmethod
    def installed_in(cls, packages: dict[str, str | None], target_mgr: dict[str, str], candidate: str) -> bool:
        return cls._installed_name(candidate) in packages

    @classmethod
    def version_packages(cls, target_mgr: dict[str, str], candidate: str) -> list[str]:
        """Return the package name of ``candidate``, without its version or range."""
        return [cls._installed_name(candidate)]


class Pip(_PackageManager):

    TARGET_PLARFORMS: list[str] = ['Linux', 'macOS', 'Windows']
    NAME: str = 'pip'
    SUPPORTS_VERSION = True
    SWITCH_IN_PLACE = True
    VERSION_OPERATORS = ('==', '>=', '<=', '~=', '!=', '<', '>')

    @classmethod
    def validate_entry(cls, entry: dict) -> None:
        """Check a ``pip`` inventory entry.

        Raises:
            ValueError: The entry uses the removed ``version`` key.
        """
        if 'version' in entry:
            raise ValueError(
                "[-] 'version' is no longer supported: declare app 'versions' and 'default_version', "
                "and map them with 'managers.pip.versions' when pip needs another value"
            )

    @classmethod
    def _normalize_target_mgr(
        cls,
        target_mgr: dict[str, str],
        *,
        candidate: str | None = None,
        require_candidate: bool = True,
    ) -> dict[str, str | None]:
        effective_candidate = candidate if candidate is not None else target_mgr.get('candidate')
        if require_candidate and not effective_candidate:
            raise ValueError("[-] Pip manager entries require 'candidate'")

        venv = target_mgr.get('venv')
        if venv is not None and not isinstance(venv, str):
            raise TypeError("[-] Pip manager field 'venv' must be a string")

        return {
            'candidate': effective_candidate,
            'venv': venv,
        }

    @classmethod
    def _target_has_version_specifier(cls, target: str) -> bool:
        return any(operator in target for operator in cls.VERSION_OPERATORS)

    @classmethod
    def _target_for_install(cls, target: str, version: str | None = None) -> str:
        if version is None or cls._target_has_version_specifier(target):
            return target
        return f'{target}=={version}'

    @classmethod
    def _targets_for_install(cls, targets: tuple[str, ...], version: str | None = None) -> list[str]:
        if len(targets) == 1:
            return [cls._target_for_install(targets[0], version=version)]
        return list(targets)

    @classmethod
    def _package_name_for_show(cls, target: str) -> str:
        package_name = target
        for operator in cls.VERSION_OPERATORS:
            if operator in package_name:
                package_name = package_name.split(operator, 1)[0]
                break
        return package_name.strip()

    @classmethod
    def _venv_path(cls, venv: str | None) -> Path | None:
        return ut.Files.expand_path(venv) if venv is not None else None

    @classmethod
    def _ensure_venv(cls, venv: str | None) -> Path | None:
        venv_path = cls._venv_path(venv)
        if venv_path is None or venv_path.exists():
            return venv_path
        venv_path.parent.mkdir(parents=True, exist_ok=True)
        cls._run_cmd(f"python -m venv {shlex.quote(str(venv_path))}")
        return venv_path

    @classmethod
    def _run_pip_cmd(cls, pip_cmd: str, *, venv: str | None = None, ensure_venv: bool = False, trace=None, **kwargs):
        venv_path = cls._ensure_venv(venv) if ensure_venv else cls._venv_path(venv)
        if venv_path is None:
            return cls._run_cmd(pip_cmd, trace=trace, **kwargs)
        if os.name == 'nt':
            # No backslash inside the f-string expression: Python 3.11 rejects it.
            separators = '/\\'
            activate_path = f"{str(venv_path).rstrip(separators)}\\Scripts\\Activate.ps1"
            cmd = f"& {shlex.quote(activate_path)}; {pip_cmd}"
            cls._trace_cmd(cmd, trace=trace)
            return ut.Shell.run(cmd, **kwargs)
        activate_path = venv_path / 'bin' / 'activate'
        return cls._run_cmd(f"source {shlex.quote(str(activate_path))} && {pip_cmd}", trace=trace, **kwargs)

    @classmethod
    def list_gpg(cls) -> list[str]:
        ut.Display.print_list()
        return []

    @classmethod
    def add_gpg(cls, url: str):
        return

    @classmethod
    def remove_gpg(cls, target: str | int):
        return

    @classmethod
    def list_repos(cls) -> list[str]:
        ut.Display.print_list()
        return []

    @classmethod
    def add_repo(cls, repo: str):
        return

    @classmethod
    def remove_repo(cls, target: str | int):
        return

    @classmethod
    def prepare(cls, target_mgr: dict[str, str]) -> None:
        return

    @classmethod
    def cleanup(cls, target_mgr: dict[str, str], remove_repo: bool = False) -> None:
        return

    @classmethod
    def upgrade(cls, *targets, venv: str | None = None, version: str | None = None):
        """Upgrade ``targets`` (``pip install --upgrade``), or pip itself when no target is given."""
        if len(targets) == 0:
            cls._run_pip_cmd('pip install --upgrade pip', venv=venv, ensure_venv=venv is not None, trace=cls._upgrade_trace)
            return
        effective_targets = cls._targets_for_install(tuple(targets), version=version)
        cls._run_pip_cmd(
            f"pip install --upgrade {' '.join(shlex.quote(target) for target in effective_targets)}",
            venv=venv,
            ensure_venv=venv is not None,
            trace=cls._upgrade_trace,
        )

    @classmethod
    def install(cls, *targets, venv: str | None = None, version: str | None = None):
        if len(targets) == 0:
            return
        effective_targets = cls._targets_for_install(tuple(targets), version=version)
        cls._run_pip_cmd(
            f"pip install {' '.join(shlex.quote(target) for target in effective_targets)}",
            venv=venv,
            ensure_venv=venv is not None,
            trace=cls._install_trace(effective_targets),
        )

    @classmethod
    def install_target(
        cls,
        target_mgr: dict[str, str],
        candidate: str,
        force: bool = False,
        version: str | None = None,
        venv: str | None = None,
        replace: bool = False,
    ) -> None:
        """Install the entry's package, exactly ``version`` (``PKG==VERSION``) when given.

        ``venv`` (the ``--venv`` option) wins over the entry's ``venv``. pip
        replaces an installed version, older ones included, so ``replace``
        needs nothing more.
        """
        config = cls._normalize_target_mgr(target_mgr, candidate=candidate)
        package = str(config['candidate'])
        if version is not None:
            package = f"{cls._package_name_for_show(package)}=={version}"
        cls.install(
            package,
            venv=venv if venv is not None else (str(config['venv']) if config['venv'] is not None else None),
        )

    @classmethod
    def uninstall(cls, *targets, venv: str | None = None, version: str | None = None) -> Never:
        if len(targets) == 0:
            return
        cls._run_pip_cmd(
            f"pip uninstall -y {' '.join(shlex.quote(target) for target in targets)}",
            venv=venv,
            ensure_venv=False,
            trace=cls._uninstall_trace(targets),
        )

    @classmethod
    def uninstall_target(
        cls,
        target_mgr: dict[str, str],
        candidate: str,
        venv: str | None = None,
    ) -> None:
        config = cls._normalize_target_mgr(target_mgr, candidate=candidate)
        cls.uninstall(
            cls._package_name_for_show(str(config['candidate'])),
            venv=venv if venv is not None else (str(config['venv']) if config['venv'] is not None else None),
        )

    @classmethod
    def _query_installed_target(cls, target_mgr: dict[str, str], candidate: str) -> bool | None:
        config = cls._normalize_target_mgr(target_mgr, candidate=candidate)
        package_name = cls._package_name_for_show(str(config['candidate']))
        if not package_name:
            return False
        result = cls._run_pip_cmd(
            f"pip show {shlex.quote(package_name)}",
            venv=str(config['venv']) if config['venv'] is not None else None,
            ensure_venv=False,
            check=False,
        )
        return result.returncode == 0

    @classmethod
    def snapshot_scope(cls, target_mgr: dict[str, str], candidate: str) -> Hashable:
        """Return the entry's virtual environment (``None`` for the active environment)."""
        venv = cls._normalize_target_mgr(target_mgr, candidate=candidate)['venv']
        return str(venv) if venv is not None else None

    @classmethod
    def read_installed(cls, scope: Hashable = None) -> dict[str, str | None]:
        """Return the normalized names of the packages installed in the ``scope`` virtual environment, with versions."""
        result = cls._run_pip_cmd('pip list --format=json', venv=scope, ensure_venv=False, check=False)
        if result.returncode != 0:
            raise RuntimeError(f"pip list exited with {result.returncode}")
        return cls.parse_list_json(result.stdout)

    @staticmethod
    def normalize_name(name: str) -> str:
        """Return ``name`` as pip compares it: lower case, runs of ``-``, ``_`` and ``.`` as one ``-`` (PEP 503)."""
        return re.sub(r'[-_.]+', '-', name).lower()

    @classmethod
    def parse_list_json(cls, output: str) -> dict[str, str | None]:
        """Return the normalized package names of ``pip list --format=json`` with their versions.

        Raises:
            ValueError: The output is not a JSON list.
        """
        data = json.loads(output or '')
        if not isinstance(data, list):
            raise ValueError('pip list returned no JSON list')
        return {
            cls.normalize_name(str(item['name'])): (str(item['version']) if item.get('version') else None)
            for item in data
            if isinstance(item, dict) and item.get('name')
        }

    @classmethod
    def installed_in(cls, packages: dict[str, str | None], target_mgr: dict[str, str], candidate: str) -> bool:
        config = cls._normalize_target_mgr(target_mgr, candidate=candidate)
        package_name = cls._package_name_for_show(str(config['candidate']))
        # 'pip show NAME[extra]' finds nothing, so the extras are part of the name it looks up.
        return bool(package_name) and cls.normalize_name(package_name) in packages

    @classmethod
    def version_packages(cls, target_mgr: dict[str, str], candidate: str) -> list[str]:
        """Return the entry's package name, without its version specifier."""
        config = cls._normalize_target_mgr(target_mgr, candidate=candidate)
        return [cls._package_name_for_show(str(config['candidate']))]

    @classmethod
    def package_version(cls, packages: object, target_mgr: dict[str, str], package: str) -> str | None:
        return super().package_version(packages, target_mgr, cls.normalize_name(package))


class Snap(_PackageManager):

    TARGET_PLARFORMS: list[str] = ['Linux']
    NAME: str = 'snap'
    REQUIRES_ELEVATION: bool = True

    @classmethod
    def list_gpg(cls) -> list[str]:
        ut.Display.print_list()
        return []

    @classmethod
    def add_gpg(cls, url: str):
        return

    @classmethod
    def remove_gpg(cls, target: str | int):
        return

    @classmethod
    def list_repos(cls) -> list[str]:
        ut.Display.print_list()
        return []

    @classmethod
    def add_repo(cls, repo: str):
        return

    @classmethod
    def remove_repo(cls, target: str | int):
        return

    @classmethod
    def prepare(cls, target_mgr: dict[str, str]) -> None:
        return

    @classmethod
    def cleanup(cls, target_mgr: dict[str, str], remove_repo: bool = False) -> None:
        return

    @classmethod
    def upgrade(cls, *targets):
        """Upgrade every installed snap, or only ``targets`` (``snap refresh``)."""
        cmd = 'snap refresh'
        if targets:
            cmd = f"{cmd} {' '.join(targets)}"
        cls._run_cmd(cmd, trace=cls._upgrade_trace)

    @classmethod
    def install(cls, *targets, channel: str | None = None, classic: bool = False):
        if len(targets) == 0:
            return
        flags: list[str] = []
        if channel:
            flags.append(f'--channel={channel}')
        if classic:
            flags.append('--classic')
        flag_prefix = f"{' '.join(flags)} " if flags else ''
        cls._run_cmd(f"snap install {flag_prefix}{' '.join(targets)}", trace=cls._install_trace(targets))

    @classmethod
    def install_target(
        cls, target_mgr: dict[str, str], candidate: str, force: bool = False, version: str | None = None, replace: bool = False
    ) -> None:
        cls._reject_version(version)
        cls.install(candidate, channel=target_mgr.get('channel'), classic=bool(target_mgr.get('classic', False)))

    @classmethod
    def uninstall(cls, *targets) -> Never:
        if len(targets) == 0:
            return
        cls._run_cmd(f"snap remove {' '.join(targets)}", trace=cls._uninstall_trace(targets))

    @classmethod
    def uninstall_target(cls, target_mgr: dict[str, str], candidate: str) -> None:
        cls.uninstall(candidate)

    @classmethod
    def list_installed(cls) -> list[str]:
        result = cls._run_cmd('snap list')
        names = [
            line.split()[0]
            for line in result.stdout.splitlines()
            if line.strip() and not line.lower().startswith('name ')
        ]
        if names:
            ut.Display.print_list(names)
        else:
            ut.Display.print_list()
        return names

    @classmethod
    def _query_installed_target(cls, target_mgr: dict[str, str], candidate: str) -> bool | None:
        return cls._run_read_cmd(f'snap list {candidate}', check=False).returncode == 0

    @classmethod
    def read_installed(cls, scope: Hashable = None) -> dict[str, str | None]:
        """Return the names of the installed snaps with their versions."""
        result = cls._run_read_cmd('snap list', check=False)
        if result.returncode != 0:
            raise RuntimeError(f"snap list exited with {result.returncode}")
        return cls.parse_list(result.stdout)

    @staticmethod
    def parse_list(output: str) -> dict[str, str | None]:
        """Return the ``Name`` and ``Version`` columns of ``snap list`` output, without the header.

        An empty output (no snaps installed) yields an empty mapping.
        """
        lines = [line for line in (output or '').splitlines() if line.strip()]
        if lines and lines[0].split()[0] == 'Name':
            lines = lines[1:]
        return {fields[0]: (fields[1] if len(fields) > 1 else None) for fields in (line.split() for line in lines)}

    @classmethod
    def installed_in(cls, packages: set[str], target_mgr: dict[str, str], candidate: str) -> bool:
        return cls._all_installed(packages, candidate)


class Pipx(_PackageManager):

    TARGET_PLARFORMS: list[str] = ['Linux', 'macOS', 'Windows']
    NAME: str = 'pipx'
    SUPPORTS_VERSION = True
    SWITCH_IN_PLACE = True

    @classmethod
    def _normalize_target_mgr(
        cls,
        target_mgr: dict[str, str],
        *,
        candidate: str | None = None,
        require_candidate: bool = True,
    ) -> dict[str, object]:
        effective_candidate = candidate if candidate is not None else target_mgr.get('candidate')
        if require_candidate and not effective_candidate:
            raise ValueError("[-] Pipx manager entries require 'candidate'")

        preinstall = target_mgr.get('preinstall')
        if preinstall is None:
            preinstall_list: list[str] = []
        elif isinstance(preinstall, str):
            preinstall_list = [preinstall]
        elif isinstance(preinstall, list) and all(isinstance(item, str) for item in preinstall):
            preinstall_list = list(preinstall)
        else:
            raise TypeError("[-] Pipx manager field 'preinstall' must be a string or list of strings")

        python = target_mgr.get('python')
        if python is not None and not isinstance(python, str):
            raise TypeError("[-] Pipx manager field 'python' must be a string")

        index_url = target_mgr.get('index_url')
        if index_url is not None and not isinstance(index_url, str):
            raise TypeError("[-] Pipx manager field 'index_url' must be a string")

        pip_args = target_mgr.get('pip_args')
        if pip_args is not None and not isinstance(pip_args, str):
            raise TypeError("[-] Pipx manager field 'pip_args' must be a string")

        return {
            'candidate': effective_candidate,
            'global': bool(target_mgr.get('global', False)),
            'include_deps': bool(target_mgr.get('include_deps', False)),
            'python': python,
            'fetch_missing_python': bool(target_mgr.get('fetch_missing_python', False)),
            'preinstall': preinstall_list,
            'system_site_packages': bool(target_mgr.get('system_site_packages', False)),
            'index_url': index_url,
            'editable': bool(target_mgr.get('editable', False)),
            'pip_args': pip_args,
            'include_injected': bool(target_mgr.get('include_injected', False)),
        }

    @staticmethod
    def _global_flag(global_install: bool) -> str:
        return '--global ' if global_install else ''

    @classmethod
    def _install_flags(cls, config: dict[str, object]) -> str:
        flags: list[str] = []
        if config['global']:
            flags.append('--global')
        if config['include_deps']:
            flags.append('--include-deps')
        if config['python'] is not None:
            flags.extend(['--python', shlex.quote(str(config['python']))])
        if config['fetch_missing_python']:
            flags.append('--fetch-missing-python')
        for package in config['preinstall']:
            flags.extend(['--preinstall', shlex.quote(str(package))])
        if config['system_site_packages']:
            flags.append('--system-site-packages')
        if config['index_url'] is not None:
            flags.extend(['--index-url', shlex.quote(str(config['index_url']))])
        if config['editable']:
            flags.append('--editable')
        if config['pip_args'] is not None:
            flags.extend(['--pip-args', shlex.quote(str(config['pip_args']))])
        return ' '.join(flags)

    @classmethod
    def _upgrade_flags(cls, config: dict[str, object]) -> str:
        flags: list[str] = []
        if config['global']:
            flags.append('--global')
        if config['include_injected']:
            flags.append('--include-injected')
        if config['python'] is not None:
            flags.extend(['--python', shlex.quote(str(config['python']))])
        if config['fetch_missing_python']:
            flags.append('--fetch-missing-python')
        if config['system_site_packages']:
            flags.append('--system-site-packages')
        if config['index_url'] is not None:
            flags.extend(['--index-url', shlex.quote(str(config['index_url']))])
        if config['editable']:
            flags.append('--editable')
        if config['pip_args'] is not None:
            flags.extend(['--pip-args', shlex.quote(str(config['pip_args']))])
        return ' '.join(flags)

    @classmethod
    def list_gpg(cls) -> list[str]:
        ut.Display.print_list()
        return []

    @classmethod
    def add_gpg(cls, url: str):
        return

    @classmethod
    def remove_gpg(cls, target: str | int):
        return

    @classmethod
    def list_repos(cls) -> list[str]:
        ut.Display.print_list()
        return []

    @classmethod
    def add_repo(cls, repo: str):
        return

    @classmethod
    def remove_repo(cls, target: str | int):
        return

    @classmethod
    def prepare(cls, target_mgr: dict[str, str]) -> None:
        return

    @classmethod
    def cleanup(cls, target_mgr: dict[str, str], remove_repo: bool = False) -> None:
        return

    @classmethod
    def upgrade(cls, *targets, global_install: bool = False, include_injected: bool = False):
        """Upgrade ``targets`` (``pipx upgrade``), or every pipx app when no target is given (``pipx upgrade-all``)."""
        flags: list[str] = []
        if global_install:
            flags.append('--global')
        if include_injected:
            flags.append('--include-injected')
        flag_prefix = f"{' '.join(flags)} " if flags else ''
        if targets:
            cls._run_cmd(f"pipx upgrade {flag_prefix}{' '.join(targets)}".rstrip(), trace=cls._upgrade_trace)
            return
        cls._run_cmd(f"pipx upgrade-all {flag_prefix}".rstrip(), trace=cls._upgrade_trace)

    @classmethod
    def install(cls, *targets, global_install: bool = False, install_flags: str = ''):
        if len(targets) == 0:
            return
        flags = install_flags.strip()
        flag_prefix = f'{flags} ' if flags else ''
        if global_install and '--global' not in flags.split():
            flag_prefix = f'--global {flag_prefix}'
        cls._run_cmd(
            f"pipx install {flag_prefix}{' '.join(shlex.quote(target) for target in targets)}".rstrip(),
            trace=cls._install_trace(targets),
        )

    @classmethod
    def reinstall(cls, *targets, global_install: bool = False, python: str | None = None, fetch_missing_python: bool = False):
        if len(targets) == 0:
            return
        flags: list[str] = []
        if global_install:
            flags.append('--global')
        if python is not None:
            flags.extend(['--python', shlex.quote(python)])
        if fetch_missing_python:
            flags.append('--fetch-missing-python')
        flag_prefix = f"{' '.join(flags)} " if flags else ''
        cls._run_cmd(
            f"pipx reinstall {flag_prefix}{' '.join(shlex.quote(target) for target in targets)}".rstrip(),
            trace=cls._install_trace(targets),
        )

    @classmethod
    def install_target(
        cls,
        target_mgr: dict[str, str],
        candidate: str,
        force: bool = False,
        version: str | None = None,
        replace: bool = False,
    ) -> None:
        """Install the entry's package; exactly ``version`` (``PKG==VERSION``) when given.

        ``force`` reinstalls an installed package; with a version it
        reinstalls at that version (``pipx install --force``). ``replace``
        does the same, so a switch keeps a single version.
        """
        config = cls._normalize_target_mgr(target_mgr, candidate=candidate)
        if version is not None:
            flags = cls._install_flags(config)
            if force or replace:
                flags = f"{flags} --force".strip()
            cls.install(
                f"{config['candidate']}=={version}",
                global_install=bool(config['global']),
                install_flags=flags,
            )
            return
        if force and cls.is_installed_target(target_mgr, candidate) is True:
            cls.reinstall(
                str(config['candidate']),
                global_install=bool(config['global']),
                python=str(config['python']) if config['python'] is not None else None,
                fetch_missing_python=bool(config['fetch_missing_python']),
            )
            return
        cls.install(
            str(config['candidate']),
            global_install=bool(config['global']),
            install_flags=cls._install_flags(config),
        )

    @classmethod
    def uninstall(cls, *targets, global_install: bool = False) -> Never:
        if len(targets) == 0:
            return
        flag_prefix = cls._global_flag(global_install)
        cls._run_cmd(
            f"pipx uninstall {flag_prefix}{' '.join(shlex.quote(target) for target in targets)}".rstrip(),
            trace=cls._uninstall_trace(targets),
        )

    @classmethod
    def uninstall_target(cls, target_mgr: dict[str, str], candidate: str) -> None:
        config = cls._normalize_target_mgr(target_mgr, candidate=candidate)
        cls.uninstall(str(config['candidate']), global_install=bool(config['global']))

    @classmethod
    def _list_installed_names(cls, global_install: bool = False) -> list[str]:
        result = cls._run_cmd(f"pipx list {cls._global_flag(global_install)}--short".rstrip(), check=False)
        return [line.strip() for line in result.stdout.splitlines() if line.strip()]

    @classmethod
    def list_installed(cls, global_install: bool = False) -> list[str]:
        names = cls._list_installed_names(global_install=global_install)
        if names:
            ut.Display.print_list(names)
        else:
            ut.Display.print_list()
        return names

    @classmethod
    def _query_installed_target(cls, target_mgr: dict[str, str], candidate: str) -> bool | None:
        scope = cls.snapshot_scope(target_mgr, candidate)
        return cls.installed_in(cls.read_installed(scope), target_mgr, candidate)

    @classmethod
    def snapshot_scope(cls, target_mgr: dict[str, str], candidate: str) -> Hashable:
        """Return ``True`` for global installs (``--global``), ``False`` for the user's."""
        return bool(cls._normalize_target_mgr(target_mgr, candidate=candidate)['global'])

    @classmethod
    def read_installed(cls, scope: Hashable = False) -> dict[str, str | None]:
        """Return the installed package names with their versions; ``pipx list --short`` prints ``NAME VERSION`` lines."""
        return {
            fields[0]: (fields[1] if len(fields) > 1 else None)
            for fields in (line.split() for line in cls._list_installed_names(global_install=bool(scope)))
            if fields
        }

    @classmethod
    def installed_in(cls, packages: dict[str, str | None], target_mgr: dict[str, str], candidate: str) -> bool:
        return str(cls._normalize_target_mgr(target_mgr, candidate=candidate)['candidate']) in packages

    @classmethod
    def version_packages(cls, target_mgr: dict[str, str], candidate: str) -> list[str]:
        """Return the entry's package name."""
        return [str(cls._normalize_target_mgr(target_mgr, candidate=candidate)['candidate'])]


@dataclass(frozen=True)
class CargoStatus:
    """Whether cargo can be used on this host, as found once per process.

    Attributes:
        path: The ``cargo`` executable on ``PATH``, or ``None`` when there is none.
        version: The version ``cargo --version`` reports, when it ran.
        reason: Why cargo cannot be used, or ``None`` when it can.
    """

    path: str | None
    version: str | None = None
    reason: str | None = None


class Cargo(_PackageManager):
    """Build and install Rust crates for the current user through ``cargo install``.

    An inventory entry names one or more whitespace-separated crates as
    ``candidate``, and may set ``locked`` (default ``True``: build with the
    crate's own ``Cargo.lock``), ``features`` (a string or a list),
    ``no_default_features``, and a Git source (``git`` with at most one of
    ``tag``, ``branch``, or ``rev``). Cargo runs without a shell and without
    elevation, so arguments reach it unchanged on every platform:

    - install: ``cargo install [--locked] [--features A,B]
      [--no-default-features] [--git URL [--tag T|--branch B|--rev R]]
      [--force] CRATE...``; a crate already installed at the requested
      version with the same options is not rebuilt.
    - exact version: ``CRATE@VERSION``; another version of an installed
      crate replaces it in place, downgrades included. Entries with a Git
      source install only ``latest``.
    - uninstall: ``cargo uninstall CRATE...``.
    - :meth:`upgrade`: ``cargo install`` of the given crates, which installs
      a newer published version over the installed one. Cargo has no command
      that upgrades every crate, so a call without targets fails.
    - :meth:`update` does nothing: cargo fetches the index an install needs.

    Crates land in cargo's install directory (``$CARGO_HOME/bin``, default
    ``~/.cargo/bin``, unless cargo's configuration sets another root).
    Installed crates are read with one ``cargo install --list`` per command,
    without network access. Cargo is unusable, with the reason, when
    ``cargo --version`` fails, such as a rustup without a default toolchain.
    """

    TARGET_PLARFORMS: list[str] = ['Linux', 'macOS', 'Windows']
    NAME: str = 'cargo'
    UPDATE_BEFORE_INSTALL = 'never'
    SUPPORTS_VERSION = True
    SWITCH_IN_PLACE = True
    GIT_REFS = ('tag', 'branch', 'rev')
    BOOL_FIELDS = ('locked', 'no_default_features')
    NO_TOOLCHAIN_REASON = "rustup has no default toolchain; run 'rustup default stable'"
    # 'NAME vVERSION:' or 'NAME vVERSION (SOURCE):' starts each crate of 'cargo install --list'.
    LIST_LINE = re.compile(r'^(?P<name>[A-Za-z0-9_-]+) v(?P<version>\S+?)(?: \(.*\))?:$')
    _status: CargoStatus | None = None

    @classmethod
    def validate_entry(cls, entry: dict) -> None:
        """Check a ``cargo`` inventory entry.

        Raises:
            TypeError: A field has the wrong type.
            ValueError: The entry declares ``repo`` or ``gpg``, a Git
                reference without ``git``, or more than one Git reference.
        """
        declared = [key for key in ('repo', 'gpg') if key in entry]
        if declared:
            fields = ', '.join(f"'{key}'" for key in declared)
            raise ValueError(f"[-] {fields}: cargo installs crates from crates.io or Git; repositories and signing keys do not apply")
        for key in cls.BOOL_FIELDS:
            if key in entry and not isinstance(entry[key], bool):
                raise TypeError(f"[-] Field '{key}' must be true or false")
        features = entry.get('features')
        if features is not None and not (
            isinstance(features, str) or (isinstance(features, list) and all(isinstance(item, str) for item in features))
        ):
            raise TypeError("[-] Field 'features' must be a string or a list of strings")
        for key in ('git', *cls.GIT_REFS):
            if key in entry and (not isinstance(entry[key], str) or not entry[key].strip()):
                raise TypeError(f"[-] Field '{key}' must be a non-empty string")
        refs = [key for key in cls.GIT_REFS if key in entry]
        if refs and 'git' not in entry:
            raise ValueError(f"[-] Field '{refs[0]}' needs 'git'")
        if len(refs) > 1:
            fields = ', '.join(f"'{key}'" for key in refs)
            raise ValueError(f"[-] Fields {fields} conflict: give at most one of 'tag', 'branch', or 'rev'")

    @classmethod
    def exact_version_reason(cls, target_mgr: dict) -> str | None:
        """Return why the entry cannot install an exact version: only a Git source cannot."""
        if target_mgr.get('git'):
            return "a Git source installs only 'latest'"
        return None

    # Usability

    @classmethod
    def status(cls) -> CargoStatus:
        """Return, once per process, whether ``cargo`` is on ``PATH`` and runs."""
        if cls._status is not None:
            return cls._status
        path = shutil.which(cls.NAME)
        if path is None:
            cls._status = CargoStatus(path=None, reason='cargo is not installed')
            return cls._status
        try:
            result = cls._run_read_args([path, '--version'], check=False, timeout=cls.VERSION_TIMEOUT)
        except (OSError, subprocess.SubprocessError) as exc:
            cls._status = CargoStatus(path=path, reason=f"'cargo --version' failed: {exc}")
            return cls._status
        output = f"{result.stdout or ''}\n{getattr(result, 'stderr', None) or ''}"
        if result.returncode != 0:
            cls._status = CargoStatus(path=path, reason=cls._failure_reason(output, result.returncode))
            return cls._status
        version = cls.parse_version(output)
        reason = None if version is not None else 'cargo does not report its version'
        cls._status = CargoStatus(path=path, version=version, reason=reason)
        return cls._status

    @classmethod
    def _failure_reason(cls, output: str, returncode: int) -> str:
        """Return why ``cargo --version`` failed, from its output."""
        lowered = output.lower()
        if 'rustup' in lowered and 'default' in lowered:
            return cls.NO_TOOLCHAIN_REASON
        lines = [line.strip() for line in output.splitlines() if line.strip()]
        detail = lines[-1] if lines else f"exit status {returncode}"
        return f"'cargo --version' failed: {detail}"

    @classmethod
    def available_on_host(cls) -> bool:
        return cls.status().reason is None

    @classmethod
    def unavailable_reason(cls) -> str | None:
        """Return why the manager cannot be used, or ``None`` when it can."""
        return cls.status().reason

    @classmethod
    def version(cls) -> str | None:
        """Return the cargo version (``1.100.1``), or ``None`` when cargo does not run."""
        return cls.status().version

    @classmethod
    def refresh(cls) -> None:
        """Forget the cached status, so cargo is looked up and run again (after a bootstrap)."""
        cls._status = None

    # Commands

    @classmethod
    def _run(cls, args: list[str], *, trace=None):
        """Run ``cargo ARGS`` without a shell; raises :class:`aplet.utils.CommandError` when it fails."""
        command = ['cargo', *args]
        display = subprocess.list2cmdline(command) if os.name == 'nt' else shlex.join(command)
        cls._trace_cmd(display, trace=trace)
        return ut.Shell.run_args([cls.status().path or cls.NAME, *args], display=display)

    @staticmethod
    def _crates(*targets: str) -> list[str]:
        """Return the crate names of ``targets``, each a whitespace-separated list."""
        return [crate for target in targets for crate in shlex.split(target)]

    @staticmethod
    def _features(value) -> list[str]:
        """Return feature names from a list, or from a string separated by commas or spaces."""
        if value is None:
            return []
        if isinstance(value, str):
            return value.replace(',', ' ').split()
        return [str(item) for item in value]

    @classmethod
    def install_args(cls, target_mgr: dict, crates: list[str], *, force: bool = False) -> list[str]:
        """Return the ``cargo install`` arguments for ``crates`` with the options of entry ``target_mgr``."""
        args = ['install']
        if target_mgr.get('locked', True):
            args.append('--locked')
        features = cls._features(target_mgr.get('features'))
        if features:
            args += ['--features', ','.join(features)]
        if target_mgr.get('no_default_features'):
            args.append('--no-default-features')
        if target_mgr.get('git'):
            args += ['--git', target_mgr['git']]
            for ref in cls.GIT_REFS:
                if target_mgr.get(ref):
                    args += [f'--{ref}', target_mgr[ref]]
        if force:
            args.append('--force')
        return args + list(crates)

    @classmethod
    def versioned_target(cls, candidate: str, version: str) -> str:
        """Return ``CRATE@VERSION``; ``candidate`` must name a single crate."""
        return f"{cls._single_package(candidate)}@{version}"

    @classmethod
    def install(cls, *targets) -> None:
        """Install crates with the default options (``cargo install --locked``); used by script actions."""
        crates = cls._crates(*targets)
        if crates:
            cls._run(cls.install_args({}, crates), trace=cls._install_trace(crates))

    @classmethod
    def install_target(
        cls,
        target_mgr: dict,
        candidate: str,
        force: bool = False,
        version: str | None = None,
        replace: bool = False,
    ) -> None:
        """Install the entry's crates; exactly ``version`` (``CRATE@VERSION``) when given.

        ``force`` rebuilds an installed crate (``--force``). ``replace`` needs
        nothing more: cargo replaces an installed crate requested at another
        version, older ones included.

        Raises:
            ValueError: A version was requested for an entry with a Git
                source, or for a candidate with more than one crate.
        """
        crates = cls._crates(candidate)
        if version is not None:
            reason = cls.exact_version_reason(target_mgr)
            if reason is not None:
                raise ValueError(f"[-] {reason}")
            crates = [cls.versioned_target(candidate, version)]
        cls._run(cls.install_args(target_mgr, crates, force=force), trace=cls._install_trace(crates))

    @classmethod
    def uninstall(cls, *targets) -> None:
        """Remove the executables of each crate (``cargo uninstall CRATE...``)."""
        crates = cls._crates(*targets)
        if crates:
            cls._run(['uninstall', *crates], trace=cls._uninstall_trace(crates))

    @classmethod
    def uninstall_target(cls, target_mgr: dict, candidate: str) -> None:
        cls.uninstall(candidate)

    @classmethod
    def upgrade(cls, *targets) -> None:
        """Install the newest version of each crate of ``targets`` over the installed one.

        Raises:
            NotImplementedError: No target was given; cargo cannot upgrade every crate at once.
        """
        crates = cls._crates(*targets)
        if not crates:
            raise NotImplementedError("cargo cannot upgrade every crate at once; name the crates to upgrade")
        cls._run(cls.install_args({}, crates), trace=cls._upgrade_trace)

    @classmethod
    def prepare(cls, target_mgr: dict) -> None:
        """Do nothing: cargo has no repositories or keys to add, and fetches its index itself."""

    @classmethod
    def cleanup(cls, target_mgr: dict, remove_repo: bool = False) -> None:
        """Do nothing: cargo has no repositories to remove."""

    # Installed-state detection

    @classmethod
    def parse_install_list(cls, output: str) -> dict[str, str | None]:
        """Return the crate names of ``cargo install --list`` output with their versions (``v`` dropped).

        Each crate starts an unindented ``NAME vVERSION:`` line (with
        `` (SOURCE)`` before the colon for Git and path installs), followed by
        indented executable names. Empty output means no crates.

        Raises:
            ValueError: An unindented line is not a crate line.
        """
        names: dict[str, str | None] = {}
        for line in (output or '').splitlines():
            if not line.strip() or line[0].isspace():
                continue
            match = cls.LIST_LINE.match(line.rstrip())
            if match is None:
                raise ValueError(f"[-] Unexpected 'cargo install --list' line: {line.strip()!r}")
            names[match.group('name')] = match.group('version')
        return names

    @classmethod
    def read_installed(cls, scope: Hashable = None) -> dict[str, str | None]:
        """Return the installed crate names with their versions, from one ``cargo install --list``."""
        result = cls._run_read_args([cls.status().path or cls.NAME, 'install', '--list'])
        return cls.parse_install_list(result.stdout)

    @classmethod
    def installed_in(cls, packages: set[str], target_mgr: dict, candidate: str) -> bool:
        return cls._all_installed(packages, candidate)

    @classmethod
    def _query_installed_target(cls, target_mgr: dict, candidate: str) -> bool | None:
        try:
            return cls.installed_in(cls.read_installed(), target_mgr, candidate)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            logger.debug(f"Unable to list the installed cargo crates: {exc}")
            return None


@dataclass(frozen=True)
class InstallResult:
    """What a manager reports about a finished install.

    Attributes:
        destination: Directory the app was installed or extracted into, or
            ``None`` when the method has no such directory. Post-install
            scripts read it through the ``{{install:destination}}`` placeholder.
    """

    destination: Path | None = None


class ManagerError(RuntimeError):
    """A manager operation failed for a known reason; the message explains it without a traceback."""


class ManualStepRequired(ManagerError):
    """The install needs a step the user runs by hand, such as a Windows installer without declared arguments."""


@dataclass(frozen=True)
class GitnestStatus:
    """Whether the gitnest CLI on this host is usable by Aplet.

    Attributes:
        path: Resolved ``gitnest`` executable, or ``None`` when it is not on ``PATH``.
        version: Version reported by ``gitnest --yaml --version``, when known.
        schema: YAML schema number reported by gitnest, when known.
        reason: Why the manager is unavailable, or ``None`` when it is usable.
    """

    path: str | None
    version: str | None = None
    schema: int | None = None
    reason: str | None = None


@dataclass(frozen=True)
class GitnestTag:
    """One installed tag of a repository, as gitnest records it.

    Attributes:
        active: Whether it owns the launchers.
        switchable: Whether gitnest can switch to and from it: every record
            of the tag is an archive, AppImage, or standalone executable.
        destination: Directory the tag is installed in, when recorded.
    """

    active: bool
    switchable: bool
    destination: str | None = None


class Gitnest(_PackageManager):
    """Install release assets from GitHub, GitLab, and other forges through the gitnest CLI.

    An inventory entry names the repository as ``candidate``
    (``PROVIDER/OWNER/REPO``; owners may be nested groups) with optional
    ``asset`` (an extension such as ``.tar.gz`` or a pattern such as
    ``*musl*.tar.gz``), ``asset_name`` (substrings the asset must contain, or
    must not contain with a leading ``^``; each one becomes gitnest
    ``--asset-name``), and ``links`` (launchers; none when absent). A link is
    ``NAME:PATH``, or ``NAME`` alone, which gitnest resolves to the executable
    named ``NAME`` (ignoring case, ``.AppImage``, and Windows suffixes such as
    ``.exe``), else to the only executable it detects. Install kinds without
    launchers, such as Windows installers, ignore links. gitnest gives Linux
    menu shortcuts the app's icon, and reads ``GH_TOKEN``/``GITHUB_TOKEN``/
    ``GITLAB_TOKEN`` from the environment Aplet passes on unchanged. A
    requested version is the release tag (see
    ``managers.gitnest.versions`` in the inventory); the latest stable
    release when none is requested. Aplet calls ``gitnest`` without a shell, with stdin closed so gitnest
    never asks a question, and reads the documented ``--yaml`` output (schema
    :attr:`SUPPORTED_SCHEMAS`). The manager is available only when gitnest is on
    ``PATH`` with at least :attr:`MIN_VERSION`.

    ``.deb``/``.rpm`` assets come back as a handoff: Aplet installs or removes
    the package with its own apt, dnf, or zypper manager and then confirms the
    step with gitnest. gitnest never runs Windows installers either: on Windows,
    an entry's ``windows_installer`` mapping requests the installer asset
    (``asset``), and Aplet runs the handed-off installer with its declared
    ``args`` (within :attr:`WINDOWS_INSTALLER_TIMEOUT`), then confirms it with
    gitnest (``--program`` when declared). Without ``args`` the install stops at
    a manual step that shows gitnest's command. After every reported success,
    Aplet checks that gitnest recorded the repository. gitnest keeps several
    installed versions per app; an app counts as installed with any of them,
    active or inactive, and uninstalling removes all of them in one
    ``gitnest uninstall -y`` call. Installing another version keeps the
    installed ones (:attr:`SWITCH_IN_PLACE`): see :meth:`install_target`. Programs installed by Windows installers stay
    on the system, which is reported as a warning.

    On Windows, a ``gitnest`` batch script (``.bat``/``.cmd``, such as a
    pyenv-win shim) is skipped in favor of a ``gitnest.exe`` later on ``PATH``,
    because arguments cannot pass through ``cmd.exe`` unchanged.

    gitnest is published on PyPI; when it is missing, an inventory app named
    ``gitnest`` (the bundled one installs it through pipx) lets Aplet install
    it first with ``aplet install --needed``. :meth:`refresh` forgets the
    cached status after such an install.
    """

    NAME = 'gitnest'
    # 0.7.0 hands Windows installers off and fails installs that record nothing.
    MIN_VERSION = (0, 7, 0)
    SUPPORTED_SCHEMAS = frozenset({2})
    # The first launch of a freshly installed gitnest can be slow (on Windows the
    # new executable is scanned before it runs); later queries take under a second.
    VERSION_TIMEOUT = 30
    SUPPORTS_VERSION = True
    # Switches act on gitnest's installed versions (see install_target()).
    SWITCH_IN_PLACE = True
    # Install kinds that gitnest can switch between; other kinds are removed before another version installs.
    SWITCHABLE_KINDS = frozenset({'archive', 'appimage', 'windows_executable'})
    ENTRY_KEYS = frozenset({'candidate', 'asset', 'asset_name', 'links', 'windows_installer'})
    WINDOWS_INSTALLER_KEYS = frozenset({'asset', 'args', 'program'})
    # Seconds Aplet waits for a Windows installer before stopping it.
    WINDOWS_INSTALLER_TIMEOUT = 1800
    SYSTEM_PACKAGE_MANAGERS = ('apt', 'dnf', 'zypper')
    WINDOWS_INSTALLER_KIND = 'windows_installer'
    _status: GitnestStatus | None = None
    _records: dict[tuple[str, str, str], list[dict]] | None = None

    # Entry validation and targets

    @classmethod
    def validate_entry(cls, entry: dict) -> None:
        """Check a ``gitnest`` inventory entry.

        ``asset_name`` must be a list of non-empty strings without ``/``, none
        of them a bare ``^``. Each link is ``NAME`` (no path separator) or
        ``NAME:PATH`` (both parts non-empty). ``windows_installer`` is a mapping
        with a required ``asset`` (without ``/``) and optional non-empty string
        ``args`` and ``program``.

        Raises:
            TypeError: A field has the wrong type.
            ValueError: ``candidate`` is missing or not ``PROVIDER/OWNER/REPO``,
                an ``asset_name`` item, a link, or ``windows_installer`` is malformed, the entry uses
                the removed ``tag`` key, or it has unknown keys.
        """
        if 'tag' in entry:
            raise ValueError(
                "[-] 'tag' is no longer supported: declare app 'versions' and 'default_version' "
                "(the version is the release tag), and map them with 'managers.gitnest.versions' when the tag differs"
            )
        unknown = sorted(set(entry) - cls.ENTRY_KEYS)
        if unknown:
            raise ValueError(f"[-] Unknown key(s): {', '.join(unknown)}; allowed: {', '.join(sorted(cls.ENTRY_KEYS))}")
        candidate = entry.get('candidate')
        if not isinstance(candidate, str) or not candidate.strip():
            raise ValueError("[-] 'candidate' is required and names the repository as PROVIDER/OWNER/REPO")
        cls.split_candidate(candidate)
        asset = entry.get('asset')
        if asset is not None and (not isinstance(asset, str) or not asset.strip()):
            raise TypeError("[-] 'asset' must be a non-empty string")
        if asset is not None and '/' in asset:
            raise ValueError("[-] 'asset' is an extension such as '.tar.gz' or a file name pattern, without '/'")
        asset_names = entry.get('asset_name')
        if asset_names is not None:
            if not isinstance(asset_names, list) or not all(isinstance(item, str) for item in asset_names):
                raise TypeError("[-] 'asset_name' must be a list of strings, for example ['^desktop', 'musl']")
            invalid = [repr(item) for item in asset_names if not item.strip() or item.strip() == '^' or '/' in item]
            if invalid:
                raise ValueError(
                    f"[-] Invalid asset_name item(s): {', '.join(invalid)}; each item is a non-empty "
                    "file name substring without '/', with a leading '^' to exclude it"
                )
        links = entry.get('links')
        if links is not None:
            if not isinstance(links, list) or not all(isinstance(link, str) for link in links):
                raise TypeError("[-] 'links' must be a list of 'NAME' or 'NAME:PATH' strings")
            invalid = [repr(link) for link in links if not cls._valid_link(link)]
            if invalid:
                raise ValueError(f"[-] Invalid link(s): {', '.join(invalid)}; a link is NAME or NAME:PATH")
        installer = entry.get('windows_installer')
        if installer is not None:
            cls._validate_windows_installer(installer)

    @classmethod
    def _validate_windows_installer(cls, installer: object) -> None:
        if not isinstance(installer, dict):
            raise TypeError("[-] 'windows_installer' must be a mapping with 'asset' and optional 'args' and 'program'")
        unknown = sorted(set(installer) - cls.WINDOWS_INSTALLER_KEYS)
        if unknown:
            raise ValueError(
                f"[-] Unknown key(s) in 'windows_installer': {', '.join(unknown)}; "
                f"allowed: {', '.join(sorted(cls.WINDOWS_INSTALLER_KEYS))}"
            )
        asset = installer.get('asset')
        if not isinstance(asset, str) or not asset.strip():
            raise ValueError("[-] 'windows_installer' needs 'asset', the installer's extension or pattern such as '*Setup*.exe'")
        if '/' in asset:
            raise ValueError("[-] 'windows_installer' 'asset' is an extension or a file name pattern, without '/'")
        for key in ('args', 'program'):
            value = installer.get(key)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise TypeError(f"[-] 'windows_installer' '{key}' must be a non-empty string")

    @staticmethod
    def _valid_link(link: str) -> bool:
        """Return whether ``link`` is ``NAME`` (without a path separator) or ``NAME:PATH``."""
        if ':' in link:
            return all(part.strip() for part in link.split(':', 1))
        return bool(link.strip()) and '/' not in link and '\\' not in link

    @staticmethod
    def split_candidate(candidate: str) -> tuple[str, str, str]:
        """Return ``(provider, owner, repo)`` from ``PROVIDER/OWNER/REPO``; nested owners keep their ``/``.

        Raises:
            ValueError: The candidate has fewer than three non-empty parts.
        """
        parts = candidate.strip().strip('/').split('/')
        if len(parts) < 3 or not all(part.strip() for part in parts) or '-' in parts:
            raise ValueError(f"[-] 'candidate' must be PROVIDER/OWNER/REPO, got '{candidate}'")
        return parts[0], '/'.join(parts[1:-1]), parts[-1]

    @classmethod
    def release_target(cls, target_mgr: dict, tag: str | None = None, *, windows: bool | None = None) -> str:
        """Return the gitnest release target for an entry, always in the nested ``REPO/-`` form.

        Args:
            target_mgr: The ``gitnest`` entry (``candidate`` and optional ``asset``
                and ``windows_installer``).
            tag: Release tag; the latest stable release when ``None``.
            windows: Whether the host is Windows; detected when ``None``. On
                Windows, ``windows_installer.asset`` replaces ``asset``, which
                requests the installer from gitnest.

        The ``-`` separator keeps nested groups and tags containing ``/``
        unambiguous; gitnest reads ``github/o/r/-`` like ``github/o/r``.
        """
        if windows is None:
            windows = cls._on_windows()
        installer = target_mgr.get('windows_installer') if windows else None
        selector = installer.get('asset') if isinstance(installer, dict) else target_mgr.get('asset')
        target = f"{str(target_mgr['candidate']).strip().strip('/')}/-"
        for part in (tag, selector):
            if part:
                target += f"/{part}"
        return target

    @staticmethod
    def _on_windows() -> bool:
        """Return whether Aplet runs on Windows (a method, so tests can stand in for another host)."""
        return os.name == 'nt'

    @staticmethod
    def _link_args(links: list[str] | None) -> list[str]:
        if not links:
            return ['--no-links']
        args: list[str] = []
        for link in links:
            args += ['-l', link]
        return args

    # Running gitnest

    @classmethod
    def _run(cls, *args: str, trace: str | None = None, leading_yaml: bool = False) -> dict | list:
        """Run ``gitnest ARGS --yaml -q`` and return the parsed YAML document.

        stdin is closed so gitnest never waits for an answer. gitnest's stderr
        (errors and hints) is reported to the run like any command output, and
        its last line is part of the error. A call with ``trace`` changes the
        system; one without it is a read-only check.

        Args:
            leading_yaml: Pass ``--yaml`` before the command, for commands
                without their own option (``release latest``), which print a
                YAML list.

        Raises:
            aplet.utils.CommandError: gitnest exited with a non-zero status.
            ValueError: gitnest printed no YAML mapping (no YAML list either,
                with ``leading_yaml``).
        """
        status = cls.status()
        if leading_yaml:
            cmd = [status.path or 'gitnest', '--yaml', *args, '-q']
        else:
            cmd = [status.path or 'gitnest', *args, '--yaml', '-q']
        display = shlex.join(['gitnest', *args])
        if trace:
            logger.info(f"{trace} ({display})")
        else:
            logger.trace(f"cmd: {display}")
        if trace:
            result = ut.Shell.run_args(cmd, display=display, check=False)
        else:
            with session.read_only():
                result = ut.Shell.run_args(cmd, display=display, check=False)
        if result.returncode != 0:
            raise ut.CommandError(
                result.returncode, cmd, output=result.stdout, stderr=getattr(result, 'stderr', None), display=display
            )
        document = ut.Yaml.loads(result.stdout or '')
        if not isinstance(document, (dict, list) if leading_yaml else dict):
            raise ValueError(f"[-] gitnest returned no YAML document for '{display}'")
        return document

    @classmethod
    def status(cls) -> GitnestStatus:
        """Return, once per process, whether gitnest is on ``PATH`` with a supported version and schema."""
        if cls._status is not None:
            return cls._status
        path = shutil.which('gitnest')
        if path is None:
            cls._status = GitnestStatus(path=None, reason='gitnest is not installed')
            return cls._status
        if cls._on_windows() and Path(path).suffix.lower() in {'.bat', '.cmd'}:
            # cmd.exe rewrites arguments (^, %, &) on the way through a batch script.
            executable = shutil.which('gitnest.exe')
            if executable is None:
                cls._status = GitnestStatus(
                    path=None,
                    reason=(
                        f"'{path}' is a batch script, and arguments cannot reach gitnest through it unchanged; "
                        "install gitnest with 'aplet install gitnest' (pipx)"
                    ),
                )
                return cls._status
            logger.debug(f"Using {executable} instead of the batch script {path}")
            path = executable
        try:
            result = subprocess.run(
                [path, '--yaml', '--version'],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, check=False, timeout=cls.VERSION_TIMEOUT,
            )
            document = ut.Yaml.loads(result.stdout or '') if result.returncode == 0 else None
        except subprocess.TimeoutExpired:
            cls._status = GitnestStatus(
                path=path, reason=f"'gitnest --yaml --version' did not answer within {cls.VERSION_TIMEOUT} seconds"
            )
            return cls._status
        except (OSError, subprocess.SubprocessError, yaml.YAMLError) as exc:
            logger.debug(f"Unable to query gitnest version: {exc}")
            document = None
        required = '.'.join(map(str, cls.MIN_VERSION))
        if not isinstance(document, dict) or 'version' not in document:
            cls._status = GitnestStatus(path=path, reason=f"gitnest does not report its version; gitnest {required} or later is required")
            return cls._status
        version = str(document['version'])
        schema = document.get('yaml_schema')
        if cls._version_tuple(version) < cls.MIN_VERSION:
            reason = f"gitnest {version} is too old; gitnest {required} or later is required"
        elif schema not in cls.SUPPORTED_SCHEMAS:
            supported = ', '.join(map(str, sorted(cls.SUPPORTED_SCHEMAS)))
            reason = f"gitnest {version} uses YAML schema {schema}; Aplet reads schema {supported}"
        else:
            reason = None
        cls._status = GitnestStatus(path=path, version=version, schema=schema, reason=reason)
        return cls._status

    @staticmethod
    def _version_tuple(version: str) -> tuple[int, ...]:
        numbers = re.findall(r'\d+', version.split('+', 1)[0])
        return tuple(int(number) for number in numbers[:3]) if numbers else (0,)

    @classmethod
    def available_on_host(cls) -> bool:
        return cls.status().reason is None

    @classmethod
    def unavailable_reason(cls) -> str | None:
        """Return why the manager cannot be used, or ``None`` when it can."""
        return cls.status().reason

    @classmethod
    def version(cls) -> str | None:
        return cls.status().version

    @classmethod
    def executable_path(cls) -> str | None:
        """Return the gitnest executable Aplet runs, which on Windows may differ from the first ``gitnest`` on ``PATH``."""
        return cls.status().path

    # Install records

    @classmethod
    def _load_records(cls) -> dict[tuple[str, str, str], list[dict]]:
        """Return gitnest's install records indexed by ``(provider, owner, repo)``, loaded once per process."""
        if cls._records is not None:
            return cls._records
        document = cls._run('list', '--installed')
        records: dict[tuple[str, str, str], list[dict]] = {}
        for provider in document.get('providers') or []:
            for owner in provider.get('owners') or []:
                for repo in owner.get('repos') or []:
                    key = (str(provider.get('name')), str(repo.get('owner', owner.get('name'))), str(repo.get('name')))
                    for tag in repo.get('tags') or []:
                        for item in tag.get('items') or []:
                            if item.get('installed'):
                                records.setdefault(key, []).append({'name': tag.get('name'), **item})
        cls._records = records
        return records

    @classmethod
    def clear_cache(cls) -> None:
        """Forget the cached install records so the next lookup asks gitnest again."""
        cls._records = None

    @classmethod
    def refresh(cls) -> None:
        """Forget the cached status and install records, so gitnest is looked up and queried again."""
        cls._status = None
        cls._records = None

    @classmethod
    def is_installed_target(cls, target_mgr: dict, candidate: str) -> bool | None:
        key = cls.split_candidate(str(target_mgr.get('candidate') or candidate))
        return bool(cls._load_records().get(key))

    @classmethod
    def prefetch_installed(cls, entries: list[tuple[dict, str]]) -> None:
        """Load gitnest's install records, which answer every gitnest check (see :meth:`_load_records`)."""
        cls._load_records()

    @classmethod
    def installed_versions(cls, target_mgr: dict, candidate: str) -> list[InstalledVersion] | None:
        """Return one entry per installed tag of the entry's repository, the active one first.

        The package is the ``PROVIDER/OWNER/REPO`` repository and the version
        the tag as gitnest writes it. Reuses the records read to tell whether
        the app is installed, so no other gitnest command runs.
        """
        key = cls.split_candidate(str(target_mgr.get('candidate') or candidate))
        package = '/'.join(key)
        tags: dict[str, bool] = {}
        for item in cls._load_records().get(key) or []:
            tag = str(item.get('name') or '')
            if tag:
                tags[tag] = tags.get(tag, False) or bool(item.get('active'))
        ordered = [tag for tag, active in tags.items() if active] + [tag for tag, active in tags.items() if not active]
        return [InstalledVersion(cls.NAME, package, tag, active=tags[tag]) for tag in ordered]

    # Install and uninstall

    @classmethod
    def prepare(cls, target_mgr: dict) -> None:
        return

    @classmethod
    def cleanup(cls, target_mgr: dict, remove_repo: bool = False) -> None:
        return

    @classmethod
    def _system_manager(cls, name: str) -> type[_PackageManager]:
        manager = MANAGERS.get(name) if name in cls.SYSTEM_PACKAGE_MANAGERS else None
        if manager is None or not manager.available_on_host():
            raise RuntimeError(f"[-] gitnest handed off a system package for '{name}', which is not available on this host")
        return manager

    @staticmethod
    def _repo_key_of_target(target: str) -> tuple[str, str, str] | None:
        """Return ``(provider, owner, repo)`` of a release target, or ``None`` when it cannot be told."""
        text = target.strip().strip('/')
        head = text.split('/-/', 1)[0] if '/-/' in text else text[:-2] if text.endswith('/-') else '/'.join(text.split('/')[:3])
        try:
            return Gitnest.split_candidate(head)
        except ValueError:
            return None

    @staticmethod
    def _exit_code_text(code: int) -> str:
        """Return ``exit code N``, with its 32-bit hexadecimal form for Windows status codes."""
        text = f"exit code {code}"
        if code < 0 or code >= 0x80000000:
            text += f" (0x{code & 0xFFFFFFFF:08X})"
        return text

    @staticmethod
    def _stop_process_tree(process: subprocess.Popen) -> None:
        """Stop ``process`` and the processes it started (``taskkill /T`` on Windows)."""
        if Gitnest._on_windows():
            subprocess.run(
                ['taskkill', '/T', '/F', '/PID', str(process.pid)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
            )
        if process.poll() is None:
            process.kill()
        process.wait()

    @classmethod
    def _run_windows_installer(cls, path: str, args: str) -> None:
        """Run a downloaded Windows installer with ``args``, waiting at most :attr:`WINDOWS_INSTALLER_TIMEOUT`.

        ``args`` is passed exactly as written, after the quoted file
        (``msiexec /i FILE ARGS`` for ``.msi``), without a shell, because
        installers parse their own command lines.

        Raises:
            ManagerError: The installer exited with an error or did not finish in time.
        """
        name = Path(path).name
        quoted = subprocess.list2cmdline([path])
        command = f"msiexec /i {quoted} {args}" if path.lower().endswith('.msi') else f"{quoted} {args}"
        logger.info(f"Running the installer {name} ({command})")
        started = ut.Shell.start(command, display=command)
        process = started.process
        try:
            started.wait(timeout=cls.WINDOWS_INSTALLER_TIMEOUT)
            code = started.finish().returncode
        except subprocess.TimeoutExpired:
            cls._stop_process_tree(process)
            started.finish()
            minutes = cls.WINDOWS_INSTALLER_TIMEOUT // 60
            raise ManagerError(
                f"[-] The installer {name} did not finish within {minutes} minutes and was stopped; "
                "the program may be partly installed"
            ) from None
        except KeyboardInterrupt:
            cls._stop_process_tree(process)
            started.finish()
            raise
        if code != 0:
            raise ManagerError(f"[-] The installer {name} failed with {cls._exit_code_text(code)}")

    @classmethod
    def _complete_installer_handoff(cls, document: dict, windows_installer: dict | None) -> None:
        """Run a handed-off Windows installer with the entry's ``args``, then confirm it with gitnest.

        Raises:
            ManualStepRequired: The entry declares no ``args``; the message shows gitnest's command.
            ManagerError: The installer failed or did not finish in time.
        """
        download = document['download']
        path = str(download['path'])
        installer = windows_installer or {}
        args = installer.get('args')
        if not args:
            command = (document.get('handoff') or {}).get('command') or path
            raise ManualStepRequired(
                f"[-] gitnest downloaded the Windows installer {Path(path).name}, and the entry declares no "
                f"'windows_installer' 'args' to run it unattended. Run it by hand; once confirmed, the app counts "
                f"as installed:\n    {command}"
            )
        cls._run_windows_installer(path, str(args))
        confirm = ['install', '--confirm', path]
        if download.get('source_url'):
            confirm += ['--origin', str(download['source_url'])]
        if installer.get('program'):
            confirm += ['--program', str(installer['program'])]
        cls._run(*confirm, trace=f"Recording {Path(path).name} with gitnest")

    @classmethod
    def _install(
        cls,
        target: str,
        links: list[str] | None = None,
        asset_names: list[str] | None = None,
        *,
        repo_key: tuple[str, str, str] | None = None,
        windows_installer: dict | None = None,
        update: bool = False,
    ) -> InstallResult:
        """Run ``gitnest install -D TARGET`` and complete a handoff.

        A ``.deb``/``.rpm`` handoff is installed with Aplet's own package
        manager and a Windows installer handoff is run with
        ``windows_installer['args']``; both are then confirmed with gitnest.
        Every success is checked against gitnest's install records.

        Args:
            target: Release target from :meth:`release_target`.
            links: Launchers, each ``NAME`` or ``NAME:PATH``; ``--no-links`` when empty.
            asset_names: Asset name filters, each passed as ``--asset-name``.
            repo_key: ``(provider, owner, repo)`` that gitnest must record; taken
                from ``target`` when ``None``.
            windows_installer: The entry's ``windows_installer`` mapping, if any.
            update: Install beside the repository's installed versions and
                make the new one active (``gitnest install --update -D``).

        Raises:
            subprocess.CalledProcessError: A gitnest or package manager command failed.
            ManagerError: An installer failed, a manual step is needed, or
                gitnest reported success without recording the repository.
        """
        filters: list[str] = []
        for item in asset_names or ():
            filters += ['--asset-name', item]
        key = repo_key or cls._repo_key_of_target(target)
        try:
            document = cls._run(
                'install', *(['--update'] if update else []), '-D', target, *filters, *cls._link_args(links),
                trace=f"Installing {target}",
            )
            handoff = document.get('handoff')
            result = InstallResult()
            if handoff and handoff.get('kind', 'system_package') == cls.WINDOWS_INSTALLER_KIND:
                cls._complete_installer_handoff(document, windows_installer)
            elif handoff:
                download = document['download']
                package = str(download['path'])
                manager = cls._system_manager(str(handoff['package_manager']))
                manager.install(shlex.quote(package))
                confirm = ['install', '--confirm', package]
                if download.get('source_url'):
                    confirm += ['--origin', str(download['source_url'])]
                cls._run(*confirm, trace=f"Recording {Path(package).name} with gitnest")
            else:
                installed = document.get('install') or (document.get('update') or {}).get('install') or {}
                destination = installed.get('destination')
                result = InstallResult(Path(destination) if destination else None)
            cls.clear_cache()
            if key is not None and not cls._load_records().get(key):
                raise ManagerError(
                    f"[-] gitnest reported success for '{target}' but has no install record for '{'/'.join(key)}'"
                )
            return result
        finally:
            cls.clear_cache()

    @classmethod
    def install_target(
        cls, target_mgr: dict, candidate: str, force: bool = False, version: str | None = None, replace: bool = False
    ) -> InstallResult:
        """Install the entry's release asset; ``version`` is the release tag (latest stable when ``None``).

        The entry's ``asset_name`` filters and ``links`` are passed to gitnest
        unchanged; on Windows, ``windows_installer`` requests and runs the
        installer. When gitnest already has versions of the repository, the
        install acts on them instead of installing over them, whatever
        ``replace`` says:

        - the requested tag is installed but inactive: ``gitnest switch``
          makes it active, with the entry's links (nothing to do for entries
          without links, which have no active version);
        - it is not installed: ``gitnest install --update -D`` installs it
          beside the others and makes it active;
        - it is the active tag: nothing to do, unless ``force``, which removes
          that tag (``gitnest uninstall --tag``) and installs it again.

        Without ``version``, the requested tag is the newest stable release
        (``gitnest release latest``). Versions that gitnest cannot switch
        between (system packages, Windows installers) are all removed first,
        then the requested one is installed. Afterwards the requested tag
        must be installed, and active when the entry has links.

        Raises:
            subprocess.CalledProcessError: A gitnest or package manager command failed.
            ManagerError: An installer failed, a manual step is needed, or
                gitnest's records do not show the requested tag afterwards.
        """
        key = cls.split_candidate(str(target_mgr['candidate']))
        links = target_mgr.get('links')

        def install(tag: str | None, *, update: bool = False) -> InstallResult:
            return cls._install(
                cls.release_target(target_mgr, tag=tag),
                links,
                target_mgr.get('asset_name'),
                repo_key=key,
                windows_installer=target_mgr.get('windows_installer'),
                update=update,
            )

        installed = cls._installed_tags(key)
        if not installed:
            return install(version)
        if not all(tag.switchable for tag in installed.values()):
            cls._uninstall_repo(*key)
            return install(version)
        repo_key = '/'.join(key)
        tag = version or cls._latest_tag(target_mgr)
        current = installed.get(tag)
        result = InstallResult()
        if current is None:
            result = install(tag, update=True)
        elif not current.active and links:
            try:
                cls._run('switch', repo_key, tag, *cls._link_args(links), trace=f"Activating {repo_key} {tag}")
            finally:
                cls.clear_cache()
        elif current.active and force:
            try:
                cls._run('uninstall', repo_key, '--tag', tag, '-y', trace=f"Removing {repo_key} {tag} to reinstall it")
            finally:
                cls.clear_cache()
            result = install(tag, update=len(installed) > 1)
        checked = cls._check_tag(key, tag, active=bool(links))
        if result.destination is None and checked.destination:
            result = InstallResult(Path(checked.destination))
        return result

    @classmethod
    def _installed_tags(cls, key: tuple[str, str, str]) -> dict[str, 'GitnestTag']:
        """Return the installed tags of repository ``key`` from gitnest's records (read once per command)."""
        tags: dict[str, GitnestTag] = {}
        for item in cls._load_records().get(key) or []:
            name = str(item.get('name') or '')
            if not name:
                continue
            seen = tags.get(name, GitnestTag(active=False, switchable=True))
            tags[name] = GitnestTag(
                active=seen.active or bool(item.get('active')),
                switchable=seen.switchable and item.get('kind') in cls.SWITCHABLE_KINDS,
                destination=seen.destination or item.get('destination') or None,
            )
        return tags

    @classmethod
    def _latest_tag(cls, target_mgr: dict) -> str:
        """Return the tag of the newest stable release of the entry's repository (``gitnest release latest``).

        Raises:
            aplet.utils.CommandError: gitnest could not tell it.
            ValueError: gitnest's answer names no tag.
        """
        target = f"{str(target_mgr['candidate']).strip().strip('/')}/-"
        document = cls._run('release', 'latest', target, leading_yaml=True)
        releases = document if isinstance(document, list) else [document]
        tag = releases[0].get('tag_name') if releases and isinstance(releases[0], dict) else None
        if not tag:
            raise ValueError(f"[-] gitnest named no latest release for '{target}'")
        return str(tag)

    @classmethod
    def _check_tag(cls, key: tuple[str, str, str], tag: str, *, active: bool) -> 'GitnestTag':
        """Return ``tag`` of repository ``key`` from gitnest's records; it must be installed, and active when ``active``.

        Raises:
            ManagerError: The records do not show it so.
        """
        current = cls._installed_tags(key).get(tag)
        if current is None or (active and not current.active):
            state = 'installed' if current is None else 'active'
            raise ManagerError(f"[-] gitnest does not show '{'/'.join(key)}' {tag} as {state} after the install")
        return current

    @classmethod
    def install(cls, *targets: str) -> None:
        """Install each gitnest release target without launchers (used by script actions).

        A Windows installer handed off here stops at the manual step, since
        script actions declare no installer arguments.
        """
        for target in targets:
            cls._install(target)

    @classmethod
    def _uninstall_repo(cls, provider: str, owner: str, repo: str) -> None:
        repo_key = f"{provider}/{owner}/{repo}"
        records = cls._load_records().get((provider, owner, repo), [])
        if not records:
            logger.warning(f"gitnest has no install record for '{repo_key}'")
            return
        try:
            # One call removes every version, so gitnest never promotes a version that is removed next.
            document = cls._run('uninstall', repo_key, '-y', trace=f"Removing {repo_key}")
            for removed in document.get('removed') or []:
                handoff = removed.get('handoff')
                if not handoff:
                    continue
                install_id = str(removed['install_id'])
                manager = cls._system_manager(str(handoff['package_manager']))
                manager.uninstall(shlex.quote(str(handoff['package_name'])))
                cls._run('uninstall', '--confirm', repo_key, '--id', install_id, trace=f"Confirming removal of {repo_key}")
            if any(record.get('kind') == cls.WINDOWS_INSTALLER_KIND for record in records):
                logger.warning(
                    f"'{repo_key}' was installed by a Windows installer: the program is still on the system; "
                    "remove it from Windows Settings > Apps"
                )
        finally:
            cls.clear_cache()

    @classmethod
    def uninstall_target(cls, target_mgr: dict, candidate: str) -> None:
        cls._uninstall_repo(*cls.split_candidate(str(target_mgr.get('candidate') or candidate)))

    @classmethod
    def uninstall(cls, *targets: str) -> None:
        """Remove every installed version of each ``PROVIDER/OWNER/REPO`` target (used by script actions)."""
        for target in targets:
            cls._uninstall_repo(*cls.split_candidate(target))


MANAGERS = {
    'apt': Apt,
    'pacman': Pacman,
    'yay': Yay,
    'yum': Yum,
    'dnf': Dnf,
    'zypper': Zypper,
    'apk': Apk,
    'brew': Brew,
    'choco': Choco,
    'scoop': Scoop,
    'winget': Winget,
    'flatpak': Flatpak,
    'snap': Snap,
    'npm': Npm,
    'pip': Pip,
    'pipx': Pipx,
    'cargo': Cargo,
    'gitnest': Gitnest,
}

class PackageManger:
    
    MANAGER: type[_PackageManager] | None = None

    @staticmethod
    def _manager() -> type[_PackageManager]:
        if PackageManger.MANAGER is not None:
            return PackageManger.MANAGER
        return MANAGERS[get_installed_manager()]

    def list_gpg():
        """List currently installed GPG keys"""
        return PackageManger._manager().list_gpg()

    def add_gpg(url: str):
        """Adds a GPG key from the package manager configuration"""
        PackageManger._manager().add_gpg(url)

    def remove_gpg(target: str | int):
        """Removes a GPG key from the package manager configuration
        target is str (to look up the gpg, or index obtained from self.list_gpg())
        """
        PackageManger._manager().remove_gpg(target)

    def list_repos():
        """Returns active repos defined in the package manager configuration"""
        return PackageManger._manager().list_repos()

    def add_repo(repo: str):
        """Adds a new repo to the package manager configuartion"""
        PackageManger._manager().add_repo(repo)

    def remove_repo(target: str | int):
        """Removes a repo from the package manager configuration
        target is str (to look up the repo, or index obtained from self.list_repos())
        """
        PackageManger._manager().remove_repo(target)

    def prepare(target_mgr: dict[str, str]) -> None:
        """Prepares package manager state before installation"""
        PackageManger._manager().prepare(target_mgr)

    def cleanup(target_mgr: dict[str, str], remove_repo: bool = False) -> None:
        """Cleans package manager state after uninstallation"""
        PackageManger._manager().cleanup(target_mgr, remove_repo=remove_repo)

    def update():
        """Refresh the default manager's package sources; installed software keeps its version"""
        PackageManger._manager().update()

    def upgrade(*targets):
        """Install newer versions of installed software through the default manager"""
        PackageManger._manager().upgrade(*targets)

    def install(*targets):
        """Runs the package manager install command to install target app"""
        PackageManger._manager().install(*targets)

    def install_target(target_mgr: dict[str, str], candidate: str, force: bool = False, version: str | None = None) -> None:
        """Runs the package manager install command for a manager-specific target config"""
        PackageManger._manager().install_target(target_mgr, candidate, force=force, version=version)

    def uninstall(*targets) -> Never:
        """Runs the package manager command to uninstall target app(s)"""
        PackageManger._manager().uninstall(*targets)

    def uninstall_target(target_mgr: dict[str, str], candidate: str) -> None:
        """Runs the package manager uninstall command for a manager-specific target config"""
        PackageManger._manager().uninstall_target(target_mgr, candidate)
