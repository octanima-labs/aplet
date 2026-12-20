"""Install-state detection from installed-package lists read once per command."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest


def _shell(monkeypatch, modules, outputs):
    """Replace the shell with one answering by command prefix; return the list of commands run."""
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        for prefix, answer in outputs.items():
            if cmd.startswith(prefix) or prefix in cmd:
                stdout, returncode = answer if isinstance(answer, tuple) else (answer, 0)
                return SimpleNamespace(stdout=stdout, stderr='', returncode=returncode)
        raise AssertionError(f'unexpected command: {cmd}')

    monkeypatch.setattr(modules.managers.ut.Shell, 'run', run)
    return calls


PACMAN_QI = '''Name            : bash
Version         : 5.3.20-1
Provides        : sh
Depends On      : readline  libreadline.so=8-64

Name            : docker
Version         : 1:28.0-1
Provides        : None

Name            : at-spi2-core
Provides        : at-spi2-atk=2.62.2-1  atk=2.62.2-1
                  libatk-1.0.so=0-64
'''


class TestPacman:
    def test_parse_names_and_provides_without_versions(self, modules):
        names = modules.managers.Pacman.parse_query_info(PACMAN_QI)

        assert {'bash', 'sh', 'docker', 'at-spi2-core', 'atk', 'libatk-1.0.so'} <= names
        assert 'None' not in names
        assert 'readline' not in names

    def test_empty_output_is_an_error(self, modules):
        with pytest.raises(ValueError):
            modules.managers.Pacman.parse_query_info('')

    def test_every_package_of_the_candidate_must_be_installed(self, modules):
        names = modules.managers.Pacman.parse_query_info(PACMAN_QI)
        Pacman = modules.managers.Pacman

        assert Pacman.installed_in(names, {}, 'docker') is True
        assert Pacman.installed_in(names, {}, 'sh') is True
        assert Pacman.installed_in(names, {}, 'docker docker-compose') is False
        assert Pacman.installed_in(names, {}, 'docker bash') is True

    def test_one_query_answers_many_apps(self, modules, monkeypatch):
        calls = _shell(monkeypatch, modules, {'LC_ALL=C pacman -Qi': PACMAN_QI})
        Pacman = modules.managers.Pacman

        answers = [Pacman.is_installed_target({}, name) for name in ('bash', 'docker', 'steam', 'sh', 'flatpak')]

        assert answers == [True, True, False, True, False]
        assert calls == ['LC_ALL=C pacman -Qi']

    def test_unreadable_list_falls_back_per_package_without_retrying(self, modules, monkeypatch):
        calls = _shell(monkeypatch, modules, {'LC_ALL=C pacman -Qi': ('', 1), 'pacman -Q bash': '', 'pacman -Q steam': ('', 1)})
        Pacman = modules.managers.Pacman

        assert Pacman.is_installed_target({}, 'bash') is True
        assert Pacman.is_installed_target({}, 'steam') is False
        assert calls == ['LC_ALL=C pacman -Qi', 'pacman -Q bash', 'pacman -Q steam']

    def test_yay_shares_the_pacman_list(self, modules, monkeypatch):
        calls = _shell(monkeypatch, modules, {'LC_ALL=C pacman -Qi': PACMAN_QI})

        assert modules.managers.Pacman.is_installed_target({}, 'bash') is True
        assert modules.managers.Yay.is_installed_target({}, 'docker') is True
        assert calls == ['LC_ALL=C pacman -Qi']


class TestApt:
    OUTPUT = (
        'htop\thtop\tinstall ok installed\n'
        'libc6\tlibc6:amd64\tinstall ok installed\n'
        'old\told\tdeinstall ok config-files\n'
    )

    def test_parse_keeps_installed_packages_with_both_names(self, modules):
        names = modules.managers.Apt.parse_dpkg_query(self.OUTPUT)

        assert names == {'htop', 'libc6', 'libc6:amd64'}

    def test_detection_uses_one_query(self, modules, monkeypatch):
        calls = _shell(monkeypatch, modules, {'dpkg-query -W -f=': self.OUTPUT})
        Apt = modules.managers.Apt

        assert [Apt.is_installed_target({}, name) for name in ('htop', 'old', 'libc6:amd64')] == [True, False, True]
        assert len(calls) == 1


class TestRpm:
    def test_detection_uses_one_query(self, modules, monkeypatch):
        calls = _shell(monkeypatch, modules, {"rpm -qa --qf": 'git\ntmux\n'})
        Dnf = modules.managers.Dnf

        assert [Dnf.is_installed_target({}, name) for name in ('git', 'tmux', 'steam')] == [True, True, False]
        assert calls == ["rpm -qa --qf '%{NAME}\\n'"]


class TestBrew:
    OUTPUT = json.dumps({
        'formulae': [
            {'name': 'python@3.13', 'full_name': 'python@3.13', 'aliases': ['python3'], 'oldnames': []},
            {'name': 'opencode', 'full_name': 'anomalyco/tap/opencode', 'aliases': [], 'oldnames': ['oc']},
        ],
        'casks': [{'token': 'joplin', 'full_token': 'joplin', 'old_tokens': ['joplin-app']}],
    })

    def test_parse_and_match_formulae_and_casks(self, modules):
        Brew = modules.managers.Brew
        packages = Brew.parse_info_json(self.OUTPUT)

        assert Brew.installed_in(packages, {}, 'python3') is True
        assert Brew.installed_in(packages, {}, 'anomalyco/tap/opencode') is True
        assert Brew.installed_in(packages, {}, 'oc') is True
        assert Brew.installed_in(packages, {}, '--cask joplin') is True
        assert Brew.installed_in(packages, {}, '--cask joplin-app') is True
        assert Brew.installed_in(packages, {}, 'joplin') is False
        assert Brew.installed_in(packages, {}, '--cask sublime-text') is False

    def test_invalid_output_is_an_error(self, modules):
        with pytest.raises(ValueError):
            modules.managers.Brew.parse_info_json('Error: not json')


class TestChoco:
    def test_parse_and_match_case_insensitively(self, modules):
        Choco = modules.managers.Choco
        packages = Choco.parse_limit_output('Git|2.47.1\nnodejs|22.0.0\nChocolatey v2.3.0\n')

        assert packages == {'git', 'nodejs'}
        assert Choco.installed_in(packages, {}, 'GIT') is True
        assert Choco.installed_in(packages, {}, 'firefox') is False


class TestScoop:
    OUTPUT = json.dumps({'buckets': [], 'apps': [
        {'Name': 'sublime-text', 'Source': 'extras', 'Version': '4'},
        {'Name': 'git', 'Source': 'main', 'Version': '2.47'},
    ]})

    def test_parse_and_match_with_optional_bucket(self, modules):
        Scoop = modules.managers.Scoop
        packages = Scoop.parse_export(self.OUTPUT)

        assert Scoop.installed_in(packages, {}, 'extras/sublime-text') is True
        assert Scoop.installed_in(packages, {}, 'sublime-text') is True
        assert Scoop.installed_in(packages, {}, 'main/sublime-text') is False
        assert Scoop.installed_in(packages, {}, 'Git') is True

    def test_text_output_of_old_scoop_is_an_error(self, modules):
        with pytest.raises(ValueError):
            modules.managers.Scoop.parse_export('git (v:2.47) [main]')


class TestSnap:
    def test_parse_skips_header_and_handles_empty_output(self, modules):
        Snap = modules.managers.Snap
        output = 'Name    Version  Rev   Tracking       Publisher  Notes\ncore22  2024     1380  latest/stable  canonical  base\nhtop    3.3      4000  latest/stable  maxiberta  -\n'

        assert Snap.parse_list(output) == {'core22', 'htop'}
        assert Snap.parse_list('') == set()


class TestFlatpak:
    def test_user_and_system_installations_are_listed_separately_once(self, modules, monkeypatch):
        calls = _shell(monkeypatch, modules, {
            'flatpak list --app --user': 'Application\norg.user.App\n',
            'flatpak list --app --system': 'Application\norg.system.App\n',
        })
        Flatpak = modules.managers.Flatpak

        assert Flatpak.is_installed_target({'user': True}, 'org.user.App') is True
        assert Flatpak.is_installed_target({}, 'org.system.App') is True
        assert Flatpak.is_installed_target({}, 'org.user.App') is False
        assert Flatpak.is_installed_target({'user': True}, 'org.other.App') is False
        assert len(calls) == 2


class TestNpm:
    def test_scoped_package_from_one_list(self, modules, monkeypatch):
        calls = _shell(monkeypatch, modules, {'npm ls -g': json.dumps({'dependencies': {'@fission-ai/openspec': {}, 'eslint': {}}})})
        Npm = modules.managers.Npm

        assert Npm.is_installed_target({}, '@fission-ai/openspec') is True
        assert Npm.is_installed_target({}, 'eslint@9') is True
        assert Npm.is_installed_target({}, 'prettier') is False
        assert len(calls) == 1


class TestPip:
    def test_names_are_normalized(self, modules):
        Pip = modules.managers.Pip
        packages = Pip.parse_list_json(json.dumps([{'name': 'PyYAML'}, {'name': 'typing_extensions'}]))

        assert Pip.installed_in(packages, {}, 'pyyaml') is True
        assert Pip.installed_in(packages, {}, 'typing-extensions>=4') is True
        assert Pip.installed_in(packages, {}, 'rich') is False

    def test_each_virtual_environment_is_listed_once(self, modules, monkeypatch, fake_platform):
        fake_platform('Linux')
        calls = _shell(monkeypatch, modules, {
            str(Path('/venvs/a', 'bin', 'activate')): json.dumps([{'name': 'rich'}]),
            str(Path('/venvs/b', 'bin', 'activate')): json.dumps([{'name': 'httpx'}]),
        })
        Pip = modules.managers.Pip

        assert Pip.is_installed_target({'candidate': 'rich', 'venv': '/venvs/a'}, 'rich') is True
        assert Pip.is_installed_target({'candidate': 'httpx', 'venv': '/venvs/a'}, 'httpx') is False
        assert Pip.is_installed_target({'candidate': 'httpx', 'venv': '/venvs/b'}, 'httpx') is True
        assert Pip.is_installed_target({'candidate': 'rich', 'venv': '/venvs/b'}, 'rich') is False
        assert len(calls) == 2


class TestPipx:
    def test_short_list_is_matched_by_name(self, modules, monkeypatch):
        calls = _shell(monkeypatch, modules, {'pipx list --short': 'httpie 3.2.4\ngitnest 0.9.0\n'})
        Pipx = modules.managers.Pipx

        assert Pipx.is_installed_target({'candidate': 'httpie'}, 'httpie') is True
        assert Pipx.is_installed_target({'candidate': 'gitnest'}, 'gitnest') is True
        assert Pipx.is_installed_target({'candidate': 'poetry'}, 'poetry') is False
        assert calls == ['pipx list --short']


INVENTORY_TEXT = '''### APLET INVENTORY ###
apps:
  bash: {managers: {pacman: {}}}
  docker: {managers: {pacman: {candidate: docker docker-compose}}}
  steam: {managers: {pacman: {}, flatpak: {candidate: com.valvesoftware.Steam}}}
  sh: {managers: {pacman: {}, yay: {}}}
  httpie: {managers: {pipx: {}}}
  gitnest: {managers: {pipx: {}}}
'''


class TestPrefetch:
    def _inventory(self, modules, monkeypatch):
        modules.inventory_path.write_text(INVENTORY_TEXT)
        api = modules.inventory.AppInventory().load(modules.inventory_path)
        monkeypatch.setattr(modules.managers.ut.Platform, 'detect_package_managers', lambda announce=True: ['pacman', 'yay', 'pipx'])
        monkeypatch.setattr(api, '_is_installed_via_path', lambda app: False)
        return api

    def test_each_manager_and_scope_is_read_once(self, modules, monkeypatch):
        api = self._inventory(modules, monkeypatch)
        calls = _shell(monkeypatch, modules, {'LC_ALL=C pacman -Qi': PACMAN_QI, 'pipx list --short': 'httpie 3.2.4\n'})

        api.prefetch_install_state(api.apps)
        prefetched = sorted(calls)
        states = {app.name: api.is_app_installed(app) for app in api.apps}

        assert prefetched == ['LC_ALL=C pacman -Qi', 'pipx list --short']
        assert sorted(calls) == prefetched
        assert states == {'bash': True, 'docker': False, 'steam': False, 'sh': True, 'httpie': True, 'gitnest': False}

    def test_recorded_apps_and_unavailable_managers_are_skipped(self, modules, monkeypatch):
        modules.state.StateStore().set_installed('httpie', True)
        modules.state.StateStore().set_installed('gitnest', False)
        api = self._inventory(modules, monkeypatch)
        calls = _shell(monkeypatch, modules, {'LC_ALL=C pacman -Qi': PACMAN_QI})

        api.prefetch_install_state(api.apps)

        assert calls == ['LC_ALL=C pacman -Qi']

    def test_workers_see_the_callers_context(self, modules, monkeypatch):
        api = self._inventory(modules, monkeypatch)
        seen = []
        monkeypatch.setattr(
            modules.managers.Pacman, 'prefetch_installed',
            classmethod(lambda cls, entries: seen.append(modules.managers.session.current())),
        )
        marker = object()
        token = modules.managers.session._CURRENT.set(marker)
        try:
            api.prefetch_install_state([api.get_app('bash')])
        finally:
            modules.managers.session._CURRENT.reset(token)

        assert seen == [marker]

    def test_one_job_per_manager_and_scope_receives_all_its_entries(self, modules, monkeypatch):
        api = self._inventory(modules, monkeypatch)
        received = []
        monkeypatch.setattr(
            modules.managers.Pacman, 'prefetch_installed',
            classmethod(lambda cls, entries: received.append(sorted(candidate for _, candidate in entries))),
        )
        monkeypatch.setattr(modules.managers.Pipx, 'prefetch_installed', classmethod(lambda cls, entries: None))
        monkeypatch.setattr(modules.managers.Yay, 'prefetch_installed', classmethod(lambda cls, entries: None))

        api.prefetch_install_state(api.apps)

        assert received == [['bash', 'docker docker-compose', 'sh', 'steam']]

    def test_custom_installer_run_forgets_the_lists(self, modules, monkeypatch):
        api = self._inventory(modules, monkeypatch)
        calls = _shell(monkeypatch, modules, {'LC_ALL=C pacman -Qi': PACMAN_QI})
        app = api.get_app('bash')
        app.installers['linux'] = SimpleNamespace(run=lambda **kwargs: 0)

        api.is_app_installed(app)
        api._run_installer(app, 'linux')
        modules.managers.Pacman.is_installed_target({}, 'bash')

        assert calls == ['LC_ALL=C pacman -Qi', 'LC_ALL=C pacman -Qi']

    def test_failed_manager_operation_forgets_the_lists(self, modules, monkeypatch):
        api = self._inventory(modules, monkeypatch)
        calls = _shell(monkeypatch, modules, {'LC_ALL=C pacman -Qi': PACMAN_QI})
        modules.managers.Pacman.is_installed_target({}, 'bash')

        def fail():
            raise RuntimeError('boom')

        api._run_manager_operation('install', api.get_app('bash'), 'pacman', fail)
        modules.managers.Pacman.is_installed_target({}, 'bash')

        assert calls == ['LC_ALL=C pacman -Qi', 'LC_ALL=C pacman -Qi']


class TestListingCommand:
    def test_trace_shows_one_list_query_per_manager(self, modules, monkeypatch, caplog, capsys):
        modules.inventory_path.write_text(INVENTORY_TEXT)
        modules.main.INVENTORY = modules.inventory.AppInventory().load(modules.inventory_path)
        monkeypatch.setattr(modules.managers.ut.Platform, 'detect_package_managers', lambda announce=True: ['pacman', 'yay', 'pipx'])
        monkeypatch.setattr(modules.inventory.AppInventory, '_is_installed_via_path', lambda self, app: False)
        calls = _shell(monkeypatch, modules, {'LC_ALL=C pacman -Qi': PACMAN_QI, 'pipx list --short': 'httpie 3.2.4\n'})

        assert modules.main.main(['-vv', 'inv', 'list', '--all']) == 0

        traced = [record.getMessage() for record in caplog.records if record.getMessage().startswith('cmd: ')]
        assert traced.count('cmd: LC_ALL=C pacman -Qi') == 1
        assert not [message for message in traced if message.startswith('cmd: pacman -Q ')]
        assert sorted(calls) == ['LC_ALL=C pacman -Qi', 'pipx list --short']
        out = capsys.readouterr().out
        assert 'bash' in out and 'httpie' in out


class TestManagerAvailability:
    def _count_scans(self, modules, monkeypatch, present=('pacman',)):
        scans = []

        def which(cmd):
            scans.append(cmd)
            return f'/usr/bin/{cmd}' if cmd in present else None

        monkeypatch.setattr(modules.utils.shutil, 'which', which)
        modules.utils.Platform.forget_package_managers()
        return scans

    def test_repeated_calls_scan_once(self, modules, monkeypatch):
        scans = self._count_scans(modules, monkeypatch)
        Platform = modules.utils.Platform

        results = [Platform.detect_package_managers(announce=False) for _ in range(50)]

        assert results == [['pacman']] * 50
        assert len(scans) == len(Platform.PACKAGE_MANAGERS)
        assert all(modules.managers.Pacman.available_on_host() for _ in range(20))
        assert len(scans) == len(Platform.PACKAGE_MANAGERS)

    def test_changed_path_or_forget_scans_again(self, modules, monkeypatch):
        scans = self._count_scans(modules, monkeypatch)
        Platform = modules.utils.Platform
        Platform.detect_package_managers(announce=False)

        monkeypatch.setenv('PATH', '/opt/tools' + modules.utils.os.pathsep + modules.utils.os.environ.get('PATH', ''))
        Platform.detect_package_managers(announce=False)
        Platform.forget_package_managers()
        Platform.detect_package_managers(announce=False)

        assert len(scans) == 3 * len(Platform.PACKAGE_MANAGERS)

    def test_install_run_makes_the_next_check_scan_again(self, modules, monkeypatch):
        modules.inventory_path.write_text(INVENTORY_TEXT)
        api = modules.inventory.AppInventory().load(modules.inventory_path)
        present = {'pacman'}
        scans = self._count_scans(modules, monkeypatch, present=present)
        assert modules.managers.Flatpak.available_on_host() is False

        def install_flatpak():
            present.add('flatpak')

        api._run_manager_operation('install', api.get_app('steam'), 'pacman', install_flatpak)

        assert modules.managers.Flatpak.available_on_host() is True
        assert len(scans) == 2 * len(modules.utils.Platform.PACKAGE_MANAGERS)


class TestDetectionCache:
    def test_winget_has_no_list_and_asks_per_package(self, modules, monkeypatch):
        Winget = modules.managers.Winget
        monkeypatch.setattr(Winget, '_query_installed_target', classmethod(lambda cls, target_mgr, candidate: candidate == 'Git.Git'))

        assert Winget.is_installed_target({'candidate': 'Git.Git'}, 'Git.Git') is True
        assert Winget.is_installed_target({'candidate': 'Mozilla.Firefox'}, 'Mozilla.Firefox') is False

    def test_answers_are_stored_and_cleared_with_the_lists(self, modules):
        managers = modules.managers
        managers.DetectionCache.store_answers(managers.Winget, {'Git.Git': True, 'Mozilla.Firefox': False})

        assert managers.DetectionCache.answer(managers.Winget, 'Git.Git') == (True, True)
        assert managers.DetectionCache.answer(managers.Winget, 'Mozilla.Firefox') == (True, False)
        assert managers.DetectionCache.answer(managers.Winget, 'OBSProject.OBSStudio') == (False, None)
        assert managers.DetectionCache.answer(managers.Choco, 'Git.Git') == (False, None)

        managers.DetectionCache.clear()

        assert managers.DetectionCache.answer(managers.Winget, 'Git.Git') == (False, None)

    def test_clear_reads_the_list_again_and_forgets_gitnest_records(self, modules, monkeypatch):
        calls = _shell(monkeypatch, modules, {'rpm -qa': 'git\n'})
        managers = modules.managers
        managers.Gitnest._records = {('github', 'o', 'r'): [{}]}

        managers.Dnf.is_installed_target({}, 'git')
        managers.DetectionCache.clear()
        managers.Dnf.is_installed_target({}, 'git')

        assert len(calls) == 2
        assert managers.Gitnest._records is None
