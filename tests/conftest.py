import importlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


def completed(stdout: str = '', stderr: str = '', returncode: int = 0):
    return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=returncode)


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
    temp_inventory.write_text('### APLET INVENTORY ###\napps: {}\n')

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
