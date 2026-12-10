"""Scopes and order of manager and app post-install hooks.

No real package manager or script runs: installs and hooks are stubbed.
"""

import pytest
import yaml


def script(modules, name, command='true'):
    return modules.runners.Script.from_data(
        name, [{'cmd': [command]}], allowed_manager_actions=modules.managers.IMPLEMENTED
    )


def write_inventory(path, apps):
    path.write_text(yaml.safe_dump({'apps': apps}, sort_keys=False))
    return path


class TestParsing:
    def test_manager_post_install_is_stored_apart_from_the_manager_entry(self, modules):
        app = modules.inventory.AppInventory().parse_app_item('tool', {
            'managers': {'gitnest': {
                'candidate': 'github/o/tool',
                'asset': '.tar.gz',
                'post_install': {'linux': [{'cmd': ['make -C {{install:destination}}']}], 'win': [{'cmd': ['dir']}]},
            }},
        })

        assert app.managers['gitnest'] == {'candidate': 'github/o/tool', 'asset': '.tar.gz'}
        assert list(app.manager_post_install['gitnest']) == ['linux', 'win']
        assert app.post_install == {}

    def test_manager_without_post_install_is_unchanged(self, modules):
        app = modules.inventory.AppInventory().parse_app_item('tool', {'managers': {'pacman': None}})

        assert app.managers == {'pacman': {}}
        assert app.manager_post_install == {}

    @pytest.mark.parametrize(
        ('hooks', 'message'),
        [
            (['true'], "Inventory entry 'demo' manager 'pacman' field 'post_install' must be a mapping"),
            ({'linux': None}, "Inventory entry 'demo' post-install 'pacman/linux' expects a list of actions"),
            ({'linux_ubuntu': [{'cmd': ['true']}]}, "Inventory entry 'demo' post-install 'pacman/linux_ubuntu':"),
        ],
    )
    def test_malformed_manager_post_install_skips_the_app(self, modules, tmp_path, caplog, hooks, message):
        path = write_inventory(tmp_path / 'layer.yml', {
            'demo': {'managers': {'pacman': {'post_install': hooks}}},
            'other': {},
        })

        inventory = modules.inventory.AppInventory().load(path)

        assert inventory.get_app('demo') is None
        assert inventory.get_app('other') is not None
        assert f"Skipping app 'demo' in inventory 'layer': {message}" in caplog.text


class TestPlaceholderScope:
    APP = {'tool': {'post_install': {'linux': [{'cmd': ['make -C {{install:destination}}']}]}}}

    def test_app_post_install_with_placeholder_skips_the_app(self, modules, tmp_path, caplog):
        path = write_inventory(tmp_path / 'layer.yml', {**self.APP, 'other': {}})

        inventory = modules.inventory.AppInventory().load(path)

        assert inventory.get_app('tool') is None
        assert inventory.get_app('other') is not None
        assert "Skipping app 'tool' in inventory 'layer'" in caplog.text
        assert "'managers.<manager>.post_install'" in caplog.text

    def test_inv_add_rejects_app_post_install_with_placeholder(self, modules, monkeypatch, tmp_path, caplog):
        source = tmp_path / 'tool.yml'
        source.write_text(yaml.safe_dump(self.APP))
        before = modules.inventory_path.read_text()
        monkeypatch.setattr('sys.argv', ['aplet', 'inv', 'add', '--source', str(source)])

        modules.main.main()

        assert "'managers.<manager>.post_install'" in caplog.text
        assert modules.inventory_path.read_text() == before
        assert not any(message.startswith('[-]') for message in caplog.messages)

    def test_manager_post_install_without_destination_names_the_manager(self, modules, monkeypatch, caplog):
        api = modules.inventory.AppInventory()
        app = modules.inventory.App('demo')
        app.add_manager('brew', candidate='demo')
        app.add_manager_post_install('brew', script(modules, 'linux', 'make -C {{install:destination}}'))
        api.add_app(app)
        monkeypatch.setattr(modules.managers.ut.Platform, 'detect_package_managers', lambda: ['brew'])
        monkeypatch.setattr(modules.managers.ut.Platform, 'host_install_tokens', lambda: {'linux'})
        monkeypatch.setattr(modules.managers.Brew, 'is_installed_target', staticmethod(lambda target_mgr, candidate: False))
        monkeypatch.setattr(api, '_install_via_named_manager', lambda app, manager_name, **kwargs: None)
        commands = []
        monkeypatch.setattr(modules.runners.ut.Shell, 'run', lambda command, **kwargs: commands.append(command))

        assert api.install('demo').exit_code == 1

        assert commands == []
        assert '{{install:destination}}' in caplog.text
        assert "method 'brew' reports no install destination" in caplog.text
        assert "Post-install 'brew/linux' failed for 'demo'" in caplog.text


class TestInstallFlow:
    @pytest.fixture
    def setup(self, modules, monkeypatch):
        api = modules.inventory.AppInventory()
        app = modules.inventory.App('demo')
        api.add_app(app)
        monkeypatch.setattr(modules.managers.ut.Platform, 'detect_package_managers', lambda: ['brew', 'flatpak'])
        monkeypatch.setattr(modules.managers.ut.Platform, 'host_install_tokens', lambda: {'linux', 'ubuntu', 'debian'})
        monkeypatch.setattr(modules.managers.Brew, 'is_installed_target', staticmethod(lambda target_mgr, candidate: False))
        monkeypatch.setattr(api, '_install_via_named_manager', lambda app, manager_name, **kwargs: None)
        monkeypatch.setattr(api, '_run_installer', lambda app, installer_name, version=None: modules.runners.SCRIPT_OK)
        saved = []
        monkeypatch.setattr(api.state, 'record_install', lambda name, **provenance: saved.append((name, provenance.get('method'))))
        calls = []
        failing = set()

        def run_post_install(app, post_install_name, script, context=None):
            calls.append(post_install_name)
            return modules.runners.SCRIPT_ERROR if post_install_name in failing else modules.runners.SCRIPT_OK

        monkeypatch.setattr(api, '_run_post_install', run_post_install)
        return api, app, calls, failing, saved

    def test_manager_hook_runs_before_app_hook(self, modules, setup):
        api, app, calls, _, _ = setup
        app.add_manager('brew', candidate='demo')
        app.add_manager_post_install('brew', script(modules, 'linux'))
        app.add_post_install(script(modules, 'linux'))

        assert api.install('demo').exit_code == 0

        assert calls == ['brew/linux', 'linux']

    def test_hook_of_another_manager_does_not_run(self, modules, setup):
        api, app, calls, _, _ = setup
        app.add_manager('brew', candidate='demo')
        app.add_manager('flatpak', candidate='org.demo')
        app.add_manager_post_install('flatpak', script(modules, 'linux'))
        app.add_post_install(script(modules, 'linux'))

        assert api.install('demo').exit_code == 0

        assert calls == ['linux']

    def test_manager_hook_failure_skips_app_hook_and_keeps_the_record(self, modules, setup):
        api, app, calls, failing, saved = setup
        app.add_manager('brew', candidate='demo')
        app.add_manager_post_install('brew', script(modules, 'linux'))
        app.add_post_install(script(modules, 'linux'))
        failing.add('brew/linux')

        assert api.install('demo').exit_code == 1

        assert calls == ['brew/linux']
        assert saved == [('demo', 'brew')]
        assert app.installed is True

    def test_custom_installer_runs_only_the_app_hook(self, modules, setup):
        api, app, calls, _, saved = setup
        app.add_installer(script(modules, 'linux'))
        app.add_manager_post_install('brew', script(modules, 'linux'))
        app.add_post_install(script(modules, 'linux'))

        assert api.install('demo').exit_code == 0

        assert calls == ['linux']
        assert saved == [('demo', 'linux')]

    def test_manager_hook_without_matching_key_falls_through(self, modules, setup):
        api, app, calls, _, _ = setup
        app.add_manager('brew', candidate='demo')
        app.add_manager_post_install('brew', script(modules, 'macos'))
        app.add_post_install(script(modules, 'linux'))
        app.add_post_install(script(modules, 'ubuntu_debian'))

        assert api.install('demo').exit_code == 0

        assert calls == ['linux']

    def test_no_hook_runs_when_already_installed(self, modules, monkeypatch, setup):
        api, app, calls, _, _ = setup
        app.add_manager('brew', candidate='demo')
        app.add_manager_post_install('brew', script(modules, 'linux'))
        app.add_post_install(script(modules, 'linux'))
        monkeypatch.setattr(modules.managers.Brew, 'is_installed_target', staticmethod(lambda target_mgr, candidate: True))

        api.install('demo')

        assert calls == []


def details(modules, app, api=None):
    """Return the plain detail block of ``app`` as ``aplet inv list --details`` shows it."""
    listing = modules.main.listing
    api = api or modules.inventory.AppInventory()
    return listing.detail_block(listing.build_view(api, app)).plain


class TestListing:
    def test_details_list_app_and_manager_hooks(self, modules, monkeypatch):
        app = modules.inventory.App('demo')
        app.add_post_install(script(modules, 'linux'))
        app.add_manager_post_install('gitnest', script(modules, 'linux'))
        app.add_manager_post_install('gitnest', script(modules, 'win'))

        assert '  post_install  linux, gitnest/linux, gitnest/win\n' in details(modules, app)

    def test_details_show_none_without_hooks(self, modules, monkeypatch):

        assert '  post_install  none\n' in details(modules, modules.inventory.App('demo'))


class TestBundledInventories:
    @pytest.mark.parametrize('filename', ['inventory.yml', 'example_inventory.yml'])
    def test_docker_installers_refresh_apt_after_adding_the_repository(self, modules, filename):
        path = modules.repo_root.joinpath('aplet', 'resources', filename)
        docker = modules.inventory.AppInventory().load(path, strict=True).get_app('docker')

        for name in ('ubuntu', 'debian'):
            types = [action.type for action in docker.installers[name].actions]
            repo = types.index('patch_file')
            update = next(
                index for index, action in enumerate(docker.installers[name].actions)
                if action.type == 'cmd' and 'sudo apt-get update' in action.payload
            )
            docker_ce = next(
                index for index, action in enumerate(docker.installers[name].actions)
                if action.type == 'apt' and 'docker-ce' in action.payload
            )
            assert repo < update < docker_ce, name

    @pytest.mark.parametrize('filename', ['inventory.yml', 'example_inventory.yml'])
    def test_docker_and_niri_follow_the_hook_scopes(self, modules, filename):
        path = modules.repo_root.joinpath('aplet', 'resources', filename)
        inventory = modules.inventory.AppInventory().load(path, strict=True)
        docker = inventory.get_app('docker')
        niri = inventory.get_app('niri')

        assert docker.managers['pacman'] == {'candidate': 'docker docker-compose'}
        assert 'arch' not in docker.installers
        assert list(docker.post_install) == ['linux']
        assert list(niri.post_install) == ['linux']
        for app in (docker, niri):
            hook_steps = {step for action in app.post_install['linux'].actions for step in action.payload}
            for installer in app.installers.values():
                for action in installer.actions:
                    if action.type == 'cmd':
                        assert not hook_steps & set(action.payload), (app.name, installer.name)
