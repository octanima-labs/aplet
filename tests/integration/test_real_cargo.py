"""cargo bootstrapped through the bundled rustup app, end to end, on a bare Debian container.

Runs only in the ``cargo`` target of ``scripts/docker-integration``
(``docker/integration/cargo.Dockerfile``: no C compiler, no Rust), where
``APLET_TEST_CARGO=1`` is set. It drives the real CLI: ``aplet install
--needed`` of an app whose only method is cargo must install ``rustup`` (with
``gcc``) as a bootstrap and then build the crate; ``aplet uninstall rustup``
must uninstall that crate first as a dependent, then rustup.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


pytestmark = pytest.mark.integration

if os.environ.get('APLET_REAL_INSTALL_TESTS') != '1' or os.environ.get('APLET_TEST_CARGO') != '1':
    pytest.skip('real cargo tests run only in the cargo integration target', allow_module_level=True)

CRATE = 'sd'
TIMEOUT_SECONDS = 1800


@pytest.fixture
def home(tmp_path) -> Path:
    """A fresh home with a user inventory that declares a cargo-only app."""
    home = tmp_path.joinpath('home')
    inventory = home.joinpath('.config', 'aplet', 'inventory.yml')
    inventory.parent.mkdir(parents=True)
    inventory.write_text(f"### APLET INVENTORY ###\napps:\n  {CRATE}:\n    managers:\n      cargo:\n", encoding='utf-8')
    return home


@pytest.fixture
def aplet(home):
    """Run the real CLI with ``home`` as the whole user environment (config, state, cargo, rustup)."""
    env = {key: value for key, value in os.environ.items() if not key.startswith(('XDG_', 'CARGO_', 'RUSTUP_'))}
    env.update(
        HOME=str(home),
        XDG_CONFIG_HOME=str(home.joinpath('.config')),
        XDG_STATE_HOME=str(home.joinpath('.local', 'state')),
        XDG_DATA_HOME=str(home.joinpath('.local', 'share')),
        XDG_CACHE_HOME=str(home.joinpath('.cache')),
    )

    def run(*args: str, new_shell: bool = False) -> subprocess.CompletedProcess:
        """Run ``aplet ARGS``; ``new_shell`` puts ``~/.cargo/bin`` on ``PATH``, as rustup's profile change does."""
        run_env = dict(env)
        if new_shell:
            run_env['PATH'] = os.pathsep.join([str(home.joinpath('.cargo', 'bin')), env.get('PATH', '')])
        return subprocess.run(
            [sys.executable, '-m', 'aplet', *args],
            capture_output=True, text=True, timeout=TIMEOUT_SECONDS, stdin=subprocess.DEVNULL, env=run_env,
        )

    return run


def test_bootstrap_then_provider_uninstall(home, aplet):
    assert shutil.which('cc') is None and shutil.which('cargo') is None

    installed = aplet('install', '--needed', '--yes', '--json', CRATE)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    apps = {app['name']: app for app in json.loads(installed.stdout)['result']['apps']}
    assert apps['rustup']['role'] == 'bootstrap' and apps['rustup']['outcome'] == 'success'
    assert apps[CRATE]['method'] == 'cargo' and apps[CRATE]['outcome'] == 'success'
    assert home.joinpath('.cargo', 'bin', CRATE).is_file()

    # Same shell: cargo is not on PATH yet, so nothing is removed and both stay recorded.
    kept = aplet('uninstall', '--yes', '--json', 'rustup')
    assert kept.returncode == 1, kept.stdout + kept.stderr
    outcomes = {app['name']: app['outcome'] for app in json.loads(kept.stdout)['result']['apps']}
    assert outcomes == {CRATE: 'failed', 'rustup': 'not run'}
    assert home.joinpath('.cargo', 'bin', CRATE).is_file()

    removed = aplet('uninstall', '--yes', '--json', 'rustup', new_shell=True)
    assert removed.returncode == 0, removed.stdout + removed.stderr
    results = json.loads(removed.stdout)['result']['apps']
    assert [(app['name'], app['role'], app['outcome']) for app in results] == [
        (CRATE, 'dependent', 'success'), ('rustup', 'requested', 'success'),
    ]
    assert not home.joinpath('.cargo').exists()

    shown = aplet('inv', 'show', '--json', CRATE, 'rustup', new_shell=True)
    records = {app['name']: app['record'] for app in json.loads(shown.stdout)['result']['apps']}
    assert records == {CRATE: None, 'rustup': None}
