"""The method install and uninstall would use, as listings show it. Nothing real runs."""

from tests.test_manager_bootstrap import gitnest_entry, host, load_inventory  # noqa: F401  (fixture and helpers)


def prefer(modules, *names):
    modules.utils.Config.data['PREFERENCE'] = [*names, 'custom_installers']


RIPGREP = {'managers': {'pacman': None, 'gitnest': {'candidate': 'github/o/rg'}}}


class TestUninstallChoice:
    def test_recorded_manager_wins_over_preference(self, modules, host):
        host.tool('pacman')
        host.tool('gitnest')
        prefer(modules, 'pacman', 'gitnest')
        api = load_inventory(modules, {'ripgrep': RIPGREP})
        api.state.record_install('ripgrep', source='user', method='gitnest', package='ripgrep', manager={'candidate': 'github/o/rg'})
        api.reload()

        choice = api.uninstall_choice(api.get_app('ripgrep'))

        assert (choice.method, choice.recorded) == ('gitnest', True)

    def test_recorded_manager_unavailable_gives_no_method(self, modules, host):
        host.tool('pacman')
        api = load_inventory(modules, {'ripgrep': RIPGREP})
        api.state.record_install('ripgrep', source='user', method='gitnest', package='ripgrep', manager={'candidate': 'github/o/rg'})
        api.reload()

        choice = api.uninstall_choice(api.get_app('ripgrep'))

        assert choice.method is None and choice.recorded
        assert "'gitnest', which is unavailable" in choice.reason

    def test_custom_installer_from_another_layer_is_refused(self, modules, host):
        api = load_inventory(modules, {'mytool': {'uninstallers': {'linux': [{'cmd': ['true']}]}}})
        api.state.record_install('mytool', source='alice', method='linux')
        api.reload()

        choice = api.uninstall_choice(api.get_app('mytool'))

        assert choice.method is None and choice.recorded
        assert "installed from 'alice' through 'linux', but is now defined by 'user'" in choice.reason

    def test_recorded_custom_uninstaller(self, modules, host):
        host.tool('pacman')
        prefer(modules, 'pacman')
        api = load_inventory(modules, {'mytool': {'managers': {'pacman': None}, 'uninstallers': {'linux': [{'cmd': ['true']}]}}})
        api.state.record_install('mytool', source='user', method='linux')
        api.reload()

        choice = api.uninstall_choice(api.get_app('mytool'))

        assert (choice.method, choice.recorded) == ('linux', True)

    def test_without_record_follows_preference(self, modules, host):
        host.tool('pacman')
        host.tool('gitnest')
        prefer(modules, 'gitnest', 'pacman')
        api = load_inventory(modules, {'ripgrep': RIPGREP})

        choice = api.uninstall_choice(api.get_app('ripgrep'))

        assert (choice.method, choice.recorded) == ('gitnest', False)

    def test_nothing_available(self, modules, host):
        api = load_inventory(modules, {'ripgrep': RIPGREP})

        choice = api.uninstall_choice(api.get_app('ripgrep'))

        assert choice.method is None and not choice.recorded
        assert choice.reason == 'no uninstallation method on this host'


class TestInstallChoice:
    def test_bootstrap(self, modules, host):
        host.tool('pipx')
        api = load_inventory(modules, {'gitnest': {'managers': {'pipx': None}}, 'tool': gitnest_entry()})

        choice = api.install_choice(api.get_app('tool'))

        assert choice.method == 'gitnest'
        assert choice.bootstrap.provider.name == 'gitnest'

    def test_direct_method_has_no_bootstrap(self, modules, host):
        host.tool('pacman')
        api = load_inventory(modules, {'tmux': {'managers': {'pacman': None}}})

        choice = api.install_choice(api.get_app('tmux'))

        assert (choice.method, choice.bootstrap) == ('pacman', None)

    def test_pinned_version_filters_methods(self, modules, host):
        host.tool('pacman')
        prefer(modules, 'pacman')
        api = load_inventory(modules, {'tool': {
            'versions': ['latest', '1.0'],
            'managers': {'pacman': None},
            'installers': {'linux': [{'cmd': ['echo {{app:version}}']}]},
        }})
        app = api.get_app('tool')
        assert api.install_choice(app).method == 'pacman'

        modules.utils.Config.data['VERSIONS'] = {'tool': '1.0'}

        assert api.install_choice(app).method == 'linux'
