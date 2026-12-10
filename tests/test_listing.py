"""Inventory listings: `aplet inv list` and `aplet inv search` tables, rows, details, and JSON.

No real package manager runs: the host is the fake one of the bootstrap tests.
Under pytest standard output is not a terminal, so listings print plain rows
unless a test makes it look like one.
"""

import json
import re
import sys

import pytest
import yaml
from rich.cells import cell_len
from rich.console import Console

from tests.test_manager_bootstrap import gitnest_entry, host  # noqa: F401  (fixture and helper)


ANSI = re.compile(r'\x1b\[[0-9;]*m')
LINUX_SCRIPT = {'linux': [{'cmd': ['true']}]}
CATALOG = {
    'tmux': {'managers': {'pacman': None}, 'tags': ['cli']},
    'Bat': {'managers': {'pacman': None, 'apt': None}},
    'steam': {'managers': {'pacman': None}},
    'gitnest': {'managers': {'pipx': None}},
    'tool': gitnest_entry(),
    'pyenv': {'installers': LINUX_SCRIPT, 'uninstallers': LINUX_SCRIPT},
    'aptonly': {'managers': {'apt': None}},
}


@pytest.fixture
def cli(modules, host, monkeypatch, capsys):
    """Run ``aplet ARGS`` on ``CATALOG``; ``tmux`` is installed by Aplet, ``Bat`` and ``aptonly`` outside it."""
    host.tool('pacman')
    host.tool('pipx')
    modules.utils.Config.data['PREFERENCE'] = ['pacman', 'apt', 'pipx', 'gitnest', 'custom_installers']
    detected = {'Bat', 'aptonly'}
    monkeypatch.setattr(
        modules.inventory.AppInventory, '_is_installed_via_named_manager',
        lambda self, app, name: app.name in detected,
    )
    monkeypatch.setattr(modules.inventory.AppInventory, '_is_installed_via_path', lambda self, app: app.name in detected)
    state = modules.state.StateStore()
    state.record_install('tmux', source='user', method='pacman', package='tmux', manager={})

    def write(apps):
        modules.inventory_path.write_text('### APLET INVENTORY ###\n' + yaml.safe_dump({'apps': apps}, sort_keys=False))

    write(CATALOG)

    class Runner:
        catalog = staticmethod(write)
        detected_apps = detected

        def __call__(self, *args, tty=False, env=None):
            for key, value in (env or {}).items():
                monkeypatch.setenv(key, value)
            monkeypatch.setenv('COLUMNS', '200')
            monkeypatch.setattr(sys.stdout, 'isatty', lambda: tty)
            monkeypatch.setattr(sys, 'argv', ['aplet', *args])
            modules.main.INVENTORY = None
            code = modules.main.main()
            out, err = capsys.readouterr()
            self.code = code
            return out, err

    return Runner()


def plain(text):
    return ANSI.sub('', text)


class TestSelection:
    def test_default_lists_installed_apps_sorted_by_name(self, cli):
        out, _ = cli('inv', 'list')

        assert out.splitlines() == ['aptonly\tnone', 'Bat\tpacman', 'tmux\tpacman']

    def test_inv_without_subcommand_is_the_default_list(self, cli):
        assert cli('inv')[0] == cli('inv', 'list')[0]

    def test_all_lists_every_app_with_the_installed_mark(self, cli):
        out, _ = cli('inv', 'list', '--all')
        rows = {line.split('\t')[1]: line.split('\t') for line in out.splitlines()}

        assert list(rows) == ['aptonly', 'Bat', 'gitnest', 'pyenv', 'steam', 'tmux', 'tool']
        assert rows['tmux'] == ['✓', 'tmux', 'pacman']
        assert rows['steam'] == ['', 'steam', 'pacman']
        assert rows['tool'] == ['', 'tool', '+gitnest']
        assert rows['pyenv'] == ['', 'pyenv', 'x:linux']

    def test_all_methods_split_usable_and_unavailable(self, cli):
        out, _ = cli('inv', 'list', '--all-methods')
        rows = {line.split('\t')[0]: line.split('\t') for line in out.splitlines()}

        assert rows['Bat'] == ['Bat', 'pacman', 'apt']
        assert rows['aptonly'] == ['aptonly', '', 'apt']

    def test_all_methods_list_bootstrappable_managers_as_usable(self, cli):
        cli.catalog({**CATALOG, 'joplin': {'managers': {'gitnest': {'candidate': 'github/o/joplin'}, 'pacman': None, 'apt': None}}})

        out, _ = cli('inv', 'list', '--all', '--all-methods')
        rows = {line.split('\t')[1]: line.split('\t') for line in out.splitlines()}

        assert rows['joplin'] == ['', 'joplin', 'pacman, +gitnest', 'apt']

    def test_recorded_method_is_shown_for_installed_apps(self, cli, modules):
        cli.catalog({'ripgrep': {'managers': {'pacman': None, 'pipx': None}}})
        modules.state.StateStore().record_install('ripgrep', source='user', method='pipx', package='ripgrep', manager={})

        out, _ = cli('inv', 'list', '--all-methods')

        assert out.splitlines() == ['ripgrep\tpipx, pacman\t']


class TestOptions:
    @pytest.mark.parametrize('option', ['--categories', '--installed', '--tags', '--tag-groups', '--show-tags', '--show-methods', '-I', '-T'])
    def test_removed_options_are_unrecognized(self, cli, option):
        with pytest.raises(SystemExit) as exc:
            cli('inv', 'list', option)

        assert exc.value.code == 2

    @pytest.mark.parametrize('command', [['inv', 'list'], ['inv', 'search', '-n', 'tmux']])
    def test_details_and_all_methods_cannot_be_combined(self, cli, capsys, command):
        with pytest.raises(SystemExit) as exc:
            cli(*command, '--details', '--all-methods')

        assert exc.value.code == 2
        assert 'not allowed with argument' in capsys.readouterr().err


class TestTerminal:
    def test_default_header_and_columns(self, cli):
        lines = plain(cli('inv', 'list', tty=True)[0]).splitlines()

        assert lines[0] == '[*] Showing 3 installed apps'
        assert lines[1].split() == ['NAME', 'METHOD']
        assert [line.split()[0] for line in lines[2:]] == ['aptonly', 'Bat', 'tmux']

    def test_every_column_in_order(self, cli):
        lines = plain(cli('inv', 'list', '--all', '--icons', '--all-methods', tty=True)[0]).splitlines()

        assert lines[0] == '[*] Showing all 7 apps (3 installed)'
        assert re.split(r'\s{2,}', lines[1].strip()) == ['INSTALLED', 'ICON', 'NAME', 'METHODS', 'UNAVAILABLE METHODS']

    def test_installed_mark_is_centered_under_its_header(self, cli):
        lines = plain(cli('inv', 'list', '--all', tty=True)[0]).splitlines()
        tmux = next(line for line in lines if 'tmux' in line)

        assert tmux.index('✓') == len('INSTALLED') // 2

    def test_empty_default_listing_points_to_all(self, cli, modules):
        cli.detected_apps.clear()
        modules.state.StateStore().remove('tmux')
        cli.catalog({name: entry for name, entry in CATALOG.items() if name != 'tmux'})

        out, _ = cli('inv', 'list', tty=True)

        assert plain(out).splitlines() == ["[*] No installed apps; 'aplet inv list --all' shows all 6 apps"]

    def test_legend_explains_only_the_markers_shown(self, cli):
        all_lines = plain(cli('inv', 'list', '--all', tty=True)[0]).splitlines()
        default_lines = plain(cli('inv', 'list', tty=True)[0]).splitlines()

        assert all_lines[-1] == 'x: custom installer or uninstaller   +: manager Aplet installs first'
        assert not any('custom installer' in line for line in default_lines)

    def test_without_colors_the_content_is_the_same(self, cli):
        colored, _ = cli('inv', 'list', '--all', tty=True, env={'FORCE_COLOR': '1'})
        uncolored, _ = cli('inv', 'list', '--all', tty=True, env={'NO_COLOR': '1'})

        assert re.search(r'\x1b\[[0-9;]*3[0-7]m', uncolored) is None
        assert plain(uncolored) == plain(colored)
        assert '✓' in uncolored


class TestOrphans:
    def test_note_after_the_table(self, cli, modules):
        modules.state.StateStore().record_install('neovim', source='alice', method='apt', package='neovim', manager={})

        lines = plain(cli('inv', 'list', tty=True)[0]).splitlines()

        assert lines[0] == '[*] Showing 4 installed apps'
        assert "[!] 1 orphaned app: neovim (installed from 'alice' via apt)" in lines
        assert all(not line.startswith('neovim') for line in lines)

    def test_note_goes_to_stderr_when_piped(self, cli, modules):
        modules.state.StateStore().record_install('neovim', source='alice', method='apt', package='neovim', manager={})

        for args in (['inv'], ['inv', 'list', '--all'], ['inv', 'list', '--details']):
            out, err = cli(*args)
            assert 'neovim' not in out
            assert "[!] 1 orphaned app: neovim (installed from 'alice' via apt)" in err

    def test_search_leaves_orphans_out(self, cli, modules):
        modules.state.StateStore().record_install('neovim', source='alice', method='apt', package='neovim', manager={})

        out, err = cli('inv', 'search', '-n', 'neo')

        assert 'neovim' not in out + err


class TestDetails:
    def test_blocks_of_installed_apps(self, cli):
        out, _ = cli('inv', 'list', '--details')
        blocks = {block.split('\n', 1)[0]: block for block in out.strip().split('\n\n')}

        assert list(blocks) == ['aptonly', 'Bat', 'tmux']
        assert '  installed     yes' in blocks['tmux']
        assert '  method        pacman (recorded)' in blocks['tmux']
        assert '  method        none' in blocks['aptonly']
        assert '  unavailable   apt' in blocks['Bat']
        assert '  source        user' in blocks['tmux']

    def test_blocks_of_the_whole_catalog(self, cli):
        out, _ = cli('inv', 'list', '--details', '--all')
        blocks = {block.split('\n', 1)[0]: block for block in out.strip().split('\n\n')}

        assert '  installed     no' in blocks['steam']
        assert "  managers      gitnest (installs 'gitnest' first)" in blocks['tool']

    def test_search_details(self, cli):
        out, _ = cli('inv', 'search', '-d', '-n', 'tmux')

        assert out.startswith('tmux\n  installed     yes\n')


class TestDetailBlock:
    def test_every_key_in_order_for_an_empty_entry(self, modules):
        listing = modules.main.listing
        api = modules.inventory.AppInventory()

        block = listing.detail_block(listing.build_view(api, modules.inventory.App('demo'))).plain

        assert block == (
            'demo\n'
            '  installed     no\n'
            '  method        none\n'
            '  methods       none\n'
            '  unavailable   none\n'
            '  versions      latest (default)\n'
            '  managers      none\n'
            '  installers    none\n'
            '  uninstallers  none\n'
            '  post_install  none\n'
            '  probes        none\n'
            '  dependencies  none\n'
            '  provides      none\n'
            '  preference    none\n'
            '  category      none\n'
            '  tags          none\n'
            '  source        none'
        )


class TestSearch:
    def test_table_always_has_the_installed_column(self, cli):
        out, _ = cli('inv', 'search', '-n', 't')

        assert out.splitlines() == [
            '✓\taptonly\tnone', '✓\tBat\tpacman', '\tgitnest\tpipx', '\tsteam\tpacman', '✓\ttmux\tpacman', '\ttool\t+gitnest',
        ]

    def test_header_and_tags_column(self, cli):
        lines = plain(cli('inv', 'search', '-n', 'tmux', '--show-tags', tty=True)[0]).splitlines()

        assert lines[0] == '[*] Showing 1 matching app (1 installed)'
        assert lines[1].split() == ['INSTALLED', 'NAME', 'METHOD', 'TAGS']
        assert lines[2].split() == ['✓', 'tmux', 'pacman', 'cli']

    def test_without_filter(self, cli, caplog):
        cli('inv', 'search')

        assert cli.code == 0
        assert 'Specify at least one search filter' in caplog.text


class TestJson:
    def test_list_document(self, cli, modules):
        modules.state.StateStore().record_install('neovim', source='alice', method='apt', package='nvim', manager={})

        document = json.loads(cli('inv', 'list', '--json')[0])

        assert (document['command'], document['status'], document['log']) == ('inventory list', 'completed', None)
        apps = {app['name']: app for app in document['result']['apps']}
        assert list(apps) == ['aptonly', 'Bat', 'tmux']
        assert (apps['Bat']['installed'], apps['Bat']['managed'], apps['Bat']['method']) == (True, False, 'pacman')
        assert apps['tmux']['managed'] is True
        assert apps['Bat']['unavailable_methods'] == ['apt']
        assert apps['tmux']['versions'] == {'declared': [], 'default': 'latest', 'pinned': None}
        assert document['result']['orphans'] == [{'name': 'neovim', 'source': 'alice', 'method': 'apt', 'package': 'nvim'}]

    def test_view_options_do_not_change_the_document(self, cli):
        assert cli('inv', 'list', '--json')[0] == cli('inv', 'list', '--json', '--icons', '--details')[0]
        assert cli('inv', 'list', '--all', '--json')[0] == cli('inv', 'list', '--all', '--json', '--all-methods')[0]

    def test_search_document(self, cli):
        document = json.loads(cli('inv', 'search', '-n', 'tool', 'pyenv', '--json')[0])

        assert document['command'] == 'inventory search'
        assert 'orphans' not in document['result']
        apps = {app['name']: app for app in document['result']['apps']}
        assert (apps['tool']['method'], apps['tool']['bootstrap']) == ('gitnest', {'gitnest': 'gitnest'})
        assert (apps['pyenv']['method'], apps['pyenv']['custom_methods']) == ('linux', ['linux'])

    def test_search_without_filter_fails(self, cli):
        document = json.loads(cli('inv', 'search', '--json')[0])

        assert cli.code == 1
        assert document['status'] == 'failed'
        assert 'search filter' in document['result']['reason']

    def test_warnings_stay_out_of_stdout(self, cli, caplog):
        cli.catalog({**CATALOG, 'broken': {'provides': ['cargo']}})

        out, _ = cli('inv', 'list', '--json')

        assert json.loads(out)['command'] == 'inventory list'
        assert "Skipping app 'broken'" in caplog.text


class TestIcons:
    def test_bundled_icons_are_two_cells_wide(self, modules):
        icons = yaml.safe_load(modules.repo_root.joinpath('aplet', 'resources', 'icons.yml').read_text())
        values = [value for section in icons.values() for value in section.values() if value]
        resolver = modules.utils.IconResolver
        values += [resolver.DEFAULT_APP_ICON, resolver.DEFAULT_CATEGORY_ICON, resolver.DEFAULT_TAG_ICON]

        bad = [value for value in values if len(value) != 1 or '️' in value or cell_len(value) != 2]

        assert bad == []

    def test_variation_selector_is_removed_from_user_icons(self, cli, modules):
        modules.utils.Config.data['ICON_OVERRIDES']['apps'] = {'tmux': '⚙️'}

        out, _ = cli('inv', 'list', '--icons')

        assert out.splitlines()[-1] == '⚙\ttmux\tpacman'

    def test_names_stay_aligned_with_mixed_icons(self, modules):
        listing = modules.main.listing
        views = [
            listing.AppView(name='gitnest', installed=True, managed=False, method='pipx', icon='🔧'),
            listing.AppView(name='plain', installed=True, managed=False, method='pacman', icon=None),
            listing.AppView(name='git', installed=True, managed=False, method='pacman', icon='⚙'),
        ]
        console = Console(record=True, width=100, color_system=None)

        console.print(listing.table(views, listing.columns(icons=True)))
        lines = console.export_text().splitlines()[1:]

        starts = {cell_len(line[:line.index(name)]) for line, name in zip(lines, ('gitnest', 'plain', 'git'))}
        assert len(starts) == 1
