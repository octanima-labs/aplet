"""Tests for the TUI's Settings: the configuration APIs behind it, the draft, and the screens.

Screens run headless through Textual's Pilot; no package manager, installer,
or sudo ever runs.
"""

import asyncio
import importlib
import sys
from pathlib import Path

import pytest
import yaml

# Slow Pilot-driven screens; the pre-push hook skips them unless the push touches the TUI.
pytestmark = pytest.mark.tui


HEADER = '### APLET INVENTORY ###\n'


def system_config(modules) -> Path:
    if sys.platform == 'win32':
        path = modules.home.joinpath('ProgramData', 'aplet', 'config.yaml')
    else:
        path = modules.home.joinpath('etc', 'xdg', 'aplet', 'config.yaml')
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def user_config(modules) -> Path:
    path = modules.utils.Config.FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def write_inventory(path: Path, apps: dict | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(HEADER + yaml.safe_dump({'apps': apps or {}}, sort_keys=False))
    return path


def saved(modules) -> dict:
    return yaml.safe_load(modules.utils.Config.FILE.read_text()) or {}


# Configuration APIs


class TestUserValues:
    def test_only_what_the_user_file_sets(self, modules):
        system_config(modules).write_text(
            'INVENTORY_SOURCES:\n  - {name: company, path: /srv/company.yml}\nHIDDEN_APPS: [tag:beta]\n'
        )
        user_config(modules).write_text(
            'INVENTORY_SOURCES:\n  - {name: alice, path: ~/alice.yml}\n  - {name: company, exclude: [docker]}\n'
            "VERSIONS: {nodejs: '20'}\n"
        )
        modules.utils.Config.load()

        values, lower = modules.utils.Config.user_values()

        assert values == {
            'INVENTORY_SOURCES': [{'name': 'alice', 'path': '~/alice.yml'}, {'name': 'company', 'exclude': ['docker']}],
            'VERSIONS': {'nodejs': '20'},
        }
        assert lower == {'builtin', 'company'}


class TestPreview:
    def test_changes_apply_in_memory_only(self, modules):
        user_config(modules).write_text('# mine\nOUTPUT_LINES: 12\n')
        modules.utils.Config.load()
        before = modules.utils.Config.FILE.read_text()

        preview = modules.utils.Config.preview({'HIDDEN_APPS': ['docker'], 'VERSIONS.nodejs': '20'})

        assert preview.settings['HIDDEN_APPS'] == ['docker']
        assert preview.settings['VERSIONS'] == {'nodejs': '20'}
        assert preview.origin('HIDDEN_APPS') == 'user'
        assert preview.origin('PREFERENCE') == 'default'
        assert modules.utils.Config.FILE.read_text() == before
        assert modules.utils.Config.data['HIDDEN_APPS'] == []

    def test_origins_of_source_fields(self, modules):
        system_config(modules).write_text(
            'INVENTORY_SOURCES:\n  - {name: company, path: /srv/company.yml, exclude: [steam]}\n'
        )
        user_config(modules).write_text('INVENTORY_SOURCES:\n  - {name: company, exclude: [docker]}\n')
        modules.utils.Config.load()

        preview = modules.utils.Config.preview()

        assert preview.origin('INVENTORY_SOURCES.company') == 'system'
        assert preview.origin('INVENTORY_SOURCES.company.exclude') == 'user'
        assert preview.origin('INVENTORY_SOURCES.builtin') == 'default'

    def test_removed_values_show_what_applies_again(self, modules):
        system_config(modules).write_text(
            "INVENTORY_SOURCES:\n  - {name: company, path: /srv/company.yml, exclude: [steam]}\n"
            "DEFAULT_PACKAGE_MANAGER: flatpak\nVERSIONS: {httpie: '3.2.4'}\nHIDDEN_APPS: ['tag:beta']\n"
        )
        user_config(modules).write_text(
            "INVENTORY_SOURCES:\n  - {name: company, exclude: [docker]}\n"
            "DEFAULT_PACKAGE_MANAGER: pacman\nVERSIONS: {httpie: '9'}\nHIDDEN_APPS: [x]\n"
        )
        modules.utils.Config.load()
        delete = modules.utils.Config.DELETE

        preview = modules.utils.Config.preview({
            'INVENTORY_SOURCES': delete, 'DEFAULT_PACKAGE_MANAGER': delete,
            'VERSIONS.httpie': delete, 'HIDDEN_APPS': delete,
        })

        assert preview.settings['DEFAULT_PACKAGE_MANAGER'] == 'flatpak'
        assert preview.settings['VERSIONS'] == {'httpie': '3.2.4'}
        assert preview.settings['HIDDEN_APPS'] == ['tag:beta']
        assert [(s.name, s.exclude) for s in preview.settings['INVENTORY_SOURCES']] == [
            ('builtin', ()), ('company', ('steam',)),
        ]
        assert preview.origin('HIDDEN_APPS') == 'system'
        assert preview.origin('VERSIONS.httpie') == 'system'

    def test_invalid_change_reports_the_conf_message(self, modules):
        modules.utils.Config.load()

        with pytest.raises(ValueError, match="'tgas:' in pattern 'tgas:games' is not a valid pattern prefix"):
            modules.utils.Config.preview({'HIDDEN_APPS': ['tgas:games']})

    def test_dotted_pin_is_refused(self, modules):
        modules.utils.Config.load()

        with pytest.raises(ValueError, match="aplet conf"):
            modules.utils.Config.preview({'VERSIONS.a.b': '1'})


class TestSaveChanges:
    def test_several_settings_in_one_write_keep_comments(self, modules):
        user_config(modules).write_text('# Personal settings\nOUTPUT_LINES: 12  # keep\n')
        modules.utils.Config.load()

        modules.utils.Config.save_changes({
            'INVENTORY_SOURCES': [{'name': 'alice', 'path': '~/alice.yml'}],
            'HIDDEN_APPS': ['tag:games'],
            'VERSIONS.nodejs': '20',
        })

        text = modules.utils.Config.FILE.read_text()
        assert '# Personal settings' in text and 'OUTPUT_LINES: 12  # keep' in text
        assert saved(modules) == {
            'INVENTORY_SOURCES': [{'name': 'alice', 'path': '~/alice.yml'}],
            'OUTPUT_LINES': 12,
            'HIDDEN_APPS': ['tag:games'],
            'VERSIONS': {'nodejs': '20'},
        }
        assert modules.utils.Config.data['HIDDEN_APPS'] == ['tag:games']

    def test_creates_the_file_and_never_copies_system_entries(self, modules):
        system_config(modules).write_text('INVENTORY_SOURCES:\n  - {name: company, path: /srv/company.yml}\n')
        modules.utils.Config.load()

        modules.utils.Config.save_changes({'INVENTORY_SOURCES': [{'name': 'company', 'enabled': False}]})

        assert saved(modules) == {'INVENTORY_SOURCES': [{'name': 'company', 'enabled': False}]}
        assert [s.enabled for s in modules.utils.Config.sources() if s.name == 'company'] == [False]

    def test_delete_restores_the_lower_value(self, modules):
        system_config(modules).write_text("DEFAULT_PACKAGE_MANAGER: flatpak\nVERSIONS: {httpie: '3.2.4'}\n")
        user_config(modules).write_text("DEFAULT_PACKAGE_MANAGER: pacman\nVERSIONS: {httpie: '3.3'}\nHIDDEN_APPS: [x]\n")
        modules.utils.Config.load()
        delete = modules.utils.Config.DELETE

        modules.utils.Config.save_changes({
            'DEFAULT_PACKAGE_MANAGER': delete, 'VERSIONS.httpie': delete, 'HIDDEN_APPS': delete,
        })

        assert modules.utils.Config.get('DEFAULT_PACKAGE_MANAGER') == 'flatpak'
        assert modules.utils.Config.version_pin('httpie') == '3.2.4'
        assert 'HIDDEN_APPS' not in saved(modules)

    def test_rejected_save_leaves_the_file_unchanged(self, modules):
        from confease import ConfigRejected

        user_config(modules).write_text('DEFAULT_PACKAGE_MANAGER: pacman\n')
        modules.utils.Config.load()

        with pytest.raises(ConfigRejected):
            modules.utils.Config.save_changes({'HIDDEN_APPS': ['tgas:games'], 'VERSIONS.nodejs': '20'})

        assert modules.utils.Config.FILE.read_text() == 'DEFAULT_PACKAGE_MANAGER: pacman\n'
        assert modules.utils.Config.version_pin('nodejs') is None


class TestPreviewLayer:
    def test_loads_a_file_without_changing_the_catalog(self, modules):
        path = modules.home.joinpath('alice.yml')
        path.write_text(HEADER + 'apps:\n  neovim: {tags: [editor]}\n  broken:\n    managers: pacman\n  steam: {}\n')
        api = modules.main.INVENTORY
        before = [app.name for app in api.apps]

        layer, issues = api.preview_layer('alice', path, exclude=('steam',))

        assert layer.status == 'ok'
        assert list(layer.apps) == ['neovim'] and list(layer.excluded) == ['steam']
        assert layer.entries == ['neovim', 'broken', 'steam']
        assert [(issue.kind, issue.app) for issue in issues] == [('entry-invalid', 'broken')]
        assert issues[0].extra['locations'] == [f"{modules.utils.Config._display_path(path)}:4"]
        assert [app.name for app in api.apps] == before

    def test_missing_file_is_an_empty_layer(self, modules):
        layer, issues = modules.main.INVENTORY.preview_layer('work', modules.home.joinpath('work.yml'))

        assert layer.status == 'missing' and layer.apps == {}
        assert [issue.kind for issue in issues] == ['layer-missing']


class TestDoctorWithCatalog:
    def test_uses_the_loaded_catalog_and_keeps_the_file_stamp(self, modules, monkeypatch):
        doctor = importlib.import_module('aplet.doctor')
        sysinfo = importlib.import_module('aplet.sysinfo')
        monkeypatch.setattr(sysinfo, 'package_managers_report', lambda *a, **k: {
            'preference': [], 'configured_default': None, 'default': None, 'managers': [],
        })
        user_config(modules).write_text(
            'INVENTORY_SOURCES:\n  - {name: builtin, enabled: false}\nUSER_INVENTORY: {exclude: [dokcer]}\n'
        )
        modules.utils.Config.load()
        api = modules.inventory.AppInventory().load(quiet=True)
        expected = [finding.subject for finding in doctor.run().findings if finding.group == 'inventories']
        modules.utils.Config.load()
        modules.utils.Config.FILE.write_text('OUTPUT_LINES: 12\n')  # changed elsewhere

        report = doctor.run(catalog=api)

        assert [finding.subject for finding in report.findings if finding.group == 'inventories'] == expected
        assert any('dokcer' in finding.subject for finding in report.findings)
        assert modules.utils.Config.user_file_changed()


# Draft


def draft_module():
    return importlib.import_module('aplet.tui.draft')


def load_draft(modules, system='', user=''):
    if system:
        system_config(modules).write_text(system)
    if user:
        user_config(modules).write_text(user)
    modules.utils.Config.load()
    return draft_module().ConfigDraft.load()


SYSTEM = (
    "INVENTORY_SOURCES:\n  - {name: company, path: /srv/company.yml, include: [neovim]}\n"
    "  - {name: games, path: /srv/games.yml, enabled: false}\n"
    "DEFAULT_PACKAGE_MANAGER: flatpak\nVERSIONS: {httpie: '3.2.4'}\n"
)


class TestDraft:
    def test_starts_clean(self, modules):
        draft = load_draft(modules, SYSTEM, 'INVENTORY_SOURCES:\n  - {name: alice, path: ~/alice.yml}\n')

        assert not draft.dirty and draft.changes() == {} and draft.pending_sections() == set()
        assert draft.own_sources() == ['alice']
        assert draft.source_names() == ['builtin', 'company', 'games', 'alice']

    def test_register_existing_and_new_files(self, modules):
        draft = load_draft(modules)
        existing = write_inventory(modules.home.joinpath('shared', 'alice.yml'))

        draft.register('alice', str(existing))
        draft.register('work', '~/work.yml')

        assert draft.changes() == {'INVENTORY_SOURCES': [
            {'name': 'alice', 'path': '~/shared/alice.yml'}, {'name': 'work', 'path': '~/work.yml'},
        ]}
        assert draft.new_files == {'work': modules.home.joinpath('work.yml')}
        assert draft.pending_sections() == {'inventories'}

    def test_register_refusals(self, modules):
        draft = load_draft(modules, SYSTEM)
        notes = modules.home.joinpath('notes.yml')
        notes.write_text('a: 1\n')
        error = draft_module().DraftError

        with pytest.raises(error, match='not an Aplet inventory'):
            draft.register('notes', str(notes))
        with pytest.raises(error, match='already listed'):
            draft.register('games', '~/games.yml')
        with pytest.raises(error, match='reserved'):
            draft.register('user', '~/u.yml')
        with pytest.raises(error, match='Invalid source name'):
            draft.register('Bad Name', '~/u.yml')
        assert not draft.dirty

    def test_move_only_own_sources(self, modules):
        draft = load_draft(modules, SYSTEM, (
            'INVENTORY_SOURCES:\n  - {name: alice, path: ~/alice.yml}\n'
            '  - {name: company, exclude: [docker]}\n  - {name: bob, path: ~/bob.yml}\n'
        ))

        assert draft.move('alice', +1)
        assert not draft.move('alice', +1)
        assert draft.own_sources() == ['bob', 'alice']
        assert [entry['name'] for entry in draft.changes()['INVENTORY_SOURCES']] == ['bob', 'company', 'alice']
        with pytest.raises(draft_module().DraftError, match='Only your own sources'):
            draft.move('company', +1)

    def test_enable_and_disable_follow_the_cli_rules(self, modules):
        draft = load_draft(modules, SYSTEM)

        draft.set_enabled('builtin', False)
        draft.set_enabled('games', True)
        assert draft.changes() == {'INVENTORY_SOURCES': [
            {'name': 'builtin', 'enabled': False}, {'name': 'games', 'enabled': True},
        ]}
        draft.set_enabled('builtin', True)
        draft.set_enabled('games', False)
        assert draft.changes() == {} and not draft.enabled('games')

    def test_unregister(self, modules):
        draft = load_draft(modules, SYSTEM, 'INVENTORY_SOURCES:\n  - {name: alice, path: ~/alice.yml}\n')

        draft.unregister('alice')
        assert draft.changes() == {'INVENTORY_SOURCES': draft_module().DELETE}
        with pytest.raises(draft_module().DraftError, match='can be disabled but not unregistered'):
            draft.unregister('company')

    def test_patterns_and_reset(self, modules):
        draft = load_draft(modules, SYSTEM, 'INVENTORY_SOURCES:\n  - {name: alice, path: ~/alice.yml}\n')

        assert draft.patterns('company', 'include') == ['neovim']
        draft.set_patterns('company', 'include', [])
        assert draft.entry('company') == {'name': 'company', 'include': ['*']}
        assert draft.patterns('company', 'include') is None
        draft.reset_source_field('company', 'include')
        assert draft.entry('company') is None
        draft.set_patterns('alice', 'exclude', ['steam'])
        draft.set_patterns('alice', 'include', [])
        assert draft.entry('alice') == {'name': 'alice', 'path': '~/alice.yml', 'exclude': ['steam']}
        draft.set_patterns('alice', 'exclude', [])
        assert draft.changes() == {}

    def test_plain_settings(self, modules):
        draft = load_draft(modules, SYSTEM)
        delete = draft_module().DELETE

        draft.set_value('HIDDEN_APPS', ['tag:games'])
        draft.set_value('USER_INVENTORY.exclude', ['mytool'])
        draft.set_value('PREFERENCE', ['flatpak', 'pacman'])
        draft.set_default_manager(None)
        assert draft.changes() == {
            'HIDDEN_APPS': ['tag:games'], 'USER_INVENTORY.exclude': ['mytool'],
            'PREFERENCE': ['flatpak', 'pacman'], 'DEFAULT_PACKAGE_MANAGER': None,
        }
        assert draft.pending_sections() == {'hidden', 'inventories', 'preference'}
        for key in ('HIDDEN_APPS', 'USER_INVENTORY.exclude', 'PREFERENCE', 'DEFAULT_PACKAGE_MANAGER'):
            draft.reset(key)
        assert draft.changes() == {}
        system_config(modules).unlink()
        draft = load_draft(modules, user='DEFAULT_PACKAGE_MANAGER: pacman\n')
        draft.set_default_manager(None)
        assert draft.changes() == {'DEFAULT_PACKAGE_MANAGER': delete}

    def test_elevation_tool(self, modules):
        delete = draft_module().DELETE
        draft = load_draft(modules)

        draft.set_elevation_tool('doas')
        assert draft.changes() == {'ELEVATION_TOOL': 'doas'}
        assert draft.pending_sections() == {'preference'}
        draft.set_elevation_tool('auto')
        assert draft.changes() == {}
        with pytest.raises(draft_module().DraftError, match='accepts auto, sudo, or doas'):
            draft.set_elevation_tool('pkexec')

        system_config(modules).write_text('ELEVATION_TOOL: doas\n')
        draft = load_draft(modules, user='ELEVATION_TOOL: sudo\n')
        assert draft.lower.elevation_tool == 'doas'
        draft.set_elevation_tool('auto')
        assert draft.changes() == {'ELEVATION_TOOL': 'auto'}
        draft.reset('ELEVATION_TOOL')
        assert draft.changes() == {'ELEVATION_TOOL': delete}
        assert draft.preview().settings['ELEVATION_TOOL'] == 'doas'
        assert draft.preview().origin('ELEVATION_TOOL') == 'system'

    def test_pins(self, modules):
        draft = load_draft(modules, SYSTEM, "VERSIONS: {nodejs: '20'}\n")
        delete = draft_module().DELETE
        error = draft_module().DraftError

        draft.set_pin('httpie', '3.3')
        draft.remove_pin('nodejs')
        assert draft.changes() == {'VERSIONS.httpie': '3.3', 'VERSIONS.nodejs': delete}
        assert draft.pending_sections() == {'pins'}
        draft.remove_pin('httpie')  # the user's replacement goes, the system pin applies again
        with pytest.raises(error, match='can be changed but not removed'):
            draft.remove_pin('httpie')
        with pytest.raises(error, match='dot'):
            draft.set_pin('a.b', '1')
        with pytest.raises(error, match='invalid version'):
            draft.set_pin('tool', 'two words')

    def test_saving_the_draft(self, modules):
        draft = load_draft(modules, SYSTEM, '# mine\nOUTPUT_LINES: 12\n')
        draft.set_enabled('builtin', False)
        draft.set_patterns('company', 'include', [])
        draft.set_pin('nodejs', '20')

        modules.utils.Config.save_changes(draft.changes())

        assert saved(modules) == {
            'OUTPUT_LINES': 12,
            'INVENTORY_SOURCES': [{'name': 'builtin', 'enabled': False}, {'name': 'company', 'include': ['*']}],
            'VERSIONS': {'nodejs': '20'},
        }
        company = next(s for s in modules.utils.Config.sources() if s.name == 'company')
        assert company.include == ('*',)


# Screens


SIZE = (140, 45)
NO_BUILTIN = 'INVENTORY_SOURCES:\n  - {name: builtin, enabled: false}\n'


def run(coroutine):
    return asyncio.run(coroutine)


@pytest.fixture(autouse=True)
def keep_root_logging():
    import logging

    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield
    for handler in root.handlers[:]:
        if handler not in handlers:
            root.removeHandler(handler)
    root.setLevel(level)


@pytest.fixture
def quiet_host(modules, monkeypatch):
    """No package manager is ever found or queried."""
    sysinfo = importlib.import_module('aplet.sysinfo')
    monkeypatch.setattr(sysinfo, 'package_managers_report', lambda *a, **k: {
        'preference': [], 'configured_default': None, 'default': None,
        'managers': [{'name': 'pacman', 'available': True}, {'name': 'flatpak', 'available': True}],
    })
    monkeypatch.setattr(modules.utils.Platform, 'detect_package_managers', classmethod(lambda cls, announce=True: []))
    monkeypatch.setattr(importlib.import_module('aplet.elevation'), 'applies', lambda: False)


def setup_catalog(modules, config=NO_BUILTIN, user_apps=None, system=''):
    if system:
        system_config(modules).write_text(system)
    user_config(modules).write_text(config)
    write_inventory(modules.utils.Config.user_inventory_path(), user_apps or {'tmux': {'tags': ['cli']}})
    modules.utils.Config.load()
    return modules.inventory.AppInventory().load(quiet=True)


def make_app(api):
    app_module = importlib.import_module('aplet.tui.app')
    symbols = importlib.import_module('aplet.tui.symbols').Symbols(unicode=True)
    return app_module.AppletApp(api, symbols=symbols)


async def settle(pilot, app, seconds=5.0):
    for _ in range(int(seconds / 0.05)):
        await pilot.pause(0.05)
        if not app.detecting and not any(worker.is_running for worker in app.workers):
            return
    raise AssertionError('the TUI did not settle')


async def open_settings(pilot, app):
    await settle(pilot, app)
    await pilot.press('comma')
    await settle(pilot, app)
    assert type(app.screen).__name__ == 'SettingsScreen'
    return app.screen


async def show(pilot, screen, section):
    screen.show_section(section)
    await settle(pilot, screen.app)
    return screen.pane()


def notes(app) -> str:
    return '\n'.join(notification.message for notification in app._notifications)


def layer_names(pane):
    return [row.name for row in pane.rows]


class TestSettingsScreens:
    def test_open_and_back_keeps_the_catalog(self, modules, quiet_host):
        api = setup_catalog(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await pilot.press('slash', *'tmu', 'enter')
                screen = await open_settings(pilot, app)
                options = screen.query_one('#sections')
                assert [options.get_option_at_index(i).id for i in range(options.option_count)] == [
                    'inventories', 'hidden', 'pins', 'preference', 'doctor', 'info', 'logs',
                ]
                assert screen.section == 'inventories'
                await pilot.click('#back')
                await settle(pilot, app)
                assert type(app.screen).__name__ == 'CatalogScreen'
                assert app.screen.query_one('#search').value == 'tmu'

        run(scenario())

    def test_cheatsheet_in_inventories(self, modules, quiet_host):
        api = setup_catalog(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                await open_settings(pilot, app)
                await pilot.press('f1')
                await pilot.pause()
                descriptions = {description for _, _, description in app.screen.entries}
                assert {
                    'Register a source', 'Move the source up', 'Enable/disable the source', 'Unregister your source',
                    'Edit include patterns', 'Edit exclude patterns', 'Save all changes', 'Discard all changes',
                    'Back to the catalog',
                } <= descriptions
                assert 'Add a pin' not in descriptions

        run(scenario())

    def test_layer_order_and_details(self, modules, quiet_host):
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'neovim': {}})
        bob = write_inventory(modules.home.joinpath('bob.yml'), {})
        broken = modules.home.joinpath('company.yml')
        broken.write_text(HEADER + 'apps:\n  ok: {}\n  bad:\n    managers: pacman\n')
        api = setup_catalog(
            modules,
            f'INVENTORY_SOURCES:\n  - {{name: builtin, enabled: false}}\n  - {{name: alice, path: {alice}}}\n'
            f'  - {{name: bob, path: {bob}}}\n',
            system=f'INVENTORY_SOURCES:\n  - {{name: company, path: {broken}}}\n',
        )

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                screen = await open_settings(pilot, app)
                pane = screen.pane()
                assert layer_names(pane) == ['user', 'bob', 'alice', 'company', 'builtin']
                assert pane.row('builtin').status == 'disabled'
                pane.highlighted = 'company'
                pane.refresh_view()
                body = screen.query_one('#layer-body').plain
                assert 'bad' in body and 'company.yml:4' in body
                assert 'defined  2' in body and 'excluded  0' in body
                assert 'system' in body

        run(scenario())

    def test_register_reorder_disable_and_save(self, modules, quiet_host):
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'neovim': {}})
        api = setup_catalog(modules, '# mine\nINVENTORY_SOURCES:\n  - {name: builtin, enabled: false}\n')

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                screen = await open_settings(pilot, app)
                pane = screen.pane()
                await pilot.press('a')
                await pilot.pause()
                assert type(app.screen).__name__ == 'RegisterSourceScreen'
                await pilot.press(*'alice', 'enter', *str(alice), 'enter')
                await pilot.pause()
                await pilot.press('a')
                await pilot.pause()
                await pilot.press(*'work', 'enter', *'~/work.yml', 'enter')
                await settle(pilot, app)
                assert layer_names(pane) == ['user', 'work', 'alice', 'builtin']
                assert screen.draft.dirty and not screen.query_one('#save').disabled
                pane.highlighted = 'alice'
                await pilot.press('shift+up')
                await settle(pilot, app)
                assert layer_names(pane) == ['user', 'alice', 'work', 'builtin']
                await pilot.press('ctrl+s')
                await settle(pilot, app)
                assert modules.home.joinpath('work.yml').read_text().startswith(HEADER)
                text = modules.utils.Config.FILE.read_text()
                assert '# mine' in text
                assert [entry['name'] for entry in saved(modules)['INVENTORY_SOURCES']] == ['builtin', 'work', 'alice']
                assert not screen.draft.dirty
                assert app.inventory.get_app('neovim') is not None

        run(scenario())

    def test_register_refuses_a_non_inventory(self, modules, quiet_host):
        notes = modules.home.joinpath('notes.yml')
        notes.write_text('a: 1\n')
        api = setup_catalog(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                await open_settings(pilot, app)
                await pilot.press('a')
                await pilot.pause()
                await pilot.press(*'notes', 'enter', *str(notes), 'enter')
                await pilot.pause()
                assert type(app.screen).__name__ == 'RegisterSourceScreen'
                assert 'not an Aplet inventory' in str(app.screen.query_one('#source-error').render())

        run(scenario())

    def test_disable_and_unregister(self, modules, quiet_host):
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'neovim': {}})
        api = setup_catalog(modules, f'INVENTORY_SOURCES:\n  - {{name: alice, path: {alice}}}\n')

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                screen = await open_settings(pilot, app)
                pane = screen.pane()
                pane.highlighted = 'builtin'
                await pilot.press('space')
                await settle(pilot, app)
                assert pane.row('builtin').status == 'disabled'
                await pilot.press('x')
                await pilot.pause()
                assert 'not unregistered' in notes(app)
                pane.highlighted = 'alice'
                await pilot.press('x')
                await pilot.pause()
                assert type(app.screen).__name__ == 'ConfirmScreen'
                await pilot.click('#yes')
                await settle(pilot, app)
                assert layer_names(pane) == ['user', 'builtin']
                await pilot.press('ctrl+s')
                await settle(pilot, app)
                assert saved(modules) == {'INVENTORY_SOURCES': [{'name': 'builtin', 'enabled': False}]}
                assert alice.exists()

        run(scenario())

    def test_pattern_editor_preview_and_reset(self, modules, quiet_host):
        company = write_inventory(modules.home.joinpath('company.yml'), {
            'vscode': {}, 'vscode-insiders': {}, 'steam': {'tags': ['games']}, 'neovim': {},
        })
        api = setup_catalog(
            modules,
            'INVENTORY_SOURCES:\n  - {name: builtin, enabled: false}\n  - {name: company, exclude: [docker]}\n',
            system=f'INVENTORY_SOURCES:\n  - {{name: company, path: {company}, exclude: [steam]}}\n',
        )

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                screen = await open_settings(pilot, app)
                pane = screen.pane()
                pane.highlighted = 'company'
                await pilot.press('e')
                await pilot.pause()
                editor_screen = app.screen
                assert type(editor_screen).__name__ == 'PatternEditorScreen'
                editor = editor_screen.query_one('PatternEditor')
                editor.set_patterns(['docker', 'vscode*', 'tgas:games'])
                await pilot.pause()
                assert not editor.valid and editor_screen.query_one('#apply').disabled
                assert "'tgas:' in pattern" in str(editor.query_one('.pattern-errors').render())
                editor.set_patterns(['docker', 'vscode*'])
                await pilot.pause()
                preview = str(editor.query_one('.pattern-preview-body').render())
                assert 'vscode, vscode-insiders' in preview and 'matches no app' in preview
                await pilot.click('#apply')
                await settle(pilot, app)
                assert screen.draft.entry('company') == {'name': 'company', 'exclude': ['docker', 'vscode*']}
                await pilot.press('e')
                await pilot.pause()
                await pilot.click('#reset')
                await settle(pilot, app)
                assert screen.draft.entry('company') is None
                assert screen.preview.origin('INVENTORY_SOURCES.company.exclude') == 'system'

        run(scenario())

    def test_pick_apps_adds_names(self, modules, quiet_host):
        api = setup_catalog(modules, user_apps={'steam': {}, 'docker': {}, 'tmux': {}})

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                await open_settings(pilot, app)
                await pilot.press('e')
                await pilot.pause()
                editor = app.screen.query_one('PatternEditor')
                editor.action_pick_apps()
                await pilot.pause()
                picker = app.screen
                assert type(picker).__name__ == 'AppPickerScreen'
                picker.query_one('#picker-list').select('steam')
                picker.query_one('#picker-list').select('docker')
                await pilot.pause()
                await pilot.click('#add')
                await pilot.pause()
                assert editor.patterns == ['docker', 'steam']

        run(scenario())

    def test_hidden_apps_and_unsaved_guard(self, modules, quiet_host):
        api = setup_catalog(
            modules, NO_BUILTIN + "OUTPUT_LINES: 12\n",
            user_apps={'steam': {'tags': ['games']}, 'tmux': {}}, system="HIDDEN_APPS: ['tag:beta']\n",
        )

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                screen = await open_settings(pilot, app)
                pane = await show(pilot, screen, 'hidden')
                editor = pane.query_one('PatternEditor')
                assert editor.patterns == ['tag:beta']
                editor.set_patterns(['tag:beta', 'tag:games', 'docker'])
                await pilot.pause(0.5)
                await settle(pilot, app)
                preview = str(editor.query_one('.pattern-preview-body').render())
                assert 'steam' in preview
                assert '●' in str(screen.query_one('#sections').get_option_at_index(1).prompt)
                await pilot.press('escape')
                await pilot.pause()
                assert type(app.screen).__name__ == 'UnsavedChangesScreen'
                await pilot.click('#stay')
                await pilot.pause()
                assert type(app.screen).__name__ == 'SettingsScreen'
                await pilot.press('ctrl+q')
                await pilot.pause()
                assert type(app.screen).__name__ == 'UnsavedChangesScreen'
                await pilot.click('#save')
                await settle(pilot, app)
                assert saved(modules)['HIDDEN_APPS'] == ['tag:beta', 'tag:games', 'docker']

        run(scenario())

    def test_discard(self, modules, quiet_host):
        api = setup_catalog(modules)
        before = modules.utils.Config.FILE.read_text()

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                screen = await open_settings(pilot, app)
                screen.pane().highlighted = 'builtin'
                await pilot.press('space')
                await settle(pilot, app)
                assert screen.pane().row('builtin').enabled
                await pilot.press('ctrl+r')
                await settle(pilot, app)
                assert not screen.pane().row('builtin').enabled and not screen.draft.dirty
                assert modules.utils.Config.FILE.read_text() == before

        run(scenario())

    def test_save_asks_when_the_file_changed_elsewhere(self, modules, quiet_host):
        api = setup_catalog(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                screen = await open_settings(pilot, app)
                screen.draft.set_value('HIDDEN_APPS', ['tmux'])
                screen.draft_changed()
                modules.utils.Config.FILE.write_text(NO_BUILTIN + 'OUTPUT_LINES: 12\n')
                await pilot.press('ctrl+s')
                await pilot.pause(0.2)
                assert type(app.screen).__name__ == 'OverwriteScreen'
                await pilot.click('#reload')
                await settle(pilot, app)
                assert not screen.draft.dirty
                assert 'HIDDEN_APPS' not in saved(modules)

        run(scenario())

    def test_pins(self, modules, quiet_host):
        api = setup_catalog(
            modules, NO_BUILTIN + "VERSIONS: {ghost: '1'}\n",
            # One installer per OS: the picker offers versions only for apps the host can install.
            user_apps={'nodejs': {'versions': ['20', '22'], 'default_version': '22', 'installers': {
                platform: [{'cmd': ['nvm install {{app:version}}']}] for platform in ('linux', 'macos', 'win')
            }}},
            system="VERSIONS: {httpie: '3.2.4'}\n",
        )

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                screen = await open_settings(pilot, app)
                pane = await show(pilot, screen, 'pins')
                rows = {option.id: str(option.prompt) for option in pane.query_one('#pins')._options}
                assert 'no effect' in rows['ghost'] and 'system' in rows['httpie']
                pane.query_one('#pins').highlighted = sorted(rows).index('httpie')
                await pilot.press('x')
                await pilot.pause()
                assert 'can be changed but not removed' in notes(app)
                pane._pick_version('nodejs')
                await settle(pilot, app)
                picker = app.screen
                assert type(picker).__name__ == 'PinVersionScreen'
                assert {'20', '22'} <= {choice.name for choice in picker.choices}
                picker.dismiss('20')
                await settle(pilot, app)
                await pilot.press('ctrl+s')
                await settle(pilot, app)
                assert saved(modules)['VERSIONS'] == {'ghost': '1', 'nodejs': '20'}

        run(scenario())

    def test_preference(self, modules, quiet_host):
        api = setup_catalog(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                screen = await open_settings(pilot, app)
                pane = await show(pilot, screen, 'preference')
                order = pane.order()
                pane.query_one('#preference').highlighted = order.index('flatpak')
                pane.query_one('#preference').focus()
                for _ in range(order.index('flatpak') - order.index('pacman')):
                    await pilot.press('shift+up')
                await settle(pilot, app)
                new_order = pane.order()
                assert new_order.index('flatpak') < new_order.index('pacman')
                pane.query_one('#default-manager').value = 'flatpak'
                await settle(pilot, app)
                await pilot.press('ctrl+s')
                await settle(pilot, app)
                assert saved(modules)['DEFAULT_PACKAGE_MANAGER'] == 'flatpak'
                assert saved(modules)['PREFERENCE'].index('flatpak') < saved(modules)['PREFERENCE'].index('pacman')

        run(scenario())

    def test_elevation_tool(self, modules, quiet_host, fake_platform, elevation_tools):
        fake_platform('Linux')
        elevation_tools('sudo', 'doas')
        api = setup_catalog(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                screen = await open_settings(pilot, app)
                pane = await show(pilot, screen, 'preference')
                assert pane.query_one('#elevation-row').display
                assert pane.query_one('#reset-elevation').disabled
                assert 'default' in str(pane.query_one('#elevation-origin').render())
                pane.query_one('#elevation-tool').value = 'doas'
                await settle(pilot, app)
                assert 'preference' in screen.draft.pending_sections()
                await pilot.press('ctrl+s')
                await settle(pilot, app)
                assert saved(modules)['ELEVATION_TOOL'] == 'doas'
                assert not pane.query_one('#reset-elevation').disabled
                assert 'user' in str(pane.query_one('#elevation-origin').render())
                await pilot.press('e')
                await settle(pilot, app)
                assert screen.draft.changes() == {'ELEVATION_TOOL': draft_module().DELETE}

        run(scenario())

    def test_elevation_choices_show_the_host(self, modules, fake_platform, elevation_tools):
        fake_platform('Linux')
        elevation_tools('doas')
        panes = importlib.import_module('aplet.tui.settings_panes')

        assert panes.PreferencePane.elevation_options() == [
            ('auto (uses doas)', 'auto'), ('sudo (unavailable)', 'sudo'), ('doas', 'doas'),
        ]
        elevation_tools()
        assert panes.PreferencePane.elevation_options()[0] == ('auto (no sudo or doas)', 'auto')

    def test_elevation_tool_hidden_on_windows(self, modules, quiet_host, fake_platform):
        fake_platform('Windows')
        api = setup_catalog(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                screen = await open_settings(pilot, app)
                pane = await show(pilot, screen, 'preference')
                assert not pane.query_one('#elevation-row').display

        run(scenario())

    def test_doctor_info_and_logs(self, modules, quiet_host, monkeypatch):
        sysinfo = importlib.import_module('aplet.sysinfo')
        monkeypatch.setattr(sysinfo, 'collect_info', lambda include_versions=False: {'versions': include_versions})
        monkeypatch.setattr(sysinfo, 'render_text', lambda report, console=None: console.print(
            f"config file at {modules.utils.Config._display_path(modules.utils.Config.FILE)} versions={report['versions']}"
        ))
        api = setup_catalog(modules, NO_BUILTIN + 'USER_INVENTORY: {exclude: [dokcer]}\n')
        session_log = importlib.import_module('aplet.session_log')

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                screen = await open_settings(pilot, app)
                pane = await show(pilot, screen, 'doctor')
                await settle(pilot, app)
                assert 'dokcer' in str(pane.query_one('.report-body').render())
                screen.draft.set_value('HIDDEN_APPS', ['x'])
                screen.draft_changed()
                assert 'saved configuration' in str(pane.query_one('.report-note').render())
                screen.discard()
                pane = await show(pilot, screen, 'info')
                assert 'config file at' in str(pane.query_one('.report-body').render())
                await pilot.press('v')
                await settle(pilot, app)
                assert 'versions=True' in str(pane.query_one('.report-body').render())
                pane = await show(pilot, screen, 'logs')
                assert 'No session logs yet' in str(pane.query_one('#logs-dir').render())
                directory = session_log.sessions_dir()
                directory.mkdir(parents=True, exist_ok=True)
                directory.joinpath('2026-12-09T10-22-31_install.log').write_text('RUN header\nEND completed\n')
                await pilot.press('r')
                await settle(pilot, app)
                assert pane.query_one('#log-text').text == 'RUN header\nEND completed\n'

        run(scenario())


class TestSessionLogList:
    def test_newest_first_with_same_second_runs(self, modules):
        session_log = importlib.import_module('aplet.session_log')
        directory = modules.home.joinpath('sessions')
        directory.mkdir()
        for name in (
            '2026-12-09T10-22-31_install.log', '2026-12-09T10-22-31_install-2.log',
            '2026-12-10T08-00-00_uninstall.log', 'notes.log',
        ):
            directory.joinpath(name).write_text('x')

        logs = session_log.list_logs(directory)

        assert [info.path.name for info in logs] == [
            '2026-12-10T08-00-00_uninstall.log', '2026-12-09T10-22-31_install-2.log', '2026-12-09T10-22-31_install.log',
        ]
        assert logs[0].command == 'uninstall' and logs[0].started.day == 10

    def test_missing_directory(self, modules):
        session_log = importlib.import_module('aplet.session_log')

        assert session_log.list_logs(modules.home.joinpath('none')) == []


def doc_anchors(page: Path) -> set[str]:
    """Return the heading anchors MyST gives ``page``: lowercase words joined by ``-``, punctuation dropped."""
    import re

    anchors = set()
    for line in page.read_text(encoding='utf-8').splitlines():
        match = re.match(r'#{1,3} (.+)', line)
        if match:
            words = re.sub(r'[^\w\s-]', '', match.group(1).lower()).split()
            anchors.add('-'.join(words))
    return anchors


class TestSettingsHelp:
    def test_every_section_has_help_with_valid_examples_and_links(self, modules):
        settings = importlib.import_module('aplet.tui.settings')
        help = importlib.import_module('aplet.tui.settings_help')
        docs_url = importlib.import_module('aplet.tui.editor_help').DOCS_URL
        config = modules.utils.Config
        docs = Path(__file__).resolve().parent.parent / 'docs'

        assert set(help.SETTINGS_HELP) == {section for section, _title, _pane in settings.SECTIONS}
        for section, entry in help.SETTINGS_HELP.items():
            assert entry.url.startswith(docs_url), section
            page, anchor = entry.doc.split('#')
            assert anchor in doc_anchors(docs / page.replace('.html', '.md')), section
            if entry.example:
                example = yaml.safe_load(entry.example)
                assert set(example) <= set(config.defaults()), section
                config._normalize({**config.defaults(), **example})

    def test_header_follows_the_section_and_shares_the_help_toggle(self, modules, quiet_host):
        api = setup_catalog(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                screen = await open_settings(pilot, app)
                header = screen.query_one('#section-header')
                assert header.title == 'Inventories' and 'INVENTORY_SOURCES' in str(header.help.renderables[0])
                await show(pilot, screen, 'pins')
                assert header.title == 'Version pins'
                await pilot.press('f2')
                await pilot.pause()
                assert not header.open and app.help_open is False

        run(scenario())


class TestSettingsPanels:
    def test_titles_count_and_origins_are_tags(self, modules, quiet_host):
        api = setup_catalog(modules, NO_BUILTIN + "VERSIONS: {tmux: '3.4'}\n", system="VERSIONS: {httpie: '3.2.4'}\n")

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                screen = await open_settings(pilot, app)
                pane = screen.pane()
                layers = pane.query_one('#layers')
                assert layers.border_title == f'Inventories · {len(pane.rows)}'
                user = str(layers.get_option_at_index(0).prompt)
                assert user.startswith('● user') and 'user' in user.split('user', 1)[1]
                assert 'Source' in pane.query_one('#layer-body').plain
                pins = await show(pilot, screen, 'pins')
                assert pins.query_one('#pins').border_title == 'Pins · 2'
                assert not pins.query_one('#pin-note').display
                pins.query_one('#pins').highlighted = 0  # httpie, from the system file
                await pilot.pause()
                assert pins.query_one('#pin-note').display
                order = await show(pilot, screen, 'preference')
                assert order.query_one('#preference').border_title.startswith('Method order · ')
                screen.draft.set_value('HIDDEN_APPS', ['tmux'])
                screen.draft_changed()
                assert screen.query_one('#settings-modified').display
                assert '●' in str(screen.query_one('#sections').get_option_at_index(1).prompt)

        run(scenario())

    def test_fits_80_by_24(self, modules, quiet_host):
        api = setup_catalog(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=(80, 24)) as pilot:
                screen = await open_settings(pilot, app)
                header = screen.query_one('#section-header')
                assert header.open and header.region.height <= 12
                pane = screen.pane()
                assert pane.query_one('#layers').region.height >= 3
                for button in pane.query('.pane-toolbar Button'):
                    assert button.region.right <= 80, button.id

        run(scenario())
