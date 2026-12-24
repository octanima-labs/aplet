"""Version pins from the ``VERSIONS`` setting. No real package manager or script runs."""

import pytest
import yaml

from tests.conftest import system_config_path
from tests.test_app_versions import host, load  # noqa: F401  (fixture and helper)


def pin(modules, **pins):
    modules.utils.Config.data['VERSIONS'] = dict(pins)


def details(modules, app, api=None):
    """Return the plain detail block of ``app`` as ``aplet inv list --details`` shows it."""
    listing = modules.main.listing
    api = api or modules.inventory.AppInventory()
    return listing.detail_block(listing.build_view(api, app)).plain


class TestSetting:
    def test_defaults_to_no_pins(self, modules):
        assert modules.utils.Config.data['VERSIONS'] == {}

    def test_system_and_user_pins_combine_per_app(self, modules, tmp_path):
        system = system_config_path(tmp_path)
        system.parent.mkdir(parents=True, exist_ok=True)
        system.write_text(yaml.safe_dump({'VERSIONS': {'nodejs': '20', 'httpie': '3.2.4'}}))
        modules.utils.Config.FILE.parent.mkdir(parents=True, exist_ok=True)
        modules.utils.Config.FILE.write_text(yaml.safe_dump({'VERSIONS': {'nodejs': '22'}}))

        modules.utils.Config.load()

        assert modules.utils.Config.data['VERSIONS'] == {'nodejs': '22', 'httpie': '3.2.4'}

    @pytest.mark.parametrize('value', [['nodejs'], {'nodejs': 20}, {'nodejs': ''}, {'nodejs': 'a b'}, 'nodejs'])
    def test_invalid_pins_make_the_config_invalid(self, modules, value):
        modules.utils.Config.FILE.parent.mkdir(parents=True, exist_ok=True)
        modules.utils.Config.FILE.write_text(yaml.safe_dump({'VERSIONS': value}))

        with pytest.raises(modules.utils.ConfigError) as exc:
            modules.utils.Config.load()

        assert 'VERSIONS' in str(exc.value)

    def test_effective_settings_show_the_pin_and_its_origin(self, modules):
        modules.utils.Config.FILE.parent.mkdir(parents=True, exist_ok=True)
        modules.utils.Config.FILE.write_text(yaml.safe_dump({'VERSIONS': {'nodejs': '20'}}))
        modules.utils.Config.load()

        settings = {key: (value, origin) for key, value, origin in modules.utils.Config.effective_settings()}

        assert settings['VERSIONS.nodejs'] == ('20', 'user')


class TestPrecedence:
    def test_pin_installs_on_a_host_without_the_app(self, modules, host):
        host.use('npm')
        pin(modules, nodejs='20')
        api = load(modules, {'nodejs': {'managers': {'npm': None}}})

        api.install('nodejs')

        assert host.installs == [('npm', 'nodejs', '20')]
        assert modules.state.StateStore().record('nodejs').version == '20'

    def test_cli_wins_over_pin(self, modules, host):
        host.use('npm')
        pin(modules, nodejs='20')
        api = load(modules, {'nodejs': {'managers': {'npm': None}}})

        api.install('nodejs@22')

        assert host.installs == [('npm', 'nodejs', '22')]

    def test_pin_wins_over_inventory_default(self, modules, host):
        host.use('npm')
        pin(modules, nodejs='20')
        api = load(modules, {'nodejs': {'versions': ['lts', '20'], 'default_version': 'lts', 'managers': {'npm': None}}})

        api.install('nodejs')

        assert host.installs == [('npm', 'nodejs', '20')]

    def test_effective_version_origins(self, modules):
        api = modules.inventory.AppInventory()
        app = modules.inventory.App('nodejs')
        request = modules.versions.VersionRequest('22', 'cli')

        assert api.effective_version(app, request) is request
        assert api.effective_version(app) == modules.versions.VersionRequest('latest', 'default')
        pin(modules, nodejs='20')
        assert api.effective_version(app) == modules.versions.VersionRequest('20', 'pin')


class TestRules:
    def test_pin_no_method_can_install_names_the_setting(self, modules, host, caplog):
        pin(modules, pyenv='1.0')
        api = load(modules, {'pyenv': {'installers': {'linux': [{'cmd': ['install pyenv']}]}}})

        assert api.install('pyenv').exit_code == 1

        assert host.commands == []
        assert "version '1.0' (pinned in the VERSIONS setting)" in caplog.text

    def test_pin_for_an_unknown_app_has_no_effect(self, modules, host):
        pin(modules, ghost='1.0')
        api = load(modules, {'htop': {'managers': {'pacman': None}}})

        assert api.get_app('ghost') is None
        assert [app.name for app in api.apps] == ['htop']

    def test_missing_dependency_installs_its_pinned_version(self, modules, host):
        host.use('npm')
        pin(modules, **{'aplet-test-dep': '20'})
        api = load(modules, {
            'aplet-test-dep': {'versions': ['20', '22'], 'default_version': '22', 'installers': {
                'linux': [{'cmd': ['install dep {{app:version}}']}],
            }},
            'aplet-test-tool': {'dependencies': ['aplet-test-dep'], 'managers': {'npm': None}},
        })

        api.install('aplet-test-tool', needed=True)

        assert host.commands == ['install dep 20']
        assert host.installs == [('npm', 'aplet-test-tool', None)]

    def test_versioned_dependent_app_keeps_dependency_default(self, modules, host):
        host.use('npm')
        api = load(modules, {
            'aplet-test-dep': {'versions': ['20', '22'], 'default_version': '22', 'installers': {
                'linux': [{'cmd': ['install dep {{app:version}}']}],
            }},
            'aplet-test-tool': {'dependencies': ['aplet-test-dep'], 'managers': {'npm': None}},
        })

        api.install('aplet-test-tool@3.2.4', needed=True)

        assert host.commands == ['install dep 22']
        assert host.installs == [('npm', 'aplet-test-tool', '3.2.4')]


class TestDetailView:
    def test_pinned_declared_version_is_marked(self, modules):
        pin(modules, nodejs='20')
        app = modules.inventory.AppInventory().parse_app_item('nodejs', {'versions': ['lts', '22', '20'], 'default_version': 'lts'})

        assert app.versions_label() == 'lts (default), 22, 20 (pinned)'
        assert '  versions            lts (default), 22, 20 (pinned)' in details(modules, app)

    def test_pinned_undeclared_version_comes_last(self, modules):
        pin(modules, httpie='3.2.4')
        app = modules.inventory.AppInventory().parse_app_item('httpie', {'managers': {'pipx': None}})

        assert app.versions_label() == 'latest (default), 3.2.4 (pinned)'

    def test_pin_on_the_default(self, modules):
        pin(modules, nodejs='latest')
        app = modules.inventory.AppInventory().parse_app_item('nodejs', {})

        assert app.versions_label() == 'latest (default, pinned)'


class TestSetPin:
    def write_user(self, modules, text):
        path = modules.utils.Config.FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def test_sets_only_that_pin_and_keeps_comments(self, modules):
        path = self.write_user(modules, "# mine\nOUTPUT_LINES: 5\nVERSIONS:\n  httpie: 3.2.4\n")
        modules.utils.Config.load()

        modules.utils.Config.set_pin('nodejs', '22')

        text = path.read_text()
        assert '# mine' in text
        assert yaml.safe_load(text) == {'OUTPUT_LINES': 5, 'VERSIONS': {'httpie': '3.2.4', 'nodejs': '22'}}
        assert modules.utils.Config.version_pin('nodejs') == '22'

    def test_replaces_the_system_pin_without_copying_others(self, modules, tmp_path):
        system = system_config_path(tmp_path)
        system.parent.mkdir(parents=True, exist_ok=True)
        system.write_text(yaml.safe_dump({'VERSIONS': {'nodejs': '20', 'httpie': '3.2.4'}}))
        modules.utils.Config.load()

        modules.utils.Config.set_pin('nodejs', '22')

        assert yaml.safe_load(modules.utils.Config.FILE.read_text()) == {'VERSIONS': {'nodejs': '22'}}
        assert modules.utils.Config.data['VERSIONS'] == {'nodejs': '22', 'httpie': '3.2.4'}

    @pytest.mark.parametrize('name, version', [('nodejs', 'has space'), ('python3.13', '3.13')])
    def test_invalid_pin_saves_nothing(self, modules, name, version):
        modules.utils.Config.load()

        with pytest.raises(ValueError):
            modules.utils.Config.set_pin(name, version)

        assert not modules.utils.Config.FILE.exists()


class TestUserFileChanged:
    def test_unchanged_after_load_and_own_saves(self, modules):
        modules.utils.Config.load()
        assert not modules.utils.Config.user_file_changed()

        modules.utils.Config.set_pin('nodejs', '22')

        assert not modules.utils.Config.user_file_changed()

    def test_change_made_elsewhere_is_noticed(self, modules):
        path = modules.utils.Config.FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('OUTPUT_LINES: 5\n')
        modules.utils.Config.load()

        path.write_text('OUTPUT_LINES: 12\n# edited elsewhere\n')

        assert modules.utils.Config.user_file_changed()
