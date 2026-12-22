import io
"""Tests for the gitnest manager. gitnest itself is never run: its CLI is replaced by canned schema-2 YAML."""

import importlib
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml


GITNEST_PATH = '/usr/bin/gitnest'


def list_document(*records):
    """Build a ``gitnest list --installed --yaml`` document from ``(provider, owner, repo, tag, item)`` tuples."""
    providers: dict = {}
    for provider, owner, repo, tag, item in records:
        owners = providers.setdefault(provider, {})
        repos = owners.setdefault(owner, {})
        tags = repos.setdefault(repo, {})
        tags.setdefault(tag, []).append({'name': tag, 'installed': True, 'missing': False, 'active': False, **item})
    return {
        'app_dir': '/home/u/.gitnest',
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
        'destination': f'/home/u/.gitnest/github/o/app/{tag}',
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
            'command': f'sudo apt install {package_path} && gitnest install --confirm {package_path}',
            'confirm_command': f'gitnest install --confirm {package_path}',
        },
    }


class FakeGitnest:
    """Answer gitnest invocations from a list of ``(predicate, returncode, document, record)`` rules, recording argv.

    Like gitnest, a successful ``install -D`` that is not a handoff, and a
    successful ``install --confirm``, record the repository of the last
    ``install -D`` target, unless the rule says ``record=False``.
    """

    def __init__(self):
        self.calls: list[list[str]] = []
        self.stdin: list[object] = []
        self.rules: list = []
        self.records = list_document()
        self.target_repo: tuple[str, str, str] | None = None

    def on(self, *words, returncode=0, document=None, record=True):
        self.rules.append((words, returncode, document, record))
        return self

    def _record(self):
        if self.target_repo is None:
            return
        provider, owner, repo = self.target_repo
        existing = [
            (p['name'], o['name'], r['name'], tag['name'], item)
            for p in self.records['providers'] for o in p['owners'] for r in o['repos']
            for tag in r['tags'] for item in tag['items']
        ]
        self.records = list_document(*existing, (provider, owner, repo, 'v1', {'kind': 'archive'}))

    def __call__(self, cmd, **kwargs):
        args = list(cmd[1:])
        self.calls.append(args)
        # Shell.run_args detaches stdin unless the caller passes its own.
        self.stdin.append(kwargs.get('stdin', subprocess.DEVNULL))
        if args[:2] == ['list', '--installed']:
            return SimpleNamespace(returncode=0, stdout=yaml.safe_dump(self.records))
        if args[:2] == ['install', '-D']:
            parts = args[2].split('/-', 1)[0].strip('/').split('/')
            self.target_repo = (parts[0], '/'.join(parts[1:-1]), parts[-1])
        for words, returncode, document, record in self.rules:
            if all(word in args for word in words):
                if returncode == 0 and record and args[0] == 'install':
                    handoff = isinstance(document, dict) and 'handoff' in document
                    if '--confirm' in args or not handoff:
                        self._record()
                stdout = '' if document is None else yaml.safe_dump(document)
                return SimpleNamespace(returncode=returncode, stdout=stdout)
        raise AssertionError(f'unexpected gitnest call: {args}')

    def commands(self, verb):
        return [call for call in self.calls if call and call[0] == verb]


@pytest.fixture
def gitnest(modules, monkeypatch):
    """Make gitnest 0.7.0 usable and route every gitnest call to a :class:`FakeGitnest`."""
    managers = modules.managers
    managers.Gitnest._status = managers.GitnestStatus(path=GITNEST_PATH, version='0.7.0', schema=2)
    managers.Gitnest._records = None
    fake = FakeGitnest()
    monkeypatch.setattr(managers.ut.Shell, 'run_args', staticmethod(fake))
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
        app = modules.inventory.AppInventory().parse_app_item('uv', {'managers': {'gitnest': {'candidate': 'github/astral-sh/uv'}}})

        assert app.managers['gitnest'] == {'candidate': 'github/astral-sh/uv'}

    @pytest.mark.parametrize('entry, field', [
        ({'asset': '.tar.gz'}, 'candidate'),
        ({'candidate': 'github/a/b', 'tag': 'v1.0'}, "'tag' is no longer supported"),
        ({'candidate': 'github/uv'}, 'candidate'),
        ({'candidate': 'github/astral-sh/uv', 'links': ['bin/tool']}, 'NAME or NAME:PATH'),
        ({'candidate': 'github/astral-sh/uv', 'links': ['bin\\tool']}, 'NAME or NAME:PATH'),
        ({'candidate': 'github/astral-sh/uv', 'links': [':uv']}, 'NAME or NAME:PATH'),
        ({'candidate': 'github/astral-sh/uv', 'links': ['uv:']}, 'NAME or NAME:PATH'),
        ({'candidate': 'github/astral-sh/uv', 'links': ['']}, 'NAME or NAME:PATH'),
        ({'candidate': 'github/astral-sh/uv', 'links': 'uv'}, 'links'),
        ({'candidate': 'github/astral-sh/uv', 'asset': 'x/y.tar.gz'}, 'asset'),
        ({'candidate': 'github/astral-sh/uv', 'asset_name': '^msi'}, 'asset_name'),
        ({'candidate': 'github/astral-sh/uv', 'asset_name': [1]}, 'asset_name'),
        ({'candidate': 'github/astral-sh/uv', 'asset_name': ['']}, 'asset_name'),
        ({'candidate': 'github/astral-sh/uv', 'asset_name': ['^']}, 'asset_name'),
        ({'candidate': 'github/astral-sh/uv', 'asset_name': ['linux/x64']}, 'asset_name'),
        ({'candidate': 'github/astral-sh/uv', 'url': 'https://x'}, 'url'),
    ])
    def test_invalid_entries_name_the_app_and_field(self, modules, entry, field):
        with pytest.raises((ValueError, TypeError)) as exc:
            modules.inventory.AppInventory().parse_app_item('tool', {'managers': {'gitnest': entry}})

        assert "'tool'" in str(exc.value)
        assert field in str(exc.value)

    def test_asset_name_and_both_link_forms_load(self, modules):
        entry = {
            'candidate': 'github/anomalyco/opencode',
            'asset_name': ['^desktop', '^baseline', 'x64'],
            'links': ['opencode', 'oc:bin/opencode'],
        }
        app = modules.inventory.AppInventory().parse_app_item('opencode', {'managers': {'gitnest': dict(entry)}})

        assert app.managers['gitnest'] == entry

    def test_removed_git_manager_points_to_gitnest(self, modules):
        with pytest.raises(ValueError) as exc:
            modules.inventory.AppInventory().parse_app_item(
                'neovim', {'managers': {'git': {'url': 'https://github.com/neovim/neovim.git'}}}
            )

        assert "'neovim'" in str(exc.value)
        assert "'git'" in str(exc.value)
        assert "'gitnest'" in str(exc.value)

    def test_invalid_entry_is_skipped_when_loading(self, modules, caplog):
        api = load_inventory(modules, {
            'old': {'managers': {'git': {'url': 'https://github.com/o/r.git'}}},
            'htop': {'managers': {'pacman': None}},
        })

        assert api.get_app('old') is None
        assert api.get_app('htop') is not None
        assert "uses the removed manager 'git'" in caplog.text

    @pytest.mark.parametrize('entry, tag, target', [
        ({'candidate': 'github/astral-sh/uv'}, None, 'github/astral-sh/uv/-'),
        ({'candidate': 'gitlab/group/sub/project'}, None, 'gitlab/group/sub/project/-'),
        ({'candidate': 'github/o/r'}, 'cli/v1.2.0', 'github/o/r/-/cli/v1.2.0'),
        ({'candidate': 'github/o/r', 'asset': '*musl*.tar.gz'}, None, 'github/o/r/-/*musl*.tar.gz'),
        ({'candidate': 'github/o/r', 'asset': '.zip'}, 'v1.2.0', 'github/o/r/-/v1.2.0/.zip'),
    ])
    def test_release_target_uses_the_nested_form(self, modules, entry, tag, target):
        assert modules.managers.Gitnest.release_target(entry, tag=tag) == target

    def test_split_candidate_keeps_nested_owners(self, modules):
        assert modules.managers.Gitnest.split_candidate('gitlab/group/sub/project') == ('gitlab', 'group/sub', 'project')


class TestAvailability:
    @pytest.fixture
    def probe(self, modules, monkeypatch):
        """Let ``Gitnest.status`` run against a fake ``gitnest --yaml --version``."""
        managers = modules.managers
        managers.Gitnest._status = None
        state = SimpleNamespace(path=GITNEST_PATH, document={'version': '0.7.0', 'yaml_schema': 2}, calls=0)
        monkeypatch.setattr(managers.shutil, 'which', lambda name: state.path if name == 'gitnest' else None)

        def run(cmd, **kwargs):
            state.calls += 1
            assert cmd == [GITNEST_PATH, '--yaml', '--version']
            assert kwargs['stdin'] is subprocess.DEVNULL
            return SimpleNamespace(returncode=0, stdout=yaml.safe_dump(state.document))

        monkeypatch.setattr(managers.subprocess, 'run', run)
        return state

    def test_slow_first_launch_is_reported_as_a_timeout(self, modules, probe, monkeypatch):
        managers = modules.managers

        def slow(cmd, **kwargs):
            assert kwargs['timeout'] == managers.Gitnest.VERSION_TIMEOUT >= 30
            raise subprocess.TimeoutExpired(cmd, kwargs['timeout'])

        monkeypatch.setattr(managers.subprocess, 'run', slow)

        assert managers.Gitnest.available_on_host() is False
        assert managers.Gitnest.unavailable_reason() == (
            f"'gitnest --yaml --version' did not answer within {managers.Gitnest.VERSION_TIMEOUT} seconds"
        )

    def test_supported_gitnest_is_available_and_queried_once(self, modules, probe):
        assert modules.managers.Gitnest.available_on_host() is True
        assert modules.managers.Gitnest.version() == '0.7.0'
        assert modules.managers.Gitnest.available_on_host() is True
        assert probe.calls == 1

    def test_missing_gitnest(self, modules, probe):
        probe.path = None

        assert modules.managers.Gitnest.available_on_host() is False
        assert modules.managers.Gitnest.unavailable_reason() == 'gitnest is not installed'
        assert probe.calls == 0

    def test_old_gitnest(self, modules, probe):
        probe.document = {'version': '0.3.0', 'yaml_schema': 1}

        assert modules.managers.Gitnest.available_on_host() is False
        assert modules.managers.Gitnest.unavailable_reason() == 'gitnest 0.3.0 is too old; gitnest 0.7.0 or later is required'

    def test_gitnest_before_installer_handoffs_is_too_old(self, modules, probe):
        probe.document = {'version': '0.6.0', 'yaml_schema': 2}

        assert modules.managers.Gitnest.available_on_host() is False
        assert modules.managers.Gitnest.unavailable_reason() == 'gitnest 0.6.0 is too old; gitnest 0.7.0 or later is required'

    def test_unknown_schema(self, modules, probe):
        probe.document = {'version': '1.0.0', 'yaml_schema': 3}

        assert modules.managers.Gitnest.available_on_host() is False
        assert modules.managers.Gitnest.unavailable_reason() == 'gitnest 1.0.0 uses YAML schema 3; Aplet reads schema 2'

    def test_gitnest_without_version_flag(self, modules, probe, monkeypatch):
        monkeypatch.setattr(
            modules.managers.subprocess, 'run', lambda cmd, **kwargs: SimpleNamespace(returncode=2, stdout='')
        )

        assert modules.managers.Gitnest.available_on_host() is False
        assert '0.7.0 or later is required' in modules.managers.Gitnest.unavailable_reason()

    def test_other_methods_still_work_without_gitnest(self, modules, monkeypatch):
        api = load_inventory(modules, {
            'joplin': {'managers': {'gitnest': {'candidate': 'github/laurent22/joplin'}, 'flatpak': {'candidate': 'org.joplinapp.joplin'}}},
        })
        monkeypatch.setattr(modules.managers.Flatpak, 'available_on_host', classmethod(lambda cls: True))

        assert api._select_method(api.get_app('joplin')) == 'flatpak'

    def test_no_method_reports_the_reason(self, modules, caplog):
        api = load_inventory(modules, {'tool': {'managers': {'gitnest': {'candidate': 'github/o/tool'}}}})

        assert api.install('tool').exit_code == 0

        assert "Skipped 'tool': no installation method on this host" in caplog.text
        assert "Manager 'gitnest' is unavailable: gitnest is not installed" in caplog.text
        assert 'aplet install gitnest' not in caplog.text

    def test_missing_gitnest_without_needed_suggests_bootstrap(self, modules, monkeypatch, tmp_path, caplog):
        # An empty PATH, so a gitnest installed on the machine running the tests is not seen.
        monkeypatch.setenv('PATH', str(tmp_path.joinpath('empty-bin')))
        api = load_inventory(modules, {
            'gitnest': {'managers': {'pipx': {'candidate': 'gitnest'}}},
            'tool': {'managers': {'gitnest': {'candidate': 'github/o/tool'}}},
        })
        pipx = modules.managers.Pipx
        monkeypatch.setattr(pipx, 'available_on_host', classmethod(lambda cls: True))
        monkeypatch.setattr(pipx, 'is_installed_target', classmethod(lambda cls, target_mgr, candidate: False))
        monkeypatch.setattr(pipx, 'install_target', classmethod(lambda cls, *a, **k: pytest.fail('nothing may be installed')))

        assert api.install('tool').exit_code == 0

        assert "run 'aplet install --needed tool' or 'aplet install gitnest'" in caplog.text
        assert api.get_app('tool').installed is None


class TestDetection:
    def test_installed_records_match_the_repository(self, modules, gitnest):
        gitnest.records = list_document(
            ('github', 'astral-sh', 'uv', '0.9.0', {'install_id': 'a1', 'kind': 'archive'}),
            ('gitlab', 'group/sub', 'project', 'v1', {'install_id': 'b2', 'kind': 'appimage'}),
        )
        Gitnest = modules.managers.Gitnest

        assert Gitnest.is_installed_target({'candidate': 'github/astral-sh/uv'}, 'uv') is True
        assert Gitnest.is_installed_target({'candidate': 'gitlab/group/sub/project'}, 'project') is True
        assert Gitnest.is_installed_target({'candidate': 'github/other/uv'}, 'uv') is False
        assert len(gitnest.commands('list')) == 1

    def test_inactive_version_counts_as_installed(self, modules, gitnest):
        gitnest.records = list_document(('github', 'o', 'tool', 'v1', {'install_id': 'a1', 'kind': 'archive', 'active': False}))

        assert modules.managers.Gitnest.is_installed_target({'candidate': 'github/o/tool'}, 'tool') is True

    def test_app_installed_outside_aplet_is_detected(self, modules, gitnest):
        gitnest.records = list_document(('github', 'astral-sh', 'uv', '0.9.0', {'install_id': 'a1', 'kind': 'archive'}))
        api = load_inventory(modules, {'uv': {'managers': {'gitnest': {'candidate': 'github/astral-sh/uv'}}}})

        assert api.is_app_installed(api.get_app('uv')) is True

    def test_app_removed_outside_aplet_is_not_installed(self, modules, gitnest, monkeypatch):
        monkeypatch.setattr(modules.inventory.shutil, 'which', lambda name: None)
        api = load_inventory(modules, {'uv': {'managers': {'gitnest': {'candidate': 'github/astral-sh/uv'}}}})

        assert api.is_app_installed(api.get_app('uv')) is False


class TestInstall:
    def test_install_runs_without_questions_or_links(self, modules, gitnest, tmp_path):
        gitnest.on('install', '-D', document=install_document(tmp_path))

        result = modules.managers.Gitnest.install_target({'candidate': 'github/astral-sh/uv'}, 'uv')

        assert gitnest.commands("install")[-1] == ['install', '-D', 'github/astral-sh/uv/-', '--no-links', '--yaml', '-q']
        assert gitnest.stdin[-1] is subprocess.DEVNULL
        assert result.destination == tmp_path

    def test_declared_links_are_passed(self, modules, gitnest, tmp_path):
        gitnest.on('install', '-D', document=install_document(tmp_path))

        modules.managers.Gitnest.install_target({'candidate': 'github/astral-sh/uv', 'links': ['uv:uv', 'uvx:uvx']}, 'uv')

        assert gitnest.commands("install")[-1][3:7] == ['-l', 'uv:uv', '-l', 'uvx:uvx']
        assert '--no-links' not in gitnest.commands("install")[-1]

    def test_asset_name_filters_and_name_only_links_are_passed(self, modules, gitnest, tmp_path):
        gitnest.on('install', '-D', document=install_document(tmp_path))
        entry = {'candidate': 'github/anomalyco/opencode', 'asset_name': ['^desktop', '^baseline'], 'links': ['opencode']}

        modules.managers.Gitnest.install_target(entry, 'opencode')

        assert gitnest.commands("install")[-1] == [
            'install', '-D', 'github/anomalyco/opencode/-',
            '--asset-name', '^desktop', '--asset-name', '^baseline',
            '-l', 'opencode', '--yaml', '-q',
        ]

    def test_asset_name_combines_with_tag_and_asset(self, modules, gitnest, tmp_path):
        gitnest.on('install', '-D', document=install_document(tmp_path))
        entry = {'candidate': 'github/laurent22/joplin', 'asset': '*.exe', 'asset_name': ['^portable']}

        modules.managers.Gitnest.install_target(entry, 'joplin', version='v3.7.24')

        assert gitnest.commands("install")[-1] == [
            'install', '-D', 'github/laurent22/joplin/-/v3.7.24/*.exe',
            '--asset-name', '^portable', '--no-links', '--yaml', '-q',
        ]

    def test_install_records_the_app_and_runs_post_install_with_destination(self, modules, gitnest, monkeypatch):
        destination = Path('/home/u/My Apps/github/o/tool/v1.0')
        gitnest.on('install', '-D', document=install_document(destination))
        commands = []
        monkeypatch.setattr(modules.runners.ut.Shell, 'run', lambda command, **kwargs: commands.append(command))
        monkeypatch.setattr(modules.managers.ut.Platform, 'host_install_tokens', lambda: {'linux'})
        api = load_inventory(modules, {
            'tool': {
                'managers': {'gitnest': {
                    'candidate': 'github/o/tool',
                    'asset': '.tar.gz',
                    'post_install': {'linux': [{'cmd': ['make -C {{install:destination}}']}]},
                }},
            },
        })

        assert api.install('tool').exit_code == 0

        assert commands == [f"make -C '{destination}'"]
        record = modules.state.StateStore().record('tool')
        assert record.method == 'gitnest'
        assert record.package == 'github/o/tool'

    def test_ambiguous_asset_fails_and_records_nothing(self, modules, gitnest, caplog):
        gitnest.on('install', '-D', returncode=1)
        api = load_inventory(modules, {'tool': {'managers': {'gitnest': {'candidate': 'github/o/tool'}}}})

        assert api.install('tool').exit_code == 1

        assert "Failed to install 'tool'" in caplog.text
        assert modules.state.StateStore().record('tool') is None


class TestSystemPackageHandoff:
    def test_deb_is_installed_with_apt_then_confirmed(self, modules, gitnest, system):
        package = '/home/u/My Apps/github/o/app/v1.2.0/app_1.2.0_amd64.deb'
        gitnest.on('install', '-D', document=handoff_document(package))
        gitnest.on('install', '--confirm', document={'destination': '/home/u/.gitnest/github/o/app/v1.2.0', 'kind': 'system_package'})

        result = modules.managers.Gitnest.install_target({'candidate': 'github/o/app'}, 'app')

        assert system == [('install', ("'/home/u/My Apps/github/o/app/v1.2.0/app_1.2.0_amd64.deb'",))]
        assert gitnest.commands('install')[-1] == [
            'install', '--confirm', package, '--origin', 'https://example.com/app_1.2.0_amd64.deb', '--yaml', '-q',
        ]
        assert result.destination is None

    def test_apt_failure_skips_the_confirmation(self, modules, gitnest, monkeypatch):
        gitnest.on('install', '-D', document=handoff_document('/tmp/app.deb'))
        apt = modules.managers.Apt
        monkeypatch.setattr(apt, 'available_on_host', classmethod(lambda cls: True))

        def fail(*targets):
            raise subprocess.CalledProcessError(100, 'apt-get install')

        monkeypatch.setattr(apt, 'install', staticmethod(fail))

        with pytest.raises(subprocess.CalledProcessError):
            modules.managers.Gitnest.install_target({'candidate': 'github/o/app'}, 'app')

        assert not any('--confirm' in call for call in gitnest.calls)

    def test_unavailable_package_manager_fails(self, modules, gitnest, monkeypatch):
        gitnest.on('install', '-D', document=handoff_document('/tmp/app.rpm', manager='dnf'))
        monkeypatch.setattr(modules.managers.Dnf, 'available_on_host', classmethod(lambda cls: False))

        with pytest.raises(RuntimeError, match="'dnf'"):
            modules.managers.Gitnest.install_target({'candidate': 'github/o/app'}, 'app')


class TestUninstall:
    def test_every_version_is_removed_in_one_call(self, modules, gitnest):
        gitnest.records = list_document(
            ('github', 'astral-sh', 'uv', '0.8.0', {'install_id': 'a1', 'kind': 'archive'}),
            ('github', 'astral-sh', 'uv', '0.9.0', {'install_id': 'a2', 'kind': 'archive', 'active': True}),
        )
        gitnest.on('uninstall', '-y', document=uninstall_document(
            'github/astral-sh/uv', removed_version('a1', '0.8.0'), removed_version('a2', '0.9.0'),
        ))

        modules.managers.Gitnest.uninstall_target({'candidate': 'github/astral-sh/uv'}, 'uv')

        assert gitnest.commands('uninstall') == [['uninstall', 'github/astral-sh/uv', '-y', '--yaml', '-q']]
        assert all(stdin is subprocess.DEVNULL for stdin in gitnest.stdin)

    def test_nested_owner_uses_the_full_repository_name(self, modules, gitnest):
        gitnest.records = list_document(('gitlab', 'group/sub', 'tool', 'v1', {'install_id': 'n1', 'kind': 'archive'}))
        gitnest.on('uninstall', '-y', document=uninstall_document('gitlab/group/sub/tool', removed_version('n1')))

        modules.managers.Gitnest.uninstall_target({'candidate': 'gitlab/group/sub/tool'}, 'tool')

        assert gitnest.commands('uninstall') == [['uninstall', 'gitlab/group/sub/tool', '-y', '--yaml', '-q']]

    def test_system_package_is_removed_with_apt_then_confirmed(self, modules, gitnest, system):
        gitnest.records = list_document(
            ('github', 'o', 'app', 'v1.1.0', {'install_id': 'a1', 'kind': 'archive'}),
            ('github', 'o', 'app', 'v1.2.0', {'install_id': 'p1', 'kind': 'system_package'}),
        )
        gitnest.on('uninstall', '--confirm', document=uninstall_document('github/o/app', removed_version('p1', 'v1.2.0')))
        gitnest.on('uninstall', '-y', document=uninstall_document(
            'github/o/app',
            removed_version('a1', 'v1.1.0'),
            removed_version('p1', 'v1.2.0', handoff={
                'package_manager': 'apt',
                'package_name': 'app',
                'command': 'sudo apt remove app && gitnest uninstall --confirm github/o/app --id p1',
                'confirm_command': 'gitnest uninstall --confirm github/o/app --id p1',
            }),
        ))

        modules.managers.Gitnest.uninstall_target({'candidate': 'github/o/app'}, 'app')

        assert system == [('uninstall', ('app',))]
        assert gitnest.commands('uninstall') == [
            ['uninstall', 'github/o/app', '-y', '--yaml', '-q'],
            ['uninstall', '--confirm', 'github/o/app', '--id', 'p1', '--yaml', '-q'],
        ]

    def test_apt_failure_skips_the_confirmation(self, modules, gitnest, monkeypatch):
        gitnest.records = list_document(('github', 'o', 'app', 'v1', {'install_id': 'p1', 'kind': 'system_package'}))
        gitnest.on('uninstall', '-y', document=uninstall_document('github/o/app', removed_version('p1', handoff={
            'package_manager': 'apt', 'package_name': 'app', 'command': 'x', 'confirm_command': 'y',
        })))
        apt = modules.managers.Apt
        monkeypatch.setattr(apt, 'available_on_host', classmethod(lambda cls: True))

        def fail(*targets):
            raise subprocess.CalledProcessError(100, 'apt-get remove')

        monkeypatch.setattr(apt, 'uninstall', staticmethod(fail))

        with pytest.raises(subprocess.CalledProcessError):
            modules.managers.Gitnest.uninstall_target({'candidate': 'github/o/app'}, 'app')

        assert not any('--confirm' in call for call in gitnest.calls)

    def test_windows_installer_warns_once_that_the_program_remains(self, modules, gitnest, caplog):
        gitnest.records = list_document(
            ('github', 'o', 'tool', 'v1', {'install_id': 'w1', 'kind': 'windows_installer'}),
            ('github', 'o', 'tool', 'v2', {'install_id': 'w2', 'kind': 'windows_installer', 'active': True}),
        )
        gitnest.on('uninstall', '-y', document=uninstall_document('github/o/tool', removed_version('w1'), removed_version('w2', 'v2')))
        api = load_inventory(modules, {'tool': {'managers': {'gitnest': {'candidate': 'github/o/tool'}}}})
        modules.state.StateStore().record_install(
            'tool', source='user', method='gitnest', package='github/o/tool', manager={'candidate': 'github/o/tool'}
        )

        assert api.uninstall('tool').exit_code == 0

        assert caplog.text.count('Windows Settings') == 1
        assert len(gitnest.commands('uninstall')) == 1

    def test_missing_record_only_warns(self, modules, gitnest, caplog):
        modules.managers.Gitnest.uninstall_target({'candidate': 'github/o/tool'}, 'tool')

        assert "gitnest has no install record for 'github/o/tool'" in caplog.text
        assert gitnest.commands('uninstall') == []


FD = 'github/sharkdp/fd'
FD_ENTRY = {'candidate': FD, 'asset': '.tar.gz', 'asset_name': ['musl'], 'links': ['fd:fd']}


class VersionedGitnest:
    """gitnest 0.7.0 for one repository whose installed tags change as the real CLI changes them.

    ``tags`` maps each installed tag to ``{'active': bool, 'kind': str}``, in
    install order. Like gitnest: ``switch`` activates an installed tag;
    ``install --update -D`` installs a tag beside the others and activates it
    when links are given; a plain ``install -D`` refuses an installed tag, and
    a launcher another version holds; ``uninstall --tag`` removes one tag and
    promotes the newest remaining one when it was active; ``uninstall -y``
    removes every tag. ``fail`` names verbs that exit 1.
    """

    def __init__(self, repo_key=FD, latest='v10.5.2'):
        self.provider, *owner, self.repo = repo_key.split('/')
        self.owner = '/'.join(owner)
        self.repo_key = repo_key
        self.latest = latest
        self.tags: dict[str, dict] = {}
        self.calls: list[list[str]] = []
        self.fail: set[str] = set()
        self.ignore_switch = False

    def destination(self, tag):
        return f'/home/u/.gitnest/{self.repo_key}/{tag}'

    def add(self, tag, active=False, kind='archive'):
        if active:
            for state in self.tags.values():
                state['active'] = False
        self.tags[tag] = {'active': active, 'kind': kind}
        return self

    def commands(self, verb):
        return [call for call in self.calls if call and call[0] == verb]

    def downloads(self):
        return [call for call in self.calls if call[0] == 'install' and '-D' in call]

    def active(self):
        return [tag for tag, state in self.tags.items() if state['active']]

    def _answer(self, document=None, returncode=0):
        return SimpleNamespace(returncode=returncode, stdout='' if document is None else yaml.safe_dump(document), stderr='')

    def __call__(self, cmd, **kwargs):
        args = [arg for arg in cmd[1:] if arg not in ('--yaml', '-q')]
        self.calls.append(args)
        verb = args[0]
        if verb in self.fail:
            return self._answer(returncode=1)
        if args[:2] == ['list', '--installed']:
            return self._answer(list_document(*(
                (self.provider, self.owner, self.repo, tag,
                 {'kind': state['kind'], 'active': state['active'], 'destination': self.destination(tag)})
                for tag, state in self.tags.items()
            )))
        if args[:2] == ['release', 'latest']:
            return self._answer([{'tag_name': self.latest, 'classification': 'stable'}])
        if verb == 'switch':
            tag = args[2]
            if tag not in self.tags:
                return self._answer(returncode=1)
            if not self.ignore_switch:
                self.add(tag, active=True, kind=self.tags[tag]['kind'])
            return self._answer({'tag': tag})
        if verb == 'uninstall' and '--tag' in args:
            tag = args[args.index('--tag') + 1]
            was_active = self.tags.pop(tag)['active']
            if was_active and self.tags:
                self.tags[list(self.tags)[-1]]['active'] = True
            return self._answer(uninstall_document(self.repo_key, removed_version('x', tag)))
        if verb == 'uninstall':
            removed = [removed_version('x', tag) for tag in self.tags]
            self.tags.clear()
            return self._answer(uninstall_document(self.repo_key, *removed))
        if verb == 'install':
            target = args[args.index('-D') + 1]
            rest = target.split('/-', 1)[1].strip('/').split('/') if '/-' in target else []
            tag = rest[0] if rest and rest[0] and not rest[0].startswith(('.', '*')) else self.latest
            links = '-l' in args
            if tag in self.tags:
                return self._answer(returncode=1)
            if '--update' in args:
                self.add(tag, active=links)
                return self._answer({'update': {'install': {'destination': self.destination(tag), 'kind': 'archive'}}})
            if links and self.active():
                return self._answer(returncode=1)
            self.add(tag, active=links)
            return self._answer(install_document(self.destination(tag)))
        raise AssertionError(f'unexpected gitnest call: {args}')


@pytest.fixture
def versions(modules, monkeypatch):
    """Route every gitnest call to a :class:`VersionedGitnest` for sharkdp/fd."""
    managers = modules.managers
    managers.Gitnest._status = managers.GitnestStatus(path=GITNEST_PATH, version='0.7.0', schema=2)
    managers.Gitnest._records = None
    fake = VersionedGitnest()
    monkeypatch.setattr(managers.ut.Shell, 'run_args', staticmethod(fake))
    return fake


class TestVersions:
    """``install_target`` acts on the installed versions instead of installing over them."""

    def install(self, modules, entry=FD_ENTRY, **options):
        return modules.managers.Gitnest.install_target(entry, 'fd', **options)

    def test_switches_in_place(self, modules):
        assert modules.managers.Gitnest.SWITCH_IN_PLACE is True

    def test_inactive_tag_is_switched_to_without_a_download(self, modules, versions):
        versions.add('v10.1.0').add('v10.2.0', active=True)

        result = self.install(modules, version='v10.1.0', replace=True)

        assert versions.commands('switch') == [['switch', FD, 'v10.1.0', '-l', 'fd:fd']]
        assert versions.downloads() == []
        assert versions.active() == ['v10.1.0'] and set(versions.tags) == {'v10.1.0', 'v10.2.0'}
        assert result.destination == Path(versions.destination('v10.1.0'))

    def test_missing_tag_is_installed_beside_the_others(self, modules, versions):
        versions.add('v10.2.0', active=True)

        self.install(modules, version='v10.1.0', replace=True)

        assert versions.downloads() == [[
            'install', '--update', '-D', f'{FD}/-/v10.1.0/.tar.gz', '--asset-name', 'musl', '-l', 'fd:fd',
        ]]
        assert versions.active() == ['v10.1.0'] and 'v10.2.0' in versions.tags

    def test_forced_reinstall_of_the_active_tag_keeps_the_others(self, modules, versions):
        versions.add('v10.1.0').add('v10.2.0', active=True)

        self.install(modules, version='v10.2.0', force=True)

        assert versions.commands('uninstall') == [['uninstall', FD, '--tag', 'v10.2.0', '-y']]
        assert versions.downloads()[0][:4] == ['install', '--update', '-D', f'{FD}/-/v10.2.0/.tar.gz']
        assert versions.active() == ['v10.2.0'] and 'v10.1.0' in versions.tags

    def test_forced_reinstall_of_the_only_tag(self, modules, versions):
        versions.add('v10.2.0', active=True)

        self.install(modules, version='v10.2.0', force=True)

        assert versions.commands('uninstall') == [['uninstall', FD, '--tag', 'v10.2.0', '-y']]
        assert versions.downloads()[0][:3] == ['install', '-D', f'{FD}/-/v10.2.0/.tar.gz']
        assert versions.active() == ['v10.2.0']

    def test_active_tag_without_force_changes_nothing(self, modules, versions):
        versions.add('v10.2.0', active=True)

        result = self.install(modules, version='v10.2.0', replace=True)

        assert [call[0] for call in versions.calls] == ['list']
        assert result.destination == Path(versions.destination('v10.2.0'))

    def test_inactive_tag_of_an_entry_without_links_is_left_as_is(self, modules, versions):
        versions.add('v1').add('v2')

        self.install(modules, {'candidate': FD}, version='v1', replace=True)

        assert versions.commands('switch') == [] and versions.downloads() == []

    def test_latest_is_resolved_when_versions_are_installed(self, modules, versions):
        versions.add('v10.1.0', active=True)

        self.install(modules, force=True)

        assert versions.commands('release') == [['release', 'latest', f'{FD}/-']]
        assert versions.downloads()[0][:4] == ['install', '--update', '-D', f'{FD}/-/v10.5.2/.tar.gz']
        assert versions.active() == ['v10.5.2']

    def test_forced_latest_that_is_active_is_reinstalled(self, modules, versions):
        versions.add('v10.1.0').add('v10.5.2', active=True)

        self.install(modules, force=True)

        assert versions.commands('uninstall') == [['uninstall', FD, '--tag', 'v10.5.2', '-y']]
        assert versions.active() == ['v10.5.2'] and 'v10.1.0' in versions.tags

    def test_first_install_needs_no_lookup(self, modules, versions):
        self.install(modules)

        assert versions.commands('release') == []
        assert versions.downloads() == [['install', '-D', f'{FD}/-/.tar.gz', '--asset-name', 'musl', '-l', 'fd:fd']]

    def test_versions_that_cannot_switch_are_removed_first(self, modules, versions):
        versions.add('v1.1.0', active=True, kind='system_package')

        self.install(modules, version='v1.2.0', replace=True)

        assert versions.commands('uninstall') == [['uninstall', FD, '-y']]
        assert versions.downloads()[0][:3] == ['install', '-D', f'{FD}/-/v1.2.0/.tar.gz']
        assert list(versions.tags) == ['v1.2.0']

    def test_failed_switch_is_reported_and_changes_nothing_else(self, modules, versions):
        versions.add('v10.1.0').add('v10.2.0', active=True)
        versions.fail.add('switch')

        with pytest.raises(modules.utils.CommandError):
            self.install(modules, version='v10.1.0', replace=True)

        assert versions.downloads() == [] and versions.commands('uninstall') == []
        assert versions.active() == ['v10.2.0']

    def test_tag_that_gitnest_does_not_show_active_fails(self, modules, versions):
        versions.add('v10.1.0').add('v10.2.0', active=True)
        versions.ignore_switch = True

        with pytest.raises(modules.managers.ManagerError, match="v10.1.0 as active"):
            self.install(modules, version='v10.1.0', replace=True)


@pytest.mark.host('Linux')
class TestInfo:
    def test_unsupported_gitnest_is_listed_with_its_reason(self, modules, monkeypatch):
        sysinfo = importlib.import_module('aplet.sysinfo')
        managers = modules.managers
        managers.Gitnest._status = managers.GitnestStatus(
            path=GITNEST_PATH, version='0.3.0', schema=1, reason='gitnest 0.3.0 is too old; gitnest 0.7.0 or later is required'
        )
        monkeypatch.setattr('shutil.which', lambda name: GITNEST_PATH if name == 'gitnest' else None)

        report = sysinfo.collect_info()

        entry = next(item for item in report['package_managers']['managers'] if item['name'] == 'gitnest')
        assert entry['available'] is False
        assert entry['path'] == str(Path(GITNEST_PATH))
        assert entry['unavailable_reason'] == 'gitnest 0.3.0 is too old; gitnest 0.7.0 or later is required'
        names = [item['name'] for item in report['package_managers']['managers']]
        assert 'gitnest' in names
        assert 'git' not in names
        assert 'gtr' not in names

    def test_info_without_versions_runs_only_the_gitnest_query(self, modules, monkeypatch):
        sysinfo = importlib.import_module('aplet.sysinfo')
        managers = modules.managers
        managers.Gitnest._status = None
        paths = {'gitnest': GITNEST_PATH, 'pacman': '/usr/bin/pacman'}
        monkeypatch.setattr('shutil.which', lambda name: paths.get(name))
        runs = []

        def run(cmd, **kwargs):
            runs.append(cmd)
            return SimpleNamespace(returncode=0, stdout='version: 0.7.0\nyaml_schema: 2\n')

        monkeypatch.setattr(managers.subprocess, 'run', run)
        monkeypatch.setattr(managers.ut.Shell, 'run', lambda *a, **k: pytest.fail('no manager command expected'))

        report = sysinfo.collect_info()

        assert runs == [[GITNEST_PATH, '--yaml', '--version']]
        entries = {item['name']: item for item in report['package_managers']['managers']}
        assert entries['gitnest']['available'] is True
        assert 'version' not in entries['pacman']


class TestBundledInventory:
    """The bundled gitnest entries: native managers first, gitnest as a Linux-first fallback."""

    @pytest.fixture
    def host(self, modules, monkeypatch):
        """Make exactly the managers in ``host.managers`` available, on a host with ``host.tokens``."""
        state = SimpleNamespace(managers=set(), tokens={'linux'})
        for name, manager in modules.managers.MANAGERS.items():
            monkeypatch.setattr(manager, 'available_on_host', classmethod(lambda cls, name=name: name in state.managers))
        monkeypatch.setattr(modules.utils.Platform, 'host_install_tokens', classmethod(lambda cls: set(state.tokens)))
        return state

    @staticmethod
    def bundled(modules):
        return modules.inventory.AppInventory().load(modules.repo_root.joinpath('aplet', 'resources', 'inventory.yml'))

    def test_bundled_gitnest_entries(self, modules, caplog):
        api = self.bundled(modules)
        entries = {app.name: app.managers['gitnest'] for app in api.apps if 'gitnest' in app.managers}

        assert 'skip' not in caplog.text.lower()
        assert set(entries) == {
            'joplin', 'opencode', 'ripgrep', 'fd', 'bat', 'lazygit', 'fzf', 'github-cli', 'rscode', 'obsidian',
            'orca-ide', 'artcraft-launcher',
        }
        assert all(entry.get('links') for entry in entries.values())
        assert {name: entry['links'] for name, entry in entries.items()} == {
            'joplin': ['joplin'], 'opencode': ['opencode'], 'ripgrep': ['rg'], 'fd': ['fd:fd'],
            'bat': ['bat'], 'lazygit': ['lazygit'], 'fzf': ['fzf'], 'github-cli': ['gh'], 'rscode': ['rscode'],
            'obsidian': ['obsidian'], 'orca-ide': ['orca-ide'], 'artcraft-launcher': ['artcraft-launcher'],
        }

    def test_native_managers_and_pypi_rule(self, modules):
        api = self.bundled(modules)

        # yay's release assets name no OS, so gitnest would pick the Linux build on macOS.
        assert 'gitnest' not in api.get_app('yay').managers
        # joplin's Windows fallback is its setup, run per user; the portable build keeps data in the version.
        joplin = api.get_app('joplin').managers['gitnest']
        assert joplin['windows_installer'] == {'asset': '*Setup*.exe', 'args': '/S /currentuser', 'program': 'Joplin'}
        assert 'asset_name' not in joplin
        # neovim's Windows zip needs the VC++ runtime: a native package everywhere instead.
        assert 'gitnest' not in api.get_app('neovim').managers
        assert {'apt', 'pacman', 'dnf', 'zypper', 'brew', 'winget'} <= set(api.get_app('neovim').managers)

        assert {'brew', 'gitnest'} <= set(api.get_app('joplin').managers)
        assert list(api.get_app('uv').managers) == ['apk', 'pacman', 'pipx', 'brew', 'winget']
        assert 'apt' not in api.get_app('lazygit').managers
        assert {'pacman', 'dnf', 'zypper', 'brew', 'winget', 'gitnest'} <= set(api.get_app('lazygit').managers)

    def test_native_package_first_on_arch(self, modules, host):
        host.managers = {'pacman', 'gitnest'}
        api = self.bundled(modules)

        assert api._select_method(api.get_app('ripgrep')) == 'pacman'

    def test_gitnest_where_no_native_package_exists(self, modules, host):
        host.managers = {'apt', 'gitnest'}
        api = self.bundled(modules)

        assert api._select_method(api.get_app('lazygit')) == 'gitnest'

    def test_macos_uses_brew_for_joplin(self, modules, host):
        host.managers, host.tokens = {'brew', 'gitnest'}, {'macos'}
        api = self.bundled(modules)

        assert api._select_method(api.get_app('joplin')) == 'brew'


def installer_handoff_document(path, url='https://example.com/App-Setup-1.0.exe'):
    """A gitnest 0.7 ``install -D`` document for a Windows installer handoff."""
    confirm = f"gitnest install --confirm '{path}' --origin '{url}'"
    return {
        'download': {'path': path, 'source_url': url},
        'handoff': {
            'kind': 'windows_installer',
            'package_manager': None,
            'package_name': None,
            'installer_command': f"Start-Process -Wait -FilePath '{path}'",
            'confirm_command': confirm,
            'command': f"Start-Process -Wait -FilePath '{path}'; {confirm}",
        },
    }


class FakeInstallerProcess:
    """Stand-in for the ``Popen`` of a Windows installer: records the command line, exits with ``code`` or hangs."""

    def __init__(self, code=0, hangs=False):
        self.code, self.hangs = code, hangs
        self.commands: list[object] = []
        self.killed = False
        self.pid = 4242

    def __call__(self, command, **kwargs):
        assert kwargs.get('stdin') is subprocess.DEVNULL
        assert not kwargs.get('shell')
        self.commands.append(command)
        self.args = command
        self.stdout = io.BytesIO(b'')
        self.stderr = io.BytesIO(b'')
        return self

    def wait(self, timeout=None):
        if self.hangs and not self.killed:
            raise subprocess.TimeoutExpired('installer', timeout)
        return self.code

    def poll(self):
        return None if self.hangs and not self.killed else self.code

    def kill(self):
        self.killed = True


class TestWindowsInstallerEntries:
    @pytest.mark.parametrize('installer, field', [
        ('*Setup*.exe', 'windows_installer'),
        ({'args': '/S'}, "needs 'asset'"),
        ({'asset': 'dir/*Setup*.exe'}, 'without'),
        ({'asset': '.msi', 'args': ''}, "'args'"),
        ({'asset': '.msi', 'program': 3}, "'program'"),
        ({'asset': '.msi', 'silent': True}, 'silent'),
    ])
    def test_invalid_windows_installer(self, modules, installer, field):
        with pytest.raises((ValueError, TypeError)) as exc:
            modules.inventory.AppInventory().parse_app_item(
                'tool', {'managers': {'gitnest': {'candidate': 'github/o/tool', 'windows_installer': installer}}}
            )

        assert "'tool'" in str(exc.value)
        assert field in str(exc.value)

    def test_valid_windows_installer_loads(self, modules):
        entry = {'candidate': 'github/laurent22/joplin', 'links': ['joplin'],
                 'windows_installer': {'asset': '*Setup*.exe', 'args': '/S /currentuser', 'program': 'Joplin'}}
        app = modules.inventory.AppInventory().parse_app_item('joplin', {'managers': {'gitnest': dict(entry)}})

        assert app.managers['gitnest'] == entry

    def test_installer_asset_replaces_asset_on_windows_only(self, modules):
        gitnest = modules.managers.Gitnest
        entry = {'candidate': 'github/o/app', 'asset': '.AppImage', 'windows_installer': {'asset': '*Setup*.exe'}}

        assert gitnest.release_target(entry, 'v1', windows=True) == 'github/o/app/-/v1/*Setup*.exe'
        assert gitnest.release_target(entry, 'v1', windows=False) == 'github/o/app/-/v1/.AppImage'
        assert gitnest.release_target({'candidate': 'github/o/app'}, windows=True) == 'github/o/app/-'

    def test_install_target_requests_the_installer_on_windows(self, modules, gitnest, monkeypatch, tmp_path):
        monkeypatch.setattr(modules.managers.Gitnest, '_on_windows', staticmethod(lambda: True))
        gitnest.on('install', '-D', document=install_document(tmp_path))
        entry = {'candidate': 'github/laurent22/joplin', 'links': ['joplin'], 'asset_name': ['x64'],
                 'windows_installer': {'asset': '*Setup*.exe'}}

        modules.managers.Gitnest.install_target(entry, 'joplin')

        assert gitnest.commands('install')[-1][:7] == [
            'install', '-D', 'github/laurent22/joplin/-/*Setup*.exe', '--asset-name', 'x64', '-l', 'joplin',
        ]


class TestWindowsInstallerHandoff:
    ENTRY = {'candidate': 'github/laurent22/joplin', 'links': ['joplin'],
             'windows_installer': {'asset': '*Setup*.exe', 'args': '/S /currentuser', 'program': 'Joplin'}}
    SETUP = r'C:\Users\u\.gitnest\github\laurent22\joplin\v3.7.24\Joplin-Setup-3.7.24.exe'

    @pytest.fixture
    def installer(self, modules, monkeypatch):
        fake = FakeInstallerProcess()
        monkeypatch.setattr(modules.managers.subprocess, 'Popen', fake)
        # Only gitnest's Windows branch: pinning the whole platform would decode
        # output with the 'oem' codec, which exists on Windows only.
        monkeypatch.setattr(modules.managers.Gitnest, '_on_windows', staticmethod(lambda: True))
        return fake

    def test_setup_runs_with_args_then_is_confirmed_with_program(self, modules, gitnest, installer):
        url = 'https://github.com/laurent22/joplin/releases/download/v3.7.24/Joplin-Setup-3.7.24.exe'
        gitnest.on('install', '-D', document=installer_handoff_document(self.SETUP, url))
        gitnest.on('install', '--confirm', document={'install': {'kind': 'windows_installer'}})

        modules.managers.Gitnest.install_target(self.ENTRY, 'joplin')

        assert installer.commands == [f'{self.SETUP} /S /currentuser']
        assert gitnest.commands('install')[-1] == [
            'install', '--confirm', self.SETUP, '--origin', url, '--program', 'Joplin', '--yaml', '-q',
        ]

    def test_msi_runs_through_msiexec_with_args_verbatim(self, modules, gitnest, installer):
        msi = r'C:\Apps\My Tool\tool-1.0.msi'
        gitnest.on('install', '-D', document=installer_handoff_document(msi))
        gitnest.on('install', '--confirm', document={'install': {'kind': 'windows_installer'}})
        entry = {'candidate': 'github/o/tool', 'windows_installer': {'asset': '.msi', 'args': '/qn INSTALLDIR="C:\\T x"'}}

        modules.managers.Gitnest.install_target(entry, 'tool')

        assert installer.commands == [r'msiexec /i "C:\Apps\My Tool\tool-1.0.msi" /qn INSTALLDIR="C:\T x"']
        assert '--program' not in gitnest.commands('install')[-1]

    def test_installer_error_is_not_confirmed(self, modules, gitnest, installer):
        installer.code = 1603
        gitnest.on('install', '-D', document=installer_handoff_document(self.SETUP))

        with pytest.raises(modules.managers.ManagerError, match='exit code 1603'):
            modules.managers.Gitnest.install_target(self.ENTRY, 'joplin')

        assert not [call for call in gitnest.commands('install') if '--confirm' in call]

    def test_killed_installer_shows_the_hex_code(self, modules, gitnest, installer):
        installer.code = 4294967295
        gitnest.on('install', '-D', document=installer_handoff_document(self.SETUP))

        with pytest.raises(modules.managers.ManagerError, match=r'exit code 4294967295 \(0xFFFFFFFF\)'):
            modules.managers.Gitnest.install_target(self.ENTRY, 'joplin')

    def test_installer_that_does_not_finish_is_stopped(self, modules, gitnest, installer, monkeypatch):
        installer.hangs = True
        stops = []
        monkeypatch.setattr(modules.managers.subprocess, 'run', lambda command, **kwargs: stops.append(command))
        gitnest.on('install', '-D', document=installer_handoff_document(self.SETUP))

        with pytest.raises(modules.managers.ManagerError, match='did not finish within 30 minutes'):
            modules.managers.Gitnest.install_target(self.ENTRY, 'joplin')

        assert stops == [['taskkill', '/T', '/F', '/PID', str(installer.pid)]]
        assert installer.killed
        assert not [call for call in gitnest.commands('install') if '--confirm' in call]

    def test_program_not_found_fails(self, modules, gitnest, installer):
        gitnest.on('install', '-D', document=installer_handoff_document(self.SETUP))
        gitnest.on('install', '--confirm', returncode=1)

        with pytest.raises(subprocess.CalledProcessError):
            modules.managers.Gitnest.install_target(self.ENTRY, 'joplin')

    def test_without_args_the_install_is_a_manual_step(self, modules, gitnest, installer):
        gitnest.on('install', '-D', document=installer_handoff_document(self.SETUP))
        entry = {'candidate': 'github/laurent22/joplin', 'windows_installer': {'asset': '*Setup*.exe'}}

        with pytest.raises(modules.managers.ManualStepRequired) as exc:
            modules.managers.Gitnest.install_target(entry, 'joplin')

        assert f"Start-Process -Wait -FilePath '{self.SETUP}'" in str(exc.value)
        assert installer.commands == []

    def test_failures_record_nothing_and_explain_without_traceback(self, modules, gitnest, installer, caplog):
        installer.code = 1603
        gitnest.on('install', '-D', document=installer_handoff_document(self.SETUP))
        api = load_inventory(modules, {'joplin': {'managers': {'gitnest': dict(self.ENTRY)}}})

        assert api.install('joplin').exit_code == 1

        assert 'exit code 1603' in caplog.text
        assert 'Traceback' not in caplog.text
        assert modules.state.StateStore().record('joplin') is None


class TestRecordCheck:
    def test_success_without_a_record_fails_and_skips_post_install(self, modules, gitnest, monkeypatch, caplog):
        gitnest.on('install', '-D', document=install_document('/home/u/.gitnest/github/o/tool/v1'), record=False)
        commands = []
        monkeypatch.setattr(modules.runners.ut.Shell, 'run', lambda command, **kwargs: commands.append(command))
        monkeypatch.setattr(modules.managers.ut.Platform, 'host_install_tokens', lambda: {'linux'})
        api = load_inventory(modules, {'tool': {'managers': {'gitnest': {
            'candidate': 'github/o/tool', 'post_install': {'linux': [{'cmd': ['echo done']}]},
        }}}})

        assert api.install('tool').exit_code == 1

        assert "no install record for 'github/o/tool'" in caplog.text
        assert commands == []
        assert modules.state.StateStore().record('tool') is None

    def test_script_action_target_is_checked_too(self, modules, gitnest):
        gitnest.on('install', '-D', document=install_document('/tmp/x'), record=False)

        with pytest.raises(modules.managers.ManagerError, match="'github/o/tool'"):
            modules.managers.Gitnest.install('github/o/tool/-/v1.0/.zip')


class TestBatchScripts:
    @pytest.fixture
    def windows(self, modules, monkeypatch):
        managers = modules.managers
        managers.Gitnest._status = None
        monkeypatch.setattr(managers.Gitnest, '_on_windows', staticmethod(lambda: True))
        paths = {'gitnest': r'C:\Users\u\.pyenv\pyenv-win\shims\gitnest.bat'}
        monkeypatch.setattr(managers.shutil, 'which', lambda name: paths.get(name))
        queried = []

        def run(cmd, **kwargs):
            queried.append(cmd[0])
            return SimpleNamespace(returncode=0, stdout='version: 0.7.0\nyaml_schema: 2\n')

        monkeypatch.setattr(managers.subprocess, 'run', run)
        return SimpleNamespace(paths=paths, queried=queried)

    def test_batch_script_gives_way_to_the_executable(self, modules, windows):
        windows.paths['gitnest.exe'] = r'C:\Users\u\.local\bin\gitnest.exe'

        assert modules.managers.Gitnest.available_on_host() is True
        assert modules.managers.Gitnest.status().path == r'C:\Users\u\.local\bin\gitnest.exe'
        assert windows.queried == [r'C:\Users\u\.local\bin\gitnest.exe']

    def test_info_shows_the_executable_in_use(self, modules, windows, monkeypatch):
        windows.paths['gitnest.exe'] = r'C:\Users\u\.local\bin\gitnest.exe'
        sysinfo = importlib.import_module('aplet.sysinfo')
        monkeypatch.setattr(sysinfo, '_mask_path', lambda path: path)

        assert sysinfo._manager_path('gitnest', windows.paths['gitnest']) == r'C:\Users\u\.local\bin\gitnest.exe'
        assert sysinfo._manager_path('apt', '/usr/bin/apt') == '/usr/bin/apt'

    def test_only_a_batch_script_is_unavailable(self, modules, windows):
        assert modules.managers.Gitnest.available_on_host() is False
        reason = modules.managers.Gitnest.unavailable_reason()
        assert 'gitnest.bat' in reason and 'batch script' in reason and 'aplet install gitnest' in reason
        assert windows.queried == []

    def test_scripts_are_used_elsewhere(self, modules, monkeypatch):
        managers = modules.managers
        managers.Gitnest._status = None
        monkeypatch.setattr(managers.shutil, 'which', lambda name: '/usr/local/bin/gitnest' if name == 'gitnest' else None)
        monkeypatch.setattr(
            managers.subprocess, 'run', lambda cmd, **kwargs: SimpleNamespace(returncode=0, stdout='version: 0.7.0\nyaml_schema: 2\n')
        )

        assert managers.Gitnest.status().path == '/usr/local/bin/gitnest'


class TestInstalledVersions:
    def test_every_installed_tag_with_the_active_one_first(self, modules, gitnest):
        gitnest.records = list_document(
            ('github', 'nodejs', 'node', 'v18.20.4', {'install_id': 'a1', 'kind': 'archive'}),
            ('github', 'nodejs', 'node', 'v20.18.1', {'install_id': 'a2', 'kind': 'archive', 'active': True}),
        )
        InstalledVersion = modules.versions.InstalledVersion

        assert modules.managers.Gitnest.installed_versions({'candidate': 'github/nodejs/node'}, 'nodejs') == [
            InstalledVersion('gitnest', 'github/nodejs/node', 'v20.18.1', active=True),
            InstalledVersion('gitnest', 'github/nodejs/node', 'v18.20.4', active=False),
        ]
        assert len(gitnest.commands('list')) == 1

    def test_only_inactive_versions(self, modules, gitnest):
        gitnest.records = list_document(('github', 'o', 'tool', 'v1.0.0', {'install_id': 'a1', 'kind': 'archive'}))

        assert modules.managers.Gitnest.installed_versions({'candidate': 'github/o/tool'}, 'tool') == [
            modules.versions.InstalledVersion('gitnest', 'github/o/tool', 'v1.0.0', active=False),
        ]

    def test_not_installed(self, modules, gitnest):
        assert modules.managers.Gitnest.installed_versions({'candidate': 'github/o/tool'}, 'tool') == []

    def test_install_check_and_versions_share_one_list(self, modules, gitnest):
        gitnest.records = list_document(('github', 'o', 'tool', 'v1', {'install_id': 'a1', 'kind': 'archive', 'active': True}))
        Gitnest = modules.managers.Gitnest

        assert Gitnest.is_installed_target({'candidate': 'github/o/tool'}, 'tool') is True
        assert Gitnest.installed_versions({'candidate': 'github/o/tool'}, 'tool')[0].version == 'v1'
        assert len(gitnest.commands('list')) == 1
