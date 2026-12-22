"""``aplet doctor`` against real package managers, in disposable containers.

Two kinds of scenario drive the real CLI and read ``aplet doctor --json``:

- A hand-written install state over a real native manager (every native
  target of ``scripts/docker-integration``): version drift, pin drift, a
  record without install, an orphan, a manager that is gone, and a command
  shadowed by another copy on ``PATH``, plus apps that must report nothing.
  The manager's real version strings (epochs, revisions) exercise version
  matching.
- Real installs changed outside Aplet (the ``doctor`` target only, where
  ``APLET_TEST_DOCTOR=1``; Debian with apt and pipx): an upgrade with pipx,
  a pin, an apt package removed with apt, a second copy from another manager,
  and a gitnest switch. Each suggested fix is run and must clear its warning.
  The same target checks gitnest version switching with real fd releases:
  switches keep the previous versions, an installed tag is activated without
  a download, and ``--force`` reinstalls the active tag.

Every doctor run must leave the config, inventory, and state files
byte-identical.
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


pytestmark = pytest.mark.integration

if os.environ.get('APLET_REAL_INSTALL_TESTS') != '1':
    pytest.skip('real package-manager tests are opt-in', allow_module_level=True)

DOCTOR_TARGET = os.environ.get('APLET_TEST_DOCTOR') == '1'
TIMEOUT_SECONDS = 900
HEADER = '### APLET INVENTORY ###\n'
NO_BUILTIN = 'INVENTORY_SOURCES:\n  - name: builtin\n    enabled: false\n'


class Aplet:
    """The real CLI with a fresh home as the whole user environment."""

    def __init__(self, home: Path):
        self.home = home
        self.config_dir = home.joinpath('.config', 'aplet')
        self.state_dir = home.joinpath('.local', 'state', 'aplet')
        self.bin_dir = home.joinpath('.local', 'bin')
        self.config_dir.mkdir(parents=True)
        self.state_dir.mkdir(parents=True)
        self.bin_dir.mkdir(parents=True)
        self.env = {key: value for key, value in os.environ.items() if not key.startswith(('XDG_', 'PIPX_'))}
        self.env.update(
            HOME=str(home),
            XDG_CONFIG_HOME=str(home.joinpath('.config')),
            XDG_STATE_HOME=str(home.joinpath('.local', 'state')),
            XDG_DATA_HOME=str(home.joinpath('.local', 'share')),
            XDG_CACHE_HOME=str(home.joinpath('.cache')),
            PATH=os.pathsep.join([str(self.bin_dir), os.environ.get('PATH', '')]),
        )

    @property
    def files(self) -> list[Path]:
        return [
            self.config_dir.joinpath('config.yaml'),
            self.config_dir.joinpath('inventory.yml'),
            self.state_dir.joinpath('state.yml'),
        ]

    def write(self, *, inventory: str, config: str = NO_BUILTIN, state: str | None = None) -> None:
        self.config_dir.joinpath('config.yaml').write_text(config, encoding='utf-8')
        self.config_dir.joinpath('inventory.yml').write_text(HEADER + inventory, encoding='utf-8')
        if state is not None:
            self.state_dir.joinpath('state.yml').write_text(state, encoding='utf-8')

    def run(self, *args: str, path_first: Path | None = None) -> subprocess.CompletedProcess:
        env = dict(self.env)
        if path_first is not None:
            env['PATH'] = os.pathsep.join([str(path_first), env['PATH']])
        return subprocess.run(
            [sys.executable, '-m', 'aplet', *args],
            capture_output=True, text=True, timeout=TIMEOUT_SECONDS, stdin=subprocess.DEVNULL, env=env,
        )

    def host(self, *args: str) -> subprocess.CompletedProcess:
        """Run a command outside Aplet, with this home's environment; it must succeed."""
        result = subprocess.run(
            list(args), capture_output=True, text=True, timeout=TIMEOUT_SECONDS, stdin=subprocess.DEVNULL, env=self.env,
        )
        assert result.returncode == 0, f"{args}: {result.stdout}{result.stderr}"
        return result

    def install(self, *args: str) -> None:
        result = self.run('install', '--yes', '--json', *args)
        assert result.returncode == 0, result.stdout + result.stderr
        outcomes = {app['name']: app['outcome'] for app in json.loads(result.stdout)['result']['apps']}
        assert set(outcomes.values()) <= {'success', 'skipped'}, outcomes

    def doctor(self, *, path_first: Path | None = None) -> dict[str, list[dict]]:
        """Run ``aplet doctor --json``; return the state findings by app, checking that no file changed."""
        before = [_digest(path) for path in self.files]
        result = self.run('doctor', '--json', path_first=path_first)
        assert [_digest(path) for path in self.files] == before, 'doctor changed a file'
        assert result.returncode in (0, 1), result.stdout + result.stderr
        found: dict[str, list[dict]] = {}
        for finding in json.loads(result.stdout)['result']['findings']:
            if finding['group'] == 'state':
                found.setdefault(finding['subject'], []).append(finding)
        return found


def _digest(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def _messages(found: dict[str, list[dict]], app: str) -> list[str]:
    return [finding['message'] for finding in found.get(app, [])]


@pytest.fixture
def aplet(tmp_path) -> Aplet:
    return Aplet(tmp_path.joinpath('home'))


def _fake_command(directory: Path, name: str, output: str) -> Path:
    """Write an executable ``name`` in ``directory`` that prints ``output``."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory.joinpath(name)
    path.write_text(f"#!/bin/sh\necho '{output}'\n", encoding='utf-8')
    path.chmod(0o755)
    return directory


# Hand-written state over a real native manager


def test_hand_written_state(real_manager, real_manager_name, real_test_package, aplet, tmp_path):
    from aplet.managers import DetectionCache
    from aplet.versions import parse_version_output

    package, manager = real_test_package, real_manager_name
    if real_manager.is_installed_target({}, package) is not True:
        real_manager.install(package)
        DetectionCache.clear()
    command = subprocess.run([package, '--version'], capture_output=True, text=True, check=False)
    upstream = parse_version_output(command.stdout, command.stderr)
    assert upstream, command.stdout + command.stderr

    def app(name: str, version_check: str | None = None) -> str:
        """Return an entry for ``name`` that installs ``package`` through ``manager``."""
        check = f"    version_check: {version_check}\n" if version_check else ''
        return f"  {name}:\n    candidate: {package}\n{check}    managers:\n      {manager}: {{}}\n"

    def record(name: str, method: str = manager, version: str = 'latest', value: str | None = None) -> str:
        """Return the state entry of ``name`` installed through ``method`` at ``version`` (value ``value``)."""
        entry = f"{{installed: true, source: user, method: {method}, package: {package}, manager: {{}}, version: '{version}'"
        return f"  {name}: {entry}{f', version_value: {value!r}' if value else ''}}}\n"

    aplet.write(
        inventory='apps:\n'
        + app('drift')                                  # recorded 0.1, the manager has the real version
        + app('pinned')                                 # VERSIONS pins 0.1
        + app('matching')                               # recorded at the upstream version: nothing
        + app('checked', version_check=f"{package} --version")  # the command agrees; shadowed in the second run
        + app('outside')                                # no record: nothing
        + '  missing:\n    managers:\n      ' + manager + ':\n        candidate: aplet-no-such-package\n'
        + '  slack:\n    managers:\n      snap: {}\n',
        config=NO_BUILTIN + "VERSIONS:\n  pinned: '0.1'\n",
        state='apps:\n'
        + record('drift', version='0.1', value='0.1')
        + record('pinned')
        + record('matching', version=upstream, value=upstream)
        + record('checked')
        + record('missing')
        + record('slack', method='snap')
        + record('ghost'),
    )

    found = aplet.doctor()

    assert sorted(found) == ['drift', 'ghost', 'missing', 'pinned', 'slack'], found
    [drift] = found['drift']
    assert drift['message'].startswith(f"'{manager}' reports version '") and "installed version '0.1'" in drift['message']
    assert drift['hint'] == "Return to it with 'aplet install --force drift@0.1'"
    assert _messages(found, 'pinned')[0].startswith("VERSIONS pins it to version '0.1', but the installed version is '")
    assert _messages(found, 'missing') == [f"recorded as installed through '{manager}', but '{manager}' does not find it"]
    assert 'not available on this host' in _messages(found, 'slack')[0]
    assert 'no inventory defines it' in _messages(found, 'ghost')[0]

    shadowed = aplet.doctor(path_first=_fake_command(tmp_path.joinpath('shadow'), package, f"{package} v9.9.9"))

    [message] = _messages(shadowed, 'checked')
    assert message.startswith(f"its command reports version '9.9.9', but '{manager}' reports '")
    assert 'comes first on PATH' in message


# Real installs changed outside Aplet (doctor target)


needs_doctor_target = pytest.mark.skipif(not DOCTOR_TARGET, reason='runs only in the doctor integration target')


@needs_doctor_target
def test_pipx_upgrade_and_pin(aplet):
    aplet.write(inventory='apps:\n  cowsay:\n    managers:\n      pipx: {}\n')
    aplet.install('cowsay@5.0')
    assert aplet.doctor() == {}

    aplet.host('pipx', 'install', '--force', 'cowsay==6.1')
    [drift] = aplet.doctor()['cowsay']
    assert drift['message'] == "'pipx' reports version '6.1', but Aplet installed version '5.0'"
    assert drift['hint'] == "Return to it with 'aplet install --force cowsay@5.0'"

    aplet.install('--force', 'cowsay@5.0')
    assert aplet.doctor() == {}

    aplet.config_dir.joinpath('config.yaml').write_text(NO_BUILTIN + "VERSIONS:\n  cowsay: '6.1'\n", encoding='utf-8')
    [pin] = aplet.doctor()['cowsay']
    assert pin['message'] == "VERSIONS pins it to version '6.1', but the installed version is '5.0'"
    assert pin['hint'] == "Apply the pin with 'aplet install --force cowsay'"

    aplet.install('--force', 'cowsay')
    assert aplet.doctor() == {}


@needs_doctor_target
def test_removed_and_installed_twice(aplet):
    subprocess.run(['apt-get', 'remove', '-y', '-q', 'tree', 'cowsay'], capture_output=True, check=False)
    tree = '  tree:\n    managers:\n      apt: {}\n'
    aplet.write(inventory=f'apps:\n{tree}  cowsay:\n    managers:\n      pipx: {{}}\n')
    aplet.install('tree', 'cowsay')
    # apt also packages a cowsay (another program); declaring it lets doctor ask apt too.
    aplet.write(inventory=f'apps:\n{tree}  cowsay:\n    managers:\n      pipx: {{}}\n      apt: {{}}\n')
    assert aplet.doctor() == {}

    aplet.host('apt-get', 'remove', '-y', '-q', 'tree')
    aplet.host('apt-get', 'install', '-y', '-q', '--no-install-recommends', 'cowsay')
    found = aplet.doctor()

    assert sorted(found) == ['cowsay', 'tree'], found
    [missing] = found['tree']
    assert missing['message'] == "recorded as installed through 'apt', but 'apt' does not find it"
    assert missing['hint'] == "Install it again with 'aplet install --force tree'"
    [twice] = found['cowsay']
    assert twice['message'].startswith("installed by several package managers: 'pipx' (")
    assert "'apt' (" in twice['message']

    aplet.install('--force', 'tree')
    aplet.host('apt-get', 'remove', '-y', '-q', 'cowsay')
    assert aplet.doctor() == {}


FD_REPO = 'github/sharkdp/fd'
FD_INVENTORY = (
    'apps:\n'
    '  gitnest:\n    managers:\n      pipx: {}\n'
    '  fd:\n'
    '    version_check: fd --version\n'
    '    managers:\n'
    f'      gitnest:\n        candidate: {FD_REPO}\n        asset: .tar.gz\n        asset_name: [musl]\n        links: ["fd:fd"]\n'
)


def _fd_tags(aplet) -> dict[str, tuple[str, bool]]:
    """Return gitnest's installed fd tags as ``{tag: (install_id, active)}``; a new install ID means a new download."""
    import yaml

    document = yaml.safe_load(aplet.host('gitnest', 'list', '--installed', '--yaml', '-q').stdout) or {}
    return {
        tag['name']: (item['install_id'], bool(item.get('active')))
        for provider in document.get('providers') or [] for owner in provider.get('owners') or []
        for repo in owner.get('repos') or [] if f"{provider['name']}/{owner['name']}/{repo['name']}" == FD_REPO
        for tag in repo.get('tags') or [] for item in tag.get('items') or [] if item.get('installed')
    }


def _fd_version(aplet) -> str:
    return aplet.host('fd', '--version').stdout.split()[-1]


@needs_doctor_target
def test_gitnest_switch_outside_aplet(aplet):
    aplet.write(inventory=FD_INVENTORY)
    aplet.install('--needed', 'fd@v10.1.0')
    assert shutil.which('fd', path=aplet.env['PATH'])
    assert aplet.doctor() == {}

    aplet.host('gitnest', 'install', '--update', '-D', f'{FD_REPO}/v10.2.0', '-q')
    [drift] = aplet.doctor()['fd']
    assert drift['message'] == (
        "'gitnest' reports version 'v10.2.0', but Aplet installed version 'v10.1.0'; "
        "'v10.1.0' is still installed but inactive"
    )
    assert drift['hint'] == "Return to it with 'aplet install --force fd@v10.1.0'"

    before = _fd_tags(aplet)
    aplet.install('--force', 'fd@v10.1.0')
    assert aplet.doctor() == {}
    after = _fd_tags(aplet)
    assert after['v10.1.0'] == (before['v10.1.0'][0], True), 'v10.1.0 was downloaded again'
    assert 'v10.2.0' in after


@needs_doctor_target
def test_gitnest_switching_keeps_versions(aplet):
    aplet.write(inventory=FD_INVENTORY)
    aplet.install('--needed', 'fd@v10.1.0')
    first = _fd_tags(aplet)['v10.1.0'][0]

    # Up: installed beside, the old version kept.
    aplet.install('fd@v10.2.0')
    tags = _fd_tags(aplet)
    assert tags['v10.2.0'][1] and tags['v10.1.0'] == (first, False)
    assert _fd_version(aplet) == '10.2.0'

    # Back down: activated, not downloaded again.
    aplet.install('--force', 'fd@v10.1.0')
    tags = _fd_tags(aplet)
    assert tags['v10.1.0'] == (first, True) and 'v10.2.0' in tags
    assert _fd_version(aplet) == '10.1.0'

    # Forced reinstall of the active tag: downloaded again, the other kept.
    aplet.install('--force', 'fd@v10.1.0')
    tags = _fd_tags(aplet)
    assert tags['v10.1.0'][1] and tags['v10.1.0'][0] != first and 'v10.2.0' in tags

    # --force without a tag: the newest release, installed beside.
    aplet.install('--force', 'fd')
    tags = _fd_tags(aplet)
    [latest] = [tag for tag, (_, active) in tags.items() if active]
    assert latest not in ('v10.1.0', 'v10.2.0') and {'v10.1.0', 'v10.2.0'} <= set(tags)
    assert _fd_version(aplet) == latest.lstrip('v')

    # Forced reinstall of the only version.
    for tag in ('v10.1.0', 'v10.2.0'):
        aplet.host('gitnest', 'uninstall', FD_REPO, '--tag', tag, '-y', '-q')
    only = _fd_tags(aplet)[latest][0]
    aplet.install('--force', 'fd')
    tags = _fd_tags(aplet)
    assert list(tags) == [latest] and tags[latest][1] and tags[latest][0] != only
    assert aplet.doctor() == {}
