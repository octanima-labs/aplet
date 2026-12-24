"""Installed versions: parsing command output, ``version_check``, detection, and display.

No real package manager runs: manager lists come from canned output, and
version commands are Python one-liners run through the real shell runner.
"""

import re
import sys

import pytest
import yaml


def load(modules, apps):
    modules.inventory_path.write_text('### APLET INVENTORY ###\n' + yaml.safe_dump({'apps': apps}, sort_keys=False))
    return modules.inventory.AppInventory().load(modules.inventory_path)


def parse(modules, name, data):
    return modules.inventory.AppInventory().parse_app_item(name, data)


def python_command(modules, tmp_path, code):
    """Return a shell command that runs ``code`` with this Python, from a script file (no quoting surprises)."""
    script = tmp_path.joinpath('version_script.py')
    script.write_text(code, encoding='utf-8')
    quote = modules.utils.Shell.quote
    prefix = '& ' if modules.utils.platform.system() == 'Windows' else ''
    return f"{prefix}{quote(sys.executable)} {quote(str(script))}"


class TestParseVersionOutput:
    @pytest.mark.parametrize(('stdout', 'expected'), [
        ('git version 2.47.1', '2.47.1'),
        ('node v20.11.1', '20.11.1'),
        ('GNU bash, version 5.2.21(1)-release (x86_64-pc-linux-gnu)', '5.2.21'),
        ('Docker version 24.0.7, build afdd53b', '24.0.7'),
        ('ffmpeg version n6.1 Copyright (c) 2000-2023 the FFmpeg developers', '6.1'),
        ('curl 8.5.0 (x86_64-pc-linux-gnu) libcurl/8.5.0 OpenSSL/3.0.13', '8.5.0'),
        ('Python 3.12.1', '3.12.1'),
        ('pyenv 2.4.17', '2.4.17'),
        ('tool 1.3.0-rc1 (2024-01-02)', '1.3.0-rc1'),
        ('yay v12.4.2 - libalpm v15.0.0', '12.4.2'),
    ])
    def test_first_dotted_version_on_stdout(self, modules, stdout, expected):
        assert modules.versions.parse_version_output(stdout) == expected

    def test_version_on_stderr_when_stdout_has_none(self, modules):
        assert modules.versions.parse_version_output('', 'openjdk version "21.0.1" 2023-10-17') == '21.0.1'

    def test_stdout_wins_over_stderr(self, modules):
        assert modules.versions.parse_version_output('tool 1.4.0', 'warning: lib 9.9.9') == '1.4.0'

    @pytest.mark.parametrize('stdout', ['usage: tool [options]', 'built for x86_64 on 2023-10-17', 'since 2019', ''])
    def test_no_version(self, modules, stdout):
        assert modules.versions.parse_version_output(stdout) is None

    def test_pattern_version_group(self, modules):
        pattern = re.compile(r'Release (?P<version>\S+)')

        assert modules.versions.parse_version_output('Tool\nRelease 2024.1-b3\n', pattern=pattern) == '2024.1-b3'

    def test_pattern_without_group_uses_the_whole_match(self, modules):
        assert modules.versions.parse_version_output('build r1234', pattern=re.compile(r'r\d+')) == 'r1234'

    def test_pattern_searches_stderr_too(self, modules):
        assert modules.versions.parse_version_output('', 'Release 7', pattern=re.compile(r'Release (?P<version>\d+)')) == '7'

    def test_installed_version_json(self, modules):
        entry = modules.versions.InstalledVersion('apt', 'foo', '1.2-1')

        assert entry.to_json() == {'source': 'apt', 'package': 'foo', 'version': '1.2-1', 'active': True}


class TestVersionCheckField:
    def test_short_form(self, modules):
        app = parse(modules, 'pyenv', {'version_check': 'pyenv --version'})

        assert app.version_check.cmd == 'pyenv --version'
        assert app.version_check.pattern is None
        assert app.version_check.to_data() == 'pyenv --version'

    def test_extended_form(self, modules):
        app = parse(modules, 'tool', {'version_check': {'cmd': 'tool info', 'pattern': r'Release (?P<version>\S+)'}})

        assert app.version_check.cmd == 'tool info'
        assert app.version_check.pattern.pattern == r'Release (?P<version>\S+)'
        assert app.version_check.to_data() == {'cmd': 'tool info', 'pattern': r'Release (?P<version>\S+)'}

    def test_extended_form_without_pattern(self, modules):
        assert parse(modules, 'tool', {'version_check': {'cmd': 'tool -V'}}).version_check.pattern is None

    def test_app_name_placeholder(self, modules):
        assert parse(modules, 'tool', {'version_check': '{{app:name}} --version'}).version_check is not None

    def test_absent(self, modules):
        assert parse(modules, 'tool', {}).version_check is None

    @pytest.mark.parametrize('value', [
        {'cmd': 'tool info', 'pattern': '(unclosed'},
        {'pattern': 'x'},
        {'cmd': 'tool', 'regex': 'x'},
        {'cmd': ''},
        '   ',
        3,
        ['tool', '--version'],
        'tool --version {{app:version}}',
        'tool {{install:destination}}',
        'tool {{app:name',
        {'cmd': 'tool', 'pattern': ''},
    ])
    def test_invalid_value_names_the_app_and_field(self, modules, value):
        with pytest.raises((TypeError, ValueError)) as exc:
            parse(modules, 'tool', {'version_check': value})

        assert "'tool'" in str(exc.value)
        assert 'version_check' in str(exc.value)

    def test_invalid_entry_is_skipped_with_its_location(self, modules, caplog):
        inventory = load(modules, {
            'tool': {'version_check': {'cmd': 'tool info', 'pattern': '(unclosed'}},
            'tmux': {'managers': {'pacman': None}},
        })

        assert inventory.get_app('tool') is None
        assert inventory.get_app('tmux') is not None
        issues = [issue for issue in inventory.load_issues if issue.app == 'tool']
        assert issues and issues[0].extra['locations']

    def test_check_field_for_editors(self, modules):
        inventory = modules.inventory.AppInventory()

        assert inventory.check_field('tool', 'version_check', 'tool --version') is None
        assert 'version_check' in inventory.check_field('tool', 'version_check', {'cmd': 'x', 'pattern': '('})


class TestVersionCheckRun:
    def check(self, modules, command, pattern=None):
        return modules.runners.VersionCheck(command, re.compile(pattern) if pattern else None)

    def test_version_on_stdout(self, modules, tmp_path):
        command = python_command(modules, tmp_path, "print('pyenv 2.4.17')")

        assert self.check(modules, command).run('pyenv') == '2.4.17'

    def test_version_on_stderr_and_non_zero_exit(self, modules, tmp_path):
        command = python_command(modules, tmp_path, "import sys\nsys.stderr.write('tool 1.4.0\\n')\nsys.exit(1)")

        assert self.check(modules, command).run('tool') == '1.4.0'

    def test_pattern(self, modules, tmp_path):
        command = python_command(modules, tmp_path, "print('Tool\\nRelease 2024.1-b3')")

        assert self.check(modules, command, r'Release (?P<version>\S+)').run('tool') == '2024.1-b3'

    def test_no_version(self, modules, tmp_path):
        command = python_command(modules, tmp_path, "print('usage: tool [options]')")

        assert self.check(modules, command).run('tool') is None

    def test_missing_command(self, modules):
        assert self.check(modules, 'aplet-no-such-command-xyz --version').run('tool') is None

    def test_standard_input_is_closed(self, modules, tmp_path):
        command = python_command(modules, tmp_path, "import sys\ndata = sys.stdin.read()\nprint('tool 1.0.0' if data == '' else 'tool 9.9.9')")

        assert self.check(modules, command).run('tool') == '1.0.0'

    def test_command_that_hangs_is_stopped(self, modules, tmp_path, monkeypatch):
        monkeypatch.setattr(modules.runners, 'VERSION_CHECK_TIMEOUT', 1)
        command = python_command(modules, tmp_path, "import time\nprint('tool 1.0.0', flush=True)\ntime.sleep(30)")

        assert self.check(modules, command).run('tool') is None

    def test_runs_read_only(self, modules, monkeypatch):
        seen = []

        def run(command, **kwargs):
            seen.append((command, modules.runners.session.command_kind(), kwargs))
            return modules.utils.subprocess.CompletedProcess(command, 0, 'tool 3.1.0\n', '')

        monkeypatch.setattr(modules.runners.ut.Shell, 'run', run)

        assert self.check(modules, '{{app:name}} --version').run('tool') == '3.1.0'
        command, kind, kwargs = seen[0]
        assert command == 'tool --version'
        assert kind == modules.runners.session.READ
        assert kwargs['check'] is False and kwargs['timeout'] == modules.runners.VERSION_CHECK_TIMEOUT
        assert kwargs['start_new_session'] is True


class TestVersionCheckDraft:
    ENTRY = (
        'mytool:\n'
        '  description: My tool\n'
        '  # how to read its version\n'
        '  version_check: mytool --version\n'
        '  managers:\n'
        '    apt:\n'
    )

    @pytest.fixture
    def draft(self, modules):
        import importlib

        entry_draft = importlib.import_module('aplet.tui.entry_draft')
        inventory = modules.inventory.AppInventory().load(modules.inventory_path)
        return entry_draft.EntryDraft(inventory, self.ENTRY, layer='user', path=modules.inventory_path)

    def test_known_field_kept_by_unrelated_edits(self, draft):
        draft.set_field('description', 'Another tool')

        assert 'version_check' not in draft.other_keys()
        assert '  # how to read its version\n  version_check: mytool --version\n' in draft.render()
        assert draft.version_check_parts() == ('mytool --version', '')

    def test_short_form_from_the_form(self, draft):
        draft.set_version_check('  mytool -V ', '')

        assert draft.value('version_check') == 'mytool -V'
        assert draft.valid

    def test_extended_form_from_the_form(self, draft):
        draft.set_version_check('mytool info', r'Release (?P<version>\S+)')

        assert draft.value('version_check') == {'cmd': 'mytool info', 'pattern': r'Release (?P<version>\S+)'}
        assert draft.version_check_parts() == ('mytool info', r'Release (?P<version>\S+)')
        assert draft.valid

    def test_cleared(self, draft):
        draft.set_version_check('', '')

        assert 'version_check' not in draft.render()

    def test_invalid_pattern_is_reported_on_the_field(self, draft):
        draft.set_version_check('mytool info', '(unclosed')

        error = draft.error_for('General', 'version_check')
        assert error is not None and 'pattern' in error.message
        assert draft.value('version_check') == 'mytool --version'


@pytest.fixture
def versions_host(modules, monkeypatch):
    """A host whose available managers and their installed packages are set per test, without running anything.

    ``versions_host.packages[(MANAGER, CANDIDATE)]`` is the list of
    ``(package, version)`` pairs that manager reports; ``versions_host.calls``
    records every manager asked for versions.
    """
    state = {'managers': [], 'packages': {}, 'calls': []}
    InstalledVersion = modules.versions.InstalledVersion
    monkeypatch.setattr(modules.utils.Platform, 'detect_package_managers', lambda *args, **kwargs: list(state['managers']))
    monkeypatch.setattr(modules.inventory.shutil, 'which', lambda name: None)
    for manager in modules.managers.MANAGERS.values():
        def installed_versions(cls, target_mgr, candidate):
            state['calls'].append((cls.NAME, candidate))
            return [InstalledVersion(cls.NAME, package, version) for package, version in state['packages'].get((cls.NAME, candidate), [])]

        def is_installed_target(cls, target_mgr, candidate):
            return (cls.NAME, candidate) in state['packages']

        monkeypatch.setattr(manager, 'installed_versions', classmethod(installed_versions))
        monkeypatch.setattr(manager, 'is_installed_target', classmethod(is_installed_target))

    class Host:
        def __getattr__(self, name):
            return state[name]

        def use(self, *managers):
            state['managers'] = list(managers)

    return Host()


def record(modules, name, method):
    modules.state.StateStore().record_install(name, source='user', method=method, package=name, manager={})


class TestDetection:
    def test_one_manager(self, modules, versions_host):
        versions_host.use('pacman')
        versions_host.packages[('pacman', 'git')] = [('git', '2.47.1-1')]
        inventory = load(modules, {'git': {'managers': {'pacman': None}}})

        assert inventory.installed_versions(inventory.get_app('git')) == [
            modules.versions.InstalledVersion('pacman', 'git', '2.47.1-1'),
        ]

    def test_several_packages(self, modules, versions_host):
        versions_host.use('apt')
        versions_host.packages[('apt', 'foo foo-data')] = [('foo', '1.2.4-1'), ('foo-data', '1.2.3-1')]
        inventory = load(modules, {'foo': {'candidate': 'foo foo-data', 'managers': {'apt': None}}})

        assert [(entry.package, entry.version) for entry in inventory.installed_versions(inventory.get_app('foo'))] == [
            ('foo', '1.2.4-1'), ('foo-data', '1.2.3-1'),
        ]

    def test_several_managers_recorded_method_first(self, modules, versions_host):
        versions_host.use('apt', 'snap')
        versions_host.packages[('apt', 'foo')] = [('foo', '1.2.4-1')]
        versions_host.packages[('snap', 'foo')] = [('foo', '1.3.0')]
        record(modules, 'foo', 'snap')
        inventory = load(modules, {'foo': {'managers': {'apt': None, 'snap': None}}})

        assert [entry.source for entry in inventory.installed_versions(inventory.get_app('foo'))] == ['snap', 'apt']

    def test_unavailable_manager_is_not_asked(self, modules, versions_host):
        versions_host.use('apt')
        versions_host.packages[('apt', 'foo')] = [('foo', '1.2.4-1')]
        inventory = load(modules, {'foo': {'managers': {'apt': None, 'snap': None}}})

        inventory.installed_versions(inventory.get_app('foo'))

        assert versions_host.calls == [('apt', 'foo')]

    def test_recorded_app_removed_outside_aplet(self, modules, versions_host):
        versions_host.use('apt')
        record(modules, 'foo', 'apt')
        inventory = load(modules, {'foo': {'managers': {'apt': None}}})

        assert inventory.installed_versions(inventory.get_app('foo')) == []

    def test_not_installed(self, modules, versions_host):
        versions_host.use('apt')
        inventory = load(modules, {'foo': {'managers': {'apt': None}}})

        assert inventory.installed_versions(inventory.get_app('foo')) == []

    def test_version_command_is_the_fallback(self, modules, versions_host, monkeypatch):
        runs = []
        monkeypatch.setattr(modules.runners.VersionCheck, 'run', lambda self, app_name: runs.append(app_name) or '2.4.17')
        record(modules, 'pyenv', 'linux')
        inventory = load(modules, {'pyenv': {
            'version_check': 'pyenv --version',
            'installers': {'linux': [{'cmd': 'true'}]},
        }})

        assert inventory.installed_versions(inventory.get_app('pyenv')) == [
            modules.versions.InstalledVersion('version_check', None, '2.4.17'),
        ]
        assert runs == ['pyenv']

    def test_manager_version_wins_over_the_command(self, modules, versions_host, monkeypatch):
        runs = []
        monkeypatch.setattr(modules.runners.VersionCheck, 'run', lambda self, app_name: runs.append(app_name) or '9')
        versions_host.use('apt')
        versions_host.packages[('apt', 'foo')] = [('foo', '1.2.4-1')]
        inventory = load(modules, {'foo': {'version_check': 'foo --version', 'managers': {'apt': None}}})

        assert [entry.source for entry in inventory.installed_versions(inventory.get_app('foo'))] == ['apt']
        assert runs == []

    def test_command_always_runs_when_asked(self, modules, versions_host, monkeypatch):
        runs = []
        monkeypatch.setattr(modules.runners.VersionCheck, 'run', lambda self, app_name: runs.append(app_name) or '1.5.0')
        versions_host.use('apt')
        versions_host.packages[('apt', 'foo')] = [('foo', '1.2.4-1')]
        inventory = load(modules, {'foo': {'version_check': 'foo --version', 'managers': {'apt': None}}})

        entries = inventory.installed_versions(inventory.get_app('foo'), run_version_check='always')

        assert [(entry.source, entry.version) for entry in entries] == [('apt', '1.2.4-1'), ('version_check', '1.5.0')]
        assert runs == ['foo']

    def test_unknown_version_check_mode(self, modules, versions_host):
        inventory = load(modules, {'foo': {'managers': {'apt': None}}})

        with pytest.raises(ValueError, match='version_check mode'):
            inventory.installed_versions(inventory.get_app('foo'), installed=True, run_version_check='never')

    def test_command_runs_when_the_manager_cannot_tell(self, modules, versions_host, monkeypatch):
        monkeypatch.setattr(modules.runners.VersionCheck, 'run', lambda self, app_name: '1.5.0')
        versions_host.use('apt')
        versions_host.packages[('apt', 'foo')] = [('foo', None)]
        inventory = load(modules, {'foo': {'version_check': 'foo --version', 'managers': {'apt': None}}})

        assert [(entry.source, entry.version) for entry in inventory.installed_versions(inventory.get_app('foo'))] == [
            ('apt', None), ('version_check', '1.5.0'),
        ]

    def test_command_without_version(self, modules, versions_host, monkeypatch):
        monkeypatch.setattr(modules.runners.VersionCheck, 'run', lambda self, app_name: None)
        record(modules, 'pyenv', 'linux')
        inventory = load(modules, {'pyenv': {'version_check': 'pyenv --version', 'installers': {'linux': [{'cmd': 'true'}]}}})

        assert inventory.installed_versions(inventory.get_app('pyenv')) == [
            modules.versions.InstalledVersion('version_check', None, None),
        ]

    def test_failing_manager_leaves_the_others(self, modules, versions_host, monkeypatch):
        versions_host.use('apt', 'snap')
        versions_host.packages[('snap', 'foo')] = [('foo', '1.3.0')]
        record(modules, 'foo', 'snap')

        def broken(cls, target_mgr, candidate):
            raise RuntimeError('apt is broken')

        monkeypatch.setattr(modules.managers.Apt, 'installed_versions', classmethod(broken))
        inventory = load(modules, {'foo': {'managers': {'apt': None, 'snap': None}}})

        assert [entry.source for entry in inventory.installed_versions(inventory.get_app('foo'))] == ['snap']


class TestLabels:
    def entries(self, modules, *items):
        return tuple(modules.versions.InstalledVersion(*item) for item in items)

    def test_two_managers(self, modules):
        listing = modules.main.listing
        entries = self.entries(modules, ('apt', 'foo', '1.2.4-1'), ('snap', 'foo', '1.3.0'))

        assert listing.installed_versions_label(entries, installed=True) == '1.2.4-1 (apt), 1.3.0 (snap)'

    def test_packages_sharing_a_version_appear_once(self, modules):
        entries = self.entries(modules, ('apt', 'foo', '1.2-1'), ('apt', 'foo-data', '1.2-1'))

        assert modules.main.listing.installed_versions_label(entries, installed=True) == '1.2-1 (apt)'

    def test_packages_with_different_versions(self, modules):
        entries = self.entries(modules, ('apt', 'foo', '1.2.4-1'), ('apt', 'foo-data', '1.2.3-1'))

        assert modules.main.listing.installed_versions_label(entries, installed=True) == 'foo 1.2.4-1, foo-data 1.2.3-1 (apt)'

    def test_unknown_version(self, modules):
        entries = self.entries(modules, ('pacman', 'tmux', None))

        assert modules.main.listing.installed_versions_label(entries, installed=True) == '? (pacman)'

    def test_gitnest_active_and_inactive(self, modules):
        entries = self.entries(
            modules, ('gitnest', 'github/nodejs/node', 'v20.18.1', True), ('gitnest', 'github/nodejs/node', 'v18.20.4', False),
        )

        assert modules.main.listing.installed_versions_label(entries, installed=True) == (
            'v20.18.1 (gitnest, active), v18.20.4 (gitnest)'
        )

    def test_gitnest_single_active_version(self, modules):
        entries = self.entries(modules, ('gitnest', 'github/o/tool', 'v1', True))

        assert modules.main.listing.installed_versions_label(entries, installed=True) == 'v1 (gitnest, active)'

    def test_installed_without_entries_and_not_installed(self, modules):
        label = modules.main.listing.installed_versions_label

        assert label((), installed=True) == 'unknown'
        assert label((), installed=False) == 'none'

    def test_primary_version_and_other_sources(self, modules):
        listing = modules.main.listing
        entries = self.entries(
            modules, ('snap', 'foo', '1.3.0'), ('apt', 'foo', '1.2.4-1'), ('apt', 'foo-data', '1.2.4-1'),
        )

        primary, others = listing.primary_installed_version(entries)

        assert (primary.source, primary.version, others) == ('snap', '1.3.0', 1)
        view = listing.AppView(name='foo', installed=True, managed=True, method='snap', installed_versions=entries)
        assert listing.installed_version_cell(view) == '1.3.0 +1'

    def test_primary_is_the_active_entry(self, modules):
        entries = self.entries(modules, ('gitnest', 'r', 'v1', False), ('gitnest', 'r', 'v2', True))

        assert modules.main.listing.primary_installed_version(entries)[0].version == 'v2'

    def test_cells(self, modules):
        listing = modules.main.listing

        def cell(installed, entries):
            return listing.installed_version_cell(
                listing.AppView(name='x', installed=installed, managed=False, method=None, installed_versions=entries),
            )

        assert cell(False, ()) == ''
        assert cell(True, ()) == '?'
        assert cell(True, self.entries(modules, ('apt', 'x', None))) == '?'


class TestBundledInventory:
    @pytest.mark.parametrize(('name', 'output', 'expected'), [
        ('pyenv', 'pyenv 2.4.17\n', '2.4.17'),
        ('nodejs', 'v24.18.0\n', '24.18.0'),
        ('rustup', 'rustup 1.27.1 (54dd3d00f 2024-04-24)\n', '1.27.1'),
        ('yay', 'yay v13.1.0 - libalpm v16.0.1\n', '13.1.0'),
        ('hermes-agent', 'Hermes Agent v1.0.7 (364f658)\nPython: 3.12.4\n', '1.0.7'),
        ('opencode', 'opencode v2.4.6\n', '2.4.6'),
        ('orca-ide', '1.4.255\n', '1.4.255'),
        ('vscode', '1.138.0\n7debcd0e2acdea1c52de81bf9ee1620444407dda\nx64\n', '1.138.0'),
        ('code-oss', '1.138.0\n7debcd0e2acdea1c52de81bf9ee1620444407dda\nx64\n', '1.138.0'),
    ])
    def test_version_commands_parse_their_output(self, modules, monkeypatch, name, output, expected):
        inventory = modules.inventory.AppInventory().load(modules.utils.Config.BUILTIN_INVENTORY_PATH)
        app = inventory.get_app(name)
        monkeypatch.setattr(
            modules.runners.ut.Shell, 'run',
            lambda command, **kwargs: modules.utils.subprocess.CompletedProcess(command, 0, output, ''),
        )

        assert app.version_check is not None
        assert app.version_check.run(name) == expected

    @pytest.mark.parametrize(('name', 'package', 'first'), [
        ('uv', 'uv', None),
        ('pipx', 'python-pipx', 'macos_linux'),
        ('niri', 'niri', 'arch'),
    ])
    def test_pacman_entries_detect_without_changing_the_installer(self, modules, name, package, first):
        inventory = modules.inventory.AppInventory().load(modules.utils.Config.BUILTIN_INVENTORY_PATH)
        app = inventory.get_app(name)

        assert inventory._get_manager_candidate(app, app.managers['pacman']) == package
        assert (app.preference[0] if app.preference else None) == first

    def test_vscode_and_code_oss_are_told_apart(self, modules, monkeypatch):
        """Both put 'code' on PATH; neither counts as installed because of the other's command."""
        inventory = modules.inventory.AppInventory().load(modules.utils.Config.BUILTIN_INVENTORY_PATH)
        monkeypatch.setattr(modules.utils.Platform, 'detect_package_managers', lambda *args, **kwargs: [])
        monkeypatch.setattr(modules.inventory.shutil, 'which', lambda name: f'/usr/bin/{name}' if name == 'code' else None)
        vscode, code_oss = inventory.get_app('vscode'), inventory.get_app('code-oss')

        assert inventory.is_app_installed(vscode) is False
        assert inventory.is_app_installed(code_oss) is False
        assert inventory._get_manager_candidate(code_oss, code_oss.managers['pacman']) == 'code'
        assert {name: inventory._get_manager_candidate(vscode, vscode.managers[name]) for name in ('dnf', 'snap')} == {
            'dnf': 'code', 'snap': 'code',
        }
