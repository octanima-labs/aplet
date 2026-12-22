import os
import sys

import pytest
import yaml


HEADER = '### APLET INVENTORY ###\n'


def write_inventory(path, apps):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(HEADER + yaml.safe_dump({'apps': apps}, sort_keys=False))
    return path


def register(modules, *sources):
    """Register ``(name, path)`` pairs as the configured sources, lowest priority first."""
    modules.utils.Config.data['INVENTORY_SOURCES'] = [
        modules.utils.InventorySource(name, path) for name, path in sources
    ]


def load(modules):
    inventory = modules.inventory.AppInventory().load()
    modules.main.INVENTORY = inventory
    return inventory


def run_cli(modules, monkeypatch, *args):
    monkeypatch.setattr(sys, 'argv', ['aplet', *args])
    return modules.main.main()


def fake_brew(modules, monkeypatch, api=None, installed=False):
    monkeypatch.setattr(modules.managers.ut.Platform, 'detect_package_managers', lambda: ['brew'])
    monkeypatch.setattr(modules.managers.Brew, 'is_installed_target', staticmethod(lambda target_mgr, candidate: installed))


class TestConfigSources:
    def test_config_and_user_inventory_live_in_platform_config_dir(self, modules):
        if sys.platform == 'win32':
            config_dir = modules.home.joinpath('AppData', 'Local', 'aplet')
        else:
            config_dir = modules.home.joinpath('.config', 'aplet')

        assert modules.utils.Config.FILE == config_dir.joinpath('config.yaml')
        assert modules.utils.Config.user_inventory_path() == config_dir.joinpath('inventory.yml')
        assert config_dir.is_relative_to(modules.home)

    def test_fresh_config_registers_only_builtin(self, modules):
        modules.utils.Config.load()

        sources = modules.utils.Config.sources()

        assert [source.name for source in sources] == ['builtin']
        assert sources[0].builtin is True
        assert sources[0].path == modules.utils.Config.BUILTIN_INVENTORY_PATH

    def test_missing_sources_key_defaults_to_builtin(self, modules):
        modules.utils.Config.FILE.write_text('PREFERENCE:\n  - apt\n')

        modules.utils.Config.load()

        assert [source.name for source in modules.utils.Config.sources()] == ['builtin']

    def test_sources_keep_config_order(self, modules):
        modules.utils.Config.FILE.write_text(
            'INVENTORY_SOURCES:\n'
            '  - name: builtin\n    path: builtin\n'
            '  - name: alice\n    path: ~/shared/alice.yml\n'
        )

        modules.utils.Config.load()

        sources = modules.utils.Config.sources()
        assert [source.name for source in sources] == ['builtin', 'alice']
        assert sources[1].path == modules.home.joinpath('shared', 'alice.yml')

    @pytest.mark.parametrize(
        'entries',
        [
            '  - name: user\n    path: ~/a.yml\n',
            '  - name: Alice\n    path: ~/a.yml\n',
            '  - name: alice\n    path: builtin\n',
            '  - name: builtin\n    path: ~/a.yml\n',
            '  - name: alice\n    path: ~/a.yml\n  - name: alice\n    path: ~/b.yml\n',
        ],
    )
    def test_invalid_sources_are_rejected(self, modules, entries):
        modules.utils.Config.FILE.write_text('INVENTORY_SOURCES:\n' + entries)

        with pytest.raises((TypeError, ValueError)):
            modules.utils.Config.load()

    def test_obsolete_inventory_path_is_reported_and_ignored(self, modules, monkeypatch, caplog):
        modules.utils.Config.FILE.write_text('DEFAULT_INVENTORY_PATH: ~/my-inventory.yml\n')
        modules.utils.Config.load()
        assert modules.utils.Config.obsolete_inventory_path == '~/my-inventory.yml'
        write_inventory(modules.inventory_path, {'mytool': {}})
        modules.main.INVENTORY = None

        run_cli(modules, monkeypatch, 'inv')

        assert "Config key 'DEFAULT_INVENTORY_PATH' is no longer used" in caplog.text
        assert 'aplet inv source add NAME ~/my-inventory.yml' in caplog.text
        assert modules.main.INVENTORY.get_app('mytool') is not None

    def test_add_source_appends_and_keeps_config_comments(self, modules):
        modules.utils.Config.FILE.write_text('# My settings\nDEFAULT_PACKAGE_MANAGER: pacman  # mine\n')
        modules.utils.Config.load()
        alice = write_inventory(modules.home.joinpath('shared', 'alice.yml'), {})

        modules.utils.Config.add_source('alice', alice)

        text = modules.utils.Config.FILE.read_text()
        assert '# My settings' in text
        assert 'DEFAULT_PACKAGE_MANAGER: pacman  # mine' in text
        assert yaml.safe_load(text)['INVENTORY_SOURCES'] == [{'name': 'alice', 'path': '~/shared/alice.yml'}]
        modules.utils.Config.load()
        assert [source.name for source in modules.utils.Config.sources()] == ['builtin', 'alice']

    def test_add_source_rejects_duplicates_and_reserved_names(self, modules):
        modules.utils.Config.load()

        with pytest.raises(ValueError):
            modules.utils.Config.add_source('builtin')
        with pytest.raises(ValueError):
            modules.utils.Config.add_source('user', modules.inventory_path)

        assert not modules.utils.Config.FILE.exists()

    def test_remove_and_re_add_builtin(self, modules):
        modules.utils.Config.load()

        assert modules.utils.Config.remove_source('builtin')[1] == 'disabled'
        assert [(source.name, source.enabled) for source in modules.utils.Config.sources()] == [('builtin', False)]
        assert yaml.safe_load(modules.utils.Config.FILE.read_text())['INVENTORY_SOURCES'] == [
            {'name': 'builtin', 'enabled': False}
        ]

        assert modules.utils.Config.add_source('builtin')[1] == 'enabled'
        assert [(source.name, source.enabled) for source in modules.utils.Config.sources()] == [('builtin', True)]
        assert 'INVENTORY_SOURCES' not in (yaml.safe_load(modules.utils.Config.FILE.read_text()) or {})

    def test_remove_unknown_source_raises(self, modules):
        with pytest.raises(KeyError):
            modules.utils.Config.remove_source('nobody')

    def test_read_only_detection_resolves_symlinks(self, modules):
        builtin = modules.utils.Config.BUILTIN_INVENTORY_PATH
        link = modules.home.joinpath('builtin-link.yml')
        os.symlink(builtin, link)

        assert modules.utils.Config.is_read_only_inventory(builtin) is True
        assert modules.utils.Config.is_read_only_inventory(link) is True
        assert modules.utils.Config.is_read_only_inventory(modules.inventory_path) is False


class TestLayeredCatalog:
    def test_apps_from_every_layer_are_listed(self, modules, monkeypatch, capsys):
        base = write_inventory(modules.home.joinpath('base.yml'), {'htop': {}})
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'neovim': {}})
        write_inventory(modules.inventory_path, {'mytool': {}})
        register(modules, ('base', base), ('alice', alice))
        load(modules)

        run_cli(modules, monkeypatch, 'inv', 'list', '--all')

        out = capsys.readouterr().out
        assert 'htop' in out and 'neovim' in out and 'mytool' in out
        assert {app.name: app.source for app in modules.main.INVENTORY.apps} == {
            'htop': 'base', 'neovim': 'alice', 'mytool': 'user',
        }

    def test_dependencies_resolve_across_layers(self, modules, monkeypatch):
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'neovim': {'managers': {'brew': None}}})
        write_inventory(modules.inventory_path, {'mytool': {'managers': {'brew': None}, 'dependencies': ['neovim']}})
        register(modules, ('alice', alice))
        api = load(modules)
        fake_brew(modules, monkeypatch)
        installed = []
        monkeypatch.setattr(api, '_install_via_named_manager', lambda app, manager_name, **kwargs: installed.append(app.name))

        assert api.install('mytool', needed=True).exit_code == 0

        assert installed == ['neovim', 'mytool']
        assert api.state.record('neovim').source == 'alice'

    def test_later_source_wins(self, modules, caplog):
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'docker': {'candidate': 'from-alice'}})
        bob = write_inventory(modules.home.joinpath('bob.yml'), {'docker': {'candidate': 'from-bob'}})

        register(modules, ('bob', bob), ('alice', alice))
        assert load(modules).get_app('docker').candidate == 'from-alice'

        register(modules, ('alice', alice), ('bob', bob))
        assert load(modules).get_app('docker').candidate == 'from-bob'

    def test_user_entry_replaces_the_whole_entry(self, modules):
        base = write_inventory(
            modules.home.joinpath('base.yml'),
            {'docker': {'managers': {'apt': None}, 'tags': ['containers'], 'category': ['dev']}},
        )
        write_inventory(modules.inventory_path, {'docker': {'managers': {'snap': None}}})
        register(modules, ('builtin-copy', base))

        docker = load(modules).get_app('docker')

        assert list(docker.managers) == ['snap']
        assert docker.tags == []
        assert docker.category == []
        assert docker.source == 'user'
        assert docker.hidden_sources == ['builtin-copy']

    def test_details_show_source_and_overrides(self, modules, monkeypatch, capsys):
        base = write_inventory(modules.home.joinpath('base.yml'), {'docker': {}})
        write_inventory(modules.inventory_path, {'docker': {}})
        register(modules, ('base', base))
        load(modules)

        run_cli(modules, monkeypatch, 'inv', 'list', '--details', '--all')

        out = capsys.readouterr().out
        assert '  source              user' in out
        assert '  overrides           base' in out

    def test_clash_between_sources_warns_on_every_run(self, modules, caplog):
        base = write_inventory(modules.home.joinpath('base.yml'), {'docker': {}})
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'docker': {}})
        register(modules, ('base', base), ('alice', alice))

        load(modules)
        load(modules)

        message = "App 'docker' is defined by several sources: using 'alice', hiding 'base'"
        assert caplog.text.count(message) == 2

    def test_user_definition_settles_a_clash(self, modules, caplog):
        base = write_inventory(modules.home.joinpath('base.yml'), {'docker': {}})
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'docker': {}})
        write_inventory(modules.inventory_path, {'docker': {}})
        register(modules, ('base', base), ('alice', alice))

        load(modules)

        assert 'defined by several sources' not in caplog.text

    def test_missing_source_is_skipped(self, modules, caplog):
        missing = modules.home.joinpath('gone.yml')
        write_inventory(modules.inventory_path, {'mytool': {}})
        register(modules, ('alice', missing))

        inventory = load(modules)

        assert f"Skipping inventory source 'alice': file not found at '{missing}'" in caplog.text
        assert [app.name for app in inventory.apps] == ['mytool']
        assert inventory.layers[0].status == 'missing'

    def test_unreadable_source_is_skipped(self, modules, caplog):
        broken = modules.home.joinpath('broken.yml')
        broken.write_text('apps: [unclosed\n')
        write_inventory(modules.inventory_path, {'mytool': {}})
        register(modules, ('broken', broken))

        inventory = load(modules)

        assert "Skipping inventory 'broken'" in caplog.text
        assert inventory.layers[0].status == 'invalid'
        assert inventory.get_app('mytool') is not None

    def test_invalid_entry_is_skipped_and_the_rest_of_the_layer_kept(self, modules, caplog):
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'neovim': {}, 'broken': {'tags': 'not-a-list'}})
        register(modules, ('alice', alice))

        inventory = load(modules)

        assert "Skipping app 'broken' in inventory 'alice'" in caplog.text
        assert inventory.get_app('neovim') is not None
        assert inventory.get_app('broken') is None

    def test_unresolved_dependency_blocks_only_that_app(self, modules, monkeypatch, caplog):
        write_inventory(modules.inventory_path, {
            'mytool': {'managers': {'brew': None}, 'dependencies': ['neovim']},
            'htop': {'managers': {'brew': None}},
        })
        api = load(modules)
        fake_brew(modules, monkeypatch)
        installed = []
        monkeypatch.setattr(api, '_install_via_named_manager', lambda app, manager_name, **kwargs: installed.append(app.name))

        status = api.install('mytool', 'htop')

        assert status.exit_code == 1
        assert installed == ['htop']
        assert "Failed 'mytool': depends on app(s) that no inventory defines: neovim" in caplog.text
        assert api.get_app('mytool') is not None

    def test_listing_leaves_a_missing_user_inventory_uncreated(self, modules, monkeypatch, capsys):
        base = write_inventory(modules.home.joinpath('base.yml'), {'htop': {}})
        modules.inventory_path.unlink()
        register(modules, ('base', base))
        load(modules)

        run_cli(modules, monkeypatch, 'inv', 'list', '--all')

        assert 'htop' in capsys.readouterr().out
        assert not modules.inventory_path.exists()


REPEATED_APP = HEADER + '''apps:
  docker:
    tags: [a]
  neovim: {}
  docker:
    tags: [b]
'''

REPEATED_KEY = HEADER + '''apps:
  mytool:
    managers:
      apt: {}
      apt: {}
  neovim: {}
'''


class TestRepeatedKeys:
    def alice(self, modules, text):
        path = modules.home.joinpath('alice.yml')
        path.write_text(text)
        return path

    def test_repeated_app_is_left_out_and_the_lower_layer_shows_through(self, modules, caplog):
        base = write_inventory(modules.home.joinpath('base.yml'), {'docker': {'tags': ['base']}})
        register(modules, ('base', base), ('alice', self.alice(modules, REPEATED_APP)))

        inventory = load(modules)

        docker = inventory.get_app('docker')
        assert (docker.source, docker.tags, docker.hidden_sources) == ('base', ['base'], [])
        assert inventory.get_app('neovim').source == 'alice'
        assert "Skipping app 'docker' in inventory 'alice' (~/alice.yml:3, :6): defined twice" in caplog.text
        [issue] = inventory.load_issues
        assert (issue.kind, issue.layer, issue.app) == ('entry-invalid', 'alice', 'docker')
        assert issue.extra['locations'] == ['~/alice.yml:3', '~/alice.yml:6']
        alice = inventory.layers[1]
        assert 'docker' not in alice.apps and 'docker' not in alice.excluded

    def test_repeated_key_invalidates_only_that_entry(self, modules, caplog):
        modules.inventory_path.write_text(REPEATED_KEY)

        inventory = load(modules)

        assert inventory.get_app('mytool') is None
        assert inventory.get_app('neovim') is not None
        location = f"{modules.utils.Config._display_path(modules.inventory_path)}:3"
        [issue] = inventory.load_issues
        assert issue.extra == {
            'reason': "repeats the key 'apt' in 'managers' at line 6 (first at line 5)",
            'locations': [location],
        }
        assert f"Skipping app 'mytool' in inventory 'user' ({location}): repeats the key 'apt'" in caplog.text

    def test_valid_entries_carry_their_location(self, modules):
        register(modules, ('alice', self.alice(modules, REPEATED_APP)))

        assert load(modules).get_app('neovim').location == '~/alice.yml:5'

    def test_excluded_repeated_app_is_only_logged_at_debug_level(self, modules, caplog):
        modules.utils.Config.data['INVENTORY_SOURCES'] = [
            modules.utils.InventorySource('alice', self.alice(modules, REPEATED_APP), exclude=('docker',)),
        ]

        inventory = load(modules)

        assert inventory.load_issues == []
        assert inventory.layers[0].unmatched == []
        records = [record for record in caplog.records if "Skipping app 'docker'" in record.getMessage()]
        assert records and all(record.levelname == 'DEBUG' for record in records)

    def test_strict_load_names_the_app_and_lines(self, modules):
        path = self.alice(modules, REPEATED_APP)

        with pytest.raises(ValueError, match=r"'docker' is defined more than once .* lines 3, 6"):
            modules.inventory.AppInventory().load(path, strict=True)


class TestProvenanceAndOrphans:
    def test_install_through_manager_records_provenance(self, modules, monkeypatch):
        base = write_inventory(modules.home.joinpath('base.yml'), {'htop': {'managers': {'brew': {'candidate': 'htop-pkg'}}}})
        register(modules, ('builtin-copy', base))
        api = load(modules)
        fake_brew(modules, monkeypatch)
        monkeypatch.setattr(api, '_install_via_named_manager', lambda app, manager_name, **kwargs: None)

        api.install('htop')

        record = api.state.record('htop')
        assert (record.installed, record.source, record.method, record.package) == (True, 'builtin-copy', 'brew', 'htop-pkg')
        assert record.manager == {'candidate': 'htop-pkg'}

    def test_install_through_custom_installer_records_provenance(self, modules, monkeypatch):
        write_inventory(modules.inventory_path, {'mytool': {'installers': {'linux': [{'cmd': ['true']}]}}})
        api = load(modules)
        monkeypatch.setattr(modules.managers.ut.Platform, 'detect_package_managers', lambda: [])
        monkeypatch.setattr(modules.managers.ut.Platform, 'host_install_tokens', lambda: {'linux'})
        monkeypatch.setattr(api, '_is_installed_via_path', lambda app: False)

        api.install('mytool')

        record = api.state.record('mytool')
        assert (record.installed, record.source, record.method, record.manager) == (True, 'user', 'linux', None)

    def test_state_follows_the_definition_to_another_layer(self, modules):
        base = write_inventory(modules.home.joinpath('base.yml'), {'docker': {}})
        register(modules, ('base', base))
        modules.state.StateStore().record_install('docker', source='base', method='apt', package='docker', manager={})
        write_inventory(modules.inventory_path, {'docker': {}})

        assert load(modules).get_app('docker').installed is True

    def test_switching_sources_keeps_install_state(self, modules):
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'docker': {}})
        bob = write_inventory(modules.home.joinpath('bob.yml'), {'docker': {}})
        modules.state.StateStore().record_install('docker', source='alice', method='apt', package='docker', manager={})
        register(modules, ('bob', bob))

        docker = load(modules).get_app('docker')

        assert docker.installed is True
        assert docker.source == 'bob'

    def test_orphans_follow_every_list(self, modules, monkeypatch, capsys):
        modules.state.StateStore().record_install('neovim', source='alice', method='apt', package='neovim', manager={})
        write_inventory(modules.inventory_path, {'htop': {}})
        inventory = load(modules)
        assert [record.name for record in inventory.orphans] == ['neovim']

        for args in (['inv'], ['inv', 'list', '--all'], ['inv', 'list', '--details'], ['inv', 'list', '--all-methods']):
            run_cli(modules, monkeypatch, *args)
            assert "[!] 1 orphaned app: neovim (installed from 'alice' via apt)" in capsys.readouterr().err

    def test_unregistered_source_turns_installed_apps_into_orphans(self, modules, monkeypatch, capsys):
        # helix: an app that no bundled inventory defines either.
        modules.utils.Config.load()
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'helix': {}})
        modules.utils.Config.add_source('alice', alice)
        modules.state.StateStore().record_install('helix', source='alice', method='apt', package='helix', manager={})
        load(modules)

        run_cli(modules, monkeypatch, 'inv', 'source', 'rm', 'alice')
        load(modules)
        run_cli(modules, monkeypatch, 'inv')

        assert "helix (installed from 'alice' via apt)" in capsys.readouterr().err
        assert alice.exists()

    def test_orphan_installed_with_a_manager_can_be_uninstalled(self, modules, monkeypatch):
        modules.state.StateStore().record_install('neovim', source='alice', method='apt', package='neovim-pkg', manager={'repo': 'x'})
        api = load(modules)
        monkeypatch.setattr(modules.managers.Apt, 'available_on_host', classmethod(lambda cls: True))
        calls = []
        monkeypatch.setattr(api, '_uninstall_via_manager_settings', lambda *args, **kwargs: calls.append((args, kwargs)))

        assert api.uninstall('neovim').exit_code == 0

        assert calls[0][0] == ('apt', {'repo': 'x'}, 'neovim-pkg')
        assert api.state.record('neovim') is None
        assert api.orphans == []

    def test_orphan_installed_with_a_custom_installer_is_left_alone(self, modules, monkeypatch, caplog):
        modules.state.StateStore().record_install('mytool', source='user', method='script')
        api = load(modules)
        before = api.state.path.read_text()
        monkeypatch.setattr(api, '_uninstall_via_manager_settings', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('must not run')))

        api.uninstall('mytool')

        assert "'mytool': no inventory defines it; it was installed from 'user' through 'script'" in caplog.text
        assert api.state.path.read_text() == before
        assert [record.name for record in api.orphans] == ['mytool']

    def test_uninstall_uses_the_recorded_manager(self, modules, monkeypatch):
        modules.state.StateStore().record_install('docker', source='builtin', method='apt', package='docker.io', manager={})
        write_inventory(modules.inventory_path, {'docker': {'managers': {'snap': None}}})
        api = load(modules)
        monkeypatch.setattr(modules.managers.Apt, 'available_on_host', classmethod(lambda cls: True))
        calls = []
        monkeypatch.setattr(api, '_uninstall_via_manager_settings', lambda *args, **kwargs: calls.append(args))
        monkeypatch.setattr(api, '_uninstall_via_named_manager', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('must use the record')))

        api.uninstall('docker')

        assert calls == [('apt', {}, 'docker.io')]
        assert api.state.record('docker') == modules.state.InstallRecord('docker', False)

    def test_custom_installer_from_a_replaced_definition_is_not_run(self, modules, monkeypatch, caplog):
        modules.state.StateStore().record_install('mytool', source='alice', method='linux')
        write_inventory(modules.inventory_path, {'mytool': {'uninstallers': {'linux': [{'cmd': ['false']}]}}})
        api = load(modules)
        monkeypatch.setattr(api, '_run_uninstaller', lambda app, name: (_ for _ in ()).throw(AssertionError('must not run')))

        api.uninstall('mytool')

        assert "'mytool' was installed from 'alice' through 'linux', but is now defined by 'user'" in caplog.text
        assert api.state.record('mytool').installed is True

    def test_custom_installer_from_the_same_layer_runs_its_uninstaller(self, modules, monkeypatch):
        modules.state.StateStore().record_install('mytool', source='user', method='linux')
        write_inventory(modules.inventory_path, {'mytool': {'uninstallers': {'linux': [{'cmd': ['true']}]}}})
        api = load(modules)
        ran = []
        monkeypatch.setattr(api, '_run_uninstaller', lambda app, name: ran.append(name) or 0)

        api.uninstall('mytool')

        assert ran == ['linux']
        assert api.state.record('mytool').installed is False

    def test_uninstall_without_record_selects_from_definition(self, modules, monkeypatch):
        write_inventory(modules.inventory_path, {'htop': {'managers': {'brew': None}}})
        api = load(modules)
        fake_brew(modules, monkeypatch, installed=True)
        calls = []
        monkeypatch.setattr(api, '_uninstall_via_named_manager', lambda app, manager_name, **kwargs: calls.append(manager_name))

        api.uninstall('htop')

        assert calls == ['brew']


class TestEditTargets:
    SOURCE = 'mytool:\n  candidate: mytool\n'

    def _source(self, modules, text=None, name='item.yml'):
        path = modules.home.joinpath(name)
        path.write_text(text or self.SOURCE)
        return path

    def test_first_add_creates_the_user_inventory(self, modules, monkeypatch, caplog):
        modules.inventory_path.unlink()
        load(modules)

        run_cli(modules, monkeypatch, 'inv', 'add', '--source', str(self._source(modules)))

        assert modules.inventory_path.read_text().startswith(HEADER)
        assert modules.main.INVENTORY.get_app('mytool').source == 'user'

    def test_inventory_option_targets_another_file(self, modules, monkeypatch):
        alice = write_inventory(modules.home.joinpath('shared', 'alice.yml'), {})
        before = modules.inventory_path.read_text()

        run_cli(modules, monkeypatch, 'inv', 'add', '--source', str(self._source(modules)), '--inventory', str(alice))

        assert 'mytool' in yaml.safe_load(alice.read_text())['apps']
        assert modules.inventory_path.read_text() == before

    @pytest.mark.parametrize('use_link', [False, True])
    def test_builtin_inventory_is_refused(self, modules, monkeypatch, caplog, use_link):
        target = modules.utils.Config.BUILTIN_INVENTORY_PATH
        before = target.read_text()
        if use_link:
            link = modules.home.joinpath('link.yml')
            os.symlink(target, link)
            target = link

        run_cli(modules, monkeypatch, 'inv', 'rm', 'git', '--force', '--inventory', str(target))

        assert 'The built-in inventory is read-only' in caplog.text
        assert modules.utils.Config.BUILTIN_INVENTORY_PATH.read_text() == before

    def test_missing_or_foreign_inventory_option_is_refused(self, modules, monkeypatch, caplog):
        notes = modules.home.joinpath('notes.yml')
        notes.write_text('apps: {}\n')

        run_cli(modules, monkeypatch, 'inv', 'rm', 'x', '--inventory', str(modules.home.joinpath('nope.yml')))
        run_cli(modules, monkeypatch, 'inv', 'rm', 'x', '--inventory', str(notes))

        assert 'Inventory file not found' in caplog.text
        assert 'Not an Aplet inventory file' in caplog.text
        assert notes.read_text() == 'apps: {}\n'

    def test_adding_an_app_from_a_source_reports_the_override(self, modules, monkeypatch, caplog):
        base = write_inventory(modules.home.joinpath('base.yml'), {'mytool': {}})
        register(modules, ('base', base))
        load(modules)

        run_cli(modules, monkeypatch, 'inv', 'add', '--source', str(self._source(modules)))

        assert "'mytool' in your user inventory overrides the definition from 'base'" in caplog.text
        assert modules.main.INVENTORY.get_app('mytool').source == 'user'

    def test_force_is_needed_only_within_the_same_file(self, modules, monkeypatch, caplog):
        write_inventory(modules.inventory_path, {'mytool': {'candidate': 'old'}})
        load(modules)
        source = self._source(modules)

        run_cli(modules, monkeypatch, 'inv', 'add', '--source', str(source))
        assert 'already defined in your user inventory' in caplog.text
        assert modules.main.INVENTORY.get_app('mytool').candidate == 'old'

        run_cli(modules, monkeypatch, 'inv', 'add', '--source', str(source), '--force')
        assert modules.main.INVENTORY.get_app('mytool').candidate == 'mytool'

    def test_removing_an_app_that_only_a_source_defines(self, modules, monkeypatch, caplog):
        base = write_inventory(modules.home.joinpath('base.yml'), {'htop': {}})
        register(modules, ('base', base))
        load(modules)
        before = (base.read_text(), modules.inventory_path.read_text())

        run_cli(modules, monkeypatch, 'inv', 'rm', 'htop', '--force')

        assert "'htop' is defined by 'base', not by your user inventory; nothing was removed" in caplog.text
        assert (base.read_text(), modules.inventory_path.read_text()) == before

    def test_removing_an_override_reports_the_active_definition(self, modules, monkeypatch, caplog):
        base = write_inventory(modules.home.joinpath('base.yml'), {'docker': {}})
        write_inventory(modules.inventory_path, {'docker': {}})
        register(modules, ('base', base))
        load(modules)

        run_cli(modules, monkeypatch, 'inv', 'rm', 'docker', '--force')

        assert "The definition of 'docker' from 'base' is now active" in caplog.text
        assert modules.main.INVENTORY.get_app('docker').source == 'base'
        assert 'docker' not in yaml.safe_load(modules.inventory_path.read_text())['apps']


class TestSourceCommands:
    def test_source_add_registers_with_highest_source_priority(self, modules, monkeypatch, capsys):
        modules.utils.Config.load()
        alice = write_inventory(modules.home.joinpath('shared', 'alice.yml'), {'neovim': {}})

        run_cli(modules, monkeypatch, 'inv', 'source', 'add', 'alice', str(alice))
        load(modules)
        run_cli(modules, monkeypatch, 'inv', 'source', 'list')

        out = capsys.readouterr().out
        assert [source.name for source in modules.utils.Config.sources()] == ['builtin', 'alice']
        assert out.index('builtin') < out.index('alice') < out.index('user')
        assert '(1 apps, loaded)' in out
        assert modules.main.INVENTORY.get_app('neovim').source == 'alice'

    def test_source_add_duplicate_name_leaves_config_unchanged(self, modules, monkeypatch, caplog):
        modules.utils.Config.load()
        other = write_inventory(modules.home.joinpath('other.yml'), {})

        run_cli(modules, monkeypatch, 'inv', 'source', 'add', 'builtin', str(other))

        assert "Inventory source name 'builtin' is already in use" in caplog.text
        assert not modules.utils.Config.FILE.exists()

    def test_source_add_rejects_files_without_the_header(self, modules, monkeypatch, caplog):
        modules.utils.Config.load()
        notes = modules.home.joinpath('notes.yml')
        notes.write_text('apps: {}\n')

        run_cli(modules, monkeypatch, 'inv', 'source', 'add', 'notes', str(notes))

        assert f"Not an Aplet inventory file: '{notes}'" in caplog.text
        assert not modules.utils.Config.FILE.exists()

    def test_source_rm_builtin_hides_builtin_apps_and_orphans_installed_ones(self, modules, monkeypatch):
        modules.utils.Config.load()
        assert load(modules).get_app('git').source == 'builtin'
        modules.state.StateStore().record_install('git', source='builtin', method='apt', package='git', manager={})

        run_cli(modules, monkeypatch, 'inv', 'source', 'rm', 'builtin')
        inventory = load(modules)

        assert inventory.apps == []
        assert [record.name for record in inventory.orphans] == ['git']

    def test_source_list_reports_missing_files_and_user_inventory(self, modules, monkeypatch, capsys):
        register(modules, ('alice', modules.home.joinpath('gone.yml')))
        modules.inventory_path.unlink()
        load(modules)

        run_cli(modules, monkeypatch, 'inv', 'source', 'list')

        out = capsys.readouterr().out
        assert 'file not found' in out
        assert 'not created yet' in out
