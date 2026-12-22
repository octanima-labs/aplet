"""Version comparison and switching installed apps. No real package manager or script runs."""

import pytest

from tests.test_app_versions import host, load  # noqa: F401  (fixture and helper)
from tests.test_gitnest import versions  # noqa: F401  (fixture)


@pytest.fixture
def switch_host(modules, host, monkeypatch):
    """``host`` plus a log of manager installs (with ``replace``) and removals in ``switch_host.calls``."""
    calls = []
    failing = set()

    for manager in modules.managers.MANAGERS.values():
        def install_target(cls, target_mgr, candidate, force=False, version=None, venv=None, replace=False):
            if cls.NAME in failing:
                raise RuntimeError(f'{cls.NAME} failed')
            calls.append(('install', cls.NAME, candidate, version, replace))

        def uninstall_target(cls, target_mgr, candidate, venv=None):
            if f'uninstall:{cls.NAME}' in failing:
                raise RuntimeError(f'{cls.NAME} removal failed')
            calls.append(('uninstall', cls.NAME, candidate))

        monkeypatch.setattr(manager, 'install_target', classmethod(install_target))
        monkeypatch.setattr(manager, 'uninstall_target', classmethod(uninstall_target))

    host.calls = calls
    host.failing = failing
    return host


def record(modules, name, method, version=None, value=None, manager=True):
    modules.state.StateStore().record_install(
        name,
        source='user',
        method=method,
        package=name if manager else None,
        manager={} if manager else None,
        version=version,
        version_value=value,
    )


def answering(answer):
    """Return a plan confirmation that records each plan it is asked about and gives ``answer``."""
    asked = []

    def confirm(plan):
        asked.append([entry.describe() for entry in plan.entries])
        return answer

    confirm.asked = asked
    return confirm


NODEJS_INSTALLER = {'nodejs': {
    'versions': ['20', '22'],
    'default_version': '22',
    'installers': {'linux': [{'cmd': ['nvm install {{app:version}}']}]},
}}


class TestCompare:
    @pytest.mark.parametrize('recorded, requested, expected', [
        ('1.2.3', '1.2.3', 'equal'),
        ('v20.18.0', '22.1', 'upgrade'),
        ('22.11.0', '20', 'downgrade'),
        ('1.2', 'v1.2.0', 'equal'),
        ('V2', 'v2.0.0', 'equal'),
        ('1.2.0', '1.3.0-rc1', 'unknown'),
        ('1-2_3+4', '1.2.3.5', 'upgrade'),
        ('lts/*', '22', 'unknown'),
        ('1:2.3-1', '1:2.4-1', 'unknown'),
        ('node', 'node', 'equal'),
        ('10', '9', 'downgrade'),
    ])
    def test_values(self, modules, recorded, requested, expected):
        assert modules.versions.compare_versions(recorded, requested) == expected

    @pytest.mark.parametrize('recorded, requested, names, expected', [
        (None, '3.3.0', (None, '3.3.0'), 'unknown'),
        ('3.3.0', None, ('3.3.0', 'latest'), 'unknown'),
        (None, None, ('latest', 'latest'), 'unknown'),
        (None, None, ('lts', 'lts'), 'equal'),
        (None, '20', ('20', '20'), 'equal'),
    ])
    def test_unknown_values(self, modules, recorded, requested, names, expected):
        recorded_name, requested_name = names

        assert modules.versions.compare_versions(
            recorded, requested, recorded_name=recorded_name, requested_name=requested_name
        ) == expected


class TestWhenToSwitch:
    def test_plain_install_of_an_installed_app_changes_nothing(self, modules, switch_host, caplog):
        switch_host.use('npm')
        record(modules, 'nodejs', 'npm', '22', '22.11.0')
        api = load(modules, {'nodejs': {'managers': {'npm': None}}})

        assert api.install('nodejs').exit_code == 0

        assert switch_host.calls == []
        assert "Skipped 'nodejs': already installed via 'npm'" in caplog.text

    def test_installed_dependency_with_another_pin_is_left_alone(self, modules, switch_host):
        switch_host.use('npm')
        modules.utils.Config.data['VERSIONS'] = {'nodejs': '20'}
        record(modules, 'nodejs', 'npm', '22', '22.11.0')
        api = load(modules, {
            'nodejs': {'managers': {'npm': None}},
            'openspec': {'dependencies': ['nodejs'], 'managers': {'npm': {'candidate': '@fission-ai/openspec'}}},
        })

        api.install('openspec', needed=True, yes=True)

        assert switch_host.calls == [('install', 'npm', '@fission-ai/openspec', None, False)]
        assert modules.state.StateStore().record('nodejs').version_value == '22.11.0'

    def test_requesting_the_installed_version_is_a_no_op(self, modules, switch_host, caplog):
        switch_host.use('pipx')
        record(modules, 'httpie', 'pipx', '3.2.4', '3.2.4')
        api = load(modules, {'httpie': {'managers': {'pipx': None}}})

        assert api.install('httpie@3.2.4').exit_code == 0

        assert switch_host.calls == []
        assert "Skipped 'httpie': already installed at version '3.2.4'" in caplog.text

    def test_force_reinstalls_the_installed_version(self, modules, switch_host):
        switch_host.use('pipx')
        record(modules, 'httpie', 'pipx', '3.2.4', '3.2.4')
        api = load(modules, {'httpie': {'managers': {'pipx': None}}})

        api.install('httpie@3.2.4', force=True)

        assert switch_host.calls == [('install', 'pipx', 'httpie', '3.2.4', False)]

    def test_a_pin_switches_an_installed_app(self, modules, switch_host):
        switch_host.use('pipx')
        modules.utils.Config.data['VERSIONS'] = {'httpie': '3.2.4'}
        record(modules, 'httpie', 'pipx', '3.2.3', '3.2.3')
        api = load(modules, {'httpie': {'managers': {'pipx': None}}})

        api.install('httpie', yes=True)

        assert switch_host.calls == [('install', 'pipx', 'httpie', '3.2.4', True)]


class TestConfirmation:
    def test_upgrade_confirmed(self, modules, switch_host, monkeypatch):
        monkeypatch.setattr(modules.versions, '_latest_release_tag', lambda forge, path: pytest.fail('no resolver here'))
        record(modules, 'nodejs', 'linux', '20', '20.18.0', manager=False)
        api = load(modules, {'nodejs': {
            'versions': {'20': '20.18.0', '22': '22.11.0'},
            'default_version': '20',
            'installers': {'linux': [{'cmd': ['nvm install {{app:version}}']}]},
        }})
        confirm = answering(True)

        assert api.install('nodejs@22', confirm=confirm).exit_code == 0

        assert confirm.asked == [['nodejs@22 [upgrade 20.18.0 -> 22.11.0] via linux']]
        assert switch_host.commands == ['nvm install 22.11.0']
        assert modules.state.StateStore().record('nodejs').version_value == '22.11.0'

    def test_upgrade_with_yes_does_not_ask(self, modules, switch_host):
        record(modules, 'nodejs', 'linux', '20', '20', manager=False)
        api = load(modules, NODEJS_INSTALLER)
        confirm = answering(False)

        api.install('nodejs@22', yes=True, confirm=confirm)

        assert confirm.asked == []
        assert switch_host.commands == ['nvm install 22']

    def test_upgrade_declined_changes_nothing(self, modules, switch_host, caplog):
        record(modules, 'nodejs', 'linux', '20', '20', manager=False)
        api = load(modules, NODEJS_INSTALLER)
        before = modules.state_path.read_text()

        assert api.install('nodejs@22', confirm=answering(False)).exit_code == 130

        assert switch_host.commands == []
        assert modules.state_path.read_text() == before
        assert 'Cancelled: nothing was installed' in caplog.text

    def batch(self, modules, switch_host):
        switch_host.use('pipx', 'pacman')
        record(modules, 'nodejs', 'linux', '20', '20', manager=False)
        record(modules, 'httpie', 'pipx', '3.2.3', '3.2.3')
        return load(modules, {
            **NODEJS_INSTALLER,
            'httpie': {'managers': {'pipx': None}},
            'tmux': {'managers': {'pacman': None}},
        })

    def test_batch_asks_once_listing_switches_and_installs(self, modules, switch_host):
        api = self.batch(modules, switch_host)
        confirm = answering(True)

        assert api.install('nodejs@22', 'httpie@3.2.4', 'tmux', confirm=confirm).exit_code == 0

        assert confirm.asked == [[
            'nodejs@22 [upgrade 20 -> 22] via linux',
            'httpie@3.2.4 [upgrade 3.2.3 -> 3.2.4] via pipx',
            'tmux via pacman',
        ]]
        assert ('install', 'pacman', 'tmux', None, False) in switch_host.calls
        assert switch_host.commands == ['nvm install 22']

    def test_batch_declined_changes_nothing(self, modules, switch_host):
        api = self.batch(modules, switch_host)

        result = api.install('nodejs@22', 'httpie@3.2.4', 'tmux', confirm=answering(False))

        assert result.status == 'cancelled'
        assert switch_host.calls == []
        assert switch_host.commands == []
        assert {app.outcome for app in result.apps} == {modules.inventory.Outcome.NOT_RUN}

    def test_non_interactive_run_changes_nothing_and_fails(self, modules, switch_host, caplog):
        switch_host.use('pipx', 'pacman')
        record(modules, 'httpie', 'pipx', '3.2.3', '3.2.3')
        api = load(modules, {'httpie': {'managers': {'pipx': None}}, 'tmux': {'managers': {'pacman': None}}})

        def no_terminal(plan):
            raise modules.inventory.ConfirmationUnavailable('confirmation requires an interactive terminal or --yes')

        result = api.install('httpie@3.2.4', 'tmux', confirm=no_terminal)

        assert result.exit_code == 1
        assert result.failure == 'confirmation requires an interactive terminal or --yes'
        assert switch_host.calls == []
        assert 'Nothing was installed: confirmation requires an interactive terminal or --yes' in caplog.text
        assert modules.state.StateStore().record('httpie').version_value == '3.2.3'


class TestGuards:
    def test_downgrade_without_force_is_refused(self, modules, switch_host, caplog):
        switch_host.use('pacman')
        record(modules, 'nodejs', 'linux', '22', '22.11.0', manager=False)
        api = load(modules, {**NODEJS_INSTALLER, 'tmux': {'managers': {'pacman': None}}})
        confirm = answering(True)

        assert api.install('nodejs@20', 'tmux', confirm=confirm).exit_code == 1

        assert confirm.asked == [['tmux via pacman']]
        assert switch_host.commands == []
        assert switch_host.calls == [('install', 'pacman', 'tmux', None, False)]
        assert 'downgrade it from 22.11.0 to 20' in caplog.text
        assert '--force' in caplog.text

    def test_downgrade_with_force_and_yes(self, modules, switch_host):
        record(modules, 'nodejs', 'linux', '22', '22.11.0', manager=False)
        api = load(modules, NODEJS_INSTALLER)

        assert api.install('nodejs@20', force=True, yes=True).exit_code == 0

        assert switch_host.commands == ['nvm install 20']
        assert modules.state.StateStore().record('nodejs').version_value == '20'

    def test_downgrade_with_force_still_asks(self, modules, switch_host):
        record(modules, 'nodejs', 'linux', '22', '22.11.0', manager=False)
        api = load(modules, NODEJS_INSTALLER)
        confirm = answering(True)

        api.install('nodejs@20', force=True, confirm=confirm)

        assert confirm.asked == [['nodejs@20 [downgrade 22.11.0 -> 20] via linux']]

    def test_unknown_installed_version_is_refused(self, modules, switch_host, caplog):
        switch_host.use('apt')
        modules.state.StateStore().set_installed('htop', True)
        api = load(modules, {'htop': {'managers': {'apt': None}}})

        assert api.install('htop@3.3.0', yes=True).exit_code == 1

        assert switch_host.calls == []
        assert 'the installed version is unknown' in caplog.text
        assert '--force' in caplog.text

    def test_pinned_refusal_names_the_setting(self, modules, switch_host, caplog):
        modules.utils.Config.data['VERSIONS'] = {'nodejs': '20'}
        record(modules, 'nodejs', 'linux', '22', '22', manager=False)
        api = load(modules, NODEJS_INSTALLER)

        assert api.install('nodejs').exit_code == 1

        assert "Failed 'nodejs': not switching to version '20' (pinned in the VERSIONS setting)" in caplog.text


class TestSwitchExecution:
    def test_same_manager_switches_in_place(self, modules, switch_host):
        switch_host.use('pipx')
        record(modules, 'httpie', 'pipx', '3.2.3', '3.2.3')
        api = load(modules, {'httpie': {'managers': {'pipx': None}}})

        api.install('httpie@3.2.4', yes=True)

        assert switch_host.calls == [('install', 'pipx', 'httpie', '3.2.4', True)]
        stored = modules.state.StateStore().record('httpie')
        assert (stored.method, stored.version, stored.version_value) == ('pipx', '3.2.4', '3.2.4')

    def test_same_manager_without_in_place_removes_first(self, modules, switch_host):
        switch_host.use('dnf')
        record(modules, 'htop', 'dnf', '3.2.0', '3.2.0')
        api = load(modules, {'htop': {'managers': {'dnf': None}}})

        api.install('htop@3.3.0', yes=True)

        assert switch_host.calls == [('uninstall', 'dnf', 'htop'), ('install', 'dnf', 'htop', '3.3.0', False)]

    def test_different_method_removes_through_the_recorded_manager(self, modules, switch_host):
        switch_host.use('pacman')
        record(modules, 'nodejs', 'pacman', 'latest', None)
        api = load(modules, {'nodejs': {**NODEJS_INSTALLER['nodejs'], 'managers': {'pacman': None}}})

        api.install('nodejs@20', force=True, yes=True)

        assert switch_host.calls == [('uninstall', 'pacman', 'nodejs')]
        assert switch_host.commands == ['nvm install 20']
        stored = modules.state.StateStore().record('nodejs')
        assert (stored.method, stored.version) == ('linux', '20')

    def test_custom_installer_with_uninstaller_removes_first(self, modules, switch_host):
        record(modules, 'nodejs', 'linux', '20', '20', manager=False)
        api = load(modules, {'nodejs': {
            **NODEJS_INSTALLER['nodejs'],
            'uninstallers': {'linux': [{'cmd': ['nvm uninstall --all']}]},
        }})

        api.install('nodejs@22', yes=True)

        assert switch_host.commands == ['nvm uninstall --all', 'nvm install 22']

    def test_custom_installer_without_uninstaller_installs_over_and_warns(self, modules, switch_host, caplog):
        record(modules, 'nodejs', 'linux', '20', '20', manager=False)
        api = load(modules, NODEJS_INSTALLER)

        api.install('nodejs@22', yes=True)

        assert switch_host.commands == ['nvm install 22']
        assert 'the previous version may remain on the system' in caplog.text
        assert modules.state.StateStore().record('nodejs').version_value == '22'

    def test_install_failure_after_removal_records_not_installed(self, modules, switch_host, caplog):
        switch_host.use('dnf')
        switch_host.failing.add('dnf')
        record(modules, 'htop', 'dnf', '3.2.0', '3.2.0')
        api = load(modules, {'htop': {'managers': {'dnf': None}}})

        assert api.install('htop@3.3.0', yes=True).exit_code == 1

        assert switch_host.calls == [('uninstall', 'dnf', 'htop')]
        assert modules.state.StateStore().record('htop').installed is False

    def test_failed_removal_keeps_the_old_version(self, modules, switch_host, caplog):
        switch_host.use('dnf')
        switch_host.failing.add('uninstall:dnf')
        record(modules, 'htop', 'dnf', '3.2.0', '3.2.0')
        api = load(modules, {'htop': {'managers': {'dnf': None}}})

        assert api.install('htop@3.3.0', yes=True).exit_code == 1

        assert switch_host.calls == []
        stored = modules.state.StateStore().record('htop')
        assert (stored.installed, stored.version_value) == (True, '3.2.0')
        assert "'htop' was not switched: removing the installed version failed" in caplog.text


class TestGitnestSwitching:
    """Switches through the real gitnest adapter, against a fake gitnest that keeps several versions."""

    @pytest.fixture
    def fd(self, modules, versions, monkeypatch):
        from tests.test_gitnest import FD_ENTRY

        monkeypatch.setattr(modules.inventory.shutil, 'which', lambda name: None)
        api = load(modules, {'fd': {'managers': {'gitnest': FD_ENTRY}}})
        return api

    def recorded(self, modules, version):
        modules.state.StateStore().record_install(
            'fd', source='user', method='gitnest', package='github/sharkdp/fd', manager={}, version=version,
            version_value=version,
        )

    def test_switch_keeps_the_previous_version(self, modules, versions, fd):
        versions.add('v10.1.0', active=True)
        self.recorded(modules, 'v10.1.0')

        assert fd.install('fd@v10.2.0', yes=True).exit_code == 0

        assert versions.active() == ['v10.2.0'] and 'v10.1.0' in versions.tags
        assert versions.commands('uninstall') == []
        assert modules.state.StateStore().record('fd').version_value == 'v10.2.0'

    def test_switch_back_activates_without_a_download(self, modules, versions, fd):
        versions.add('v10.1.0').add('v10.2.0', active=True)
        self.recorded(modules, 'v10.2.0')

        assert fd.install('fd@v10.1.0', force=True, yes=True).exit_code == 0

        assert versions.downloads() == [] and versions.commands('switch')
        assert versions.active() == ['v10.1.0'] and 'v10.2.0' in versions.tags
        assert modules.state.StateStore().record('fd').version_value == 'v10.1.0'

    def test_force_on_the_recorded_tag_made_inactive_outside_aplet(self, modules, versions, fd):
        versions.add('v10.1.0').add('v10.2.0', active=True)
        self.recorded(modules, 'v10.1.0')

        assert fd.install('fd@v10.1.0', force=True, yes=True).exit_code == 0

        assert versions.downloads() == []
        assert versions.active() == ['v10.1.0'] and 'v10.2.0' in versions.tags
