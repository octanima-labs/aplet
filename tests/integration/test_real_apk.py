"""apk against a real Alpine container: commands without bash, bundled package names, and detection without root.

Runs only in the ``apk`` and ``apk-edge`` targets of ``scripts/docker-integration``;
the weekly ``apk-drift`` workflow runs it to catch apk-tools output changes and
renamed or dropped Alpine packages.
"""

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


pytestmark = pytest.mark.integration

if os.environ.get('APLET_REAL_INSTALL_TESTS') != '1' or os.environ.get('APLET_TEST_MANAGER') != 'apk':
    pytest.skip('real apk tests run only in the apk integration targets', allow_module_level=True)

REGULAR_USER = 'aplet-it'


def bundled_apk_targets() -> dict[str, str]:
    """Return every apk package set the bundled inventory names, keyed by where it is declared."""
    from aplet.inventory import AppInventory

    path = Path(__file__).resolve().parents[2].joinpath('aplet', 'resources', 'inventory.yml')
    inventory = AppInventory().load(path, strict=True)
    targets: dict[str, str] = {}
    for app in inventory.apps:
        if 'apk' in app.managers:
            targets[app.name] = inventory._get_manager_candidate(app, app.managers['apk'])
        for kind, scripts in (('installer', app.installers), ('post_install', app.post_install)):
            for script_name, script in scripts.items():
                for index, action in enumerate(script.actions):
                    if action.type == 'apk':
                        targets[f'{app.name} {kind} {script_name}#{index}'] = ' '.join(action.payload)
    return targets


def test_stock_alpine_runs_commands_without_bash(real_manager):
    from aplet import utils as ut
    from aplet.managers import Apk

    assert shutil.which('bash') is None, 'the apk images must be stock Alpine, without bash'
    assert Apk.available_on_host(), Apk.unavailable_reason()
    assert ut.Shell.run('set -e; echo ok').stdout.strip() == 'ok'


def test_every_bundled_apk_candidate_resolves(real_manager):
    subprocess.run(['apk', 'update'], check=True)
    targets = bundled_apk_targets()
    assert targets, 'the bundled inventory declares no apk packages'

    failures = {}
    for where, packages in targets.items():
        result = subprocess.run(
            ['apk', '--no-interactive', '--simulate', 'add', *shlex.split(packages)],
            capture_output=True, text=True, check=False,
        )
        if result.returncode != 0:
            failures[where] = f"{packages}: {(result.stderr or result.stdout).strip()}"

    assert not failures, 'apk cannot resolve:\n' + '\n'.join(f'  {where}: {why}' for where, why in failures.items())


@pytest.fixture(scope='module')
def regular_user():
    subprocess.run(['adduser', '-D', REGULAR_USER], check=False, capture_output=True)
    return REGULAR_USER


def test_detection_works_without_root(real_manager, regular_user):
    script = (
        'from aplet.managers import Apk\n'
        'assert Apk.available_on_host(), Apk.unavailable_reason()\n'
        "assert 'busybox' in Apk.read_installed()\n"
        "assert 'cmd:sh' in Apk.read_installed()\n"
        "assert Apk._query_installed_target({}, 'busybox') is True\n"
        "assert Apk._query_installed_target({}, 'aplet-no-such-package') is False\n"
        "print('ok')\n"
    )
    command = shlex.join([sys.executable, '-c', script])
    result = subprocess.run(
        ['su', regular_user, '-s', '/bin/sh', '-c', f'HOME=/tmp/{regular_user} {command}'],
        capture_output=True, text=True, check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'ok'
