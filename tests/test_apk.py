"""The apk adapter (Alpine Linux). Commands are captured, never run."""

from pathlib import Path

import pytest
import yaml

from tests.conftest import completed


pytestmark = pytest.mark.host('Linux')

# `apk query --installed --fields name,provides --format json '*'`, apk-tools 3.0.8 on alpine:latest (3.24), trimmed.
QUERY_JSON = '''[
  {
    "name": "alpine-baselayout"
  }, {
    "name": "apk-tools",
    "provides": [
      "apk-tools3=3.0.8-r0",
      "cmd:apk=3.0.8-r0"
    ]
  }, {
    "name": "busybox-binsh",
    "provides": [
      "/bin/sh",
      "cmd:sh=1.37.0-r31"
    ]
  }, {
    "name": "libapk",
    "provides": [
      "libapk2=3.0.8-r0",
      "so:libapk.so.3.0.0=3.0.0"
    ]
  }, {
    "name": "ripgrep",
    "version": "14.1.1-r0",
    "provides": [
      "cmd:rg=14.1.1-r0"
    ]
  }
]
'''


def usable(modules, version='3.0.8-r0'):
    modules.managers.Apk._status = modules.managers.ApkStatus(path='/sbin/apk', version=version)


def load(modules, apps):
    modules.inventory_path.write_text('### APLET INVENTORY ###\n' + yaml.safe_dump({'apps': apps}, sort_keys=False))
    return modules.inventory.AppInventory().load(modules.inventory_path)


def parse(modules, name, data):
    return modules.inventory.AppInventory().parse_app_item(name, data)


@pytest.fixture
def commands(modules, monkeypatch):
    captured = []
    monkeypatch.setattr(modules.managers.ut.Shell, 'run', lambda cmd, **kwargs: captured.append(cmd) or completed())
    return captured


class TestCommands:
    @pytest.mark.host('Linux', euid=0)
    def test_install_as_root_runs_without_sudo(self, modules, commands):
        modules.managers.Apk.install_target({}, 'ripgrep')

        assert commands == ['apk --no-interactive --no-progress add ripgrep']

    def test_install_as_a_regular_user_runs_through_sudo(self, modules, commands):
        modules.managers.Apk.install_target({}, 'tree')

        assert commands == ['sudo apk --no-interactive --no-progress add tree']

    def test_install_as_a_regular_user_with_doas_only(self, modules, commands, elevation_tools):
        elevation_tools('doas')

        modules.managers.Apk.install_target({}, 'tree')

        assert commands == ['doas apk --no-interactive --no-progress add tree']

    @pytest.mark.host('Linux', euid=0)
    def test_several_packages_install_in_one_transaction(self, modules, commands):
        modules.managers.Apk.install_target({'candidate': 'docker docker-cli-compose'}, 'docker docker-cli-compose')

        assert commands == ['apk --no-interactive --no-progress add docker docker-cli-compose']

    def test_uninstall(self, modules, commands):
        modules.managers.Apk.uninstall_target({}, 'ripgrep')

        assert commands == ['sudo apk --no-interactive --no-progress del ripgrep']

    def test_update_refreshes_the_indexes(self, modules, commands):
        modules.managers.Apk.update()

        assert commands == ['sudo apk update']

    @pytest.mark.host('Linux', euid=0)
    def test_upgrade_everything_or_targets(self, modules, commands):
        modules.managers.Apk.upgrade()
        modules.managers.Apk.upgrade('git', 'tmux')

        assert commands == [
            'apk --no-interactive --no-progress upgrade',
            'apk --no-interactive --no-progress upgrade git tmux',
        ]

    def test_install_needs_no_separate_refresh(self, modules, commands):
        modules.managers.Apk.prepare({})

        assert modules.managers.Apk.UPDATE_BEFORE_INSTALL == 'never'
        assert commands == []

    def test_exact_version_is_refused(self, modules, commands):
        with pytest.raises(ValueError, match='cannot install a specific version'):
            modules.managers.Apk.install_target({}, 'tmux', version='3.5')

        assert commands == []


class TestDetection:
    def test_query_json_lists_names_and_provides_without_versions(self, modules):
        names = modules.managers.Apk.parse_query_json(QUERY_JSON)

        assert {'alpine-baselayout', 'apk-tools', 'ripgrep', 'cmd:rg', 'cmd:apk', 'apk-tools3', '/bin/sh'} <= names.keys()
        assert 'so:libapk.so.3.0.0' in names
        assert not any('=' in name for name in names)

    def test_parse_keeps_versions(self, modules):
        names = modules.managers.Apk.parse_query_json(QUERY_JSON)

        assert names['ripgrep'] == '14.1.1-r0'
        assert names['cmd:rg'] == '14.1.1-r0'
        assert names['alpine-baselayout'] is None

    @pytest.mark.parametrize('output', ['', 'not json', '{"name": "x"}', '[]', '[\n]\n', '["x"]'])
    def test_malformed_or_empty_query_output_raises(self, modules, output):
        with pytest.raises(ValueError):
            modules.managers.Apk.parse_query_json(output)

    def test_read_installed_runs_the_query_without_a_shell(self, modules, monkeypatch):
        calls = []
        monkeypatch.setattr(
            modules.managers.ut.Shell, 'run_args',
            lambda args, **kwargs: calls.append(args) or completed(stdout=QUERY_JSON),
        )

        names = modules.managers.Apk.read_installed()

        assert calls == [['apk', 'query', '--installed', '--fields', 'name,version,provides', '--format', 'json', '*']]
        assert 'ripgrep' in names

    @pytest.mark.parametrize('candidate, installed', [
        ('ripgrep', True),
        ('cmd:rg', True),
        ('ripgrep apk-tools', True),
        ('docker docker-cli-compose', False),
        ('tmux', False),
    ])
    def test_every_package_of_the_candidate_must_be_installed(self, modules, monkeypatch, candidate, installed):
        monkeypatch.setattr(modules.managers.ut.Shell, 'run_args', lambda args, **kwargs: completed(stdout=QUERY_JSON))

        assert modules.managers.Apk.is_installed_target({}, candidate) is installed

    def test_query_is_read_once_per_command(self, modules, monkeypatch):
        calls = []
        monkeypatch.setattr(
            modules.managers.ut.Shell, 'run_args',
            lambda args, **kwargs: calls.append(args) or completed(stdout=QUERY_JSON),
        )

        modules.managers.Apk.is_installed_target({}, 'ripgrep')
        modules.managers.Apk.is_installed_target({}, 'tmux')

        assert len(calls) == 1

    @pytest.mark.parametrize('stdout, returncode', [('not json', 0), ('[\n]\n', 0), ('', 1)])
    @pytest.mark.parametrize('info_status, installed', [(0, True), (1, False)])
    def test_unreadable_list_falls_back_to_apk_info(self, modules, monkeypatch, stdout, returncode, info_status, installed):
        commands = []
        monkeypatch.setattr(
            modules.managers.ut.Shell, 'run_args', lambda args, **kwargs: completed(stdout=stdout, returncode=returncode)
        )
        monkeypatch.setattr(
            modules.managers.ut.Shell, 'run',
            lambda cmd, **kwargs: commands.append(cmd) or completed(returncode=info_status),
        )

        assert modules.managers.Apk.is_installed_target({}, 'docker docker-cli-compose') is installed
        assert commands == ['apk info -e docker docker-cli-compose']


class TestUsability:
    @pytest.fixture
    def apk_host(self, modules, monkeypatch, tmp_path):
        """An apk on PATH, a world file, and ``apk --version`` printing ``state['version']``."""
        world = tmp_path.joinpath('etc', 'apk', 'world')
        world.parent.mkdir(parents=True)
        world.write_text('alpine-base\n')
        state = {'which': '/sbin/apk', 'version': 'apk-tools 3.0.8-r0, compiled for x86_64.\n', 'returncode': 0}
        monkeypatch.setattr(modules.managers.Apk, 'WORLD_FILE', world)
        monkeypatch.setattr(
            modules.managers.shutil, 'which', lambda name: state['which'] if name == 'apk' else None
        )
        monkeypatch.setattr(
            modules.managers.ut.Shell, 'run',
            lambda cmd, **kwargs: completed(stdout=state['version'], returncode=state['returncode']),
        )
        modules.managers.Apk.refresh()
        state['world'] = world
        return state

    def test_alpine_host_is_usable(self, modules, apk_host):
        assert modules.managers.Apk.available_on_host() is True
        assert modules.managers.Apk.unavailable_reason() is None
        assert modules.managers.Apk.version() == '3.0.8-r0'

    def test_apk_missing_from_path(self, modules, apk_host):
        apk_host['which'] = None

        assert modules.managers.Apk.available_on_host() is False
        assert modules.managers.Apk.status().path is None

    def test_no_world_file(self, modules, apk_host):
        apk_host['world'].unlink()

        assert modules.managers.Apk.available_on_host() is False
        assert modules.managers.Apk.unavailable_reason() == (
            f"apk does not manage this system (no {apk_host['world'].as_posix()})"
        )
        assert modules.managers.Apk.status().path == '/sbin/apk'

    def test_apk_tools_2_is_too_old(self, modules, apk_host):
        apk_host['version'] = 'apk-tools 2.14.13, compiled for x86_64.\n'

        reason = modules.managers.Apk.unavailable_reason()

        assert modules.managers.Apk.available_on_host() is False
        assert '2.14.13' in reason
        assert 'apk-tools 3.0 or later is required' in reason
        assert modules.managers.Apk.version() == '2.14.13'

    @pytest.mark.parametrize('stdout, returncode', [('', 0), ('garbage', 0), ('apk-tools 3.0.8-r0', 1)])
    def test_unreadable_version(self, modules, apk_host, stdout, returncode):
        apk_host['version'] = stdout
        apk_host['returncode'] = returncode

        assert modules.managers.Apk.available_on_host() is False
        assert 'apk-tools 3.0 or later is required' in modules.managers.Apk.unavailable_reason()

    def test_status_is_cached_until_refresh(self, modules, apk_host):
        assert modules.managers.Apk.available_on_host() is True
        apk_host['world'].unlink()

        assert modules.managers.Apk.available_on_host() is True
        modules.managers.Apk.refresh()
        assert modules.managers.Apk.available_on_host() is False

    def test_info_lists_an_unusable_apk_with_location_and_reason(self, modules, apk_host, monkeypatch):
        from aplet import sysinfo

        apk_host['world'].unlink()
        monkeypatch.setattr(
            modules.utils.Platform, 'locate_package_managers',
            classmethod(lambda cls: {'pacman': '/usr/bin/pacman', 'apk': '/sbin/apk'}),
        )
        monkeypatch.setattr(
            modules.utils.Platform, 'detect_package_managers', classmethod(lambda cls, announce=True: ['pacman', 'apk'])
        )

        report = sysinfo.package_managers_report()
        apk = next(entry for entry in report['managers'] if entry['name'] == 'apk')

        assert apk['available'] is False
        assert apk['path'] == str(Path('/sbin/apk'))
        assert 'apk does not manage this system' in apk['unavailable_reason']
        assert report['default'] == 'pacman'


class TestDefaultManager:
    def test_arch_with_apk_tools_keeps_pacman(self, modules, monkeypatch):
        modules.managers.Apk._status = modules.managers.ApkStatus(
            path='/usr/bin/apk', reason='apk does not manage this system (no /etc/apk/world)'
        )
        monkeypatch.setattr(modules.managers, 'INSTALLED_MGR', None)
        monkeypatch.setattr(
            modules.utils.Platform, 'detect_package_managers', classmethod(lambda cls, announce=True: ['apk', 'pacman'])
        )
        modules.utils.Config.data['DEFAULT_PACKAGE_MANAGER'] = 'apk'

        assert modules.managers.get_installed_manager() == 'pacman'

    def test_usable_apk_is_the_default_on_alpine(self, modules, monkeypatch):
        usable(modules)
        monkeypatch.setattr(modules.managers, 'INSTALLED_MGR', None)
        monkeypatch.setattr(
            modules.utils.Platform, 'detect_package_managers', classmethod(lambda cls, announce=True: ['apk', 'pip'])
        )

        assert modules.managers.get_installed_manager() == 'apk'

    def test_apk_follows_zypper_in_detection_and_preference(self, modules):
        for order in (list(modules.utils.Platform.PACKAGE_MANAGERS), modules.utils.Config.DEFAULT_PREFERENCE):
            assert order[order.index('zypper') + 1] == 'apk'
        assert 'apk' in modules.managers.IMPLEMENTED
        assert modules.managers.MANAGERS['apk'] is modules.managers.Apk


class TestPlatformToken:
    @pytest.mark.parametrize('name, tokens', [('alpine', ['alpine']), ('alpine_arch', ['alpine', 'arch'])])
    def test_alpine_tokens_parse(self, modules, name, tokens):
        assert modules.utils.Platform.installer_tokens(name) == tokens

    def test_linux_alpine_is_rejected(self, modules):
        with pytest.raises(ValueError, match="cannot mix 'linux'"):
            modules.utils.Platform.installer_tokens('linux_alpine')

    @pytest.mark.parametrize('release', [
        {'ID': 'alpine'},
        {'ID': 'postmarketos', 'ID_LIKE': 'alpine'},
    ])
    def test_alpine_and_derivatives_match(self, modules, monkeypatch, host_libc, release):
        monkeypatch.setattr(modules.utils.Platform, 'os_release', classmethod(lambda cls: dict(release)))
        host_libc('musl')

        assert modules.utils.Platform.host_install_tokens() == {'linux', 'alpine', 'musl'}

    def test_derivative_id_is_reported_as_not_recognized(self, modules, monkeypatch, host_libc):
        from aplet import sysinfo

        monkeypatch.setattr(
            modules.utils.Platform, 'os_release', classmethod(lambda cls: {'ID': 'postmarketos', 'ID_LIKE': 'alpine'})
        )
        host_libc('musl')

        section = sysinfo._platform_section()

        assert section['install_tokens'] == ['alpine', 'linux', 'musl']
        assert section['os_release']['unrecognized'] == ['postmarketos']


class TestEntries:
    def test_empty_entry_uses_the_app_name(self, modules):
        app = parse(modules, 'tmux', {'managers': {'apk': None}})

        assert app.managers['apk'] == {}

    @pytest.mark.parametrize('field, value', [('repo', 'https://example.org/alpine'), ('gpg', 'https://example.org/key.rsa.pub')])
    def test_repo_and_gpg_are_invalid(self, modules, field, value):
        with pytest.raises(ValueError) as exc:
            parse(modules, 'tmux', {'managers': {'apk': {field: value}}})

        message = str(exc.value)
        assert "'tmux'" in message
        assert f"'{field}'" in message
        assert 'apk repositories and signing keys are not supported yet' in message

    def test_versions_other_than_latest_are_invalid(self, modules):
        with pytest.raises(ValueError) as exc:
            parse(modules, 'tmux', {'managers': {'apk': {'versions': {'3.5': '3.5-r0'}}}})

        assert "'apk' cannot install a specific version, so it accepts only 'latest'" in str(exc.value)

    def test_latest_override_is_allowed(self, modules):
        app = parse(modules, 'tmux', {'managers': {'apk': {'versions': {'latest': 'tmux-extra'}}}})

        assert app.manager_versions == {'apk': {'latest': 'tmux-extra'}}


class TestInstallThroughInventory:
    @pytest.fixture
    def host(self, modules, monkeypatch):
        """An Alpine host where apk is the only usable manager; ``installs`` collects manager installs."""
        usable(modules)
        installs = []
        monkeypatch.setattr(modules.managers.ut.Platform, 'detect_package_managers', lambda *args, **kwargs: ['apk'])
        monkeypatch.setattr(modules.managers.ut.Platform, 'host_install_tokens', lambda: {'linux', 'alpine'})
        monkeypatch.setattr(modules.inventory.shutil, 'which', lambda name: None)
        for manager in modules.managers.MANAGERS.values():
            monkeypatch.setattr(manager, 'is_installed_target', classmethod(lambda cls, target_mgr, candidate: False))
            monkeypatch.setattr(manager, 'prepare', classmethod(lambda cls, target_mgr: None))

            def install_target(cls, target_mgr, candidate, force=False, version=None, venv=None):
                installs.append((cls.NAME, candidate, version))

            monkeypatch.setattr(manager, 'install_target', classmethod(install_target))
        return installs

    def test_empty_entry_installs_the_app_name(self, modules, host):
        api = load(modules, {'tmux': {'managers': {'apk': None}}})

        api.install('tmux')

        assert host == [('apk', 'tmux', None)]

    def test_multi_package_candidate(self, modules, host):
        api = load(modules, {'docker': {'managers': {'apk': {'candidate': 'docker docker-cli-compose'}}}})

        api.install('docker')

        assert host == [('apk', 'docker docker-cli-compose', None)]

    def test_apk_wins_over_flatpak_by_default(self, modules, host, monkeypatch):
        monkeypatch.setattr(modules.managers.ut.Platform, 'detect_package_managers', lambda *args, **kwargs: ['apk', 'flatpak'])
        api = load(modules, {'firefox': {'managers': {'flatpak': {'candidate': 'org.mozilla.firefox'}, 'apk': None}}})

        api.install('firefox')

        assert host == [('apk', 'firefox', None)]

    def test_exact_version_installs_nothing(self, modules, host, caplog):
        api = load(modules, {'tmux': {'managers': {'apk': None}}})

        assert api.install('tmux@3.5').exit_code == 1

        assert host == []
        assert "no method can install version '3.5'" in caplog.text
        assert "apk: 'apk' cannot install a specific version" in caplog.text

    def test_custom_action_with_apk_targets(self, modules, monkeypatch, commands):
        usable(modules)
        monkeypatch.setattr(modules.managers.ut.Platform, 'detect_package_managers', lambda *args, **kwargs: ['apk'])
        monkeypatch.setattr(modules.managers.ut.Platform, 'host_install_tokens', lambda: {'linux', 'alpine'})
        monkeypatch.setattr(modules.inventory.shutil, 'which', lambda name: None)
        monkeypatch.setattr(modules.managers.Apk, 'is_installed_target', classmethod(lambda cls, target_mgr, candidate: False))
        api = load(modules, {'nodejs': {'installers': {'alpine': [{'apk': 'nodejs npm'}]}}})

        api.install('nodejs')

        assert 'sudo apk --no-interactive --no-progress add nodejs npm' in commands


class TestBundledInventory:
    APK_APPS = {
        'asciinema': None, 'bat': None, 'caddy': None, 'docker': 'docker docker-cli-compose', 'fd': None, 'firefox': None,
        'flameshot': None, 'flatpak': None, 'fzf': None, 'gdu': None, 'git': None, 'github-cli': 'github-cli',
        'httpie': None, 'keepassxc': None, 'krita': None, 'lazygit': None, 'lynx': None, 'ncdu': None,
        'neovim': None, 'niri': 'niri xwayland-satellite', 'obs': None, 'pipx': None, 'ripgrep': None,
        'tmux': None, 'tree': None, 'uv': None, 'w3m': None,
    }

    @pytest.fixture
    def inventory(self, modules):
        path = modules.repo_root.joinpath('aplet', 'resources', 'inventory.yml')
        return modules.inventory.AppInventory().load(path, strict=True)

    @pytest.fixture
    def alpine(self, modules, monkeypatch, host_libc):
        """Pin an Alpine host (musl) where apk is the only usable manager."""
        usable(modules)
        host_libc('musl')
        monkeypatch.setattr(modules.utils.Platform, 'os_release', classmethod(lambda cls: {'ID': 'alpine'}))
        monkeypatch.setattr(modules.utils.Platform, 'detect_package_managers', lambda *args, **kwargs: ['apk'])

    def test_apk_apps_and_candidates(self, inventory):
        declared = {app.name: app.managers['apk'].get('candidate') for app in inventory.apps if 'apk' in app.managers}

        assert declared == self.APK_APPS

    @pytest.mark.parametrize('name', ['rich', 'pyyaml', 'beautiful-soup'])
    def test_python_libraries_stay_with_pip(self, inventory, name):
        assert list(inventory.get_app(name).managers) == ['pip']

    def test_nodejs_installs_through_the_alpine_installer_first(self, inventory, alpine):
        nodejs = inventory.get_app('nodejs')

        assert list(nodejs.installers)[:2] == ['alpine', 'glibc_macos']
        assert nodejs.installers['alpine'].to_data() == [{'apk': ['nodejs', 'npm']}]
        assert inventory._ordered_available_methods(nodejs)[0] == 'alpine'
        assert inventory.method_version_skip_reason(nodejs, 'alpine', 'lts') is None
        assert inventory.method_version_skip_reason(nodejs, 'alpine', '22') is not None

    def test_docker_runs_the_openrc_hook_on_alpine(self, inventory, alpine):
        docker = inventory.get_app('docker')
        steps = [step for action in docker.post_install['alpine'].actions for step in action.payload]

        assert list(docker.post_install) == ['alpine', 'linux']
        assert inventory._select_post_install(docker.post_install) == 'alpine'
        assert steps == [
            'sudo rc-update add docker default',
            'if [ -e /run/openrc/softlevel ]; then sudo rc-service docker start; fi',
            'sudo addgroup "$(whoami)" docker',
        ]
        assert not any('systemctl' in step for step in steps)

    def test_niri_has_no_hook_on_alpine(self, inventory, alpine):
        niri = inventory.get_app('niri')

        assert inventory._select_post_install(niri.post_install) is None
        assert inventory._ordered_available_methods(niri) == ['apk']


class TestRepositoriesAndKeys:
    def test_list_repos_reads_both_files(self, modules, monkeypatch, tmp_path, capsys):
        main = tmp_path.joinpath('repositories')
        main.write_text('# main\nhttps://dl-cdn.alpinelinux.org/alpine/v3.24/main\n\nhttps://dl-cdn.alpinelinux.org/alpine/v3.24/community\n')
        extra = tmp_path.joinpath('repositories.d')
        extra.mkdir()
        extra.joinpath('local.list').write_text('/home/me/packages\n')
        extra.joinpath('ignored.txt').write_text('https://ignored\n')
        monkeypatch.setattr(modules.managers.Apk, 'REPOSITORIES_FILE', main)
        monkeypatch.setattr(modules.managers.Apk, 'REPOSITORIES_DIR', extra)

        assert modules.managers.Apk.list_repos() == [
            'https://dl-cdn.alpinelinux.org/alpine/v3.24/main',
            'https://dl-cdn.alpinelinux.org/alpine/v3.24/community',
            '/home/me/packages',
        ]
        assert 'community' in capsys.readouterr().out

    def test_list_repos_without_files(self, modules, monkeypatch, tmp_path):
        monkeypatch.setattr(modules.managers.Apk, 'REPOSITORIES_FILE', tmp_path.joinpath('missing'))
        monkeypatch.setattr(modules.managers.Apk, 'REPOSITORIES_DIR', tmp_path.joinpath('missing.d'))

        assert modules.managers.Apk.list_repos() == []

    def test_list_gpg_names_the_key_files(self, modules, monkeypatch, tmp_path):
        keys = tmp_path.joinpath('keys')
        keys.mkdir()
        keys.joinpath('b.rsa.pub').write_text('b')
        keys.joinpath('a.rsa.pub').write_text('a')
        monkeypatch.setattr(modules.managers.Apk, 'KEYS_DIR', keys)

        assert modules.managers.Apk.list_gpg() == ['a.rsa.pub', 'b.rsa.pub']

    @pytest.mark.parametrize('method, argument', [('add_repo', 'https://x'), ('remove_repo', 1), ('add_gpg', 'https://x'), ('remove_gpg', 1)])
    def test_changing_repositories_or_keys_is_not_supported(self, modules, method, argument):
        with pytest.raises(NotImplementedError):
            getattr(modules.managers.Apk, method)(argument)
