import importlib
import os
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


def _missing_killpg(pid, sig):
    raise AssertionError('os.killpg reached on a host that has no process groups; patch it in the test')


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
def modules(monkeypatch, tmp_path):
    repo_root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(repo_root))
    monkeypatch.setenv('HOME', str(tmp_path))
    # On Windows, `~` expands through USERPROFILE (read before HOMEDRIVE/HOMEPATH), not HOME.
    monkeypatch.setenv('USERPROFILE', str(tmp_path))
    # Keep platformdirs config paths inside the test HOME on every platform.
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path.joinpath('.config')))
    monkeypatch.setenv('APPDATA', str(tmp_path.joinpath('AppData', 'Roaming')))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path.joinpath('AppData', 'Local')))

    for name in tuple(sys.modules):
        if name == 'aplet' or name.startswith('aplet.'):
            sys.modules.pop(name, None)
    for name in ('main', 'managers', 'utils', 'runners', 'inventory'):
        sys.modules.pop(name, None)

    utils = importlib.import_module('aplet.utils')
    utils.Config.load()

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
