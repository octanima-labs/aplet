import subprocess

import pytest
import yaml

from tests.conftest import completed


pytestmark = pytest.mark.host('Windows')


NON_INTERACTIVE = '--silent --disable-interactivity --accept-package-agreements --accept-source-agreements'
NO_APPLICATIONS_FOUND = 0x8A150014
UPDATE_NOT_APPLICABLE = 0x8A15002B
PACKAGE_ALREADY_INSTALLED = 0x8A150061
REBOOT_REQUIRED_TO_FINISH = 0x8A150109
ERROR_CANCELLED = 0x800704C7
INSTALL_FAILED = 0x8A150008


def signed(code: int) -> int:
    """Return ``code`` as the negative 32-bit value some hosts report."""
    return code - (1 << 32)


@pytest.fixture
def shell(modules, monkeypatch):
    """Record winget commands (without the PowerShell exit suffix) and answer with queued exit codes."""
    state = {'commands': [], 'codes': []}

    def fake_run(cmd, **kwargs):
        assert cmd.endswith('; exit $LASTEXITCODE')
        state['commands'].append(cmd.removesuffix('; exit $LASTEXITCODE'))
        code = state['codes'].pop(0) if state['codes'] else 0
        return completed(stdout='winget output', returncode=code)

    def fake_run_args(args, **kwargs):
        # Read-only queries run winget.exe directly, without the PowerShell wrapper.
        state['commands'].append(' '.join(args))
        code = state['codes'].pop(0) if state['codes'] else 0
        return completed(stdout='winget output', returncode=code)

    monkeypatch.setattr(modules.managers.ut.Shell, 'run', fake_run)
    monkeypatch.setattr(modules.managers.ut.Shell, 'run_args', fake_run_args)
    return state


def parse(modules, entry, name='tool'):
    return modules.inventory.AppInventory().parse_app_item(name, {'managers': {'winget': entry}})


class TestEntries:
    def test_full_entry_loads(self, modules):
        entry = {'candidate': 'Git.Git', 'source': 'msstore', 'scope': 'user'}

        assert parse(modules, entry).managers['winget'] == entry

    def test_versions_map_names_to_winget_versions(self, modules):
        app = modules.inventory.AppInventory().parse_app_item('tool', {
            'versions': ['20'],
            'managers': {'winget': {'candidate': 'OpenJS.NodeJS', 'versions': {'20': '20.18.0'}}},
        })

        assert app.managers['winget'] == {'candidate': 'OpenJS.NodeJS'}
        assert modules.inventory.AppInventory().version_value_for(app, 'winget', '20') == '20.18.0'

    def test_legacy_version_key_points_to_versions(self, modules):
        with pytest.raises(ValueError) as exc:
            parse(modules, {'candidate': 'Git.Git', 'version': '2.47.1'})

        assert "'tool'" in str(exc.value)
        assert "'version' is no longer supported" in str(exc.value)
        assert "'versions'" in str(exc.value)
        assert "'default_version'" in str(exc.value)

    @pytest.mark.parametrize('entry, field', [
        (None, 'candidate'),
        ({'scope': 'user'}, 'candidate'),
        ({'candidate': '  '}, 'candidate'),
        ({'candidate': 'Git.Git', 'scope': 'global'}, 'scope'),
        ({'candidate': 'Git.Git', 'source': 1}, 'source'),
        ({'candidate': 'Git.Git', 'id': 'Git.Git'}, 'id'),
    ])
    def test_invalid_entries_name_the_app_and_field(self, modules, entry, field):
        with pytest.raises((ValueError, TypeError)) as exc:
            parse(modules, entry)

        assert "'tool'" in str(exc.value)
        assert field in str(exc.value)


class TestInstall:
    def test_install_uses_exact_id_from_the_entry(self, modules, shell):
        modules.managers.Winget.install_target({'candidate': 'Git.Git'}, 'git')

        assert shell['commands'] == [f"winget install --id 'Git.Git' --exact --source 'winget' {NON_INTERACTIVE}"]

    def test_install_with_source_scope_version_and_force(self, modules, shell):
        entry = {'candidate': 'Demo.App', 'source': 'msstore', 'scope': 'user'}

        modules.managers.Winget.install_target(entry, 'demo', force=True, version='1.2.3')

        assert shell['commands'] == [
            f"winget install --id 'Demo.App' --exact --source 'msstore' {NON_INTERACTIVE} --scope user --version '1.2.3' --force"
        ]

    def test_prepare_runs_nothing(self, modules, shell):
        modules.managers.Winget.prepare({'candidate': 'Git.Git'})

        assert shell['commands'] == []

    @pytest.mark.parametrize('code', [
        PACKAGE_ALREADY_INSTALLED,
        UPDATE_NOT_APPLICABLE,
        signed(PACKAGE_ALREADY_INSTALLED),
    ])
    def test_already_installed_counts_as_installed(self, modules, shell, code):
        shell['codes'] = [code]

        modules.managers.Winget.install_target({'candidate': 'Git.Git'}, 'git')

    def test_restart_required_warns(self, modules, shell, caplog):
        shell['codes'] = [REBOOT_REQUIRED_TO_FINISH]

        modules.managers.Winget.install_target({'candidate': 'Git.Git'}, 'git')

        assert "Windows must restart to finish installing 'Git.Git'" in caplog.text

    def test_refused_elevation_explains_what_to_do(self, modules, shell):
        shell['codes'] = [signed(ERROR_CANCELLED)]

        with pytest.raises(subprocess.CalledProcessError) as exc:
            modules.managers.Winget.install_target({'candidate': 'Git.Git'}, 'git')

        message = str(exc.value)
        assert '0x800704C7' in message
        assert 'administrator rights' in message
        assert 'scope: user' in message
        assert exc.value.output == 'winget output'

    def test_other_failures_raise_with_hex_code(self, modules, shell):
        shell['codes'] = [INSTALL_FAILED]

        with pytest.raises(subprocess.CalledProcessError) as exc:
            modules.managers.Winget.install_target({'candidate': 'Git.Git'}, 'git')

        assert '0x8A150008' in str(exc.value)

    def test_action_installs_each_id(self, modules, shell):
        script = modules.runners.Script.from_data(
            'win',
            [{'winget': ['Git.Git', 'Microsoft.PowerShell']}],
            allowed_manager_actions=modules.managers.IMPLEMENTED,
        )

        status = script.run(app_name='demo', manager_map=modules.managers.MANAGERS)

        assert status == modules.runners.SCRIPT_OK
        assert shell['commands'] == [
            f"winget install --id 'Git.Git' --exact --source 'winget' {NON_INTERACTIVE}",
            f"winget install --id 'Microsoft.PowerShell' --exact --source 'winget' {NON_INTERACTIVE}",
        ]


class TestUninstallAndState:
    def test_uninstall_uses_exact_id_from_the_entry(self, modules, shell):
        modules.managers.Winget.uninstall_target({'candidate': 'Mozilla.Firefox'}, 'firefox')
        modules.managers.Winget.cleanup({'candidate': 'Mozilla.Firefox'}, remove_repo=True)

        assert shell['commands'] == [
            "winget uninstall --id 'Mozilla.Firefox' --exact --silent --disable-interactivity --accept-source-agreements"
        ]

    def test_uninstall_failure_raises(self, modules, shell):
        shell['codes'] = [NO_APPLICATIONS_FOUND]

        with pytest.raises(subprocess.CalledProcessError):
            modules.managers.Winget.uninstall('Mozilla.Firefox')

    @pytest.mark.parametrize('code, expected', [
        (0, True),
        (NO_APPLICATIONS_FOUND, False),
        (signed(NO_APPLICATIONS_FOUND), False),
        (INSTALL_FAILED, None),
    ])
    def test_installed_state(self, modules, shell, code, expected):
        shell['codes'] = [code]

        assert modules.managers.Winget.is_installed_target({'candidate': 'Git.Git'}, 'git') is expected
        assert shell['commands'] == [
            'winget list --id Git.Git --exact --disable-interactivity --accept-source-agreements'
        ]


IDS = ['Git.Git', 'Mozilla.Firefox', 'OBSProject.OBSStudio']


@pytest.fixture
def module_query(modules, monkeypatch):
    """Answer the module query and winget.exe queries; record every program run."""
    state = {'calls': [], 'module': completed(stdout='["Git.Git","Mozilla.Firefox"]\r\n'), 'installed': {'Git.Git'}}

    def fake_run_args(args, **kwargs):
        state['calls'].append(list(args))
        if args[0] in ('pwsh', 'powershell.exe'):
            return state['module']
        assert args[:3] == ['winget', 'list', '--id']
        return completed(returncode=0 if args[3] in state['installed'] else NO_APPLICATIONS_FOUND)

    monkeypatch.setattr(modules.managers.ut.Shell, 'run_args', fake_run_args)
    monkeypatch.setattr(modules.managers.shutil, 'which', lambda name: None)
    return state


def entries(*ids):
    return [({'candidate': package_id}, package_id) for package_id in ids]


class TestListingPrefetch:
    def test_one_module_query_answers_every_id(self, modules, module_query):
        Winget = modules.managers.Winget

        Winget.prefetch_installed(entries(*IDS))
        answers = [Winget.is_installed_target({'candidate': package_id}, package_id) for package_id in IDS]

        assert answers == [True, True, False]
        assert len(module_query['calls']) == 1
        executable, *options, script = module_query['calls'][0]
        assert (executable, options) == ('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command'])
        assert "Import-Module Microsoft.WinGet.Client -ErrorAction Stop" in script
        assert "@('Git.Git','Mozilla.Firefox','OBSProject.OBSStudio')" in script
        assert 'Get-WinGetPackage -Id $id -MatchOption Equals' in script and 'Where-Object Id -ceq $id' in script

    def test_pwsh_is_preferred(self, modules, module_query, monkeypatch):
        monkeypatch.setattr(modules.managers.shutil, 'which', lambda name: 'C:/pwsh/pwsh.exe' if name == 'pwsh' else None)

        modules.managers.Winget.prefetch_installed(entries(*IDS))

        assert module_query['calls'][0][0] == 'pwsh'

    def test_ids_are_quoted_for_powershell(self, modules):
        args = modules.managers.Winget.module_query_args(["O'Brien.Tool", 'A.B'])

        assert "@('O''Brien.Tool','A.B')" in args[-1]

    @pytest.mark.parametrize('reply', [
        completed(returncode=1, stderr='Import-Module : no se encontró el módulo'),
        completed(stdout='not json'),
        completed(stdout='{"Id": "Git.Git"}'),
        completed(stdout=''),
    ])
    def test_module_failure_falls_back_to_each_id(self, modules, module_query, reply):
        module_query['module'] = reply
        Winget = modules.managers.Winget

        Winget.prefetch_installed(entries(*IDS))
        answers = [Winget.is_installed_target({'candidate': package_id}, package_id) for package_id in IDS]

        assert answers == [True, False, False]
        assert [call[0] for call in module_query['calls']] == ['powershell.exe', 'winget', 'winget', 'winget']

    def test_fewer_ids_ask_winget_directly(self, modules, module_query):
        Winget = modules.managers.Winget

        Winget.prefetch_installed(entries('Git.Git', 'Mozilla.Firefox'))

        assert [call[:4] for call in module_query['calls']] == [
            ['winget', 'list', '--id', 'Git.Git'],
            ['winget', 'list', '--id', 'Mozilla.Firefox'],
        ]
        assert Winget.is_installed_target({'candidate': 'Git.Git'}, 'git') is True
        assert len(module_query['calls']) == 2

    def test_answered_ids_are_not_asked_again(self, modules, module_query):
        Winget = modules.managers.Winget
        Winget.prefetch_installed(entries(*IDS))

        Winget.prefetch_installed(entries(*IDS, 'Mozilla.Firefox'))

        assert len(module_query['calls']) == 1

    def test_listing_runs_one_module_query(self, modules, module_query, monkeypatch, caplog, capsys):
        modules.inventory_path.write_text(
            'apps:\n'
            '  git: {managers: {winget: {candidate: Git.Git}}}\n'
            '  firefox: {managers: {winget: {candidate: Mozilla.Firefox}}}\n'
            '  obs: {managers: {winget: {candidate: OBSProject.OBSStudio}}}\n'
        )
        modules.main.INVENTORY = modules.inventory.AppInventory().load(modules.inventory_path)
        monkeypatch.setattr(modules.managers.ut.Platform, 'detect_package_managers', lambda announce=True: ['winget'])
        monkeypatch.setattr(modules.inventory.AppInventory, '_is_installed_via_path', lambda self, app: False)

        assert modules.main.main(['-vv', 'inv', 'list', '--all']) == 0

        traced = [record.getMessage() for record in caplog.records if record.getMessage().startswith('cmd: ')]
        assert len(traced) == 1 and 'Get-WinGetPackage' in traced[0] and 'OBSProject.OBSStudio' in traced[0]
        assert [call[0] for call in module_query['calls']] == ['powershell.exe']
        rows = capsys.readouterr().out.splitlines()
        assert [row.split('\t')[:2] for row in rows] == [['●', 'firefox'], ['●', 'git'], ['○', 'obs']]

    @pytest.mark.parametrize('output, expected', [
        ('[]', [False, False]),
        ('"Git.Git"', [True, False]),
        ('\ufeff["Git.Git","Mozilla.Firefox"]', [True, True]),
        ('WARNING: something\r\n["mozilla.firefox"]\r\n', [False, False]),
    ])
    def test_parse_module_output(self, modules, output, expected):
        result = modules.managers.Winget.parse_module_output(output, ['Git.Git', 'Mozilla.Firefox'])

        assert list(result.values()) == expected

    @pytest.mark.parametrize('output, expected', [
        ('[{"Id":"Git.Git","Version":"2.47.1"},{"Id":"Mozilla.Firefox","Version":""}]', {'Git.Git': '2.47.1', 'Mozilla.Firefox': None}),
        ('{"Id":"Git.Git","Version":"2.47.1"}', {'Git.Git': '2.47.1'}),
        ('["Git.Git"]', {'Git.Git': None}),
        ('[]', {}),
    ])
    def test_parse_module_versions(self, modules, output, expected):
        assert modules.managers.Winget.parse_module_versions(output, ['Git.Git', 'Mozilla.Firefox']) == expected

    def test_module_query_versions_are_reused(self, modules, module_query):
        module_query['module'] = completed(stdout='[{"Id":"Git.Git","Version":"2.47.1"}]\r\n')
        Winget = modules.managers.Winget

        Winget.prefetch_installed(entries(*IDS))

        assert Winget.installed_versions({'candidate': 'Git.Git'}, 'git') == [
            modules.versions.InstalledVersion('winget', 'Git.Git', '2.47.1'),
        ]
        assert Winget.installed_versions({'candidate': 'Mozilla.Firefox'}, 'firefox') == []
        assert len(module_query['calls']) == 1


class TestListVersion:
    TABLE = (
        'Name    Id       Version  Available Source\n'
        '-------------------------------------------\n'
        'Git     Git.Git  2.47.1   2.48.0    winget\n'
    )

    def test_version_follows_the_id(self, modules):
        assert modules.managers.Winget.parse_list_version(self.TABLE, 'git.git') == '2.47.1'

    def test_truncated_id_has_no_version(self, modules):
        assert modules.managers.Winget.parse_list_version('Git  Git.G…  2.47.1\n', 'Git.Git') is None

    def test_installed_versions_read_the_list_once(self, modules, monkeypatch):
        calls = []

        def fake_run_args(args, **kwargs):
            calls.append(list(args))
            return completed(stdout=self.TABLE)

        monkeypatch.setattr(modules.managers.ut.Shell, 'run_args', fake_run_args)

        assert modules.managers.Winget.installed_versions({'candidate': 'Git.Git'}, 'git') == [
            modules.versions.InstalledVersion('winget', 'Git.Git', '2.47.1'),
        ]
        assert len(calls) == 1


class TestUpdateAndUpgrade:
    def test_update_refreshes_sources(self, modules, shell):
        modules.managers.Winget.update()

        assert shell['commands'] == ['winget source update --disable-interactivity']

    def test_upgrade_targets_one_by_one(self, modules, shell):
        shell['codes'] = [0, UPDATE_NOT_APPLICABLE]

        modules.managers.Winget.upgrade('Git.Git', 'Mozilla.Firefox')

        assert shell['commands'] == [
            f"winget upgrade --id 'Git.Git' --exact {NON_INTERACTIVE}",
            f"winget upgrade --id 'Mozilla.Firefox' --exact {NON_INTERACTIVE}",
        ]

    def test_upgrade_everything(self, modules, shell):
        modules.managers.Winget.upgrade()

        assert shell['commands'] == [f'winget upgrade --all {NON_INTERACTIVE}']


class TestOrder:
    def test_detection_and_default_preference_rank_winget_after_choco_and_scoop(self, modules):
        for order in (list(modules.utils.Platform.PACKAGE_MANAGERS), modules.utils.Config.DEFAULT_PREFERENCE):
            assert order.index('choco') < order.index('scoop') < order.index('winget')

    @pytest.mark.parametrize('found, expected', [
        ({'choco', 'winget'}, 'choco'),
        ({'scoop', 'winget'}, 'scoop'),
        ({'winget'}, 'winget'),
    ])
    def test_default_manager(self, modules, monkeypatch, found, expected):
        monkeypatch.setattr(modules.utils.shutil, 'which', lambda cmd: f'C:\\bin\\{cmd}.exe' if cmd in found else None)

        detected = modules.utils.Platform.detect_package_managers()

        assert modules.managers._select_installed_manager(detected, None) == expected

    @pytest.mark.parametrize('found, preference, expected', [
        (['choco', 'winget'], None, 'choco'),
        (['winget'], None, 'winget'),
        (['choco', 'winget'], ['winget', 'choco'], 'winget'),
    ])
    def test_app_method_order(self, modules, monkeypatch, found, preference, expected):
        app = parse(modules, {'candidate': 'SublimeHQ.SublimeText.4'}, name='sublime-text')
        app.add_manager('choco', candidate='sublimetext4')
        monkeypatch.setattr(modules.managers.ut.Platform, 'detect_package_managers', lambda announce=True: found)
        monkeypatch.setattr(modules.managers.ut.Platform, 'host_install_tokens', lambda: {'win'})
        if preference is not None:
            monkeypatch.setitem(modules.managers.ut.Config.data, 'PREFERENCE', preference)
        else:
            monkeypatch.setitem(modules.managers.ut.Config.data, 'PREFERENCE', list(modules.utils.Config.DEFAULT_PREFERENCE))

        assert modules.inventory.AppInventory()._ordered_available_methods(app)[0] == expected


class TestBundledInventory:
    EXPECTED = {
        'git': 'Git.Git',
        'flameshot': 'Flameshot.Flameshot',
        'sublime-text': 'SublimeHQ.SublimeText.4',
        'joplin': 'Joplin.Joplin',
        'vscode': 'Microsoft.VisualStudioCode',
        'keepassxc': 'KeePassXCTeam.KeePassXC',
        'firefox': 'Mozilla.Firefox',
        'obs': 'OBSProject.OBSStudio',
    }

    def test_winget_client_installs_the_module_on_windows_only(self, modules, monkeypatch):
        api = modules.inventory.AppInventory().load(modules.repo_root.joinpath('aplet', 'resources', 'inventory.yml'))
        app = api.get_app('winget-client')
        monkeypatch.setattr(modules.managers.ut.Platform, 'detect_package_managers', lambda announce=True: ['winget'])

        assert (list(app.installers), list(app.uninstallers), list(app.probes)) == (['win'], ['win'], ['win'])
        raw = yaml.safe_load(modules.repo_root.joinpath('aplet', 'resources', 'inventory.yml').read_text())['apps']['winget-client']
        installer = raw['installers']['win'][0]['cmd']
        assert 'Install-Module -Name Microsoft.WinGet.Client' in installer
        assert '-Scope CurrentUser' in installer and '-Force' in installer
        assert 'Uninstall-Module -Name Microsoft.WinGet.Client' in raw['uninstallers']['win'][0]['cmd']

        monkeypatch.setattr(modules.managers.ut.Platform, 'host_install_tokens', lambda: {'win'})
        assert api._ordered_available_methods(app) == ['win']
        assert api._probe_available(app, 'win') is True
        assert api._available_uninstall_method_names(app) == {'win'}

        monkeypatch.setattr(modules.managers.ut.Platform, 'host_install_tokens', lambda: {'linux', 'arch'})
        assert api._ordered_available_methods(app) == []
        assert api._probe_available(app, 'win') is False

    def test_bundled_apps_declare_winget_ids(self, modules):
        api = modules.inventory.AppInventory().load(modules.repo_root.joinpath('aplet', 'resources', 'inventory.yml'))

        for name, package_id in self.EXPECTED.items():
            assert api.get_app(name).managers['winget'] == {'candidate': package_id}
        git = api.get_app('git')
        assert {'winget', 'choco'} <= set(git.managers)
        assert 'win' not in git.installers
