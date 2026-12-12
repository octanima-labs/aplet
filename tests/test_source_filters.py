"""Tests for inventory source filters, combined source lists, and disabled sources."""

import json
import logging
import sys

import pytest
import yaml


HEADER = '### APLET INVENTORY ###\n'


def write_inventory(path, apps):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(HEADER + yaml.safe_dump({'apps': apps}, sort_keys=False))
    return path


def system_config(modules):
    if sys.platform == 'win32':
        path = modules.home.joinpath('ProgramData', 'aplet', 'config.yaml')
    else:
        path = modules.home.joinpath('etc', 'xdg', 'aplet', 'config.yaml')
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def user_config(modules):
    path = modules.utils.Config.FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def user_sources(modules):
    return (yaml.safe_load(modules.utils.Config.FILE.read_text()) or {}).get('INVENTORY_SOURCES')


def register(modules, *sources):
    """Set the configured sources: ``(name, path)`` pairs or ``(name, path, options)`` triples."""
    modules.utils.Config.data['INVENTORY_SOURCES'] = [
        modules.utils.InventorySource(source[0], source[1], **(source[2] if len(source) > 2 else {}))
        for source in sources
    ]


def exclude_from_user(modules, *patterns):
    modules.utils.Config.data['USER_INVENTORY'] = {'exclude': list(patterns)}


def load(modules):
    inventory = modules.inventory.AppInventory().load()
    modules.main.INVENTORY = inventory
    return inventory


def fake_brew(modules, monkeypatch):
    monkeypatch.setattr(modules.managers.ut.Platform, 'detect_package_managers', lambda: ['brew'])
    monkeypatch.setattr(modules.managers.Brew, 'is_installed_target', staticmethod(lambda target_mgr, candidate: False))


@pytest.fixture
def editor(modules, monkeypatch):
    """Replace the embedded editor; ``editor.script(text, validator)`` returns the outcome."""
    import edital

    class ScriptedEditor:
        def __init__(self):
            self.script = lambda text, validator: edital.EditResult('cancelled')

        def __call__(self, text, *, title, validator=None):
            return self.script(text, validator)

    scripted = ScriptedEditor()
    monkeypatch.setattr(edital, 'edit_text', scripted)
    monkeypatch.setattr(modules.main, '_require_terminal', lambda: True)
    return scripted


class TestCombinedSourceList:
    def test_system_and_user_sources_combine(self, modules):
        company = write_inventory(modules.home.joinpath('company.yml'), {})
        alice = write_inventory(modules.home.joinpath('alice.yml'), {})
        system_config(modules).write_text(
            f'INVENTORY_SOURCES:\n  - name: company\n    path: {company}\nPREFERENCE: [apt]\n'
        )
        user_config(modules).write_text(f'INVENTORY_SOURCES:\n  - name: alice\n    path: {alice}\nPREFERENCE: [flatpak]\n')

        data = modules.utils.Config.load()

        assert [source.name for source in modules.utils.Config.sources()] == ['builtin', 'company', 'alice']
        assert data['PREFERENCE'] == ['flatpak']

    def test_user_field_replaces_the_system_value_and_keeps_the_position(self, modules):
        system_config(modules).write_text(
            'INVENTORY_SOURCES:\n  - name: company\n    path: /srv/company.yml\n    exclude: [steam]\n'
        )
        user_config(modules).write_text('INVENTORY_SOURCES:\n  - name: company\n    exclude: [docker]\n')

        modules.utils.Config.load()

        sources = modules.utils.Config.sources()
        assert [source.name for source in sources] == ['builtin', 'company']
        assert sources[1].exclude == ('docker',)

    def test_changed_path_of_a_system_source_is_rejected(self, modules, monkeypatch, caplog):
        system_config(modules).write_text('INVENTORY_SOURCES:\n  - name: company\n    path: /srv/company.yml\n')
        user_config(modules).write_text('INVENTORY_SOURCES:\n  - name: company\n    path: ~/company.yml\n')
        monkeypatch.setattr(modules.utils.Config, 'data', {})
        monkeypatch.setattr(modules.main, 'INVENTORY', None)

        assert modules.main.main(['inv']) == 1

        assert "'company'" in caplog.text
        assert "'path'" in caplog.text
        assert 'Fix it with: aplet conf' in caplog.text

    def test_identical_copied_path_is_accepted(self, modules):
        system_config(modules).write_text('INVENTORY_SOURCES:\n  - name: company\n    path: /srv/company.yml\n')
        user_config(modules).write_text(
            'INVENTORY_SOURCES:\n  - name: builtin\n    path: builtin\n  - name: company\n    path: /srv/company.yml\n'
        )

        modules.utils.Config.load()

        assert [source.name for source in modules.utils.Config.sources()] == ['builtin', 'company']

    @pytest.mark.parametrize(
        ('text', 'message'),
        [
            ('INVENTORY_SOURCES:\n  - name: family\n    path: ~/f.yml\n    exlude: [steam]\n',
             "'exlude' is not a valid field of inventory source 'family'"),
            ('INVENTORY_SOURCES:\n  - name: family\n    path: ~/f.yml\n    include: []\n', "exclude: ['*']"),
            ('INVENTORY_SOURCES:\n  - name: family\n    path: ~/f.yml\n    include: steam\n', "'include' of inventory source 'family'"),
            ('INVENTORY_SOURCES:\n  - name: family\n    path: ~/f.yml\n    exclude: [""]\n', "'exclude' of inventory source 'family'"),
            ('INVENTORY_SOURCES:\n  - name: family\n    path: ~/f.yml\n    enabled: "yes"\n', "'enabled' of inventory source 'family'"),
            ('INVENTORY_SOURCES:\n  - name: family\n    exclude: [steam]\n', "Inventory source 'family' needs a 'path'"),
            ('USER_INVENTORY:\n  include: [mytool]\n', "accepts only 'exclude'"),
            ('USER_INVENTORY:\n  exclude: mytool\n', "'USER_INVENTORY.exclude'"),
        ],
    )
    def test_invalid_source_settings_are_rejected(self, modules, text, message):
        user_config(modules).write_text(text)

        with pytest.raises(modules.utils.ConfigError) as exc:
            modules.utils.Config.load()

        assert message in exc.value.reason

    def test_editor_reports_an_unknown_source_field(self, modules, editor):
        import edital

        messages = []

        def reject(text, validator):
            messages.append(validator('INVENTORY_SOURCES:\n  - name: family\n    path: ~/f.yml\n    exlude: [steam]\n'))
            return edital.EditResult('cancelled')

        editor.script = reject

        modules.main.main(['conf'])

        assert "'exlude' is not a valid field of inventory source 'family'" in messages[0]
        assert not modules.utils.Config.FILE.exists()

    def test_user_inventory_exclusions_default_to_none(self, modules):
        modules.utils.Config.load()

        assert modules.utils.Config.user_inventory_exclude() == ()

        user_config(modules).write_text('USER_INVENTORY:\n  exclude: [mytool]\n')
        modules.utils.Config.load()

        assert modules.utils.Config.user_inventory_exclude() == ('mytool',)


class TestSourceCommands:
    def test_add_keeps_the_filters_of_other_entries(self, modules, monkeypatch):
        alice = write_inventory(modules.home.joinpath('shared', 'alice.yml'), {})
        user_config(modules).write_text('INVENTORY_SOURCES:\n  - name: builtin\n    exclude: [docker]\n')
        modules.utils.Config.load()
        load(modules)

        assert modules.main.main(['inv', 'source', 'add', 'alice', str(alice)]) == 0

        assert user_sources(modules) == [
            {'name': 'builtin', 'exclude': ['docker']},
            {'name': 'alice', 'path': '~/shared/alice.yml'},
        ]

    def test_rm_builtin_disables_it_and_keeps_its_filters(self, modules, capsys):
        user_config(modules).write_text('INVENTORY_SOURCES:\n  - name: builtin\n    exclude: [docker]\n')
        modules.utils.Config.load()
        load(modules)

        assert modules.main.main(['inv', 'source', 'rm', 'builtin']) == 0
        inventory = load(modules)
        modules.main.main(['inv', 'source', 'list'])

        assert user_sources(modules) == [{'name': 'builtin', 'exclude': ['docker'], 'enabled': False}]
        assert inventory.apps == []
        assert '(disabled)' in capsys.readouterr().out

    def test_add_enables_builtin_again(self, modules, caplog):
        user_config(modules).write_text('INVENTORY_SOURCES:\n  - name: builtin\n    enabled: false\n')
        modules.utils.Config.load()
        load(modules)

        assert modules.main.main(['inv', 'source', 'add', 'builtin']) == 0

        assert "Enabled inventory source 'builtin'" in caplog.text
        assert user_sources(modules) is None
        assert load(modules).get_app('git') is not None

    def test_add_enables_a_source_the_system_disables(self, modules):
        games = write_inventory(modules.home.joinpath('games.yml'), {'supertux': {}})
        system_config(modules).write_text(f'INVENTORY_SOURCES:\n  - name: games\n    path: {games}\n    enabled: false\n')
        modules.utils.Config.load()
        assert load(modules).get_app('supertux') is None

        assert modules.main.main(['inv', 'source', 'add', 'games', str(games)]) == 0

        assert user_sources(modules) == [{'name': 'games', 'enabled': True}]
        assert load(modules).get_app('supertux').source == 'games'

    def test_add_of_a_disabled_source_rejects_another_path(self, modules, caplog):
        games = write_inventory(modules.home.joinpath('games.yml'), {})
        other = write_inventory(modules.home.joinpath('other.yml'), {})
        system_config(modules).write_text(f'INVENTORY_SOURCES:\n  - name: games\n    path: {games}\n    enabled: false\n')
        modules.utils.Config.load()
        load(modules)

        modules.main.main(['inv', 'source', 'add', 'games', str(other)])

        assert "its path cannot change" in caplog.text
        assert not modules.utils.Config.FILE.exists()

    def test_rm_of_a_user_source_drops_its_entry(self, modules, caplog):
        alice = write_inventory(modules.home.joinpath('alice.yml'), {})
        user_config(modules).write_text(
            f'# mine\nINVENTORY_SOURCES:\n  - name: alice\n    path: {alice}\n    exclude: [docker]\n'
        )
        modules.utils.Config.load()
        load(modules)

        assert modules.main.main(['inv', 'source', 'rm', 'alice']) == 0

        assert "Unregistered inventory source 'alice'" in caplog.text
        assert user_sources(modules) is None
        assert '# mine' in modules.utils.Config.FILE.read_text()
        assert alice.exists()

    def test_source_commands_never_copy_system_entries(self, modules):
        company = write_inventory(modules.home.joinpath('company.yml'), {})
        alice = write_inventory(modules.home.joinpath('alice.yml'), {})
        system_config(modules).write_text(f'INVENTORY_SOURCES:\n  - name: company\n    path: {company}\n')
        modules.utils.Config.load()

        modules.utils.Config.add_source('alice', alice)
        modules.utils.Config.remove_source('company')

        assert [entry['name'] for entry in user_sources(modules)] == ['alice', 'company']
        assert user_sources(modules)[1] == {'name': 'company', 'enabled': False}

    def test_list_shows_excluded_counts(self, modules, capsys):
        base = write_inventory(modules.home.joinpath('base.yml'), {'docker': {}, 'htop': {}, 'git': {}})
        write_inventory(modules.inventory_path, {'mytool': {}, 'old': {}})
        register(modules, ('base', base, {'exclude': ('docker',)}))
        exclude_from_user(modules, 'old')
        load(modules)

        modules.main.main(['inv', 'source', 'list'])

        out = capsys.readouterr().out
        assert '(3 apps, 1 excluded, loaded)' in out
        assert '(2 apps, 1 excluded, loaded)' in out


class TestFiltering:
    def test_exclude_with_globs(self, modules):
        base = write_inventory(
            modules.home.joinpath('base.yml'), {'docker': {}, 'vscode': {}, 'vscode-insiders': {}, 'htop': {}},
        )
        register(modules, ('base', base, {'exclude': ('docker', 'vscode*')}))

        inventory = load(modules)

        assert [app.name for app in inventory.apps] == ['htop']
        assert sorted(inventory.layers[0].excluded) == ['docker', 'vscode', 'vscode-insiders']

    def test_include_selects_apps(self, modules):
        family = write_inventory(modules.home.joinpath('family.yml'), {'neovim': {}, 'python-poetry': {}, 'steam': {}})
        register(modules, ('family', family, {'include': ('neovim', 'python-*')}))

        assert [app.name for app in load(modules).apps] == ['neovim', 'python-poetry']

    def test_exclude_wins_over_include(self, modules):
        family = write_inventory(modules.home.joinpath('family.yml'), {'python-poetry': {}, 'python-black': {}})
        register(modules, ('family', family, {'include': ('python-*',), 'exclude': ('python-poetry',)}))

        assert [app.name for app in load(modules).apps] == ['python-black']

    def test_patterns_are_case_sensitive(self, modules):
        family = write_inventory(modules.home.joinpath('family.yml'), {'neovim': {}, 'Bat': {}})
        register(modules, ('family', family, {'include': ('Neovim', 'b?t', '[B]at')}))

        assert [app.name for app in load(modules).apps] == ['Bat']

    def test_lower_definition_shows_through_without_a_clash(self, modules, caplog):
        base = write_inventory(modules.home.joinpath('base.yml'), {'docker': {'candidate': 'from-base'}})
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'docker': {'candidate': 'from-alice'}})
        register(modules, ('base', base), ('alice', alice, {'exclude': ('docker',)}))

        docker = load(modules).get_app('docker')

        assert (docker.source, docker.candidate, docker.hidden_sources) == ('base', 'from-base', [])
        assert 'defined by several sources' not in caplog.text

    def test_clash_warning_suggests_excluding(self, modules, caplog):
        base = write_inventory(modules.home.joinpath('base.yml'), {'docker': {}})
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'docker': {}})
        register(modules, ('base', base), ('alice', alice))

        load(modules)

        assert 'exclude it from a source' in caplog.text

    def test_user_exclusion_shows_the_upstream_definition(self, modules):
        base = write_inventory(modules.home.joinpath('base.yml'), {'docker': {'candidate': 'upstream'}})
        write_inventory(modules.inventory_path, {'docker': {'candidate': 'mine'}, 'mytool': {}})
        register(modules, ('base', base))
        exclude_from_user(modules, 'docker', 'mytool')

        inventory = load(modules)

        assert inventory.get_app('docker').candidate == 'upstream'
        assert inventory.get_app('mytool') is None
        assert 'mytool' in yaml.safe_load(modules.inventory_path.read_text())['apps']

    def test_disabled_source_is_not_loaded(self, modules):
        games = write_inventory(modules.home.joinpath('games.yml'), {'supertux': {}})
        register(modules, ('games', games, {'enabled': False}))

        inventory = load(modules)

        assert inventory.get_app('supertux') is None
        assert [layer.name for layer in inventory.layers] == ['user']

    def test_app_excluded_everywhere_cannot_be_installed(self, modules, caplog):
        base = write_inventory(modules.home.joinpath('base.yml'), {'steam': {'managers': {'brew': None}}})
        register(modules, ('base', base, {'exclude': ('steam',)}))
        api = load(modules)

        assert api.install('steam').exit_code == 1

        assert 'no inventory defines it' in caplog.text

    def test_excluded_app_provides_no_manager(self, modules):
        base = write_inventory(modules.home.joinpath('base.yml'), {'flatpak': {'managers': {'pacman': None}}})
        register(modules, ('base', base))
        assert load(modules).manager_provider('flatpak') is not None

        register(modules, ('base', base, {'exclude': ('flatpak',)}))

        assert load(modules).manager_provider('flatpak') is None

    def test_excluded_dependency_names_the_excluding_layer(self, modules, monkeypatch, caplog):
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'neovim': {'managers': {'brew': None}}})
        write_inventory(modules.inventory_path, {'mytool': {'managers': {'brew': None}, 'dependencies': ['neovim']}})
        register(modules, ('alice', alice, {'exclude': ('neovim',)}))
        api = load(modules)
        fake_brew(modules, monkeypatch)

        assert api.install('mytool').exit_code == 1

        assert "depends on 'neovim', which 'alice' excludes" in caplog.text
        assert 'no inventory defines: neovim' not in caplog.text

    def test_excluded_invalid_entry_is_skipped_quietly(self, modules, caplog):
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'neovim': {}, 'broken': {'tags': 'not-a-list'}})
        register(modules, ('alice', alice, {'exclude': ('broken',)}))

        inventory = load(modules)

        skipped = [record for record in caplog.records if "Skipping app 'broken'" in record.getMessage()]
        assert skipped and all(record.levelno == logging.DEBUG for record in skipped)
        assert inventory.layers[0].unmatched == []


class TestExcludedUninstall:
    UNINSTALLER = {'uninstallers': {'linux': [{'cmd': ['true']}]}}

    def test_orphaned_excluded_app_uses_its_custom_uninstaller(self, modules, monkeypatch, capsys):
        write_inventory(modules.inventory_path, {'mytool': self.UNINSTALLER})
        modules.state.StateStore().record_install('mytool', source='user', method='linux')
        exclude_from_user(modules, 'mytool')
        api = load(modules)
        assert [record.name for record in api.orphans] == ['mytool']
        modules.main.main(['inv'])
        assert "mytool (installed from 'user' via linux; excluded by 'user')" in capsys.readouterr().err
        ran = []
        monkeypatch.setattr(api, '_run_uninstaller', lambda app, name: ran.append((app.source, name)) or 0)

        assert api.uninstall('mytool').exit_code == 0

        assert ran == [('user', 'linux')]
        assert api.state.record('mytool').installed is False
        assert api.orphans == []
        assert load(modules).orphans == []

    def test_excluded_override_uninstalls_with_the_recorded_layer(self, modules, monkeypatch):
        base = write_inventory(modules.home.joinpath('base.yml'), {'docker': {'uninstallers': {'macos': [{'cmd': ['false']}]}}})
        write_inventory(modules.inventory_path, {'docker': self.UNINSTALLER})
        register(modules, ('base', base))
        modules.state.StateStore().record_install('docker', source='user', method='linux')
        exclude_from_user(modules, 'docker')
        api = load(modules)
        assert api.get_app('docker').source == 'base'
        ran = []
        monkeypatch.setattr(api, '_run_uninstaller', lambda app, name: ran.append((app.source, name)) or 0)

        assert api.uninstall('docker').exit_code == 0

        assert ran == [('user', 'linux')]
        assert api.state.record('docker').installed is False
        assert api.get_app('docker').source == 'base'

    def test_json_orphans_name_the_excluding_layer(self, modules, capsys):
        write_inventory(modules.inventory_path, {'mytool': self.UNINSTALLER})
        modules.state.StateStore().record_install('mytool', source='user', method='linux')
        exclude_from_user(modules, 'mytool')
        load(modules)

        modules.main.main(['inv', 'list', '--json'])

        orphans = json.loads(capsys.readouterr().out)['result']['orphans']
        assert orphans == [
            {'name': 'mytool', 'source': 'user', 'method': 'linux', 'package': None, 'excluded_by': ['user']}
        ]


class TestUnmatchedPatterns:
    def test_source_list_warns_about_unmatched_patterns(self, modules, caplog):
        base = write_inventory(modules.home.joinpath('base.yml'), {'docker': {}})
        register(modules, ('base', base, {'exclude': ('dokcer', 'docker')}))
        exclude_from_user(modules, 'ghost')
        load(modules)

        modules.main.main(['inv', 'source', 'list'])

        assert "Filter pattern 'dokcer' of 'base' matches no app" in caplog.text
        assert "Filter pattern 'ghost' of 'user' matches no app" in caplog.text
        assert "pattern 'docker'" not in caplog.text

    def test_other_commands_stay_quiet(self, modules, caplog):
        base = write_inventory(modules.home.joinpath('base.yml'), {'docker': {}})
        register(modules, ('base', base, {'exclude': ('dokcer',)}))
        load(modules)

        modules.main.main(['inv'])

        assert 'matches no app' not in caplog.text

    def test_missing_layer_patterns_are_not_reported(self, modules, caplog):
        register(modules, ('base', modules.home.joinpath('gone.yml'), {'exclude': ('dokcer',)}))
        load(modules)

        modules.main.main(['inv', 'source', 'list'])

        assert 'matches no app' not in caplog.text

    def test_conf_warns_after_an_accepted_edit(self, modules, editor, caplog):
        import edital

        editor.script = lambda text, validator: edital.EditResult(
            'accepted', 'INVENTORY_SOURCES:\n  - name: builtin\n    exclude: [dokcer]\n'
        )

        assert modules.main.main(['conf']) == 0

        assert "Filter pattern 'dokcer' of 'builtin' matches no app" in caplog.text


class TestEffectiveSourceFields:
    def test_each_source_field_has_its_origin(self, modules, capsys):
        system_config(modules).write_text('INVENTORY_SOURCES:\n  - name: company\n    path: /srv/company.yml\n')
        user_config(modules).write_text('INVENTORY_SOURCES:\n  - name: company\n    exclude: [docker]\n')

        assert modules.main.main(['conf', '-r']) == 0

        lines = {line.split()[0]: line for line in capsys.readouterr().out.splitlines() if line.strip()}
        assert lines['INVENTORY_SOURCES.builtin.path'].endswith('(default)')
        assert lines['INVENTORY_SOURCES.company.path'].endswith('(system)')
        assert lines['INVENTORY_SOURCES.company.exclude'].endswith('(user)')
        assert lines['USER_INVENTORY.exclude'].endswith('(default)')
        keys = list(lines)
        assert keys.index('INVENTORY_SOURCES.builtin.path') < keys.index('INVENTORY_SOURCES.company.path')
