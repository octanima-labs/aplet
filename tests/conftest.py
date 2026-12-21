import copy
import importlib
import os
import pkgutil
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest


posix_only = pytest.mark.skipif(sys.platform == 'win32', reason='needs a POSIX host (bash, permissions, process groups)')
"""Mark a test that checks POSIX behavior itself and cannot run on Windows.

Prefer :func:`fake_platform` when the test only needs Aplet to *believe* it
runs on a POSIX host.
"""

PLATFORM_MODULES = ('elevation', 'managers', 'session_log', 'sysinfo', 'utils')
"""Aplet modules that read ``os.name``, ``os.geteuid``, or ``os.killpg``; :func:`fake_platform` patches each one."""

REGULAR_USER_EUID = 1000


def completed(stdout: str = '', stderr: str = '', returncode: int = 0):
    return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=returncode)


@pytest.fixture
def fake_platform(monkeypatch):
    """Return ``pin(system, *, euid=None)``, which makes Aplet see ``system`` as its host platform.

    ``system`` is a ``platform.system()`` value: ``'Linux'``, ``'Darwin'``, or
    ``'Windows'``. ``pin`` patches ``platform.system`` and gives each module of
    :data:`PLATFORM_MODULES` its own copy of ``os`` with the matching ``name``
    (``'posix'`` or ``'nt'``). On POSIX the copy's ``geteuid`` returns
    ``euid`` (a regular user by default) and ``killpg`` exists; on Windows
    both are absent, as they are there.

    The global ``os``, ``sys.platform``, and :mod:`pathlib` stay untouched, so
    paths keep the host's flavor. Call ``pin`` after the ``modules`` fixture
    has imported Aplet: it patches the modules loaded at call time.

    Pinning Windows on another host suits tests that replace command
    execution: real command output would be decoded with the ``oem`` codec,
    which exists on Windows only.
    """

    def pin(system: str, *, euid: int | None = None) -> None:
        windows = system == 'Windows'
        if windows and euid is not None:
            raise ValueError('Windows has no effective user ID')
        monkeypatch.setattr('platform.system', lambda: system)
        for name in PLATFORM_MODULES:
            module = importlib.import_module(f'aplet.{name}')
            fake_os = types.ModuleType('os')
            fake_os.__dict__.update(vars(os))
            fake_os.name = 'nt' if windows else 'posix'
            if windows:
                fake_os.__dict__.pop('geteuid', None)
                fake_os.__dict__.pop('killpg', None)
            else:
                effective = REGULAR_USER_EUID if euid is None else euid
                fake_os.geteuid = lambda effective=effective: effective
                fake_os.killpg = getattr(os, 'killpg', _missing_killpg)
            monkeypatch.setattr(module, 'os', fake_os)

    return pin


DEFAULT_ELEVATION_TOOLS = {'sudo': '/usr/bin/sudo'}
"""Elevation tools the ``modules`` fixture makes Aplet see: ``sudo`` only, whatever the real host has."""


@pytest.fixture
def elevation_tools(modules, monkeypatch):
    """Return ``pin(*names, **paths)``, which sets the elevation tools Aplet finds on the host.

    ``names`` are installed under ``/usr/bin``; ``paths`` map a tool to its
    path (for a fake ``doas`` written by the test). Tools not given are
    absent. ``pin()`` means neither ``sudo`` nor ``doas``. The remembered
    tool choice is forgotten.
    """
    elevation = importlib.import_module('aplet.elevation')

    def pin(*names: str, **paths: str) -> None:
        found = {name: f"/usr/bin/{name}" for name in names}
        found.update(paths)
        monkeypatch.setattr(elevation, '_which', lambda name, path=None: found.get(name))
        elevation.forget()

    return pin


@pytest.fixture
def host_libc(modules, monkeypatch):
    """Return ``pin(libc)``, which sets the C library Aplet sees on a Linux host.

    ``libc`` is ``'glibc'``, ``'musl'``, or ``None`` (unknown). ``pin`` sets
    the remembered :meth:`aplet.utils.Platform.host_libc` answer; non-Linux
    hosts still get ``None``. Pin the platform with :func:`fake_platform`.
    """
    platform_class = modules.utils.Platform

    def pin(libc: str | None) -> None:
        monkeypatch.setattr(platform_class, '_libc', (libc,))

    return pin


def _missing_killpg(pid, sig):
    raise AssertionError('os.killpg reached on a host that has no process groups; patch it in the test')


class BindingSnapshot:
    """The attribute bindings of some modules and classes, recorded so they can be put back.

    A binding is a name in the owner's ``__dict__`` and the object it refers
    to. :meth:`restore` rebinds every recorded name that now refers to a
    different object and deletes the names added since the snapshot, which
    undoes ``global x = ...``, ``cls.x = ...``, and direct test assignments.
    It also puts back the contents of the ``dict``, ``list``, and ``set``
    objects bound at snapshot time (caches such as ``DetectionCache._entries``),
    in place, so modules that imported them by name keep sharing them. That
    restore is shallow: a list inside a recorded dict is not copied.
    Dunder names are left alone.
    """

    def __init__(self, owners) -> None:
        self._records = [(owner, dict(vars(owner))) for owner in owners]
        self._contents = [
            (value, copy.copy(value))
            for _, recorded in self._records
            for name, value in recorded.items()
            if isinstance(value, (dict, list, set)) and not _is_dunder(name)
        ]

    def restore(self) -> None:
        for owner, recorded in self._records:
            current = vars(owner)
            for name in [name for name in current if name not in recorded and not _is_dunder(name)]:
                delattr(owner, name)
            for name, value in recorded.items():
                if not _is_dunder(name) and current.get(name, _MISSING) is not value:
                    setattr(owner, name, value)
        for container, contents in self._contents:
            if container != contents:
                if isinstance(container, list):
                    container[:] = contents
                else:
                    container.clear()
                    container.update(contents)


_MISSING = object()


def _is_dunder(name: str) -> bool:
    return name.startswith('__') and name.endswith('__')


def package_namespaces(package: str):
    """Import ``package`` with every submodule and return the modules and the classes defined in them.

    Classes nested in those classes are included. ``__main__`` modules are
    skipped, since importing one runs the program.
    """
    root = importlib.import_module(package)
    modules = [root]
    for info in pkgutil.walk_packages(root.__path__, f'{package}.'):
        if info.name.rsplit('.', 1)[-1] != '__main__':
            modules.append(importlib.import_module(info.name))

    def owned(value) -> bool:
        return isinstance(value, type) and (value.__module__ == package or value.__module__.startswith(f'{package}.'))

    classes = []
    pending = [value for module in modules for value in vars(module).values() if owned(value)]
    while pending:
        cls = pending.pop()
        if cls not in classes:
            classes.append(cls)
            pending.extend(value for value in vars(cls).values() if owned(value))
    return modules + classes


@pytest.fixture(scope='session')
def aplet_bindings() -> BindingSnapshot:
    """Import Aplet once per test process and record the bindings of its modules and classes."""
    return BindingSnapshot(package_namespaces('aplet'))


@pytest.fixture(autouse=True)
def restore_aplet_bindings(aplet_bindings):
    """Give each test the Aplet module and class bindings of a fresh import.

    Aplet is imported once per process (:func:`aplet_bindings`); this undoes
    whatever the previous test rebound without ``monkeypatch``, such as
    ``cli.INVENTORY``, ``Gitnest._status``, or ``Config._conf``. It runs
    before the test, so it also cleans up after code that ``monkeypatch``
    does not track.
    """
    aplet_bindings.restore()


def pytest_configure(config):
    config.addinivalue_line(
        'markers',
        "host(system, euid=None): run the test with Aplet pinned to `system` through `fake_platform` "
        "(for code that serves one platform, such as a Linux-only package manager)",
    )


@pytest.fixture(autouse=True)
def _pin_marked_host(request):
    """Apply the ``host`` marker: pin the platform after ``modules`` has imported Aplet."""
    marker = request.node.get_closest_marker('host')
    if marker is None:
        return
    request.getfixturevalue('modules')
    request.getfixturevalue('fake_platform')(*marker.args, **marker.kwargs)


@pytest.fixture(autouse=True)
def capture_all_logs(caplog):
    caplog.set_level(0)


@pytest.fixture(autouse=True)
def isolate_config_dirs(monkeypatch, tmp_path):
    """Point user and system config directories at ``tmp_path`` so no test reads real config files."""
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path.joinpath('.config')))
    monkeypatch.setenv('XDG_CONFIG_DIRS', str(tmp_path.joinpath('etc', 'xdg')))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path.joinpath('AppData', 'Local')))
    monkeypatch.setenv('PROGRAMDATA', str(tmp_path.joinpath('ProgramData')))
    # On Windows, platformdirs asks the Win32 API for known folders and ignores
    # LOCALAPPDATA and PROGRAMDATA; its WIN_PD_OVERRIDE_* variables take precedence.
    monkeypatch.setenv('WIN_PD_OVERRIDE_LOCAL_APPDATA', str(tmp_path.joinpath('AppData', 'Local')))
    monkeypatch.setenv('WIN_PD_OVERRIDE_APPDATA', str(tmp_path.joinpath('AppData', 'Roaming')))
    monkeypatch.setenv('WIN_PD_OVERRIDE_COMMON_APPDATA', str(tmp_path.joinpath('ProgramData')))
    # Session and diagnostic logs stay inside the test directory.
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path.joinpath('.local', 'state')))


def system_config_path(tmp_path: Path) -> Path:
    """Return the system config file the isolated environment exposes for Aplet."""
    if sys.platform == 'win32':
        return tmp_path.joinpath('ProgramData', 'aplet', 'config.yaml')
    return tmp_path.joinpath('etc', 'xdg', 'aplet', 'config.yaml')


@pytest.fixture
def modules(restore_aplet_bindings, monkeypatch, tmp_path):
    """Return Aplet's modules set up for one test, isolated in ``tmp_path``.

    The modules are imported once per process, and :func:`restore_aplet_bindings`
    gives them the bindings of a fresh import first. Then ``HOME`` and the
    config directories point inside ``tmp_path``, the configuration is
    reloaded, the state file moves to ``tmp_path``, the user inventory is the
    only (empty) layer, gitnest and apk count as absent, the host's C library
    is unknown (see :func:`host_libc`), and ``cli.INVENTORY`` holds that
    inventory.
    """
    repo_root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv('HOME', str(tmp_path))
    # On Windows, `~` expands through USERPROFILE (read before HOMEDRIVE/HOMEPATH), not HOME.
    monkeypatch.setenv('USERPROFILE', str(tmp_path))
    # Keep platformdirs config paths inside the test HOME on every platform.
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path.joinpath('.config')))
    monkeypatch.setenv('APPDATA', str(tmp_path.joinpath('AppData', 'Roaming')))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path.joinpath('AppData', 'Local')))

    utils = importlib.import_module('aplet.utils')
    utils.Config.load()
    # The host's C library is unknown, whatever the real one is: tests that need one pin it (see `host_libc`).
    utils.Platform._libc = (None,)

    state = importlib.import_module('aplet.state')
    state_path = tmp_path / 'state' / 'state.yml'
    monkeypatch.setattr(state, 'default_state_path', lambda: state_path)

    # Tests start without registered sources; the user inventory is the only layer.
    utils.Config.data['INVENTORY_SOURCES'] = []
    temp_inventory = utils.Config.user_inventory_path()
    temp_inventory.parent.mkdir(parents=True, exist_ok=True)
    temp_inventory.write_text('### APLET INVENTORY ###\napps: {}\n', encoding='utf-8')

    runners = importlib.import_module('aplet.runners')
    placeholders = importlib.import_module('aplet.placeholders')
    versions = importlib.import_module('aplet.versions')
    inventory = importlib.import_module('aplet.inventory')
    inventory_file = importlib.import_module('aplet.inventory_file')
    managers = importlib.import_module('aplet.managers')
    # Never reach a real gitnest: tests that need it reset or replace the cached status.
    managers.Gitnest._status = managers.GitnestStatus(path=None, reason='gitnest is not installed')
    # Nor a real apk (Arch and openSUSE package apk-tools): tests that need it replace the cached status.
    managers.Apk._status = managers.ApkStatus(path=None, reason='apk is not installed')
    # Elevation tools come from a fixed host, not the real one: sudo only (see `elevation_tools`).
    elevation = importlib.import_module('aplet.elevation')
    monkeypatch.setattr(elevation, '_which', lambda name, path=None: DEFAULT_ELEVATION_TOOLS.get(name))
    main = importlib.import_module('aplet.cli')
    main.INVENTORY = inventory.AppInventory().load(temp_inventory)

    return SimpleNamespace(
        repo_root=repo_root,
        home=tmp_path,
        utils=utils,
        state=state,
        state_path=state_path,
        # OverrideStore derives its file from the state file, so it stays in tmp_path too.
        overrides_path=state_path.parent.joinpath(state.OVERRIDES_FILE_NAME),
        runners=runners,
        placeholders=placeholders,
        versions=versions,
        inventory=inventory,
        inventory_file=inventory_file,
        managers=managers,
        main=main,
        inventory_path=temp_inventory,
    )
