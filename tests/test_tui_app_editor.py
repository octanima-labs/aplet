"""Pilot tests for the TUI's app editor, removals, renames, and override review.

Screens run headless; no package manager, installer, or sudo ever runs.
"""

import asyncio
import importlib
import io

import pytest
import yaml

from tests.test_tui_settings import (  # noqa: F401  (fixtures and helpers)
    HEADER, SIZE, keep_root_logging, make_app, notes, quiet_host, settle, setup_catalog, system_config, user_config,
    write_inventory,
)

# Slow Pilot-driven screens; the pre-push hook skips them unless the push touches the TUI.
pytestmark = pytest.mark.tui

NO_BUILTIN = 'INVENTORY_SOURCES:\n  - {name: builtin, enabled: false}\n'

USER_TEXT = HEADER + '''apps:
  # Terminal multiplexer
  tmux:
    # what it is
    description: Terminal multiplexer
    tags: [cli]
    managers:
      pacman:
  mytool:
    description: My tool
'''


def run(coroutine):
    return asyncio.run(coroutine)


def user_inventory(modules):
    return modules.utils.Config.user_inventory_path()


def setup(modules, text=USER_TEXT, config=NO_BUILTIN, system=''):
    api = setup_catalog(modules, config, system=system)
    user_inventory(modules).write_text(text)
    return modules.inventory.AppInventory().load(quiet=True)


def screen_named(app, name):
    return next(screen for screen in reversed(app.screen_stack) if type(screen).__name__ == name)


async def highlight(pilot, app, name):
    catalog = screen_named(app, 'CatalogScreen')
    catalog.highlighted = name
    catalog.refresh_catalog()
    await pilot.pause()
    return catalog


async def open_editor(pilot, app, name):
    await settle(pilot, app)
    await highlight(pilot, app, name)
    await pilot.press('e')
    await settle(pilot, app)
    await pilot.pause(0.2)
    assert type(app.screen).__name__ == 'AppEditorScreen'
    return app.screen


async def type_into(pilot, screen, selector, text, *, clear=True):
    widget = screen.query_one(selector)
    widget.focus()
    if clear:
        widget.value = ''
    await pilot.pause()
    for character in text:
        await pilot.press(character if character != ' ' else 'space')
    await pilot.pause()


async def set_input(pilot, screen, selector, value):
    widget = screen.query_one(selector)
    if hasattr(widget, 'load_text'):  # the description's text area
        widget.load_text(value)
    else:
        widget.value = value
    await pilot.pause(0.1)


async def set_yaml(pilot, screen, section_id, text):
    area = screen.query_one(f'#{section_id} TextArea')
    area.load_text(text)
    screen.section_changed(screen.query_one(f'#{section_id}').section, text)
    await pilot.pause()


class TestEditInPlace:
    def test_edit_keeps_comments_and_reloads(self, modules, quiet_host):
        api = setup(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                editor = await open_editor(pilot, app, 'tmux')
                assert editor.draft.layer == 'user'
                assert editor.query_one('#save').disabled
                await set_input(pilot, editor, '#input-tags', 'cli, terminal')
                assert not editor.query_one('#save').disabled
                await pilot.press('ctrl+s')
                await settle(pilot, app)
                assert type(app.screen).__name__ == 'CatalogScreen'
                text = user_inventory(modules).read_text()
                assert text == USER_TEXT.replace('    tags: [cli]\n', '    tags: [cli, terminal]\n')
                assert app.inventory.get_app('tmux').tags == ['cli', 'terminal']
                assert app.screen.highlighted == 'tmux'

        run(scenario())

    def test_version_command_saved_in_the_short_form(self, modules, quiet_host):
        api = setup(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                editor = await open_editor(pilot, app, 'mytool')
                await set_input(pilot, editor, '#input-version_check', 'mytool --version')
                await pilot.press('ctrl+s')
                await settle(pilot, app)
                assert '    version_check: mytool --version\n' in user_inventory(modules).read_text()
                assert app.inventory.get_app('mytool').version_check.cmd == 'mytool --version'

        run(scenario())

    def test_version_command_with_a_pattern(self, modules, quiet_host):
        api = setup(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                editor = await open_editor(pilot, app, 'mytool')
                await set_input(pilot, editor, '#input-version_check', 'mytool info')
                await set_input(pilot, editor, '#input-version_check_pattern', r'Release (?P<version>\S+)')
                await pilot.press('ctrl+s')
                await settle(pilot, app)
                entry = yaml.safe_load(user_inventory(modules).read_text())['apps']['mytool']
                assert entry['version_check'] == {'cmd': 'mytool info', 'pattern': r'Release (?P<version>\S+)'}

        run(scenario())

    def test_version_command_shown_when_editing(self, modules, quiet_host):
        api = setup(modules, USER_TEXT + "    version_check: {cmd: mytool info, pattern: 'v(\\S+)'}\n")

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                editor = await open_editor(pilot, app, 'mytool')
                assert editor.query_one('#input-version_check').value == 'mytool info'
                assert editor.query_one('#input-version_check_pattern').value == 'v(\\S+)'

        run(scenario())

    def test_invalid_pattern_is_shown_on_the_pattern(self, modules, quiet_host):
        api = setup(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                editor = await open_editor(pilot, app, 'mytool')
                await set_input(pilot, editor, '#input-version_check', 'mytool info')
                await set_input(pilot, editor, '#input-version_check_pattern', '(unclosed')
                error = str(editor.query_one('#field-version_check_pattern .field-error').render())
                assert 'regular expression' in error
                assert str(editor.query_one('#field-version_check .field-error').render()).strip() == ''
                assert editor.query_one('#save').disabled
                assert '⚠' in str(editor.query_one('#editor-sections').get_option_at_index(0).prompt)

        run(scenario())

    def test_invalid_field_blocks_saving(self, modules, quiet_host):
        api = setup(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                editor = await open_editor(pilot, app, 'mytool')
                await set_input(pilot, editor, '#input-homepage', 'example.com')
                error = str(editor.query_one('#field-homepage .field-error').render())
                assert 'http' in error
                assert editor.query_one('#save').disabled
                assert '⚠' in str(editor.query_one('#editor-sections').get_option_at_index(0).prompt)

        run(scenario())

    def test_undefined_dependency(self, modules, quiet_host):
        api = setup(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                editor = await open_editor(pilot, app, 'mytool')
                await set_input(pilot, editor, '#input-dependencies', 'ghost')
                await pilot.press('ctrl+s')
                await settle(pilot, app)
                assert type(app.screen).__name__ == 'AppEditorScreen'
                assert "No inventory defines 'ghost'" in notes(app)
                assert user_inventory(modules).read_text() == USER_TEXT

        run(scenario())

    def test_yaml_section_repeated_key(self, modules, quiet_host):
        api = setup(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                editor = await open_editor(pilot, app, 'tmux')
                editor.show_section('Managers')
                await set_yaml(pilot, editor, 'section-managers', 'managers:\n  apt:\n  apt:\n')
                error = str(editor.query_one('#section-managers .field-error').render())
                assert "'apt'" in error and 'Line 3' in error
                assert editor.query_one('#save').disabled

        run(scenario())

    def test_unknown_key_kept(self, modules, quiet_host):
        api = setup(modules, USER_TEXT + '    x-notes: keep me\n')

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                editor = await open_editor(pilot, app, 'mytool')
                assert 'x-notes: keep me' in editor.query_one('#section-other TextArea').text
                await set_input(pilot, editor, '#input-description', 'Changed')
                await pilot.press('ctrl+s')
                await settle(pilot, app)
                assert yaml.safe_load(user_inventory(modules).read_text())['apps']['mytool'] == {
                    'description': 'Changed', 'x-notes': 'keep me',
                }

        run(scenario())

    def test_entry_changed_outside(self, modules, quiet_host):
        api = setup(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                editor = await open_editor(pilot, app, 'mytool')
                await set_input(pilot, editor, '#input-description', 'Mine')
                user_inventory(modules).write_text(USER_TEXT.replace('My tool', 'Theirs') + '  other: {}\n')
                await pilot.press('ctrl+s')
                await pilot.pause(0.3)
                assert type(app.screen).__name__ == 'EntryChangedScreen'
                await pilot.click('#overwrite')
                await settle(pilot, app)
                data = yaml.safe_load(user_inventory(modules).read_text())['apps']
                assert data['mytool'] == {'description': 'Mine'}
                assert 'other' in data

        run(scenario())

    def test_other_entry_changed_outside_needs_no_question(self, modules, quiet_host):
        api = setup(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                editor = await open_editor(pilot, app, 'mytool')
                await set_input(pilot, editor, '#input-description', 'Mine')
                user_inventory(modules).write_text(USER_TEXT + '  othertool: {}\n')
                await pilot.press('ctrl+s')
                await settle(pilot, app)
                data = yaml.safe_load(user_inventory(modules).read_text())['apps']
                assert data['mytool'] == {'description': 'Mine'} and 'othertool' in data

        run(scenario())

    def test_quit_with_changes_asks(self, modules, quiet_host):
        api = setup(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                editor = await open_editor(pilot, app, 'mytool')
                await set_input(pilot, editor, '#input-description', 'Mine')
                await pilot.press('ctrl+q')
                await pilot.pause(0.3)
                assert type(app.screen).__name__ == 'UnsavedChangesScreen'
                await pilot.click('#stay')
                await pilot.pause(0.2)
                assert type(app.screen).__name__ == 'AppEditorScreen'

        run(scenario())

    def test_details_name_the_inventory(self, modules, quiet_host):
        api = setup(modules, config='')

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                catalog = await highlight(pilot, app, 'mytool')
                body = catalog.query_one('#detail-body').plain
                assert 'inventory  user (rw)  Rename  Remove' in body
                catalog = await highlight(pilot, app, 'pyenv')
                assert 'inventory  builtin (ro)' in catalog.query_one('#detail-body').plain.splitlines()
                origin = catalog.query_one('#details-origin')
                assert str(origin.tooltip).startswith('builtin: ')

        run(scenario())

    def test_leave_with_changes_asks(self, modules, quiet_host):
        api = setup(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                editor = await open_editor(pilot, app, 'mytool')
                await set_input(pilot, editor, '#input-description', 'Mine')
                await pilot.press('escape')
                await pilot.pause(0.3)
                assert type(app.screen).__name__ == 'UnsavedChangesScreen'
                await pilot.click('#stay')
                await pilot.pause(0.2)
                assert type(app.screen).__name__ == 'AppEditorScreen'
                await pilot.press('escape')
                await pilot.pause(0.3)
                await pilot.click('#discard')
                await settle(pilot, app)
                assert type(app.screen).__name__ == 'CatalogScreen'
                assert user_inventory(modules).read_text() == USER_TEXT

        run(scenario())


class TestCopies:
    def test_edit_a_builtin_app_saves_a_copy(self, modules, quiet_host):
        api = setup(modules, config='')
        builtin_path = next(layer.path for layer in api.layers if layer.name == 'builtin')
        builtin_before = builtin_path.read_text()

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                editor = await open_editor(pilot, app, 'pyenv')
                assert editor.draft.copied_from == 'builtin' and editor.draft.layer == 'user'
                assert 'copy' in str(editor.query_one('#editor-notice-text').render())
                assert user_inventory(modules).read_text() == USER_TEXT
                assert not editor.query_one('#save').disabled
                await set_input(pilot, editor, '#input-description', 'My pyenv')
                await pilot.press('ctrl+s')
                await settle(pilot, app)
                text = user_inventory(modules).read_text()
                assert '# List of actions' in text
                assert yaml.safe_load(text)['apps']['pyenv']['description'] == 'My pyenv'
                assert app.inventory.get_app('pyenv').source == 'user'
                assert builtin_path.read_text() == builtin_before

        run(scenario())

    def test_copy_into_an_inventory_that_excludes_the_app(self, modules, quiet_host):
        api = setup(modules, config="USER_INVENTORY: {exclude: [pyenv]}\n")

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                editor = await open_editor(pilot, app, 'pyenv')
                notice = str(editor.query_one('#editor-notice-text').render())
                assert "excludes 'pyenv' by 'pyenv'" in notice

        run(scenario())


class TestNewApp:
    def test_new_app_in_the_user_inventory(self, modules, quiet_host):
        api = setup(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await pilot.press('n')
                await pilot.pause(0.3)
                editor = app.screen
                assert type(editor).__name__ == 'AppEditorScreen' and editor.draft.new
                assert editor.query_one('#inventory-choice').value == 'user'
                assert editor.query_one('#save').disabled
                await set_input(pilot, editor, '#input-name', 'newtool')
                await set_input(pilot, editor, '#input-description', 'A new tool')
                editor.show_section('Managers')
                await set_yaml(pilot, editor, 'section-managers', 'managers:\n  apt:\n')
                assert not editor.query_one('#save').disabled
                await pilot.press('ctrl+s')
                await settle(pilot, app)
                text = user_inventory(modules).read_text()
                assert text == USER_TEXT + '  newtool:\n    description: A new tool\n    managers:\n      apt:\n'
                assert app.screen.highlighted == 'newtool'

        run(scenario())

    def test_name_rules(self, modules, quiet_host):
        api = setup(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await pilot.press('n')
                await pilot.pause(0.3)
                editor = app.screen
                await set_input(pilot, editor, '#input-name', 'mytool')
                assert 'already defines' in str(editor.query_one('#field-name .field-error').render())
                assert editor.query_one('#save').disabled
                await set_input(pilot, editor, '#input-name', 'onlyname')
                assert not editor.query_one('#save').disabled
                await pilot.press('ctrl+s')
                await settle(pilot, app)
                assert yaml.safe_load(user_inventory(modules).read_text())['apps']['onlyname'] == {}

        run(scenario())

    def test_shared_inventory_and_override_warnings(self, modules, quiet_host):
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'neovim': {'description': 'Alice vim'}})
        api = setup(modules, config=NO_BUILTIN + f"  - {{name: alice, path: {alice.as_posix()}}}\n")

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await pilot.press('n')
                await pilot.pause(0.3)
                editor = app.screen
                await set_input(pilot, editor, '#input-name', 'neovim')
                notice = str(editor.query_one('#editor-notice-text').render())
                assert "would override the definition of 'neovim' from 'alice'" in notice
                assert editor.query_one('#copy-instead').display
                await pilot.click('#copy-instead')
                await pilot.pause(0.3)
                editor = app.screen
                assert editor.draft.copied_from == 'alice'
                assert editor.query_one('#input-description').text == 'Alice vim'

                await pilot.press('escape')
                await settle(pilot, app)
                await pilot.press('n')
                await pilot.pause(0.3)
                editor = app.screen
                editor.query_one('#inventory-choice').value = 'alice'
                await pilot.pause(0.1)
                await set_input(pilot, editor, '#input-name', 'tmux')
                assert "'tmux' from 'user' would hide the new app" in str(editor.query_one('#editor-notice-text').render())
                await set_input(pilot, editor, '#input-name', 'helix')
                await pilot.press('ctrl+s')
                await settle(pilot, app)
                assert 'helix' in yaml.safe_load(alice.read_text())['apps']
                assert user_inventory(modules).read_text() == USER_TEXT

        run(scenario())

    def test_new_app_from_settings(self, modules, quiet_host):
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'neovim': {}})
        api = setup(modules, config=f"INVENTORY_SOURCES:\n  - {{name: alice, path: {alice.as_posix()}}}\n")

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await pilot.press('comma')
                await settle(pilot, app)
                pane = app.screen.pane()
                pane.highlighted = 'builtin'
                pane.refresh_view()
                assert app.screen.query_one('#new-app').disabled
                assert 'read-only' in app.screen.query_one('#layer-body').plain
                pane.highlighted = 'alice'
                pane.refresh_view()
                await pilot.press('n')
                await pilot.pause(0.3)
                editor = app.screen
                assert type(editor).__name__ == 'AppEditorScreen'
                assert editor.draft.layer == 'alice'

        run(scenario())


class TestRemove:
    def test_remove_and_override_becomes_active(self, modules, quiet_host):
        base = write_inventory(modules.home.joinpath('base.yml'), {'tmux': {'description': 'Base tmux'}})
        api = setup(modules, system=f"INVENTORY_SOURCES:\n  - {{name: base, path: {base.as_posix()}}}\n")

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await highlight(pilot, app, 'tmux')
                await pilot.press('delete')
                await pilot.pause(0.3)
                assert type(app.screen).__name__ == 'RemoveAppScreen'
                await pilot.click('#yes')
                await settle(pilot, app)
                assert 'tmux' not in yaml.safe_load(user_inventory(modules).read_text())['apps']
                assert '# Terminal multiplexer' not in user_inventory(modules).read_text()
                assert "from 'base' is now active" in notes(app)
                assert app.inventory.get_app('tmux').source == 'base'

        run(scenario())

    def test_guard_defaults_to_cancel(self, modules, quiet_host):
        api = setup(modules)
        modules.state.StateStore().record_install('mytool', source='user', method='script')
        api = modules.inventory.AppInventory().load(quiet=True)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await highlight(pilot, app, 'mytool')
                await pilot.press('delete')
                await pilot.pause(0.3)
                dialog = app.screen
                assert type(dialog).__name__ == 'RemoveAppScreen'
                assert 'custom installer' in str(dialog.query_one('#remove-message').render())
                assert app.focused.id == 'no'
                await pilot.press('enter')
                await settle(pilot, app)
                assert user_inventory(modules).read_text() == USER_TEXT

        run(scenario())

    def test_read_only_definitions_offer_no_remove(self, modules, quiet_host):
        api = setup(modules, config='')

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                catalog = await highlight(pilot, app, 'pyenv')
                await settle(pilot, app)
                body = catalog.query_one('#detail-body').plain
                assert 'Remove' not in body and 'Rename' not in body
                assert catalog.query_one('#do-edit').display
                await pilot.press('delete')
                await pilot.pause(0.2)
                assert type(app.screen).__name__ == 'CatalogScreen'
                assert 'read-only' in notes(app)

        run(scenario())


class TestRename:
    def test_preview_and_rename(self, modules, quiet_host):
        api = setup(modules, config=NO_BUILTIN + "VERSIONS: {mytool: '2.0'}\nHIDDEN_APPS: [mytool]\n")

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                app.screen.model.set_filter('state', {'hidden'})
                await highlight(pilot, app, 'mytool')
                await pilot.press('r')
                await pilot.pause(0.3)
                dialog = app.screen
                assert type(dialog).__name__ == 'RenameScreen'
                await set_input(pilot, dialog, '#new-name', 'my-tool')
                preview = str(dialog.query_one('#rename-body').render())
                assert 'VERSIONS' in preview and 'HIDDEN_APPS' in preview
                await pilot.click('#yes')
                await settle(pilot, app)
                text = user_inventory(modules).read_text()
                assert text == USER_TEXT.replace('  mytool:', '  my-tool:')
                config = yaml.safe_load(modules.utils.Config.FILE.read_text())
                assert config['VERSIONS'] == {'my-tool': '2.0'} and config['HIDDEN_APPS'] == ['my-tool']
                assert app.inventory.get_app('my-tool') is not None

        run(scenario())

    def test_refusals(self, modules, quiet_host):
        base = write_inventory(modules.home.joinpath('base.yml'), {'tmux': {}})
        api = setup(modules, system=f"INVENTORY_SOURCES:\n  - {{name: base, path: {base.as_posix()}}}\n")
        modules.state.StateStore().record_install('mytool', source='user', method='script')
        api = modules.inventory.AppInventory().load(quiet=True)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await highlight(pilot, app, 'mytool')
                await pilot.press('r')
                await pilot.pause(0.2)
                assert type(app.screen).__name__ == 'CatalogScreen'
                assert "Uninstall it ('aplet uninstall mytool')" in notes(app)
                await highlight(pilot, app, 'tmux')
                await pilot.press('r')
                await pilot.pause(0.2)
                assert "'base' also defines 'tmux'" in notes(app)

        run(scenario())

    def test_shared_inventory_warning(self, modules, quiet_host):
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'myvim': {}})
        api = setup(modules, config=NO_BUILTIN + f"  - {{name: alice, path: {alice.as_posix()}}}\n")

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await highlight(pilot, app, 'myvim')
                await pilot.press('r')
                await pilot.pause(0.3)
                await set_input(pilot, app.screen, '#new-name', 'mvim')
                assert "other people's configurations" in str(app.screen.query_one('#rename-body').render())

        run(scenario())


class TestOverrideReview:
    def changed_override(self, modules):
        base = write_inventory(modules.home.joinpath('base.yml'), {
            'tmux': {'description': 'Base tmux', 'managers': {'apt': None}},
            'mytool': {'description': 'Base tool'},
        })
        api = setup(modules, system=f"INVENTORY_SOURCES:\n  - {{name: base, path: {base.as_posix()}}}\n")
        write_inventory(base, {
            'tmux': {'description': 'Base tmux', 'managers': {'apt': None, 'pacman': None}},
            'mytool': {'description': 'Base tool'},
        })
        return modules.inventory.AppInventory().load(quiet=True)

    def test_marker_filter_and_details(self, modules, quiet_host):
        api = self.changed_override(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                catalog = await highlight(pilot, app, 'tmux')
                await settle(pilot, app)
                entry = app.model.get('tmux')
                assert entry.upstream_changed and not app.model.get('mytool').upstream_changed
                assert 'Δ' in str(catalog._row(entry, depth=0))
                body = catalog.query_one('#detail-body').plain
                assert 'upstream  base (ro) changed' in body.splitlines()
                assert 'Compare  Mark reviewed  Try upstream  Revert' in body
                assert str(catalog.query_one('#details-origin').tooltip).startswith('base: ')
                assert 'overrides' not in body  # the upstream row names the hidden layers
                app.model.set_filter('state', {'upstream changed'})
                assert [found.name for found, _ in app.model.visible()] == ['tmux']

        run(scenario())

    def test_compare_and_mark_reviewed(self, modules, quiet_host):
        api = self.changed_override(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await highlight(pilot, app, 'tmux')
                await pilot.press('o')
                await pilot.pause(0.3)
                dialog = app.screen
                assert type(dialog).__name__ == 'OverrideCompareScreen'
                upstream = str(dialog.query_one('#compare-upstream').render())
                mine = str(dialog.query_one('#compare-mine').render())
                assert '+   apt: null' in upstream
                assert 'apt' not in mine
                await pilot.click('#reviewed')
                await settle(pilot, app)
                assert not app.model.get('tmux').upstream_changed

        run(scenario())

    def test_try_upstream_and_use_mine_again(self, modules, quiet_host):
        api = self.changed_override(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                catalog = await highlight(pilot, app, 'tmux')
                catalog.action_override('try', 'tmux')
                await settle(pilot, app)
                assert modules.utils.Config.user_inventory_exclude() == ('tmux',) or list(
                    modules.utils.Config.user_inventory_exclude()) == ['tmux']
                assert app.inventory.get_app('tmux').source == 'base'
                assert 'tmux' in yaml.safe_load(user_inventory(modules).read_text())['apps']
                catalog = await highlight(pilot, app, 'tmux')
                assert 'Use mine again' in catalog.query_one('#detail-body').plain
                editor = await open_editor(pilot, app, 'tmux')
                assert editor.draft.layer == 'user' and editor.draft.copied_from is None
                assert "excludes it by 'tmux'" in str(editor.query_one('#editor-notice-text').render())
                await pilot.press('escape')
                await settle(pilot, app)
                catalog = await highlight(pilot, app, 'tmux')
                catalog.action_override('mine', 'tmux')
                await settle(pilot, app)
                assert list(modules.utils.Config.user_inventory_exclude()) == []
                assert app.inventory.get_app('tmux').source == 'user'

        run(scenario())

    def test_revert(self, modules, quiet_host):
        api = self.changed_override(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                catalog = await highlight(pilot, app, 'tmux')
                catalog.action_override('revert', 'tmux')
                await pilot.pause(0.3)
                await pilot.click('#yes')
                await settle(pilot, app)
                assert 'tmux' not in yaml.safe_load(user_inventory(modules).read_text())['apps']
                assert "from 'base' is now active" in notes(app)

        run(scenario())


class TestShortcuts:
    def test_cheatsheets(self, modules, quiet_host):
        api = setup(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await pilot.press('f1')
                await pilot.pause()
                catalog = {description for _, _, description in app.screen.entries}
                assert {'Edit the app', 'New app', 'Rename the app', 'Remove the app from its inventory',
                        'Compare the override with upstream'} <= catalog
                await pilot.press('escape')
                await open_editor(pilot, app, 'mytool')
                await pilot.press('f1')
                await pilot.pause()
                editor = {description for _, _, description in app.screen.entries}
                assert {'Save the app', 'Discard the changes', 'Next section', 'Previous section', 'Back'} <= editor

        run(scenario())

    def test_editor_fits_80_by_24(self, modules, quiet_host):
        api = setup(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=(80, 24)) as pilot:
                await settle(pilot, app)
                catalog = await highlight(pilot, app, 'tmux')
                screen_width = app.size.width
                shown = [widget for widget in catalog.query('#detail-bar > *') if widget.display]
                assert {'detail-title', 'do-edit', 'do-hide'} <= {widget.id for widget in shown}
                for widget in shown:
                    assert widget.region.width > 0 and widget.region.right <= screen_width, widget.id
                assert str(catalog.query_one('#do-edit').label) == '✎'
                editor = await open_editor(pilot, app, 'tmux')
                assert editor.query_one('#save').region.width > 0
                assert editor.query_one('#discard').region.right <= screen_width
                assert editor.query_one('#input-description').region.width >= 20
                # Narrow panes stack the General form in one column.
                assert editor.query_one('.general-form').has_class('-narrow')
                homepage, candidate = editor.query_one('#field-homepage').region, editor.query_one('#field-candidate').region
                assert candidate.y > homepage.y and candidate.x == homepage.x

        run(scenario())


def plain(renderable):
    from rich.console import Console

    console = Console(width=200, record=True, file=io.StringIO())
    console.print(renderable)
    return console.export_text()


class TestLayout:
    def test_examples_of_the_help_are_valid(self, modules, quiet_host):
        api = setup(modules)
        help = importlib.import_module('aplet.tui.editor_help')
        entry = {}
        for section in help.SECTION_HELP.values():
            if section.example:
                entry.update(yaml.safe_load(section.example))
            assert section.url.startswith(help.DOCS_URL)
        assert set(entry) >= {'description', 'versions', 'managers', 'installers', 'uninstallers', 'post_install', 'probes'}
        api.parse_app_item('vscode', entry)

    def test_header_help_toggles_and_is_remembered(self, modules, quiet_host):
        api = setup(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                editor = await open_editor(pilot, app, 'tmux')
                header = editor.query_one('#section-header')
                assert header.open and 'Lists are comma-separated' in plain(header.help)
                assert editor.query_one('#input-homepage').placeholder == 'https://code.visualstudio.com'
                await pilot.press('ctrl+down')
                await pilot.pause()
                assert header.title == 'Versions' and 'APP@VERSION' in plain(header.help)
                await pilot.press('f2')
                await pilot.pause()
                assert not header.open and not header.query_one('.section-help').display
                await pilot.click('.section-info')
                await pilot.pause()
                assert header.open
                await pilot.press('f2', 'escape')
                await settle(pilot, app)
                editor = await open_editor(pilot, app, 'tmux')
                assert not editor.query_one('#section-header').open

        run(scenario())

    def test_destination_is_in_the_save_tooltip_not_a_notice(self, modules, quiet_host):
        api = setup(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                editor = await open_editor(pilot, app, 'tmux')
                assert 'your user inventory' in str(editor.query_one('#save').tooltip)
                assert 'user inventory' in str(editor.query_one('#editor-target').render())
                assert not editor.query_one('#editor-notice').display
                assert not editor.query_one('#editor-modified').display
                await set_input(pilot, editor, '#input-tags', 'cli, terminal')
                assert editor.query_one('#editor-modified').display
                assert not editor.query_one('.general-form').has_class('-narrow')
                homepage, candidate = editor.query_one('#field-homepage').region, editor.query_one('#field-candidate').region
                assert candidate.y == homepage.y and candidate.x > homepage.x

        run(scenario())

    def test_multiline_description_is_saved_as_a_block(self, modules, quiet_host):
        api = setup(modules)

        async def scenario():
            app = make_app(api)
            async with app.run_test(size=SIZE) as pilot:
                editor = await open_editor(pilot, app, 'mytool')
                await set_input(pilot, editor, '#input-description', 'My tool.\nIt does things.\n')
                await pilot.press('ctrl+s')
                await settle(pilot, app)
                text = user_inventory(modules).read_text()
                assert '    description: |-\n      My tool.\n      It does things.\n' in text
                assert app.inventory.get_app('mytool').description == 'My tool.\nIt does things.'

        run(scenario())
