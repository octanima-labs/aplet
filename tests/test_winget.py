import subprocess

import pytest

from tests.conftest import completed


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

    monkeypatch.setattr(modules.managers.ut.Shell, 'run', fake_run)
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

        assert shell['commands'] == [f'winget install --id Git.Git --exact --source winget {NON_INTERACTIVE}']

    def test_install_with_source_scope_version_and_force(self, modules, shell):
        entry = {'candidate': 'Demo.App', 'source': 'msstore', 'scope': 'user'}

        modules.managers.Winget.install_target(entry, 'demo', force=True, version='1.2.3')

        assert shell['commands'] == [
            f'winget install --id Demo.App --exact --source msstore {NON_INTERACTIVE} --scope user --version 1.2.3 --force'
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
            f'winget install --id Git.Git --exact --source winget {NON_INTERACTIVE}',
            f'winget install --id Microsoft.PowerShell --exact --source winget {NON_INTERACTIVE}',
        ]


class TestUninstallAndState:
    def test_uninstall_uses_exact_id_from_the_entry(self, modules, shell):
        modules.managers.Winget.uninstall_target({'candidate': 'Mozilla.Firefox'}, 'firefox')
        modules.managers.Winget.cleanup({'candidate': 'Mozilla.Firefox'}, remove_repo=True)

        assert shell['commands'] == [
            'winget uninstall --id Mozilla.Firefox --exact --silent --disable-interactivity --accept-source-agreements'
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


class TestUpdateAndUpgrade:
    def test_update_refreshes_sources(self, modules, shell):
        modules.managers.Winget.update()

        assert shell['commands'] == ['winget source update --disable-interactivity']

    def test_upgrade_targets_one_by_one(self, modules, shell):
        shell['codes'] = [0, UPDATE_NOT_APPLICABLE]

        modules.managers.Winget.upgrade('Git.Git', 'Mozilla.Firefox')

        assert shell['commands'] == [
            f'winget upgrade --id Git.Git --exact {NON_INTERACTIVE}',
            f'winget upgrade --id Mozilla.Firefox --exact {NON_INTERACTIVE}',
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

    @pytest.mark.parametrize('filename', ['inventory.yml', 'example_inventory.yml'])
    def test_bundled_apps_declare_winget_ids(self, modules, filename):
        api = modules.inventory.AppInventory().load(modules.repo_root.joinpath('aplet', 'resources', filename))

        for name, package_id in self.EXPECTED.items():
            assert api.get_app(name).managers['winget'] == {'candidate': package_id}
        git = api.get_app('git')
        assert {'winget', 'choco'} <= set(git.managers)
        assert 'win' not in git.installers
