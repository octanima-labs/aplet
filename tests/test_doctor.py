"""Tests for ``aplet doctor``: checks, skipped groups, read-only runs, ``--inventory``, exit status, and output."""

import importlib
import json
import logging
import subprocess

import pytest
import yaml
from rich.console import Console

from tests.conftest import system_config_path


HEADER = '### APLET INVENTORY ###\n'
NO_BUILTIN = 'INVENTORY_SOURCES:\n  - name: builtin\n    enabled: false\n'


def write_inventory(path, apps, header=HEADER):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(header + yaml.safe_dump({'apps': apps}, sort_keys=False))
    return path


def write_config(modules, text=NO_BUILTIN):
    path = modules.utils.Config.FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def sources_config(*sources, extra=''):
    """Return a config that disables builtin and registers ``(name, path, options)`` sources."""
    lines = ['INVENTORY_SOURCES:', '  - name: builtin', '    enabled: false']
    for name, path, *options in sources:
        lines += [f'  - name: {name}', f'    path: {path}']
        for key, value in (options[0] if options else {}).items():
            lines.append(f'    {key}: {json.dumps(value)}')
    return '\n'.join(lines) + '\n' + extra


def write_state(modules, apps):
    modules.state_path.parent.mkdir(parents=True, exist_ok=True)
    modules.state_path.write_text(yaml.safe_dump({'apps': apps}))


@pytest.fixture
def doctor(modules):
    write_config(modules)
    return importlib.import_module('aplet.doctor')


@pytest.fixture
def detected(modules, monkeypatch):
    """Installed packages and version commands as doctor sees them, without running anything.

    ``detected.packages[(MANAGER, CANDIDATE)]`` lists the ``(package, version)``
    or ``(package, version, active)`` entries that manager reports;
    ``detected.commands[APP]`` is what the app's ``version_check`` prints.
    ``detected.asked`` records every manager asked about a candidate, and
    ``detected.prefetched`` every manager whose list was read.
    """
    state = {'packages': {}, 'commands': {}, 'asked': [], 'prefetched': []}
    InstalledVersion = modules.versions.InstalledVersion
    for manager in modules.managers.MANAGERS.values():
        def installed_versions(cls, target_mgr, candidate):
            state['asked'].append((cls.NAME, candidate))
            return [InstalledVersion(cls.NAME, *entry) for entry in state['packages'].get((cls.NAME, candidate), [])]

        def is_installed_target(cls, target_mgr, candidate):
            state['asked'].append((cls.NAME, candidate))
            return (cls.NAME, candidate) in state['packages']

        def prefetch_installed(cls, entries):
            state['prefetched'].append(cls.NAME)

        monkeypatch.setattr(manager, 'installed_versions', classmethod(installed_versions))
        monkeypatch.setattr(manager, 'is_installed_target', classmethod(is_installed_target))
        monkeypatch.setattr(manager, 'prefetch_installed', classmethod(prefetch_installed))
    monkeypatch.setattr(modules.runners.VersionCheck, 'run', lambda self, app_name: state['commands'].get(app_name))

    class Detected:
        def __getattr__(self, name):
            return state[name]

    return Detected()


@pytest.fixture
def host(modules, monkeypatch, fake_platform, detected):
    """Linux host outside WSL and virtual environments with only ``pacman`` 7.1.0; returns the ``which`` map.

    Installed packages come from :func:`detected`, so no manager runs.
    """
    sysinfo = importlib.import_module('aplet.sysinfo')
    fake_platform('Linux')
    monkeypatch.setattr(sysinfo.platform, 'release', lambda: '6.18.65-1-lts')
    monkeypatch.delenv('WSL_DISTRO_NAME', raising=False)
    monkeypatch.setattr(sysinfo.sys, 'prefix', sysinfo.sys.base_prefix)
    paths = {'pacman': '/usr/bin/pacman'}
    monkeypatch.setattr('shutil.which', lambda name: paths.get(name))
    registry = modules.managers.MANAGERS
    versions = {'pacman': '7.1.0', 'flatpak': '1.16.0'}
    for name, manager in registry.items():
        monkeypatch.setattr(manager, 'version', classmethod(lambda cls, name=name: versions.get(name)))
    return paths


def findings(report, group=None, severity=None):
    return [
        finding for finding in report.findings
        if (group is None or finding.group == group) and (severity is None or finding.severity == severity)
    ]


def subjects(report, group=None, severity=None):
    return [finding.subject for finding in findings(report, group, severity)]


def render(doctor, report):
    console = Console(record=True, width=300, no_color=True)
    doctor.render_text(report, console=console)
    return console.export_text()


class TestConfigChecks:
    def test_valid_config_has_no_findings(self, doctor, host):
        assert findings(doctor.run(), 'config') == []

    def test_obsolete_repo_dir(self, doctor, modules, host):
        write_config(modules, NO_BUILTIN + 'DEFAULT_REPO_DIR: ~/Apps\n')

        [finding] = findings(doctor.run(), 'config')

        assert (finding.severity, finding.subject) == ('warning', 'DEFAULT_REPO_DIR')
        assert 'aplet conf' in finding.hint

    def test_obsolete_inventory_path(self, doctor, modules, host):
        write_config(modules, NO_BUILTIN + 'DEFAULT_INVENTORY_PATH: ~/apps.yml\n')

        [finding] = findings(doctor.run(), 'config')

        assert finding.subject == 'DEFAULT_INVENTORY_PATH'
        assert "aplet inv source add NAME ~/apps.yml" in finding.hint

    def test_obsolete_key_wording_matches_other_commands(self, doctor, modules, host, caplog, monkeypatch):
        write_config(modules, NO_BUILTIN + 'DEFAULT_REPO_DIR: ~/Apps\n')
        [finding] = findings(doctor.run(), 'config')
        monkeypatch.setattr(modules.utils.Config, 'data', {})

        modules.main.initialize_runtime(load_inventory=False)

        assert f"{finding.message}. {finding.hint}" in caplog.text

    def test_unreadable_system_config(self, doctor, modules, host, tmp_path):
        system = system_config_path(tmp_path)
        system.parent.mkdir(parents=True, exist_ok=True)
        system.write_text('PREFERENCE: [unclosed\n')

        [finding] = findings(doctor.run(), 'config')

        assert (finding.severity, finding.subject) == ('warning', str(system))

    def test_invalid_user_config_skips_inventories_and_state(self, doctor, modules, host):
        write_config(modules, 'PREFERENCE: [unclosed\n')

        report = doctor.run()

        [finding] = findings(report, 'config')
        assert finding.severity == 'error'
        assert finding.subject == modules.utils.Config._display_path(modules.utils.Config.FILE)
        assert "aplet conf" in finding.hint
        assert set(report.skipped) == {'inventories', 'state'}
        assert [entry['name'] for entry in report.managers] == ['pacman']
        assert report.exit_code == 1
        text = render(doctor, report)
        assert 'skipped: the configuration cannot be loaded' in text
        assert 'pacman' in text


class TestInventoryChecks:
    def test_healthy_inventories(self, doctor, modules, host):
        write_inventory(modules.inventory_path, {'mytool': {'managers': {'pacman': {}}}})

        assert findings(doctor.run(), 'inventories') == []

    def test_missing_source(self, doctor, modules, host):
        alice = modules.home.joinpath('alice.yml')
        write_config(modules, sources_config(('alice', alice)))

        [finding] = findings(doctor.run(), 'inventories')

        assert (finding.severity, finding.subject) == ('error', 'alice')
        assert 'alice.yml' in finding.message
        assert 'aplet inv source rm alice' in finding.hint

    def test_missing_user_inventory_is_not_reported(self, doctor, modules, host):
        modules.inventory_path.unlink()

        assert findings(doctor.run(), 'inventories') == []

    @pytest.mark.parametrize('text', ['apps: [unclosed\n', '- just\n- a list\n'])
    def test_invalid_source_file(self, doctor, modules, host, text):
        alice = modules.home.joinpath('alice.yml')
        alice.write_text(HEADER + text)
        write_config(modules, sources_config(('alice', alice)))

        [finding] = findings(doctor.run(), 'inventories')

        assert (finding.severity, finding.subject) == ('error', 'alice')

    def test_file_without_header(self, doctor, modules, host):
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'neovim': {}}, header='')
        write_config(modules, sources_config(('alice', alice)))

        [finding] = findings(doctor.run(), 'inventories')

        assert (finding.severity, finding.subject) == ('error', 'alice')
        assert 'header' in finding.message

    def test_file_without_apps_mapping(self, doctor, modules, host):
        alice = modules.home.joinpath('alice.yml')
        alice.write_text(HEADER + 'other: 1\n')
        write_config(modules, sources_config(('alice', alice)))

        [finding] = findings(doctor.run(), 'inventories')

        assert finding.subject == 'alice'
        assert "'apps'" in finding.message

    def test_invalid_entry(self, doctor, modules, host):
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'broken': {'managers': 'pacman'}, 'neovim': {}})
        write_config(modules, sources_config(('alice', alice)))

        [finding] = findings(doctor.run(), 'inventories')

        assert (finding.severity, finding.subject) == ('error', 'broken')
        assert "'alice'" in finding.message
        assert 'managers' in finding.message

    def test_excluded_invalid_entry_is_not_reported(self, doctor, modules, host):
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'broken': {'managers': 'pacman'}})
        write_config(modules, sources_config(('alice', alice, {'exclude': ['broken']})))

        assert findings(doctor.run(), 'inventories') == []

    def test_undefined_dependency(self, doctor, modules, host):
        write_inventory(modules.inventory_path, {'mytool': {'dependencies': ['ghost']}})

        [finding] = findings(doctor.run(), 'inventories')

        assert (finding.severity, finding.subject) == ('error', 'mytool')
        assert "'ghost'" in finding.message and "'user'" in finding.message

    def test_defined_dependency(self, doctor, modules, host):
        write_inventory(modules.inventory_path, {'mytool': {'dependencies': ['git']}, 'git': {}})

        assert findings(doctor.run(), 'inventories') == []

    def test_excluded_dependency(self, doctor, modules, host):
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'git': {}})
        write_config(modules, sources_config(('alice', alice, {'exclude': ['git']})))
        write_inventory(modules.inventory_path, {'mytool': {'dependencies': ['git']}})

        [finding] = findings(doctor.run(), 'inventories')

        assert (finding.severity, finding.subject) == ('warning', 'mytool')
        assert "'git'" in finding.message and "'alice'" in finding.message

    def test_clash(self, doctor, modules, host):
        base = write_inventory(modules.home.joinpath('base.yml'), {'docker': {}})
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'docker': {}})
        write_config(modules, sources_config(('base', base), ('alice', alice)))

        [finding] = findings(doctor.run(), 'inventories')

        assert (finding.severity, finding.subject) == ('warning', 'docker')
        assert "using 'alice'" in finding.message and "'base'" in finding.message

    def test_user_override_is_not_a_clash(self, doctor, modules, host):
        base = write_inventory(modules.home.joinpath('base.yml'), {'docker': {}})
        write_config(modules, sources_config(('base', base)))
        write_inventory(modules.inventory_path, {'docker': {}})

        assert findings(doctor.run(), 'inventories') == []

    def test_unmatched_pattern(self, doctor, modules, host):
        base = write_inventory(modules.home.joinpath('base.yml'), {'docker': {}})
        write_config(modules, sources_config(('base', base, {'exclude': ['dokcer']})))

        [finding] = findings(doctor.run(), 'inventories')

        assert (finding.severity, finding.subject) == ('warning', 'dokcer')
        assert "'base'" in finding.message

    def test_matched_pattern(self, doctor, modules, host):
        base = write_inventory(modules.home.joinpath('base.yml'), {'docker': {}})
        write_config(modules, sources_config(('base', base, {'exclude': ['dock*']})))

        assert findings(doctor.run(), 'inventories') == []

    def test_unmatched_hidden_pattern(self, doctor, modules, host):
        base = write_inventory(modules.home.joinpath('base.yml'), {'steam': {'tags': ['games']}})
        write_config(modules, sources_config(('base', base), extra="HIDDEN_APPS: ['tag:games', 'tag:gmaes']\n"))

        [finding] = findings(doctor.run(), 'inventories')

        assert (finding.severity, finding.subject) == ('warning', 'tag:gmaes')
        assert "aplet inv unhide 'tag:gmaes'" in finding.hint

    def test_errors_come_first(self, doctor, modules, host):
        base = write_inventory(modules.home.joinpath('base.yml'), {'docker': {}})
        write_config(modules, sources_config(('base', base, {'exclude': ['dokcer']})))
        write_inventory(modules.inventory_path, {'mytool': {'dependencies': ['ghost']}})

        report = doctor.run()

        assert [finding.severity for finding in findings(report, 'inventories')] == ['error', 'warning']


class TestStateChecks:
    def test_no_state(self, doctor, host):
        assert findings(doctor.run(), 'state') == []

    def test_unreadable_state_file(self, doctor, modules, host, caplog):
        modules.state_path.parent.mkdir(parents=True, exist_ok=True)
        modules.state_path.write_text('apps: [unclosed\n')

        [finding] = findings(doctor.run(), 'state')

        assert finding.severity == 'error'
        assert finding.subject.endswith('state.yml')
        assert not [record for record in caplog.records if record.levelno >= logging.WARNING]

    def test_state_problem_is_still_logged_for_other_commands(self, modules, caplog):
        modules.state_path.parent.mkdir(parents=True, exist_ok=True)
        modules.state_path.write_text('apps: [unclosed\n')
        store = modules.state.StateStore()

        assert store.load() == {}
        assert store.problem() is not None
        assert "Ignoring unreadable state file" in caplog.text
        assert caplog.text.count('Ignoring unreadable state file') == 1

    def test_orphan(self, doctor, modules, host):
        host['apt'] = '/usr/bin/apt'
        write_state(modules, {'neovim': {'installed': True, 'source': 'alice', 'method': 'apt', 'package': 'neovim', 'manager': {}}})

        [finding] = findings(doctor.run(), 'state')

        assert (finding.severity, finding.subject) == ('warning', 'neovim')
        assert "'alice'" in finding.message and "'apt'" in finding.message
        assert 'aplet uninstall neovim' in finding.hint

    def test_orphan_excluded_by_a_layer(self, doctor, modules, host):
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'neovim': {}})
        write_config(modules, sources_config(('alice', alice, {'exclude': ['neovim']})))
        write_state(modules, {'neovim': {'installed': True, 'source': 'alice', 'method': 'linux'}})

        [finding] = findings(doctor.run(), 'state')

        assert "'alice' excludes it" in finding.message

    def test_defined_app_is_not_an_orphan(self, doctor, modules, host):
        write_inventory(modules.inventory_path, {'neovim': {}})
        write_state(modules, {'neovim': {'installed': True, 'source': 'user', 'method': 'linux'}})

        assert findings(doctor.run(), 'state') == []

    def test_recorded_manager_gone(self, doctor, modules, host):
        write_inventory(modules.inventory_path, {'slack': {'managers': {'snap': {}}}})
        write_state(modules, {'slack': {'installed': True, 'source': 'user', 'method': 'snap', 'package': 'slack', 'manager': {}}})

        [finding] = findings(doctor.run(), 'state')

        assert (finding.severity, finding.subject) == ('warning', 'slack')
        assert "'snap'" in finding.message

    def test_recorded_manager_available(self, doctor, modules, host, detected):
        detected.packages[('pacman', 'htop')] = [('htop', '3.3.0-3')]
        write_inventory(modules.inventory_path, {'htop': {'managers': {'pacman': {}}}})
        write_state(modules, {'htop': {'installed': True, 'source': 'user', 'method': 'pacman', 'package': 'htop', 'manager': {}}})

        assert findings(doctor.run(), 'state') == []


def record(name, method, version='latest', value=None, **extra):
    """Return the state entry of ``name`` installed through ``method`` at ``version`` (value ``value``)."""
    entry = {'installed': True, 'source': 'user', 'method': method, 'version': version, **extra}
    if value is not None:
        entry['version_value'] = value
    return entry


def managed(name, method, version='latest', value=None):
    return record(name, method, version, value, package=name, manager={})


class TestVersionChecks:
    GITNEST = 'github/nodejs/node'

    @pytest.fixture
    def gitnest(self, modules, host):
        host['gitnest'] = '/usr/bin/gitnest'
        modules.managers.Gitnest._status = modules.managers.GitnestStatus(path='/usr/bin/gitnest', version='0.9.0', reason=None)

    def nodejs(self, modules):
        write_inventory(modules.inventory_path, {'nodejs': {'managers': {'gitnest': {'candidate': self.GITNEST}}}})

    def test_upgraded_past_the_recorded_version(self, doctor, modules, host, detected):
        host['pipx'] = '/usr/bin/pipx'
        write_inventory(modules.inventory_path, {'httpie': {'managers': {'pipx': {}}}})
        write_state(modules, {'httpie': managed('httpie', 'pipx', '3.2.3', '3.2.3')})
        detected.packages[('pipx', 'httpie')] = [('httpie', '3.2.4')]

        [finding] = findings(doctor.run(), 'state')

        assert (finding.severity, finding.subject) == ('warning', 'httpie')
        assert finding.message == "'pipx' reports version '3.2.4', but Aplet installed version '3.2.3'"
        assert finding.hint == "Return to it with 'aplet install --force httpie@3.2.3'"

    def test_recorded_latest(self, doctor, modules, host, detected):
        write_inventory(modules.inventory_path, {'git': {'managers': {'pacman': {}}}})
        write_state(modules, {'git': managed('git', 'pacman')})
        detected.packages[('pacman', 'git')] = [('git', '2.48.0-1')]

        assert findings(doctor.run(), 'state') == []

    def test_matching_packaging_revision(self, doctor, modules, host, detected):
        write_inventory(modules.inventory_path, {'git': {'managers': {'pacman': {}}}})
        write_state(modules, {'git': managed('git', 'pacman', '2.47.1', '2.47.1')})
        detected.packages[('pacman', 'git')] = [('git', '1:2.47.1-2')]

        assert findings(doctor.run(), 'state') == []

    def test_unknown_detected_version(self, doctor, modules, host, detected):
        write_inventory(modules.inventory_path, {'git': {'managers': {'pacman': {}}}})
        write_state(modules, {'git': managed('git', 'pacman', '2.47.1', '2.47.1')})
        detected.packages[('pacman', 'git')] = [('git', None)]

        assert findings(doctor.run(), 'state') == []

    def test_gitnest_switched_outside_aplet(self, doctor, modules, host, detected, gitnest):
        self.nodejs(modules)
        write_state(modules, {'nodejs': managed('nodejs', 'gitnest', '20', 'v20.18.1')})
        detected.packages[('gitnest', self.GITNEST)] = [(self.GITNEST, 'v22.11.0', True), (self.GITNEST, 'v20.18.1', False)]

        [finding] = findings(doctor.run(), 'state')

        assert finding.message == (
            "'gitnest' reports version 'v22.11.0', but Aplet installed version '20' (v20.18.1); "
            "'v20.18.1' is still installed but inactive"
        )
        assert finding.hint == f"Make it active again with 'gitnest switch {self.GITNEST} v20.18.1'"

    def test_pin_not_applied(self, doctor, modules, host, detected, gitnest):
        write_config(modules, NO_BUILTIN + "VERSIONS:\n  nodejs: '20'\n")
        self.nodejs(modules)
        write_state(modules, {'nodejs': managed('nodejs', 'gitnest', '22', '22')})
        detected.packages[('gitnest', self.GITNEST)] = [(self.GITNEST, 'v22.11.0', True)]

        [finding] = findings(doctor.run(), 'state')

        assert finding.message == "VERSIONS pins it to version '20', but the installed version is 'v22.11.0'"
        assert finding.hint == "Apply the pin with 'aplet install --force nodejs'"

    def test_pin_matches_the_recorded_version(self, doctor, modules, host, detected):
        host['pipx'] = '/usr/bin/pipx'
        write_config(modules, NO_BUILTIN + "VERSIONS:\n  httpie: 3.2.3\n")
        write_inventory(modules.inventory_path, {'httpie': {'managers': {'pipx': {}}}})
        write_state(modules, {'httpie': managed('httpie', 'pipx', '3.2.3', '3.2.3')})
        detected.packages[('pipx', 'httpie')] = [('httpie', '3.2.4')]

        [finding] = findings(doctor.run(), 'state')

        assert finding.message.startswith("'pipx' reports version '3.2.4'")

    def test_pin_with_a_resolver_is_not_checked(self, doctor, modules, host, detected, monkeypatch):
        def offline(*args, **kwargs):
            raise AssertionError('doctor must not resolve versions')

        monkeypatch.setattr(modules.versions, '_http_get', offline)
        write_config(modules, NO_BUILTIN + "VERSIONS:\n  pyenv: newest\n")
        write_inventory(modules.inventory_path, {'pyenv': {
            'versions': {'newest': {'resolve': {'github': 'pyenv/pyenv'}}, '2.4.16': None},
            'default_version': '2.4.16',
            'version_check': 'pyenv --version',
            'installers': {'linux': [{'cmd': 'true {{app:version}}'}]},
        }})
        write_state(modules, {'pyenv': record('pyenv', 'linux', '2.4.16', '2.4.16')})
        detected.commands['pyenv'] = '2.4.16'

        assert findings(doctor.run(), 'state') == []

    def test_custom_installer_drift(self, doctor, modules, host, detected):
        write_inventory(modules.inventory_path, {'pyenv': {
            'versions': ['2.4.16'],
            'default_version': '2.4.16',
            'version_check': 'pyenv --version',
            'installers': {'linux': [{'cmd': 'true {{app:version}}'}]},
        }})
        write_state(modules, {'pyenv': record('pyenv', 'linux', '2.4.16', '2.4.16')})
        detected.commands['pyenv'] = '2.4.17'

        [finding] = findings(doctor.run(), 'state')

        assert finding.message == "its version command reports '2.4.17', but Aplet installed version '2.4.16' with 'linux'"
        assert finding.hint == "Return to it with 'aplet install --force pyenv@2.4.16'"

    def test_two_managers(self, doctor, modules, host, detected):
        host.update({'apt': '/usr/bin/apt', 'snap': '/usr/bin/snap'})
        write_inventory(modules.inventory_path, {'foo': {'managers': {'apt': {}, 'snap': {}}}})
        write_state(modules, {'foo': managed('foo', 'apt')})
        detected.packages[('apt', 'foo')] = [('foo', '1.2.4-1')]
        detected.packages[('snap', 'foo')] = [('foo', '1.3.0')]

        [finding] = findings(doctor.run(), 'state')

        assert finding.message == "installed by several package managers: 'apt' (1.2.4-1), 'snap' (1.3.0)"
        assert finding.hint == "Remove the copies you do not want with their package managers (Aplet installed it with 'apt')"

    def test_removed_outside_aplet(self, doctor, modules, host, detected):
        host['apt'] = '/usr/bin/apt'
        write_inventory(modules.inventory_path, {'foo': {'managers': {'apt': {}}}})
        write_state(modules, {'foo': managed('foo', 'apt')})

        [finding] = findings(doctor.run(), 'state')

        assert finding.message == "recorded as installed through 'apt', but 'apt' does not find it"
        assert finding.hint == "Install it again with 'aplet install --force foo'"

    def test_manager_that_cannot_tell_reports_nothing(self, doctor, modules, host, detected, monkeypatch):
        host['apt'] = '/usr/bin/apt'
        monkeypatch.setattr(modules.managers.Apt, 'is_installed_target', classmethod(lambda cls, target_mgr, candidate: None))
        write_inventory(modules.inventory_path, {'foo': {'managers': {'apt': {}}}})
        write_state(modules, {'foo': managed('foo', 'apt')})

        assert findings(doctor.run(), 'state') == []

    def test_shadowing_copy(self, doctor, modules, host, detected):
        host['apt'] = '/usr/bin/apt'
        write_inventory(modules.inventory_path, {'foo': {'version_check': 'foo --version', 'managers': {'apt': {}}}})
        write_state(modules, {'foo': managed('foo', 'apt')})
        detected.packages[('apt', 'foo')] = [('foo', '1.2.4-1')]
        detected.commands['foo'] = '1.5.0'

        [finding] = findings(doctor.run(), 'state')

        assert finding.message == (
            "its command reports version '1.5.0', but 'apt' reports '1.2.4-1'; "
            "another copy of the command probably comes first on PATH"
        )
        assert 'first on PATH' in finding.hint

    def test_command_agrees_with_the_package(self, doctor, modules, host, detected):
        host['apt'] = '/usr/bin/apt'
        write_inventory(modules.inventory_path, {'foo': {'version_check': 'foo --version', 'managers': {'apt': {}}}})
        write_state(modules, {'foo': managed('foo', 'apt', '2.47.1', '2.47.1')})
        detected.packages[('apt', 'foo')] = [('foo', '1:2.47.1-1ubuntu2')]
        detected.commands['foo'] = '2.47.1'

        assert findings(doctor.run(), 'state') == []

    def test_app_installed_outside_aplet(self, doctor, modules, host, detected):
        host['flatpak'] = '/usr/bin/flatpak'
        write_inventory(modules.inventory_path, {'git': {'version_check': 'git --version', 'managers': {'pacman': {}, 'flatpak': {}}}})
        detected.packages[('pacman', 'git')] = [('git', '2.47.1-1')]
        detected.packages[('flatpak', 'git')] = [('git', '2.40.0')]
        detected.commands['git'] = '9.9.9'

        assert findings(doctor.run(), 'state') == []
        assert detected.asked == [] and detected.prefetched == []

    def test_reads_only_the_managers_of_managed_apps(self, doctor, modules, host, detected):
        host.update({'apt': '/usr/bin/apt', 'snap': '/usr/bin/snap', 'flatpak': '/usr/bin/flatpak'})
        write_inventory(modules.inventory_path, {
            'foo': {'managers': {'apt': {}, 'snap': {}}},
            'bar': {'managers': {'flatpak': {}}},
        })
        write_state(modules, {'foo': managed('foo', 'apt')})
        detected.packages[('apt', 'foo')] = [('foo', '1.2.4-1')]

        doctor.run()

        assert sorted(set(detected.prefetched)) == ['apt', 'snap']
        assert {manager for manager, _ in detected.asked} == {'apt', 'snap'}

    def test_manager_gone_is_left_to_its_own_warning(self, doctor, modules, host, detected):
        write_inventory(modules.inventory_path, {'slack': {'version_check': 'slack --version', 'managers': {'snap': {}}}})
        write_state(modules, {'slack': managed('slack', 'snap', '4.41', '4.41')})
        detected.commands['slack'] = '4.40.0'

        [finding] = findings(doctor.run(), 'state')

        assert 'not available on this host' in finding.message
        assert detected.asked == []

    def test_read_only(self, doctor, modules, host, detected):
        host['pipx'] = '/usr/bin/pipx'
        config = write_config(modules, NO_BUILTIN + "VERSIONS:\n  httpie: 3.2.5\n")
        write_inventory(modules.inventory_path, {'httpie': {'version_check': 'http --version', 'managers': {'pipx': {}}}})
        write_state(modules, {'httpie': managed('httpie', 'pipx', '3.2.3', '3.2.3')})
        detected.packages[('pipx', 'httpie')] = [('httpie', '3.2.4')]
        detected.commands['httpie'] = '3.1.0'
        files = [config, modules.inventory_path, modules.state_path]
        before = [path.read_bytes() for path in files]

        assert len(findings(doctor.run(), 'state')) == 3

        assert [path.read_bytes() for path in files] == before

    def test_json_shape(self, doctor, modules, host, detected, capsys):
        host['apt'] = '/usr/bin/apt'
        write_inventory(modules.inventory_path, {'foo': {'managers': {'apt': {}}}})
        write_state(modules, {'foo': managed('foo', 'apt')})

        assert modules.main.main(['doctor', '--json']) == 0

        [finding] = json.loads(capsys.readouterr().out)['result']['findings']
        assert finding == {
            'group': 'state', 'severity': 'warning', 'subject': 'foo',
            'message': "recorded as installed through 'apt', but 'apt' does not find it",
            'hint': "Install it again with 'aplet install --force foo'", 'locations': [],
        }

    def test_single_inventory_skips_the_version_checks(self, doctor, modules, host, detected):
        host['apt'] = '/usr/bin/apt'
        shared = write_inventory(modules.home.joinpath('shared.yml'), {'foo': {'managers': {'apt': {}}}})
        write_inventory(modules.inventory_path, {'foo': {'managers': {'apt': {}}}})
        write_state(modules, {'foo': managed('foo', 'apt')})

        report = doctor.run(shared)

        assert report.groups == ('inventories',)
        assert report.findings == []
        assert detected.asked == [] and detected.prefetched == []


class TestManagerChecks:
    def test_healthy_managers_and_list(self, doctor, host):
        host['flatpak'] = '/usr/bin/flatpak'

        report = doctor.run()

        assert findings(report, 'managers') == []
        assert report.managers == [
            {'name': 'pacman', 'version': '7.1.0', 'default': True},
            {'name': 'flatpak', 'version': '1.16.0', 'default': False},
        ]
        text = render(doctor, report)
        pacman_line = next(line for line in text.splitlines() if 'pacman' in line)
        assert '7.1.0' in pacman_line and pacman_line.rstrip().endswith('default')

    def test_no_manager(self, doctor, host):
        host.clear()

        report = doctor.run()

        [finding] = findings(report, 'managers')
        assert finding.severity == 'error'
        assert report.managers == []

    def test_default_manager_missing(self, doctor, modules, host, caplog):
        write_config(modules, NO_BUILTIN + 'DEFAULT_PACKAGE_MANAGER: flatpak\n')

        [finding] = findings(doctor.run(), 'managers')

        assert (finding.severity, finding.subject) == ('warning', 'flatpak')
        assert "'pacman' instead" in finding.message
        assert not [record for record in caplog.records if record.levelno >= logging.WARNING]

    def test_configured_elevation_tool_missing(self, doctor, modules, host, elevation_tools, caplog):
        elevation_tools('sudo')
        write_config(modules, NO_BUILTIN + 'ELEVATION_TOOL: doas\n')

        [finding] = findings(doctor.run(), 'managers')

        assert (finding.severity, finding.subject) == ('warning', 'doas')
        assert 'doas is not installed; Aplet uses sudo instead' in finding.message
        assert not [record for record in caplog.records if record.levelno >= logging.WARNING]

    def test_configured_elevation_tool_missing_without_any_tool(self, doctor, modules, host, elevation_tools):
        elevation_tools()
        write_config(modules, NO_BUILTIN + 'ELEVATION_TOOL: sudo\n')

        [finding] = findings(doctor.run(), 'managers')

        assert finding.subject == 'sudo'
        assert finding.message.endswith('no sudo or doas is available')

    @pytest.mark.parametrize('installed', [(), ('doas',), ('sudo', 'doas')])
    def test_automatic_elevation_has_no_finding(self, doctor, modules, host, elevation_tools, installed):
        elevation_tools(*installed)

        assert findings(doctor.run(), 'managers') == []

    def test_installed_elevation_tool_has_no_finding(self, doctor, modules, host, elevation_tools):
        elevation_tools('sudo', 'doas')
        write_config(modules, NO_BUILTIN + 'ELEVATION_TOOL: doas\n')

        assert findings(doctor.run(), 'managers') == []

    def test_unusable_gitnest(self, doctor, modules, host):
        host['gitnest'] = '/usr/bin/gitnest'
        modules.managers.Gitnest._status = modules.managers.GitnestStatus(
            path='/usr/bin/gitnest', version='0.1.0', reason='gitnest 0.1.0 is older than the supported 0.5.0'
        )

        [finding] = findings(doctor.run(), 'managers')

        assert (finding.severity, finding.subject) == ('warning', 'gitnest')
        assert 'older than the supported' in finding.message

    def test_pip_from_virtualenv(self, doctor, modules, host, monkeypatch, tmp_path):
        sysinfo = importlib.import_module('aplet.sysinfo')
        venv = tmp_path.joinpath('venv')
        monkeypatch.setattr(sysinfo.sys, 'prefix', str(venv))
        host['pip'] = str(venv.joinpath('bin', 'pip'))

        [finding] = findings(doctor.run(), 'managers')

        assert (finding.severity, finding.subject) == ('warning', 'pip')
        assert 'venv' in finding.message

    def test_windows_binary_through_wsl(self, doctor, modules, host, monkeypatch):
        sysinfo = importlib.import_module('aplet.sysinfo')
        monkeypatch.setattr(sysinfo.platform, 'release', lambda: '5.15.167.4-microsoft-standard-WSL2')
        host['npm'] = '/mnt/c/Program Files/nodejs/npm'

        [finding] = findings(doctor.run(), 'managers')

        assert (finding.severity, finding.subject) == ('warning', 'npm')
        assert 'WSL interop' in finding.message


class TestReadOnly:
    def test_files_unchanged_and_nothing_runs(self, doctor, modules, host, monkeypatch):
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'docker': {}, 'broken': {'managers': 'x'}})
        config = write_config(modules, sources_config(('alice', alice), extra='DEFAULT_REPO_DIR: ~/Apps\n'))
        write_inventory(modules.inventory_path, {'docker': {}, 'mytool': {'dependencies': ['ghost']}})
        write_state(modules, {'neovim': {'installed': True, 'source': 'alice', 'method': 'snap', 'package': 'neovim', 'manager': {}}})
        files = [config, alice, modules.inventory_path, modules.state_path]
        before = [path.read_bytes() for path in files]
        calls = []

        def forbidden(*args, **kwargs):
            calls.append(args)
            raise AssertionError('doctor must not run commands')

        monkeypatch.setattr(subprocess, 'Popen', forbidden)
        for manager in modules.managers.MANAGERS.values():
            monkeypatch.setattr(manager, 'install', forbidden, raising=False)
            monkeypatch.setattr(manager, 'uninstall', forbidden, raising=False)
        monkeypatch.setattr(modules.main, '_require_terminal', forbidden)

        assert modules.main.main(['doctor']) == 1

        assert [path.read_bytes() for path in files] == before
        assert calls == []


class TestLoadWarnings:
    def fixture(self, modules):
        base = write_inventory(modules.home.joinpath('base.yml'), {'docker': {}})
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'docker': {}, 'broken': {'managers': 'x'}})
        ghost = modules.home.joinpath('ghost.yml')
        write_config(modules, sources_config(('base', base), ('alice', alice), ('gone', ghost)))

    def test_not_printed_separately(self, doctor, modules, host, caplog, capsys):
        self.fixture(modules)

        modules.main.main(['doctor'])

        assert not [record for record in caplog.records if record.levelno >= logging.WARNING]
        out = capsys.readouterr().out
        assert out.count('defined by several sources') == 1

    def test_parity_with_inv(self, doctor, modules, host, caplog, monkeypatch):
        self.fixture(modules)
        monkeypatch.setattr(modules.utils.Config, 'data', {})
        monkeypatch.setattr(modules.main, 'INVENTORY', None)
        modules.main.main(['inv'])
        logged = [
            record.getMessage() for record in caplog.records
            if record.levelno == logging.WARNING and record.name == 'aplet.inventory'
        ]

        report = doctor.run()

        inventory = modules.inventory.AppInventory().load(quiet=True)
        assert [issue.message for issue in inventory.load_issues] == logged
        assert len(logged) == 3
        assert sorted(subjects(report, 'inventories')) == sorted(issue.app or issue.layer for issue in inventory.load_issues)


class TestSingleInventory:
    def test_unregistered_file(self, doctor, modules, host):
        shared = write_inventory(modules.home.joinpath('shared', 'alice.yml'), {
            'neovim': {'managers': {'pacman': {}}}, 'broken': {'managers': 'pacman'},
        })
        modules.state_path.parent.mkdir(parents=True, exist_ok=True)
        modules.state_path.write_text('apps: [unclosed\n')
        write_config(modules, NO_BUILTIN + 'DEFAULT_REPO_DIR: ~/Apps\n')

        report = doctor.run(shared)

        assert report.groups == ('inventories',)
        assert report.skipped == {}
        [finding] = report.findings
        assert (finding.severity, finding.subject) == ('error', 'broken')
        assert report.managers == []
        assert 'Managers' not in render(doctor, report)

    def test_dependency_from_the_catalog(self, doctor, modules, host):
        write_inventory(modules.inventory_path, {'git': {}})
        shared = write_inventory(modules.home.joinpath('shared.yml'), {'mytool': {'dependencies': ['git']}})

        assert doctor.run(shared).findings == []

    def test_undefined_dependency(self, doctor, modules, host):
        shared = write_inventory(modules.home.joinpath('shared.yml'), {'mytool': {'dependencies': ['ghost']}})

        [finding] = doctor.run(shared).findings

        assert (finding.severity, finding.subject) == ('error', 'mytool')

    def test_invalid_config_resolves_against_the_file(self, doctor, modules, host):
        write_inventory(modules.inventory_path, {'git': {}})
        write_config(modules, 'PREFERENCE: [unclosed\n')
        shared = write_inventory(modules.home.joinpath('shared.yml'), {'mytool': {'dependencies': ['git']}})

        [finding] = doctor.run(shared).findings

        assert (finding.group, finding.subject) == ('inventories', 'mytool')

    def test_missing_path(self, doctor, modules, host):
        report = doctor.run(modules.home.joinpath('missing.yml'))

        [finding] = report.findings
        assert (finding.group, finding.severity) == ('inventories', 'error')
        assert 'missing.yml' in finding.subject
        assert report.exit_code == 1

    def test_repeated_app_fails_with_both_lines(self, doctor, modules, host, capsys):
        shared = modules.home.joinpath('shared', 'alice.yml')
        shared.parent.mkdir(parents=True)
        shared.write_text(HEADER + 'apps:\n  docker: {}\n  git: {}\n  docker:\n    tags: [b]\n')

        assert modules.main.main(['doctor', '--inventory', str(shared)]) == 1

        out = capsys.readouterr().out
        assert "docker: invalid entry in 'alice': defined twice in the same file (~/shared/alice.yml:3, :5)" in out

    def test_cli_option(self, doctor, modules, host, capsys):
        shared = write_inventory(modules.home.joinpath('shared.yml'), {'broken': {'managers': 'pacman'}})

        assert modules.main.main(['doctor', '--inventory', str(shared)]) == 1

        out = capsys.readouterr().out
        assert 'broken' in out and 'Config' not in out


class TestExitStatusAndJson:
    def warnings_only(self, modules):
        base = write_inventory(modules.home.joinpath('base.yml'), {'docker': {}})
        write_config(modules, sources_config(('base', base, {'exclude': ['dokcer', 'podmn']})))

    def test_only_warnings(self, doctor, modules, host):
        self.warnings_only(modules)

        assert modules.main.main(['doctor']) == 0

    def test_strict(self, doctor, modules, host):
        self.warnings_only(modules)

        assert modules.main.main(['doctor', '--strict']) == 1

    def test_healthy(self, doctor, modules, host, capsys):
        assert modules.main.main(['doctor']) == 0

        out = capsys.readouterr().out
        assert out.count('no problems found') == 4
        assert out.rstrip().endswith('0 errors, 0 warnings')

    def test_json_failed(self, doctor, modules, host, capsys):
        write_config(modules, sources_config(('alice', modules.home.joinpath('alice.yml'))))

        assert modules.main.main(['doctor', '--json']) == 1

        document = json.loads(capsys.readouterr().out)
        assert (document['command'], document['status'], document['log']) == ('doctor', 'failed', None)
        result = document['result']
        assert set(result) == {'findings', 'skipped', 'managers', 'summary'}
        [finding] = result['findings']
        assert finding == {
            'group': 'inventories', 'severity': 'error', 'subject': 'alice',
            'message': finding['message'], 'hint': finding['hint'], 'locations': [],
        }
        assert result['skipped'] == []
        assert result['managers'] == [{'name': 'pacman', 'version': '7.1.0', 'default': True}]
        assert result['summary'] == {'errors': 1, 'warnings': 0}

    def test_json_locations_of_a_repeated_app(self, doctor, modules, host, capsys):
        alice = modules.home.joinpath('alice.yml')
        alice.write_text(HEADER + 'apps:\n  docker: {}\n  git: {}\n  docker: {}\n')
        write_config(modules, sources_config(('alice', alice)))

        assert modules.main.main(['doctor', '--json']) == 1

        [finding] = json.loads(capsys.readouterr().out)['result']['findings']
        assert finding['subject'] == 'docker'
        assert finding['locations'] == ['~/alice.yml:3', '~/alice.yml:5']

    def test_json_locations_of_entry_findings(self, doctor, modules, host, capsys):
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'mytool': {'dependencies': ['ghost']}, 'broken': {'tags': 'x'}})
        write_config(modules, sources_config(('alice', alice)))

        assert modules.main.main(['doctor', '--json']) == 1

        findings_by_subject = {f['subject']: f for f in json.loads(capsys.readouterr().out)['result']['findings']}
        assert findings_by_subject['broken']['locations'] == ['~/alice.yml:6']
        assert findings_by_subject['mytool']['locations'] == ['~/alice.yml:3']

    def test_clash_names_every_definition(self, doctor, modules, host):
        base = write_inventory(modules.home.joinpath('base.yml'), {'docker': {}})
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'git': {}, 'docker': {}})
        write_config(modules, sources_config(('base', base), ('alice', alice)))

        [finding] = findings(doctor.run(), 'inventories')

        assert finding.locations == ('~/alice.yml:4', '~/base.yml:3')

    def test_json_strict(self, doctor, modules, host, capsys):
        self.warnings_only(modules)

        assert modules.main.main(['doctor', '--json', '--strict']) == 1

        document = json.loads(capsys.readouterr().out)
        assert document['status'] == 'failed'
        assert document['result']['summary'] == {'errors': 0, 'warnings': 2}

    def test_json_completed_with_warnings(self, doctor, modules, host, capsys):
        self.warnings_only(modules)

        assert modules.main.main(['doctor', '--json']) == 0

        assert json.loads(capsys.readouterr().out)['status'] == 'completed'

    def test_json_skipped(self, doctor, modules, host, capsys):
        write_config(modules, 'PREFERENCE: [unclosed\n')

        modules.main.main(['doctor', '--json'])

        skipped = json.loads(capsys.readouterr().out)['result']['skipped']
        assert skipped == [
            {'group': 'inventories', 'reason': 'the configuration cannot be loaded'},
            {'group': 'state', 'reason': 'the configuration cannot be loaded'},
        ]

    def test_text_uses_words_without_colors(self, doctor, modules, host, monkeypatch, capsys):
        write_inventory(modules.inventory_path, {'mytool': {'dependencies': ['ghost']}})
        monkeypatch.setenv('NO_COLOR', '1')

        modules.main.main(['doctor'])

        out = capsys.readouterr().out
        assert '\x1b[' not in out
        line = next(line for line in out.splitlines() if 'ghost' in line)
        assert line.split()[0] == 'error'
        assert 'hint:' in out
        assert out.rstrip().endswith('1 error, 0 warnings')


class TestRegistry:
    def test_extra_check_runs(self, doctor, host, monkeypatch):
        monkeypatch.setattr(doctor, '_CHECKS', {group: list(checks) for group, checks in doctor._CHECKS.items()})

        @doctor.register('inventories')
        def check_extra(ctx):
            yield doctor.Finding('inventories', 'warning', 'docker', 'overridden upstream', 'review it')

        [finding] = findings(doctor.run(), 'inventories')

        assert (finding.subject, finding.message) == ('docker', 'overridden upstream')

    def test_crashing_check_becomes_an_error(self, doctor, host, monkeypatch):
        monkeypatch.setattr(doctor, '_CHECKS', {group: list(checks) for group, checks in doctor._CHECKS.items()})

        @doctor.register('state')
        def check_broken(ctx):
            raise RuntimeError('boom')

        report = doctor.run()

        [finding] = findings(report, 'state')
        assert (finding.severity, finding.subject) == ('error', 'check_broken')
        assert 'boom' in finding.message
        assert findings(report, 'managers') == []
        assert report.managers

    def test_unknown_group(self, doctor):
        with pytest.raises(ValueError):
            doctor.register('network')


class TestLoadProblems:
    def load(self, modules):
        modules.utils.Config.load()
        return modules.inventory.AppInventory().load(quiet=True)

    def test_invalid_entry_and_clash_with_locations(self, doctor, modules, host):
        base = write_inventory(modules.home.joinpath('base.yml'), {'docker': {}})
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'docker': {}, 'broken': {'managers': 'pacman'}})
        write_config(modules, sources_config(('base', base), ('alice', alice)))

        problems = doctor.load_problems(self.load(modules))

        assert [(finding.severity, finding.subject) for finding in problems] == [
            ('error', 'broken'), ('warning', 'docker'),
        ]
        assert problems[0].locations and problems[0].locations[0].startswith('~')
        assert problems[0].hint

    def test_clean_setup_has_no_problems(self, doctor, modules, host):
        write_inventory(modules.inventory_path, {'mytool': {}})

        assert doctor.load_problems(self.load(modules)) == []

    def test_undefined_dependency_is_not_a_load_problem(self, doctor, modules, host):
        write_inventory(modules.inventory_path, {'mytool': {'dependencies': ['ghost']}})

        assert doctor.load_problems(self.load(modules)) == []
