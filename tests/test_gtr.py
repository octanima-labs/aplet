"""Tests for the gtr manager. gtr itself is never run: its CLI is replaced by canned schema-2 YAML."""

import importlib
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml


GTR_PATH = '/usr/bin/gtr'


def list_document(*records):
    """Build a ``gtr list --installed --yaml`` document from ``(provider, owner, repo, tag, item)`` tuples."""
    providers: dict = {}
    for provider, owner, repo, tag, item in records:
        owners = providers.setdefault(provider, {})
        repos = owners.setdefault(owner, {})
        tags = repos.setdefault(repo, {})
        tags.setdefault(tag, []).append({'name': tag, 'installed': True, 'missing': False, 'active': False, **item})
    return {
        'app_dir': '/home/u/.gtr',
        'installed_only': True,
        'providers': [
            {
                'name': provider,
                'owners': [
                    {
                        'name': owner,
                        'repos': [
                            {
                                'owner': owner,
                                'name': repo,
                                'tags': [{'name': tag, 'path': None, 'items': items} for tag, items in tags.items()],
                            }
                            for repo, tags in repos.items()
                        ],
                    }
                    for owner, repos in owners.items()
                ],
            }
            for provider, owners in providers.items()
        ],
    }


def install_document(destination):
    return {
        'download': {'path': f'{destination}/tool.tar.gz', 'source_url': 'https://example.com/tool.tar.gz'},
        'install': {'destination': str(destination), 'kind': 'archive'},
    }


def removed_version(install_id, tag='v1', handoff=None):
    """One ``removed[]`` item of a schema-2 uninstall result."""
    return {
        'tag': tag,
        'install_id': install_id,
        'destination': f'/home/u/.gtr/github/o/app/{tag}',
        'metadata_removed': handoff is None,
        'notes': [],
        'handoff': handoff,
    }


def uninstall_document(repo_key, *removed, promoted=None):
    provider, *owner, repo = repo_key.split('/')
    return {
        'name': repo_key,
        'provider': provider,
        'owner': '/'.join(owner),
        'repo': repo,
        'removed': list(removed),
        'promoted': promoted,
        'notes': [],
    }


def handoff_document(package_path, manager='apt'):
    return {
        'download': {'path': package_path, 'source_url': 'https://example.com/app_1.2.0_amd64.deb'},
        'handoff': {
            'package_manager': manager,
            'package_name': None,
            'command': f'sudo apt install {package_path} && gtr install --confirm {package_path}',
            'confirm_command': f'gtr install --confirm {package_path}',
        },
    }


class FakeGtr:
    """Answer gtr invocations from a list of ``(predicate, returncode, document)`` rules, recording argv."""

    def __init__(self):
        self.calls: list[list[str]] = []
        self.stdin: list[object] = []
        self.rules: list = []
        self.records = list_document()

    def on(self, *words, returncode=0, document=None):
        self.rules.append((words, returncode, document))
        return self

    def __call__(self, cmd, **kwargs):
        args = list(cmd[1:])
        self.calls.append(args)
        self.stdin.append(kwargs.get('stdin'))
        if args[:2] == ['list', '--installed']:
            return SimpleNamespace(returncode=0, stdout=yaml.safe_dump(self.records))
        for words, returncode, document in self.rules:
            if all(word in args for word in words):
                stdout = '' if document is None else yaml.safe_dump(document)
                return SimpleNamespace(returncode=returncode, stdout=stdout)
        raise AssertionError(f'unexpected gtr call: {args}')

    def commands(self, verb):
        return [call for call in self.calls if call and call[0] == verb]


@pytest.fixture
def gtr(modules, monkeypatch):
    """Make gtr 0.4.0 usable and route every gtr call to a :class:`FakeGtr`."""
    managers = modules.managers
    managers.Gtr._status = managers.GtrStatus(path=GTR_PATH, version='0.4.0', schema=2)
    managers.Gtr._records = None
    fake = FakeGtr()
    monkeypatch.setattr(managers.subprocess, 'run', fake)
    return fake


@pytest.fixture
def system(modules, monkeypatch):
    """Record apt calls instead of running them; apt is available."""
    calls = []
    apt = modules.managers.Apt
    monkeypatch.setattr(apt, 'available_on_host', classmethod(lambda cls: True))
    monkeypatch.setattr(apt, 'install', staticmethod(lambda *targets: calls.append(('install', targets))))
    monkeypatch.setattr(apt, 'uninstall', staticmethod(lambda *targets: calls.append(('uninstall', targets))))
    return calls


def load_inventory(modules, apps):
    path = modules.inventory_path
    path.write_text('### APLET INVENTORY ###\n' + yaml.safe_dump({'apps': apps}, sort_keys=False))
    return modules.inventory.AppInventory().load(path)


class TestEntries:
    def test_minimal_entry_loads(self, modules):
        app = modules.inventory.AppInventory().parse_app_item('uv', {'managers': {'gtr': {'candidate': 'github/astral-sh/uv'}}})

        assert app.managers['gtr'] == {'candidate': 'github/astral-sh/uv'}

    @pytest.mark.parametrize('entry, field', [
        ({'tag': 'v1.0'}, 'candidate'),
        ({'candidate': 'github/uv'}, 'candidate'),
        ({'candidate': 'github/astral-sh/uv', 'links': ['uv']}, 'NAME:PATH'),
        ({'candidate': 'github/astral-sh/uv', 'asset': 'x/y.tar.gz'}, 'asset'),
        ({'candidate': 'github/astral-sh/uv', 'url': 'https://x'}, 'url'),
    ])
    def test_invalid_entries_name_the_app_and_field(self, modules, entry, field):
        with pytest.raises((ValueError, TypeError)) as exc:
            modules.inventory.AppInventory().parse_app_item('tool', {'managers': {'gtr': entry}})

        assert "'tool'" in str(exc.value)
        assert field in str(exc.value)

    def test_removed_git_manager_points_to_gtr(self, modules):
        with pytest.raises(ValueError) as exc:
            modules.inventory.AppInventory().parse_app_item(
                'neovim', {'managers': {'git': {'url': 'https://github.com/neovim/neovim.git'}}}
            )

        assert "'neovim'" in str(exc.value)
        assert "'git'" in str(exc.value)
        assert "'gtr'" in str(exc.value)

    def test_invalid_entry_is_skipped_when_loading(self, modules, caplog):
        api = load_inventory(modules, {
            'old': {'managers': {'git': {'url': 'https://github.com/o/r.git'}}},
            'htop': {'managers': {'pacman': None}},
        })

        assert api.get_app('old') is None
        assert api.get_app('htop') is not None
        assert "uses the removed manager 'git'" in caplog.text

    @pytest.mark.parametrize('entry, target', [
        ({'candidate': 'github/astral-sh/uv'}, 'github/astral-sh/uv/-'),
        ({'candidate': 'gitlab/group/sub/project'}, 'gitlab/group/sub/project/-'),
        ({'candidate': 'github/o/r', 'tag': 'cli/v1.2.0'}, 'github/o/r/-/cli/v1.2.0'),
        ({'candidate': 'github/o/r', 'asset': '*musl*.tar.gz'}, 'github/o/r/-/*musl*.tar.gz'),
        ({'candidate': 'github/o/r', 'tag': 'v1.2.0', 'asset': '.zip'}, 'github/o/r/-/v1.2.0/.zip'),
    ])
    def test_release_target_uses_the_nested_form(self, modules, entry, target):
        assert modules.managers.Gtr.release_target(entry) == target

    def test_split_candidate_keeps_nested_owners(self, modules):
        assert modules.managers.Gtr.split_candidate('gitlab/group/sub/project') == ('gitlab', 'group/sub', 'project')


class TestAvailability:
    @pytest.fixture
    def probe(self, modules, monkeypatch):
        """Let ``Gtr.status`` run against a fake ``gtr --yaml --version``."""
        managers = modules.managers
        managers.Gtr._status = None
        state = SimpleNamespace(path=GTR_PATH, document={'version': '0.4.0', 'yaml_schema': 2}, calls=0)
        monkeypatch.setattr(managers.shutil, 'which', lambda name: state.path if name == 'gtr' else None)

        def run(cmd, **kwargs):
            state.calls += 1
            assert cmd == [GTR_PATH, '--yaml', '--version']
            assert kwargs['stdin'] is subprocess.DEVNULL
            return SimpleNamespace(returncode=0, stdout=yaml.safe_dump(state.document))

        monkeypatch.setattr(managers.subprocess, 'run', run)
        return state

    def test_supported_gtr_is_available_and_queried_once(self, modules, probe):
        assert modules.managers.Gtr.available_on_host() is True
        assert modules.managers.Gtr.version() == '0.4.0'
        assert modules.managers.Gtr.available_on_host() is True
        assert probe.calls == 1

    def test_missing_gtr(self, modules, probe):
        probe.path = None

        assert modules.managers.Gtr.available_on_host() is False
        assert modules.managers.Gtr.unavailable_reason() == 'gtr is not installed'
        assert probe.calls == 0

    def test_old_gtr(self, modules, probe):
        probe.document = {'version': '0.3.0', 'yaml_schema': 1}

        assert modules.managers.Gtr.available_on_host() is False
        assert modules.managers.Gtr.unavailable_reason() == 'gtr 0.3.0 is too old; gtr 0.4.0 or later is required'

    def test_unknown_schema(self, modules, probe):
        probe.document = {'version': '1.0.0', 'yaml_schema': 3}

        assert modules.managers.Gtr.available_on_host() is False
        assert modules.managers.Gtr.unavailable_reason() == 'gtr 1.0.0 uses YAML schema 3; Aplet reads schema 2'

    def test_gtr_without_version_flag(self, modules, probe, monkeypatch):
        monkeypatch.setattr(
            modules.managers.subprocess, 'run', lambda cmd, **kwargs: SimpleNamespace(returncode=2, stdout='')
        )

        assert modules.managers.Gtr.available_on_host() is False
        assert '0.4.0 or later is required' in modules.managers.Gtr.unavailable_reason()

    def test_other_methods_still_work_without_gtr(self, modules, monkeypatch):
        api = load_inventory(modules, {
            'joplin': {'managers': {'gtr': {'candidate': 'github/laurent22/joplin'}, 'flatpak': {'candidate': 'org.joplinapp.joplin'}}},
        })
        monkeypatch.setattr(modules.managers.Flatpak, 'available_on_host', classmethod(lambda cls: True))

        assert api._select_method(api.get_app('joplin')) == 'flatpak'

    def test_no_method_reports_the_reason(self, modules, caplog):
        api = load_inventory(modules, {'tool': {'managers': {'gtr': {'candidate': 'github/o/tool'}}}})

        assert api.install('tool') == modules.runners.SCRIPT_OK

        assert "No installation method available for 'tool'" in caplog.text
        assert "Manager 'gtr' is unavailable: gtr is not installed" in caplog.text
        assert 'aplet install gtr' not in caplog.text

    def test_no_method_suggests_installing_a_defined_gtr_app(self, modules, caplog):
        api = load_inventory(modules, {
            'gtr': {'managers': {'pipx': {'candidate': 'gtr-cli'}}},
            'tool': {'managers': {'gtr': {'candidate': 'github/o/tool'}}},
        })

        api.install('tool')

        assert "run 'aplet install gtr'" in caplog.text


class TestDetection:
    def test_installed_records_match_the_repository(self, modules, gtr):
        gtr.records = list_document(
            ('github', 'astral-sh', 'uv', '0.9.0', {'install_id': 'a1', 'kind': 'archive'}),
            ('gitlab', 'group/sub', 'project', 'v1', {'install_id': 'b2', 'kind': 'appimage'}),
        )
        Gtr = modules.managers.Gtr

        assert Gtr.is_installed_target({'candidate': 'github/astral-sh/uv'}, 'uv') is True
        assert Gtr.is_installed_target({'candidate': 'gitlab/group/sub/project'}, 'project') is True
        assert Gtr.is_installed_target({'candidate': 'github/other/uv'}, 'uv') is False
        assert len(gtr.commands('list')) == 1

    def test_inactive_version_counts_as_installed(self, modules, gtr):
        gtr.records = list_document(('github', 'o', 'tool', 'v1', {'install_id': 'a1', 'kind': 'archive', 'active': False}))

        assert modules.managers.Gtr.is_installed_target({'candidate': 'github/o/tool'}, 'tool') is True

    def test_app_installed_outside_aplet_is_detected(self, modules, gtr):
        gtr.records = list_document(('github', 'astral-sh', 'uv', '0.9.0', {'install_id': 'a1', 'kind': 'archive'}))
        api = load_inventory(modules, {'uv': {'managers': {'gtr': {'candidate': 'github/astral-sh/uv'}}}})

        assert api.is_app_installed(api.get_app('uv')) is True

    def test_app_removed_outside_aplet_is_not_installed(self, modules, gtr, monkeypatch):
        monkeypatch.setattr(modules.inventory.shutil, 'which', lambda name: None)
        api = load_inventory(modules, {'uv': {'managers': {'gtr': {'candidate': 'github/astral-sh/uv'}}}})

        assert api.is_app_installed(api.get_app('uv')) is False


class TestInstall:
    def test_install_runs_without_questions_or_links(self, modules, gtr, tmp_path):
        gtr.on('install', '-D', document=install_document(tmp_path))

        result = modules.managers.Gtr.install_target({'candidate': 'github/astral-sh/uv'}, 'uv')

        assert gtr.calls[-1] == ['install', '-D', 'github/astral-sh/uv/-', '--no-links', '--yaml', '-q']
        assert gtr.stdin[-1] is subprocess.DEVNULL
        assert result.destination == tmp_path

    def test_declared_links_are_passed(self, modules, gtr, tmp_path):
        gtr.on('install', '-D', document=install_document(tmp_path))

        modules.managers.Gtr.install_target({'candidate': 'github/astral-sh/uv', 'links': ['uv:uv', 'uvx:uvx']}, 'uv')

        assert gtr.calls[-1][3:7] == ['-l', 'uv:uv', '-l', 'uvx:uvx']
        assert '--no-links' not in gtr.calls[-1]

    def test_install_records_the_app_and_runs_post_install_with_destination(self, modules, gtr, monkeypatch):
        destination = Path('/home/u/My Apps/github/o/tool/v1.0')
        gtr.on('install', '-D', document=install_document(destination))
        commands = []
        monkeypatch.setattr(modules.runners.ut.Shell, 'run', lambda command, **kwargs: commands.append(command))
        monkeypatch.setattr(modules.managers.ut.Platform, 'host_install_tokens', lambda: {'linux'})
        api = load_inventory(modules, {
            'tool': {
                'managers': {'gtr': {'candidate': 'github/o/tool', 'asset': '.tar.gz'}},
                'post_install': {'linux': [{'cmd': ['make -C {{install:destination}}']}]},
            },
        })

        assert api.install('tool') == modules.runners.SCRIPT_OK

        assert commands == ["make -C '/home/u/My Apps/github/o/tool/v1.0'"]
        record = modules.state.StateStore().record('tool')
        assert record.method == 'gtr'
        assert record.package == 'github/o/tool'

    def test_ambiguous_asset_fails_and_records_nothing(self, modules, gtr, caplog):
        gtr.on('install', '-D', returncode=1)
        api = load_inventory(modules, {'tool': {'managers': {'gtr': {'candidate': 'github/o/tool'}}}})

        assert api.install('tool') == modules.runners.SCRIPT_ERROR

        assert "Failed to install 'tool'" in caplog.text
        assert modules.state.StateStore().record('tool') is None


class TestSystemPackageHandoff:
    def test_deb_is_installed_with_apt_then_confirmed(self, modules, gtr, system):
        package = '/home/u/My Apps/github/o/app/v1.2.0/app_1.2.0_amd64.deb'
        gtr.on('install', '-D', document=handoff_document(package))
        gtr.on('install', '--confirm', document={'destination': '/home/u/.gtr/github/o/app/v1.2.0', 'kind': 'system_package'})

        result = modules.managers.Gtr.install_target({'candidate': 'github/o/app'}, 'app')

        assert system == [('install', ("'/home/u/My Apps/github/o/app/v1.2.0/app_1.2.0_amd64.deb'",))]
        assert gtr.commands('install')[-1] == [
            'install', '--confirm', package, '--origin', 'https://example.com/app_1.2.0_amd64.deb', '--yaml', '-q',
        ]
        assert result.destination is None

    def test_apt_failure_skips_the_confirmation(self, modules, gtr, monkeypatch):
        gtr.on('install', '-D', document=handoff_document('/tmp/app.deb'))
        apt = modules.managers.Apt
        monkeypatch.setattr(apt, 'available_on_host', classmethod(lambda cls: True))

        def fail(*targets):
            raise subprocess.CalledProcessError(100, 'apt-get install')

        monkeypatch.setattr(apt, 'install', staticmethod(fail))

        with pytest.raises(subprocess.CalledProcessError):
            modules.managers.Gtr.install_target({'candidate': 'github/o/app'}, 'app')

        assert not any('--confirm' in call for call in gtr.calls)

    def test_unavailable_package_manager_fails(self, modules, gtr, monkeypatch):
        gtr.on('install', '-D', document=handoff_document('/tmp/app.rpm', manager='dnf'))
        monkeypatch.setattr(modules.managers.Dnf, 'available_on_host', classmethod(lambda cls: False))

        with pytest.raises(RuntimeError, match="'dnf'"):
            modules.managers.Gtr.install_target({'candidate': 'github/o/app'}, 'app')


class TestUninstall:
    def test_every_version_is_removed_in_one_call(self, modules, gtr):
        gtr.records = list_document(
            ('github', 'astral-sh', 'uv', '0.8.0', {'install_id': 'a1', 'kind': 'archive'}),
            ('github', 'astral-sh', 'uv', '0.9.0', {'install_id': 'a2', 'kind': 'archive', 'active': True}),
        )
        gtr.on('uninstall', '-y', document=uninstall_document(
            'github/astral-sh/uv', removed_version('a1', '0.8.0'), removed_version('a2', '0.9.0'),
        ))

        modules.managers.Gtr.uninstall_target({'candidate': 'github/astral-sh/uv'}, 'uv')

        assert gtr.commands('uninstall') == [['uninstall', 'github/astral-sh/uv', '-y', '--yaml', '-q']]
        assert all(stdin is subprocess.DEVNULL for stdin in gtr.stdin)

    def test_nested_owner_uses_the_full_repository_name(self, modules, gtr):
        gtr.records = list_document(('gitlab', 'group/sub', 'tool', 'v1', {'install_id': 'n1', 'kind': 'archive'}))
        gtr.on('uninstall', '-y', document=uninstall_document('gitlab/group/sub/tool', removed_version('n1')))

        modules.managers.Gtr.uninstall_target({'candidate': 'gitlab/group/sub/tool'}, 'tool')

        assert gtr.commands('uninstall') == [['uninstall', 'gitlab/group/sub/tool', '-y', '--yaml', '-q']]

    def test_system_package_is_removed_with_apt_then_confirmed(self, modules, gtr, system):
        gtr.records = list_document(
            ('github', 'o', 'app', 'v1.1.0', {'install_id': 'a1', 'kind': 'archive'}),
            ('github', 'o', 'app', 'v1.2.0', {'install_id': 'p1', 'kind': 'system_package'}),
        )
        gtr.on('uninstall', '--confirm', document=uninstall_document('github/o/app', removed_version('p1', 'v1.2.0')))
        gtr.on('uninstall', '-y', document=uninstall_document(
            'github/o/app',
            removed_version('a1', 'v1.1.0'),
            removed_version('p1', 'v1.2.0', handoff={
                'package_manager': 'apt',
                'package_name': 'app',
                'command': 'sudo apt remove app && gtr uninstall --confirm github/o/app --id p1',
                'confirm_command': 'gtr uninstall --confirm github/o/app --id p1',
            }),
        ))

        modules.managers.Gtr.uninstall_target({'candidate': 'github/o/app'}, 'app')

        assert system == [('uninstall', ('app',))]
        assert gtr.commands('uninstall') == [
            ['uninstall', 'github/o/app', '-y', '--yaml', '-q'],
            ['uninstall', '--confirm', 'github/o/app', '--id', 'p1', '--yaml', '-q'],
        ]

    def test_apt_failure_skips_the_confirmation(self, modules, gtr, monkeypatch):
        gtr.records = list_document(('github', 'o', 'app', 'v1', {'install_id': 'p1', 'kind': 'system_package'}))
        gtr.on('uninstall', '-y', document=uninstall_document('github/o/app', removed_version('p1', handoff={
            'package_manager': 'apt', 'package_name': 'app', 'command': 'x', 'confirm_command': 'y',
        })))
        apt = modules.managers.Apt
        monkeypatch.setattr(apt, 'available_on_host', classmethod(lambda cls: True))

        def fail(*targets):
            raise subprocess.CalledProcessError(100, 'apt-get remove')

        monkeypatch.setattr(apt, 'uninstall', staticmethod(fail))

        with pytest.raises(subprocess.CalledProcessError):
            modules.managers.Gtr.uninstall_target({'candidate': 'github/o/app'}, 'app')

        assert not any('--confirm' in call for call in gtr.calls)

    def test_windows_installer_warns_once_that_the_program_remains(self, modules, gtr, caplog):
        gtr.records = list_document(
            ('github', 'o', 'tool', 'v1', {'install_id': 'w1', 'kind': 'windows_installer'}),
            ('github', 'o', 'tool', 'v2', {'install_id': 'w2', 'kind': 'windows_installer', 'active': True}),
        )
        gtr.on('uninstall', '-y', document=uninstall_document('github/o/tool', removed_version('w1'), removed_version('w2', 'v2')))
        api = load_inventory(modules, {'tool': {'managers': {'gtr': {'candidate': 'github/o/tool'}}}})
        modules.state.StateStore().record_install(
            'tool', source='user', method='gtr', package='github/o/tool', manager={'candidate': 'github/o/tool'}
        )

        assert api.uninstall('tool') == modules.runners.SCRIPT_OK

        assert caplog.text.count('Windows Settings') == 1
        assert len(gtr.commands('uninstall')) == 1

    def test_missing_record_only_warns(self, modules, gtr, caplog):
        modules.managers.Gtr.uninstall_target({'candidate': 'github/o/tool'}, 'tool')

        assert "gtr has no install record for 'github/o/tool'" in caplog.text
        assert gtr.commands('uninstall') == []


class TestInfo:
    def test_unsupported_gtr_is_listed_with_its_reason(self, modules, monkeypatch):
        sysinfo = importlib.import_module('aplet.sysinfo')
        managers = modules.managers
        managers.Gtr._status = managers.GtrStatus(
            path=GTR_PATH, version='0.3.0', schema=1, reason='gtr 0.3.0 is too old; gtr 0.4.0 or later is required'
        )
        monkeypatch.setattr('shutil.which', lambda name: GTR_PATH if name == 'gtr' else None)

        report = sysinfo.collect_info()

        entry = next(item for item in report['package_managers']['managers'] if item['name'] == 'gtr')
        assert entry['available'] is False
        assert entry['path'] == GTR_PATH
        assert entry['unavailable_reason'] == 'gtr 0.3.0 is too old; gtr 0.4.0 or later is required'
        assert 'git' not in [item['name'] for item in report['package_managers']['managers']]

    def test_info_without_versions_runs_only_the_gtr_query(self, modules, monkeypatch):
        sysinfo = importlib.import_module('aplet.sysinfo')
        managers = modules.managers
        managers.Gtr._status = None
        paths = {'gtr': GTR_PATH, 'pacman': '/usr/bin/pacman'}
        monkeypatch.setattr('shutil.which', lambda name: paths.get(name))
        runs = []

        def run(cmd, **kwargs):
            runs.append(cmd)
            return SimpleNamespace(returncode=0, stdout='version: 0.4.0\nyaml_schema: 2\n')

        monkeypatch.setattr(managers.subprocess, 'run', run)
        monkeypatch.setattr(managers.ut.Shell, 'run', lambda *a, **k: pytest.fail('no manager command expected'))

        report = sysinfo.collect_info()

        assert runs == [[GTR_PATH, '--yaml', '--version']]
        entries = {item['name']: item for item in report['package_managers']['managers']}
        assert entries['gtr']['available'] is True
        assert 'version' not in entries['pacman']
