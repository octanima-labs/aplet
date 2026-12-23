"""Tests for the TUI: the catalog model, symbols, version choices, the CLI entry, and the screens.

Screens run headless through Textual's Pilot against the fake host of the
manager-bootstrap tests: no package manager, installer, or sudo ever runs.
"""

import asyncio
import importlib
import sys

import pytest
import yaml

from tests.test_manager_bootstrap import LINUX_INSTALLER, host, load_inventory  # noqa: F401  (fixture and helpers)

# Slow Pilot-driven screens; the pre-push hook skips them unless the push touches the TUI.
pytestmark = pytest.mark.tui


SIZE = (140, 40)


# Helpers


def tui(name):
    return importlib.import_module(f'aplet.tui.{name}')


def view(modules, name, **fields):
    listing = importlib.import_module('aplet.listing')
    defaults = dict(name=name, installed=False, managed=False, method=None, detected=True)
    defaults.update(fields)
    return listing.AppView(**defaults)


def entry(modules, name, **fields):
    m = tui('model')
    switchable = fields.pop('switchable', False)
    return m.CatalogEntry(name, view(modules, name, **fields), switchable=switchable)


def run(coroutine):
    return asyncio.run(coroutine)


async def settle(pilot, app, seconds=5.0):
    """Wait until background detection, previews, and runs are idle."""
    for _ in range(int(seconds / 0.05)):
        await pilot.pause(0.05)
        busy = app.detecting or any(worker.is_running for worker in app.workers)
        if not busy:
            return
    raise AssertionError('the TUI did not settle')


def make_app(modules, api, **kwargs):
    app_module = tui('app')
    symbols = importlib.import_module('aplet.symbols').Symbols(unicode=True)
    return app_module.AppletApp(api, symbols=symbols, **kwargs)


def catalog(app):
    return app.screen if type(app.screen).__name__ == 'CatalogScreen' else next(
        screen for screen in app.screen_stack if type(screen).__name__ == 'CatalogScreen'
    )


async def highlight(pilot, app, name):
    screen = catalog(app)
    screen.highlighted = name
    screen.refresh_catalog()
    await pilot.pause()


@pytest.fixture(autouse=True)
def keep_root_logging():
    """Restore the root logger's handlers, which the CLI entry may replace."""
    import logging

    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield
    for handler in root.handlers[:]:
        if handler not in handlers:
            root.removeHandler(handler)
    for handler in handlers:
        if handler not in root.handlers:
            root.addHandler(handler)
    root.setLevel(level)


@pytest.fixture(autouse=True)
def no_sudo(modules, monkeypatch):
    monkeypatch.setattr(importlib.import_module('aplet.elevation'), 'applies', lambda: False)


# Model


class TestModel:
    def test_fuzzy_search_matches_names_tags_and_categories(self, modules):
        m = tui('model')
        model = m.CatalogModel()
        model.set_entries([
            entry(modules, 'lazygit', tags=('git',)),
            entry(modules, 'firefox', tags=('browser',), category=('internet', 'browsers')),
            entry(modules, 'tmux'),
        ])

        model.set_query('lzgt')
        assert [found.name for found, _ in model.visible()] == ['lazygit']
        model.set_query('browser')
        assert [found.name for found, _ in model.visible()] == ['firefox']
        model.set_query('')
        assert [found.name for found, _ in model.visible()] == ['firefox', 'lazygit', 'tmux']

    def test_name_ranks_above_description(self, modules):
        m = tui('model')
        model = m.CatalogModel()
        model.set_entries([
            entry(modules, 'zed', description='An editor, not git'),
            entry(modules, 'git'),
        ])

        model.set_query('git')

        assert [found.name for found, _ in model.visible()][0] == 'git'

    def test_filters_combine_within_and_across_kinds(self, modules):
        m = tui('model')
        model = m.CatalogModel()
        model.set_entries([
            entry(modules, 'neovim', tags=('editor', 'cli'), installed=True),
            entry(modules, 'pycharm', tags=('ide',)),
            entry(modules, 'tmux', tags=('cli',), installed=True),
        ])

        model.set_filter('tag', {'editor', 'ide'})
        assert [found.name for found, _ in model.visible()] == ['neovim', 'pycharm']
        model.set_filter('tag', {'cli'})
        model.set_filter('state', {m.INSTALLED})
        assert [found.name for found, _ in model.visible()] == ['neovim', 'tmux']
        model.set_filter('state', {m.NOT_INSTALLED})
        assert model.visible() == []

    def test_category_filter_matches_path_prefixes(self, modules):
        m = tui('model')
        model = m.CatalogModel()
        model.set_entries([entry(modules, 'neovim', category=('development', 'editors'))])

        model.set_filter('category', {'development'})

        assert [found.name for found, _ in model.visible()] == ['neovim']
        assert 'development > editors' in model.facets()['category']

    def test_hidden_apps_only_with_the_hidden_state(self, modules):
        m = tui('model')
        model = m.CatalogModel()
        model.set_entries([entry(modules, 'steam', hidden_by='tag:games'), entry(modules, 'tmux')])

        assert [found.name for found, _ in model.visible()] == ['tmux']
        model.set_filter('state', {m.HIDDEN})
        assert [found.name for found, _ in model.visible()] == ['steam']

    def test_detecting_entries_match_no_state(self, modules):
        m = tui('model')
        model = m.CatalogModel()
        model.set_entries([entry(modules, 'tmux', detected=False)])

        assert len(model.visible()) == 1
        model.set_filter('state', {m.INSTALLED, m.NOT_INSTALLED})
        assert model.visible() == []

    def test_actions_follow_the_state(self, modules):
        m = tui('model')
        listing = importlib.import_module('aplet.listing')

        assert entry(modules, 'htop', method='pacman').actions() == (m.INSTALL,)
        assert entry(modules, 'steam').actions() == ()
        assert entry(modules, 'tmux', installed=True).actions() == (m.UNINSTALL,)
        assert entry(modules, 'nodejs', installed=True, switchable=True).actions() == (m.SWITCH, m.UNINSTALL)
        assert entry(modules, 'tmux', detected=False, method='pacman').actions() == ()
        orphan = m.CatalogEntry('old', orphan=listing.OrphanView('old', method='apt'), orphan_uninstallable=True)
        assert orphan.actions() == (m.UNINSTALL,) and orphan.state == m.ORPHANED

    def test_selection_survives_searches_and_targets_it(self, modules):
        m = tui('model')
        model = m.CatalogModel()
        model.set_entries([entry(modules, 'tmux'), entry(modules, 'lazygit')])

        model.toggle('tmux')
        model.set_query('git')
        model.toggle('lazygit')

        assert model.selected == {'tmux', 'lazygit'}
        assert [target.name for target in model.targets('tmux')] == ['lazygit', 'tmux']
        model.clear_selection()
        assert [target.name for target in model.targets('tmux')] == ['tmux']


class TestSymbols:
    def test_ascii_fallback(self, modules):
        symbols = importlib.import_module('aplet.symbols')

        assert not symbols.supports_unicode('ascii')
        assert symbols.supports_unicode('UTF-8')
        plain = symbols.Symbols(unicode=False)
        assert all(ord(char) < 128 for name in symbols.ASCII for char in plain[name])
        assert plain.icon('🔧') == ''

    def test_icons_lose_the_variation_selector(self, modules):
        assert importlib.import_module('aplet.symbols').Symbols(unicode=True).icon('⚙️') == '⚙'


class TestRowNames:
    def test_long_names_are_shortened_in_the_middle(self, modules):
        truncate = tui('catalog')._truncate_middle

        assert truncate('understand-anything', 16) == 'understa…nything'
        assert truncate('understand-anything', 15) == 'underst…nything'
        assert truncate('hermes-agent', 12) == 'hermes-agent'
        assert truncate('tmux', 8) == 'tmux'
        assert len(truncate('understand-anything', 9)) == 9


class TestLinks:
    def test_only_web_links_open_on_click(self, modules):
        from rich.style import Style
        from rich.text import Text

        text = Text()
        text.append('https://example.org', style=Style(link='https://example.org'))
        text.append(' ')
        text.append('file:///etc/passwd', style=Style(link='file:///etc/passwd'))

        tui('catalog').clickable_links(text)

        clicks = [span.style.meta.get('@click') for span in text.spans if isinstance(span.style, Style) and span.style.meta]
        assert clicks == [('screen.open_url', ('https://example.org',))]


    def test_short_url_drops_the_scheme_and_trailing_slash(self, modules):
        short_url = tui('catalog').short_url

        assert short_url('https://nodejs.org/') == 'nodejs.org'
        assert short_url('HTTP://example.org/a/b') == 'example.org/a/b'
        assert short_url('file:///etc/') == 'file:///etc'


class TestMethodChoices:
    def test_candidate_is_bracketed_where_it_is(self, modules):
        listing = importlib.import_module('aplet.listing')

        def rows(**fields):
            return {key: value.plain for key, value in listing.method_choices(view(modules, 'demo', **fields))}

        assert rows(method='apt', methods=('flatpak', 'apt'), unavailable_methods=('snap',)) == {
            'available': 'flatpak, [apt]', 'unavailable': 'snap',
        }
        assert rows(method='snap', unavailable_methods=('snap',)) == {'unavailable': '[snap]'}
        assert rows(method='apt', methods=('flatpak',)) == {'available': 'flatpak, [apt]'}
        assert rows() == {}

    def test_marker_notes_explain_marked_names_only(self, modules):
        listing = importlib.import_module('aplet.listing')
        fields = dict(custom_methods=frozenset({'arch'}), bootstrap={'cargo': 'rustup'})

        notes = listing.marker_notes(view(modules, 'demo', **fields), ['apt', 'arch', 'cargo', 'arch'])
        installed = listing.marker_notes(view(modules, 'demo', installed=True, **fields), ['arch'])

        assert notes == [
            ('x:arch', 'Custom installer'),
            ('+cargo', "Installs 'rustup' first"),
        ]
        assert installed == [('x:arch', 'Custom uninstaller')]
        assert listing.manager_labels(view(modules, 'demo', managers=('apt', 'cargo'), **fields)).plain == 'apt, +cargo'

    def test_candidate_is_bold(self, modules):
        listing = importlib.import_module('aplet.listing')

        (_, text), = listing.method_choices(view(modules, 'demo', method='apt', methods=('apt',)))

        assert text.style == 'bold' or any('bold' in str(span.style) for span in text.spans)


class TestCategoryTree:
    PATHS = ['b', 'a', 'a > y', 'a > x', 'a > x > deep', 'a > x > Deeper', 'b > z']

    def test_paths_come_in_tree_order_with_rich_tree_guides(self, modules):
        tree = tui('catalog').category_tree(self.PATHS)

        assert [(path, prompt.plain) for path, prompt in tree] == [
            ('a', 'a'),
            ('a > x', '├── x'),
            ('a > x > deep', '│   ├── deep'),
            ('a > x > Deeper', '│   └── Deeper'),
            ('a > y', '└── y'),
            ('b', 'b'),
            ('b > z', '└── z'),
        ]
        prompt = dict(tree)['a > x > deep']
        assert [str(span.style) for span in prompt.spans] == ['dim']  # only the guides

    def test_ascii_guides(self, modules):
        tree = dict(tui('catalog').category_tree(self.PATHS, unicode=False))

        assert tree['a > x > deep'].plain == '|   |-- deep'
        assert tree['a > y'].plain == '`-- y'


class TestDetailSections:
    def test_fields_go_to_their_section_and_unknown_keys_to_other(self, modules):
        from rich.text import Text

        details = tui('details')
        fields = [(key, Text(key)) for key in ('description', 'installed', 'managers', 'available', 'tags', 'source', 'new_key')]

        sections = details.group_fields(fields)

        assert [(section.title, [key for key, _ in section.rows]) for section in sections] == [
            ('Status', ['installed']),
            ('Methods', ['available']),
            ('Manifest', ['managers']),
            ('Origin', ['source']),
            ('Other', ['new_key']),
        ]

    def test_every_detail_key_has_a_place(self, modules):
        details = tui('details')
        listing = importlib.import_module('aplet.listing')
        placed = details.SUMMARY_KEYS.union(details.METHOD_KEYS, *details.SECTIONS.values())

        assert set(listing.DETAIL_KEYS) | {'hidden'} <= placed
        assert [title for column in details.COLUMNS for title in column] == list(details.SECTIONS)

    def test_fields_without_a_value_can_be_left_out(self, modules):
        listing = importlib.import_module('aplet.listing')
        app = view(modules, 'demo', managers=('apt',))

        everything = dict(listing.detail_fields(app))
        valued = dict(listing.detail_fields(app, empty=False))

        assert everything['installers'].plain == 'none'
        assert 'installers' not in valued and 'method' not in valued
        assert valued['managers'].plain == 'apt' and valued['installed'].plain == 'no'

    def test_empty_state_keeps_the_cat_whole(self, modules):
        details = tui('details')

        lines = details.empty_state().plain.split('\n')
        offset = lines[1].index('ZZZzz')
        assert lines[0][offset:].startswith('      |\\')
        assert 'Highlight an app' in details.empty_state().plain
        assert 'No apps match' in details.empty_state(no_matches=True).plain
        assert all(ord(char) < 128 for char in details.empty_state(unicode=False).plain)


class TestVersionChoices:
    NODEJS = {'nodejs': {
        'versions': ['20', '22'],
        'default_version': '22',
        'installers': {'linux': [{'cmd': ['nvm install {{app:version}}']}]},
    }}

    def record(self, modules, name, method, version=None, value=None):
        modules.state.StateStore().record_install(
            name, source='user', method=method, version=version, version_value=value,
        )

    def test_declared_versions_with_directions(self, modules, host):
        api = load_inventory(modules, self.NODEJS)
        self.record(modules, 'nodejs', 'linux', '20', '20')
        api.reload()
        choices = tui('version_choices').version_choices(api, api.get_app('nodejs'), pin='20')

        by_name = {choice.name: choice for choice in choices}
        assert by_name['22'].direction == 'upgrade'
        assert by_name['20'].direction == 'equal' and by_name['20'].installed and by_name['20'].pinned
        assert by_name['22'].default
        assert tui('version_choices').can_switch(api, api.get_app('nodejs'))

    def test_manager_without_versions_cannot_switch(self, modules, host):
        host.tool('pacman')
        api = load_inventory(modules, {'tmux': {'managers': {'pacman': None}}})
        self.record(modules, 'tmux', 'pacman')
        api.reload()

        assert not tui('version_choices').can_switch(api, api.get_app('tmux'))


# CLI entry


class TestEntry:
    def test_without_a_terminal_the_usage_error_stays(self, modules, monkeypatch):
        monkeypatch.setattr(sys.stdin, 'isatty', lambda: False, raising=False)

        with pytest.raises(SystemExit) as exc:
            modules.main.main([])

        assert exc.value.code == 2

    def test_terminal_opens_the_tui(self, modules, monkeypatch):
        calls = []
        monkeypatch.setattr(sys.stdin, 'isatty', lambda: True, raising=False)
        monkeypatch.setattr(sys.stdout, 'isatty', lambda: True, raising=False)
        monkeypatch.setattr(importlib.import_module('aplet.tui'), 'run_tui', lambda inventory, **kw: calls.append(kw) or 0)

        assert modules.main.main(['-v']) == 0
        assert calls == [{'verbose': 1, 'quiet': False}]

    def test_invalid_config_does_not_open_the_tui(self, modules, monkeypatch, capsys):
        monkeypatch.setattr(sys.stdin, 'isatty', lambda: True, raising=False)
        monkeypatch.setattr(sys.stdout, 'isatty', lambda: True, raising=False)
        monkeypatch.setattr(importlib.import_module('aplet.tui'), 'run_tui', lambda *a, **k: pytest.fail('opened'))
        modules.utils.Config.data.clear()
        modules.utils.Config.FILE.parent.mkdir(parents=True, exist_ok=True)
        modules.utils.Config.FILE.write_text('VERSIONS: [nodejs]\n')

        assert modules.main.main([]) == 1
        assert 'Invalid config file' in capsys.readouterr().out

    def test_cli_import_does_not_import_textual(self, modules):
        import subprocess

        code = 'import sys, aplet.cli; print(any(m == "textual" or m.startswith("textual.") for m in sys.modules))'
        out = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, cwd=modules.repo_root)

        assert out.stdout.strip() == 'False'


# Screens


APPS = {
    'tmux': {'category': ['terminal'], 'tags': ['cli'], 'managers': {'pacman': None}},
    'htop': {'category': ['system'], 'tags': ['cli'], 'managers': {'pacman': None}},
    'pipx': {'dependencies': ['python'], 'installers': LINUX_INSTALLER},
    'python': {'installers': LINUX_INSTALLER},
    'httpie': {'description': 'HTTP client', 'managers': {'pipx': None}},
}


@pytest.fixture
def api(modules, host):
    host.tool('pacman')
    host.installs_to('pipx', 'pipx', host.local_bin())
    return load_inventory(modules, APPS)


class TestInstalledVersionsDetails:
    @pytest.fixture
    def pacman_versions(self, modules, monkeypatch):
        """Make pacman report ``tmux`` at 3.5a-1; ``gate`` holds the answer until it is set."""
        import threading

        gate = threading.Event()
        gate.set()
        asked = []

        def installed_versions(cls, target_mgr, candidate):
            asked.append(candidate)
            gate.wait(10)
            return [modules.versions.InstalledVersion('pacman', candidate, '3.5a-1')] if candidate == 'tmux' else []

        monkeypatch.setattr(modules.managers.Pacman, 'installed_versions', classmethod(installed_versions))
        modules.state.StateStore().record_install('tmux', source='user', method='pacman', package='tmux', manager={})
        return gate, asked

    def test_details_show_the_installed_versions(self, modules, api, pacman_versions):
        api.reload()

        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await highlight(pilot, app, 'tmux')
                await settle(pilot, app)
                body = catalog(app).query_one('#detail-body').plain
                assert 'installed_versions  3.5a-1 (pacman)' in body
                # Highlighting again reuses the versions found.
                await highlight(pilot, app, 'htop')
                await highlight(pilot, app, 'tmux')
                await settle(pilot, app)
                assert pacman_versions[1] == ['tmux']

        run(scenario())

    def test_installed_app_shows_uninstall_methods_and_managed(self, modules, api, pacman_versions):
        api.reload()

        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await highlight(pilot, app, 'tmux')
                await settle(pilot, app)
                lines = catalog(app).query_one('#detail-body').plain.splitlines()
                assert 'Uninstall methods' in lines and 'Install methods' not in lines
                assert "managed  yes: pacman, package tmux, from 'user'" in lines
                await highlight(pilot, app, 'htop')
                lines = catalog(app).query_one('#detail-body').plain.splitlines()
                assert 'Install methods' in lines
                assert not any(line.startswith('managed') for line in lines)

        run(scenario())

    def test_slow_detection_keeps_navigation(self, modules, api, pacman_versions):
        gate, _ = pacman_versions
        gate.clear()
        api.reload()

        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await highlight(pilot, app, 'tmux')
                body = catalog(app).query_one('#detail-body').plain
                assert 'installed_versions' in body and 'detecting' in body
                await highlight(pilot, app, 'httpie')
                assert 'HTTP client' in catalog(app).query_one('#detail-body').plain
                gate.set()
                await highlight(pilot, app, 'tmux')
                await settle(pilot, app)
                await highlight(pilot, app, 'tmux')
                assert '3.5a-1 (pacman)' in catalog(app).query_one('#detail-body').plain

        run(scenario())


class TestShell:
    def test_catalog_lists_every_app_with_its_state(self, modules, host, api):
        modules.state.StateStore().record_install('tmux', source='user', method='pacman', package='tmux', manager={})
        api.reload()

        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                states = {name: found.state for name, found in app.model.entries.items()}
                assert states['tmux'] == 'installed'
                assert states['htop'] == 'not installed'
                assert not catalog(app).query_one('#problems').display

        run(scenario())

    def test_small_terminal_asks_to_enlarge(self, modules, api):
        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=(60, 15)) as pilot:
                await pilot.pause()
                assert type(app.screen).__name__ == 'TooSmallScreen'
                await pilot.resize_terminal(*SIZE)
                await pilot.pause()
                assert type(app.screen).__name__ == 'CatalogScreen'

        run(scenario())

    def test_cheatsheet_lists_the_catalog_shortcuts(self, modules, api):
        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await pilot.press('f1')
                await pilot.pause()
                assert type(app.screen).__name__ == 'CheatsheetScreen'
                descriptions = {description for _, _, description in app.screen.entries}
                assert {'Install', 'Uninstall', 'Switch version', 'Hide/unhide', 'Search', 'Filters', 'Refresh', 'Quit'} <= descriptions
                await pilot.press('escape')
                await pilot.pause()
                assert type(app.screen).__name__ == 'CatalogScreen'

        run(scenario())

    def test_quit_is_refused_during_a_run(self, modules, api):
        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                app.running = True
                await pilot.press('q')
                await pilot.pause()
                assert app.is_running
                app.running = False

        run(scenario())

    def test_loading_problems_badge(self, modules, host):
        path = modules.inventory_path
        path.write_text('### APLET INVENTORY ###\napps:\n  broken:\n    managers: pacman\n  tmux: {}\n')
        api = modules.inventory.AppInventory().load(path, quiet=True)

        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                badge = catalog(app).query_one('#problems')
                assert badge.display and '1' in str(badge.label)
                await pilot.press('p')
                await pilot.pause()
                assert type(app.screen).__name__ == 'ProblemsScreen'
                assert app.screen.findings[0].subject == 'broken'
                assert app.screen.findings[0].locations

        run(scenario())


class TestCatalog:
    def test_filter_dialog_fits_a_small_terminal(self, modules, api):
        facets = {
            'category': ['dev'] + [f'dev > sub{index:02}' for index in range(30)],
            'tag': [f'tag{index:02}' for index in range(30)],
            'inventory': ['builtin'], 'method': ['pacman', 'pipx'], 'state': ['installed', 'not installed'],
        }

        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=(80, 24)) as pilot:
                await settle(pilot, app)
                current = {kind: set() for kind in facets}
                app.push_screen(tui('catalog').FilterScreen(facets, current))
                await pilot.pause()
                dialog = app.screen.query_one('#filters-dialog').region
                apply = app.screen.query_one('#apply').region
                assert apply.bottom <= dialog.bottom <= 24
                assert dialog.bottom - apply.bottom <= 2  # border and padding, no empty rows
                prompts = [str(option.prompt) for option in app.screen.query_one('#filter-category').options[:2]]
                assert prompts == ['dev', '├── sub00']
                app.screen.query_one('#filter-tag').select('tag03')
                await pilot.pause()
                assert str(app.screen.query_one('#filter-title-tag').render()) == 'Tag · 1'

        run(scenario())

    def test_views_switch_and_keep_the_search(self, modules, api):
        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await pilot.press('slash', *'htp', 'enter')
                await pilot.pause()
                screen = catalog(app)
                tree = screen.query_one('CatalogTree')
                assert screen.view_mode == 'tree'
                await pilot.press('v')
                await pilot.pause()
                assert screen.view_mode == 'list'
                names = [node.data[1] for node in tree.root.children]
                assert names[0] in {'htop', 'httpie'}
                assert screen.query_one('#search').value == 'htp'

        run(scenario())

    def test_tree_groups_by_category(self, modules, api):
        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                tree = catalog(app).query_one('CatalogTree')
                groups = [str(node.label) for node in tree.root.children]
                assert any('terminal' in label for label in groups)
                assert groups[-1] == 'Uncategorized'

        run(scenario())

    def test_details_show_the_app(self, modules, api):
        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                screen = catalog(app)
                assert 'Nothing to see here' in screen.query_one('#detail-body').plain
                await highlight(pilot, app, 'httpie')
                body = screen.query_one('#detail-body').plain
                assert 'HTTP client' in body
                assert 'Status' in body and 'Origin' in body
                # The name is the bar's title only, and empty fields are left out.
                assert 'httpie' in str(screen.query_one('#detail-title').render())
                assert not body.startswith('httpie') and 'none' not in body.split()

        run(scenario())

    NODEJS = {'nodejs': {
        'description': 'JavaScript runtime', 'homepage': 'https://nodejs.org/en/',
        'category': ['development', 'javascript'], 'tags': ['javascript', 'cli'],
        'managers': {'pacman': None, 'apt': None},
    }}

    def test_header_shows_the_homepage(self, modules, host):
        host.tool('pacman')
        api = load_inventory(modules, self.NODEJS)

        async def scenario():
            app = make_app(modules, api)
            opened = []
            app.open_url = opened.append
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await highlight(pilot, app, 'nodejs')
                screen = catalog(app)
                title, link = screen.query_one('#detail-title'), screen.query_one('#detail-homepage')
                assert str(link.render()) == '↗ nodejs.org/en'
                assert str(link.tooltip) == 'https://nodejs.org/en/'
                assert title.region.right <= link.region.x
                assert link.region.right <= screen.query_one('#do-edit').region.x
                assert 'nodejs.org' not in screen.query_one('#detail-body').plain
                await pilot.click('#detail-homepage')
                assert opened == ['https://nodejs.org/en/']
                await highlight(pilot, app, 'httpie')
                assert not link.display

        run(scenario())

    def test_long_homepage_shrinks_before_the_name(self, modules, host):
        host.tool('pacman')
        url = 'https://example.org/' + 'a-very-long-path/' * 6
        api = load_inventory(modules, {'tool': {'homepage': url, 'managers': {'pacman': None}}})

        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=(80, 24)) as pilot:
                await settle(pilot, app)
                await highlight(pilot, app, 'tool')
                screen = catalog(app)
                title, link = screen.query_one('#detail-title'), screen.query_one('#detail-homepage')
                assert title.region.width >= len('tool')
                assert 0 <= link.region.width < len(url)
                assert link.region.right <= screen.query_one('#do-edit').region.x

        run(scenario())

    @pytest.mark.parametrize(('size', 'side_by_side'), [((200, 40), True), ((80, 24), False)])
    def test_category_and_tags_share_a_row_above_the_description(self, modules, host, size, side_by_side):
        host.tool('pacman')
        api = load_inventory(modules, self.NODEJS)

        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=size) as pilot:
                await settle(pilot, app)
                await highlight(pilot, app, 'nodejs')
                screen = catalog(app)
                category, tags = screen.query_one('#detail-category').region, screen.query_one('#detail-tags').region
                description = screen.query_one('#detail-description').region
                if side_by_side:
                    assert category.y == tags.y and tags.x > category.right
                    assert tags.x == screen.query_one('#details-manifest').region.x
                else:
                    assert tags.y > category.y and tags.x == category.x
                assert description.y > max(category.bottom, tags.bottom) - 1
                body = screen.query_one('#detail-body').plain
                assert body.startswith('development › javascript\n')
                assert body.index('javascript ') < body.index('JavaScript runtime') < body.index('Status')

        run(scenario())

    def test_methods_mark_the_candidate(self, modules, host):
        host.tool('pacman')
        api = load_inventory(modules, self.NODEJS)

        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await highlight(pilot, app, 'nodejs')
                lines = catalog(app).query_one('#detail-body').plain.splitlines()
                assert 'available  [pacman]' in lines and 'unavailable  apt' in lines
                assert not any(line.startswith(('method ', 'methods ')) for line in lines)

        run(scenario())

    def test_marked_methods_explain_themselves(self, modules, api):
        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await highlight(pilot, app, 'httpie')
                screen = catalog(app)
                lines = screen.query_one('#detail-body').plain.splitlines()
                assert 'managers  +pipx' in lines
                assert 'available  [+pipx]' in lines
                methods = str(screen.query_one('#details-methods').tooltip)
                assert methods == "+pipx    Installs 'pipx' first\n[+pipx]  Preferred method"
                assert str(screen.query_one('#details-manifest').tooltip) == "+pipx  Installs 'pipx' first"

        run(scenario())

    def test_versions_and_preference_are_manifest(self, modules, host):
        host.tool('pacman')
        api = load_inventory(modules, {'tool': {'managers': {'pacman': None}, 'preference': ['pacman']}})

        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await highlight(pilot, app, 'tool')
                lines = catalog(app).query_one('#detail-body').plain.splitlines()
                manifest = lines.index('Manifest')
                assert lines[lines.index('Status') + 1:lines.index('Install methods')] == ['installed  no']
                assert lines[manifest + 1:manifest + 4] == ['versions  latest (default)', 'managers  pacman', 'preference  pacman']
                assert not catalog(app).query_one('#details-manifest').tooltip

        run(scenario())

    def test_detail_bar_buttons_carry_icons(self, modules, api):
        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                screen = catalog(app)
                await highlight(pilot, app, 'httpie')
                labels = {
                    button: str(screen.query_one(f'#{button}').label)
                    for button in ('do-edit', 'do-switch', 'do-install', 'do-uninstall', 'do-hide')
                }
                assert labels == {
                    'do-edit': '✎ Edit', 'do-switch': '⇅ Switch version', 'do-install': '↓ Install',
                    'do-uninstall': '✕ Uninstall', 'do-hide': '◐ Hide',
                }

        run(scenario())

    def test_panel_title_counts_apps_and_subtitle_the_selection(self, modules, api):
        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                screen = catalog(app)
                tree = screen.query_one('CatalogTree')
                total = len(app.model.visible())
                assert (tree.border_title, tree.border_subtitle) == (f'Apps · {total}', '')
                assert str(screen.query_one('#filters').label) == '≡'

                app.model.toggle('httpie')
                app.model.set_filter('tag', {app.model.facets()['tag'][0]})
                screen.refresh_catalog()
                await pilot.pause()
                shown = len(app.model.visible())
                assert shown < total
                assert (tree.border_title, tree.border_subtitle) == (f'Apps · {shown}/{total}', '1 selected')
                assert str(screen.query_one('#filters').label) == '≡ 1'

        run(scenario())

    def test_rows_show_no_action_symbols(self, modules, api):
        action_symbols = set('↓↺✕✎⇅')

        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                screen = catalog(app)
                tree = screen.query_one('CatalogTree')
                rows = [
                    screen._row(entry(modules, 'htop', method='pacman'), depth=0),
                    screen._row(entry(modules, 'nodejs', installed=True, switchable=True), depth=0),
                ]
                for mode in ('tree', 'list'):
                    if screen.view_mode != mode:
                        await pilot.press('v')
                        await pilot.pause()
                    rows += [node.label for node in screen._walk(tree.root) if node.data[0] == 'app']
                assert len(rows) > 2
                for row in rows:
                    assert not action_symbols & set(str(row)), str(row)
                    assert not any('@click' in getattr(span.style, 'meta', {}) for span in row.spans), row.spans

        run(scenario())

    def test_long_names_fit_their_row(self, modules, host):
        name = 'understand-anything-with-a-long-name'
        api = load_inventory(modules, {name: {'category': ['development', 'ai', 'skills'], 'managers': {'pacman': None}}})

        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=(80, 24)) as pilot:
                await settle(pilot, app)
                await highlight(pilot, app, name)
                screen = catalog(app)
                tree = screen.query_one('CatalogTree')
                node = next(node for node in screen._walk(tree.root) if node.data == ('app', name))
                label = str(node.label)
                shown = label.split()[-1]
                assert '…' in shown and shown.startswith('under') and shown.endswith('name')
                assert len(label) <= screen._row_width(3)
                assert name in str(screen.query_one('#detail-title').render())

        run(scenario())

    def test_state_markers_take_theme_colors(self, modules, api):
        async def scenario():
            m = tui('model')
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                screen = catalog(app)
                palette = screen._palette()
                for name, color in (('installed', palette[m.INSTALLED]), ('absent', 'dim')):
                    row = screen._row(entry(modules, name, installed=name == 'installed'), depth=0)
                    assert any(span.start == 1 and str(span.style).lower() == color.lower() for span in row.spans), (name, row.spans)

        run(scenario())

    def test_hide_and_unhide(self, modules, api):
        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await highlight(pilot, app, 'htop')
                await pilot.press('h')
                await settle(pilot, app)
                assert yaml.safe_load(modules.utils.Config.FILE.read_text())['HIDDEN_APPS'] == ['htop']
                assert 'htop' not in [found.name for found, _ in app.model.visible()]
                app.model.set_filter('state', {'hidden'})
                await highlight(pilot, app, 'htop')
                await pilot.press('h')
                await settle(pilot, app)
                assert yaml.safe_load(modules.utils.Config.FILE.read_text())['HIDDEN_APPS'] == []

        run(scenario())

    def test_config_changed_elsewhere_asks_before_writing(self, modules, api):
        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                modules.utils.Config.FILE.parent.mkdir(parents=True, exist_ok=True)
                modules.utils.Config.FILE.write_text('OUTPUT_LINES: 12\n')
                await highlight(pilot, app, 'htop')
                await pilot.press('h')
                await pilot.pause(0.2)
                assert type(app.screen).__name__ == 'OverwriteScreen'
                await pilot.click('#overwrite')
                await settle(pilot, app)
                assert yaml.safe_load(modules.utils.Config.FILE.read_text())['HIDDEN_APPS'] == ['htop']

        run(scenario())


class TestRuns:
    def test_plan_dialog_plans_again_when_an_option_changes(self, modules, host, api):
        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await highlight(pilot, app, 'pipx')
                await pilot.press('i')
                await settle(pilot, app)
                screen = app.screen
                assert type(screen).__name__ == 'PlanScreen'
                assert [entry.app.name for entry in screen.plan.entries] == ['python', 'pipx']
                screen.query_one('#needed').value = False
                await settle(pilot, app)
                assert screen.plan.entries == []
                assert 'missing dependencies' in screen.plan.result('pipx').reason
                assert screen.query_one('#confirm').disabled
                await pilot.press('escape')
                await pilot.pause()
                assert host.installs == []
                assert not list(importlib.import_module('aplet.session_log').sessions_dir().glob('*.log'))

        run(scenario())

    def test_confirmed_run_installs_and_logs(self, modules, host, api):
        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await highlight(pilot, app, 'pipx')
                await pilot.press('i')
                await settle(pilot, app)
                await pilot.click('#confirm')
                await settle(pilot, app)
                screen = app.screen
                assert type(screen).__name__ == 'RunScreen'
                assert screen.finished and screen.result.status == 'completed'
                assert host.installs == [('python', 'linux'), ('pipx', 'linux')]
                summary = str(screen.query_one('#run-summary').render())
                assert 'Install completed' in summary and 'Logs:' in summary
                [log] = importlib.import_module('aplet.session_log').sessions_dir().glob('*_install.log')
                assert 'tui, as install --needed pipx' in log.read_text()
                await pilot.press('escape')
                await settle(pilot, app)
                assert type(app.screen).__name__ == 'CatalogScreen'
                assert app.model.get('pipx').state == 'installed'

        run(scenario())

    def test_selection_reports_skipped_apps(self, modules, host, api):
        modules.state.StateStore().record_install('tmux', source='user', method='pacman', package='tmux', manager={})
        api.reload()

        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                app.model.selected = {'tmux', 'htop'}
                await pilot.press('i')
                await settle(pilot, app)
                screen = app.screen
                assert screen.request.targets == ['htop']
                assert screen.request.skipped == [('tmux', 'already installed')]

        run(scenario())

    def test_cancel_stops_the_rest_of_the_run(self, modules, host, api, monkeypatch):
        original = host.install

        async def scenario():
            app = make_app(modules, api)

            def install(target, method):
                outcome = original(target, method)
                if target.name == 'python':
                    app.screen.run_session.cancel()
                return outcome

            monkeypatch.setattr(host, 'install', install)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await highlight(pilot, app, 'pipx')
                await pilot.press('i')
                await settle(pilot, app)
                await pilot.click('#confirm')
                await settle(pilot, app)
                screen = app.screen
                assert screen.result.status == 'cancelled'
                assert str(screen.result.get('pipx').outcome) == 'not run'
                assert 'Install cancelled' in str(screen.query_one('#run-summary').render())

        run(scenario())

    def test_uninstall_run(self, modules, host, api, monkeypatch):
        removed = []
        modules.state.StateStore().record_install('tmux', source='user', method='pacman', package='tmux', manager={})
        api.reload()
        monkeypatch.setattr(type(api), '_uninstall_app', lambda self, app, **kwargs: removed.append(app.name) or 0)

        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await highlight(pilot, app, 'tmux')
                await pilot.press('u')
                await settle(pilot, app)
                assert type(app.screen).__name__ == 'PlanScreen'
                await pilot.click('#confirm')
                await settle(pilot, app)
                assert removed == ['tmux']
                assert 'Uninstall completed' in str(app.screen.query_one('#run-summary').render())

        run(scenario())

    def test_uninstalling_a_provider_warns_and_enter_cancels(self, modules, host, api, monkeypatch):
        removed = []
        store = modules.state.StateStore()
        store.record_install('pipx', source='user', method='linux')
        store.record_install('httpie', source='user', method='pipx', package='httpie', manager={})
        api.reload()
        monkeypatch.setattr(type(api), '_uninstall_app', lambda self, app, **kwargs: removed.append(app.name) or 0)

        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await highlight(pilot, app, 'pipx')
                await pilot.press('u')
                await settle(pilot, app)
                screen = app.screen
                assert type(screen).__name__ == 'PlanScreen'
                body = str(screen.query_one('#plan-body').render())
                assert 'httpie [dependent]' in body
                assert "Uninstalling 'pipx' removes the 'pipx' manager" in body
                assert app.focused is screen.query_one('#cancel')
                await pilot.press('enter')
                await settle(pilot, app)
                assert type(app.screen).__name__ != 'PlanScreen'
                assert removed == []

        run(scenario())


class TestVersionSwitch:
    NODEJS = {'nodejs': {
        'versions': ['20', '22'],
        'default_version': '20',
        'installers': {'linux': [{'cmd': ['nvm install {{app:version}}']}]},
    }}

    def setup(self, modules, version, value):
        api = load_inventory(modules, self.NODEJS)
        modules.state.StateStore().record_install(
            'nodejs', source='user', method='linux', version=version, version_value=value,
        )
        api.reload()
        return api

    async def open_picker(self, pilot, app):
        await settle(pilot, app)
        await highlight(pilot, app, 'nodejs')
        await pilot.press('s')
        await settle(pilot, app)
        assert type(app.screen).__name__ == 'VersionPickerScreen'
        return app.screen

    def pick(self, screen, name):
        option_list = screen.query_one('#versions')
        option_list.highlighted = [choice.name for choice in screen.choices].index(name)

    def test_upgrade_goes_to_the_plan(self, modules, host):
        api = self.setup(modules, '20', '20')

        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                picker = await self.open_picker(pilot, app)
                self.pick(picker, '22')
                await pilot.pause()
                assert not picker.query_one('#continue').disabled
                await pilot.click('#continue')
                await settle(pilot, app)
                plan = app.screen.plan
                assert plan.entries[0].switch is not None
                assert plan.entries[0].switch.direction == 'upgrade'

        run(scenario())

    def test_downgrade_needs_force(self, modules, host):
        api = self.setup(modules, '22', '22')

        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                picker = await self.open_picker(pilot, app)
                self.pick(picker, '20')
                await pilot.pause()
                assert picker.query_one('#continue').disabled
                assert 'Force' in str(picker.query_one('#picker-note').render())
                picker.query_one('#force').value = True
                await pilot.pause()
                assert not picker.query_one('#continue').disabled

        run(scenario())

    def test_pin_is_updated_after_a_successful_switch(self, modules, host):
        modules.utils.Config.FILE.parent.mkdir(parents=True, exist_ok=True)
        modules.utils.Config.FILE.write_text("VERSIONS:\n  nodejs: '20'\n")
        modules.utils.Config.load()
        modules.utils.Config.data['INVENTORY_SOURCES'] = []
        api = self.setup(modules, '20', '20')

        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                picker = await self.open_picker(pilot, app)
                self.pick(picker, '22')
                await pilot.pause()
                assert 'pinned' in str(picker.query_one('#picker-note').render())
                picker.query_one('#pin').value = True
                await pilot.click('#continue')
                await settle(pilot, app)
                await pilot.click('#confirm')
                await settle(pilot, app)
                assert app.screen.result.status == 'completed'
                assert yaml.safe_load(modules.utils.Config.FILE.read_text())['VERSIONS'] == {'nodejs': '22'}

        run(scenario())



class TestMoreScenarios:
    def test_refresh_keeps_search_filters_and_selection(self, modules, host, api, monkeypatch):
        monkeypatch.setattr(modules.inventory.AppInventory, 'load', lambda self, *a, **k: api)

        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await pilot.press('slash', *'tmux', 'enter', 'v')
                app.model.toggle('tmux')
                app.model.set_filter('tag', {'cli'})
                await pilot.press('f5')
                await settle(pilot, app)
                screen = catalog(app)
                assert screen.view_mode == 'list'
                assert app.model.query == 'tmux' and app.model.filters['tag'] == {'cli'}
                assert app.model.selected == {'tmux'}
                assert [found.name for found, _ in app.model.visible()] == ['tmux']

        run(scenario())

    def test_single_app_method_choice(self, modules, host):
        host.tool('pacman')
        host.tool('flatpak')
        api = load_inventory(modules, {'firefox': {'managers': {'pacman': None, 'flatpak': None}}})

        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await highlight(pilot, app, 'firefox')
                await pilot.press('i')
                await settle(pilot, app)
                screen = app.screen
                assert screen.plan.entries[0].method == 'pacman'
                screen.query_one('#method').value = 'flatpak'
                await settle(pilot, app)
                assert screen.plan.entries[0].method == 'flatpak'
                await pilot.click('#confirm')
                await settle(pilot, app)
                assert host.installs == [('firefox', 'flatpak')]

        run(scenario())

    @pytest.mark.parametrize('reason', ['administrator rights were not granted', 'doas must remember the password'])
    def test_elevation_not_granted_installs_nothing(self, modules, host, api, monkeypatch, reason):
        from contextlib import contextmanager

        elevation = importlib.import_module('aplet.elevation')
        monkeypatch.setattr(elevation, 'applies', lambda: True)
        monkeypatch.setattr(elevation, 'plan_needs_elevation', lambda plan, inventory: True)

        def refuse(self):
            self.reason = reason
            return False

        monkeypatch.setattr(elevation.ElevationSession, 'start', refuse)
        suspended = []

        async def scenario():
            app = make_app(modules, api)

            @contextmanager
            def suspend():
                suspended.append(True)
                yield

            monkeypatch.setattr(app, 'suspend', suspend)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await highlight(pilot, app, 'htop')
                await pilot.press('i')
                await settle(pilot, app)
                await pilot.click('#confirm')
                await settle(pilot, app)
                result = app.screen.result
                assert suspended == [True]
                assert result.status == 'failed'
                assert result.failure == reason
                assert host.installs == []

        run(scenario())

    def test_tui_run_matches_the_cli(self, modules, host, api):
        async def scenario():
            app = make_app(modules, api)
            async with app.run_test(size=SIZE) as pilot:
                await settle(pilot, app)
                await highlight(pilot, app, 'pipx')
                await pilot.press('i')
                await settle(pilot, app)
                await pilot.click('#confirm')
                await settle(pilot, app)
                return app.screen.result

        tui_result = run(scenario())
        tui_outcomes = [(found.name, str(found.outcome), found.method) for found in tui_result.apps]
        tui_installs = list(host.installs)
        tui_records = {name: record.method for name, record in api.state.records().items()}

        modules.state_path.unlink()
        host.installs.clear()
        for path in host.local_bin().glob('pipx*'):
            path.unlink()
        api.reload()
        cli_result = api.install('pipx', needed=True, yes=True)

        assert [(found.name, str(found.outcome), found.method) for found in cli_result.apps] == tui_outcomes
        assert host.installs == tui_installs
        assert {name: record.method for name, record in api.state.records().items()} == tui_records
