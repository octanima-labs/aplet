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
    for name in ('main', 'managers', 'utils', 'runners', 'inventory', 'repositories'):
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
    inventory = importlib.import_module('aplet.inventory')
    inventory_file = importlib.import_module('aplet.inventory_file')
    repositories = importlib.import_module('aplet.repositories')
    managers = importlib.import_module('aplet.managers')
    main = importlib.import_module('aplet.cli')
    main.INVENTORY = inventory.AppInventory().load(temp_inventory)

    return SimpleNamespace(
        repo_root=repo_root,
        home=tmp_path,
        utils=utils,
        state=state,
        state_path=state_path,
        runners=runners,
        inventory=inventory,
        inventory_file=inventory_file,
        repositories=repositories,
        managers=managers,
        main=main,
        inventory_path=temp_inventory,
    )
