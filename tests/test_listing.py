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
    # Managers report version 1.0 of the detected apps' packages, and nothing else, on every platform.
    for manager in modules.managers.MANAGERS.values():
        monkeypatch.setattr(manager, 'installed_versions', classmethod(
            lambda cls, target_mgr, candidate: [modules.versions.InstalledVersion(cls.NAME, candidate, '1.0')]
            if candidate in detected else []
        ))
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


# Rich draws box.ROUNDED with square corners on legacy Windows consoles.
LEGEND_TOP = ('╭─ Legend', '┌─ Legend')
BOTTOM_LEFT = ('╰', '└')


def legend_rows(lines):
    """Return the rows of the Legend panel in ``lines``, spaces collapsed, or ``None`` without a panel."""
    start = next((index for index, line in enumerate(lines) if line.startswith(LEGEND_TOP)), None)
    if start is None:
        return None
    rows = []
    for line in lines[start + 1:]:
        if line.startswith(BOTTOM_LEFT):
            return rows
        rows.append(' '.join(line.strip().strip('│').split()))
    raise AssertionError('unterminated Legend panel')


class TestSelection:
    def test_default_lists_installed_apps_sorted_by_name(self, cli):
        out, _ = cli('inv', 'list')

        assert out.splitlines() == ['aptonly\tnone', 'Bat\tpacman', 'tmux\tpacman']

    def test_inv_without_subcommand_is_the_default_list(self, cli):
        assert cli('inv')[0] == cli('inv', 'list')[0]

    def test_all_lists_every_app_with_the_status_mark(self, cli):
        out, _ = cli('inv', 'list', '--all')
        rows = {line.split('\t')[1]: line.split('\t') for line in out.splitlines()}

        assert list(rows) == ['aptonly', 'Bat', 'gitnest', 'pyenv', 'steam', 'tmux', 'tool']
        assert rows['tmux'] == ['●', 'tmux', 'pacman']
        assert rows['steam'] == ['○', 'steam', 'pacman']
        assert rows['tool'] == ['○', 'tool', '+gitnest']
        assert rows['pyenv'] == ['○', 'pyenv', 'x:linux']

    def test_status_marks_fall_back_to_ascii(self, cli, monkeypatch):
        monkeypatch.setattr('aplet.symbols.supports_unicode', lambda encoding=None: False)

        out, _ = cli('inv', 'list', '--all')
        rows = {line.split('\t')[1]: line.split('\t')[0] for line in out.splitlines()}

        assert (rows['tmux'], rows['steam']) == ('*', '-')

    def test_all_methods_split_usable_and_unavailable(self, cli):
        out, _ = cli('inv', 'list', '--all-methods')
        rows = {line.split('\t')[0]: line.split('\t') for line in out.splitlines()}

        assert rows['Bat'] == ['Bat', 'pacman', 'apt']
        assert rows['aptonly'] == ['aptonly', '', 'apt']

    def test_all_methods_list_bootstrappable_managers_as_usable(self, cli):
        cli.catalog({**CATALOG, 'joplin': {'managers': {'gitnest': {'candidate': 'github/o/joplin'}, 'pacman': None, 'apt': None}}})

        out, _ = cli('inv', 'list', '--all', '--all-methods')
        rows = {line.split('\t')[1]: line.split('\t') for line in out.splitlines()}

        assert rows['joplin'] == ['○', 'joplin', 'pacman, +gitnest', 'apt']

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
        assert re.split(r'\s{2,}', lines[1].strip()) == ['ICON', 'NAME', 'METHODS', 'UNAVAILABLE METHODS']

    def test_status_column_has_no_header_and_one_cell(self, cli):
        lines = plain(cli('inv', 'list', '--all', tty=True)[0]).splitlines()
        tmux = next(line for line in lines if 'tmux' in line)
        steam = next(line for line in lines if 'steam' in line)

        assert lines[1].index('NAME') == tmux.index('tmux') == 4
        assert (tmux[:2], steam[:2]) == (' ●', ' ○')

    def test_first_column_is_indented(self, cli):
        lines = plain(cli('inv', 'list', tty=True)[0]).splitlines()

        assert lines[1].startswith(' NAME') and lines[2].startswith(' aptonly')

    def test_empty_default_listing_points_to_all(self, cli, modules):
        cli.detected_apps.clear()
        modules.state.StateStore().remove('tmux')
        cli.catalog({name: entry for name, entry in CATALOG.items() if name != 'tmux'})

        out, _ = cli('inv', 'list', tty=True)

        assert plain(out).splitlines() == ["[*] No installed apps; 'aplet inv list --all' shows all 6 apps"]

    def test_legend_explains_only_the_markers_shown(self, cli):
        all_lines = plain(cli('inv', 'list', '--all', tty=True)[0]).splitlines()
        default_lines = plain(cli('inv', 'list', tty=True)[0]).splitlines()

        assert legend_rows(all_lines) == [
            '● installed', '○ not installed',
            "x:linux custom installer or uninstaller: the inventory's own commands, no package manager",
            '+gitnest manager not on this host yet: Aplet installs it first, then the app',
        ]
        assert all_lines[-1].startswith(BOTTOM_LEFT)
        assert legend_rows(default_lines) is None

    @pytest.mark.parametrize('command', [['inv', 'list', '--all'], ['inv', 'search', '-n', 't'], ['inv', 'show', 'tool']])
    def test_no_legend_leaves_the_panel_out(self, cli, command):
        assert legend_rows(plain(cli(*command, tty=True)[0]).splitlines()) is not None
        assert legend_rows(plain(cli(*command, '--no-legend', tty=True)[0]).splitlines()) is None

    def test_without_colors_the_content_is_the_same(self, cli):
        colored, _ = cli('inv', 'list', '--all', tty=True, env={'FORCE_COLOR': '1'})
        uncolored, _ = cli('inv', 'list', '--all', tty=True, env={'NO_COLOR': '1'})

        assert re.search(r'\x1b\[[0-9;]*3[0-7]m', uncolored) is None
        assert plain(uncolored) == plain(colored)
        assert '●' in uncolored and '○' in uncolored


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
        assert '  installed           yes' in blocks['tmux']
        assert '  method              pacman (recorded)' in blocks['tmux']
        assert '  method              none' in blocks['aptonly']
        assert '  unavailable         apt' in blocks['Bat']
        assert '  source              user' in blocks['tmux']

    def test_blocks_of_the_whole_catalog(self, cli):
        out, _ = cli('inv', 'list', '--details', '--all')
        blocks = {block.split('\n', 1)[0]: block for block in out.strip().split('\n\n')}

        assert '  installed           no' in blocks['steam']
        assert "  managers            gitnest (installs 'gitnest' first)" in blocks['tool']

    def test_search_details(self, cli):
        out, _ = cli('inv', 'search', '-d', '-n', 'tmux')

        assert out.startswith('tmux\n  installed           yes\n')


class TestDetailBlock:
    def test_every_key_in_order_for_an_empty_entry(self, modules):
        listing = modules.main.listing
        api = modules.inventory.AppInventory()

        block = listing.detail_block(listing.build_view(api, modules.inventory.App('demo'))).plain

        assert block == (
            'demo\n'
            '  installed           no\n'
            '  method              none\n'
            '  methods             none\n'
            '  unavailable         none\n'
            '  versions            latest (default)\n'
            '  managers            none\n'
            '  installers          none\n'
            '  uninstallers        none\n'
            '  post_install        none\n'
            '  probes              none\n'
            '  dependencies        none\n'
            '  provides            none\n'
            '  preference          none\n'
            '  category            none\n'
            '  tags                none\n'
            '  source              none'
        )


class TestSearch:
    def test_table_always_has_the_status_column(self, cli):
        out, _ = cli('inv', 'search', '-n', 't')

        assert out.splitlines() == [
            '●\taptonly\tnone', '●\tBat\tpacman', '○\tgitnest\tpipx', '○\tsteam\tpacman', '●\ttmux\tpacman', '○\ttool\t+gitnest',
        ]

    def test_header_and_tags_column(self, cli):
        lines = plain(cli('inv', 'search', '-n', 'tmux', '--show-tags', tty=True)[0]).splitlines()

        assert lines[0] == '[*] Showing 1 matching app (1 installed)'
        assert lines[1].split() == ['NAME', 'METHOD', 'TAGS']
        assert lines[2].split() == ['●', 'tmux', 'pacman', 'cli']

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
        assert document['result']['orphans'] == [
            {'name': 'neovim', 'source': 'alice', 'method': 'apt', 'package': 'nvim', 'excluded_by': []}
        ]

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
        cli.catalog({**CATALOG, 'broken': {'provides': ['conda']}})

        out, _ = cli('inv', 'list', '--json')

        assert json.loads(out)['command'] == 'inventory list'
        assert "Skipping app 'broken'" in caplog.text


def show_blocks(out):
    """Map each block of ``aplet inv show`` output to its lines, by app name."""
    return {block.split('\n', 1)[0]: block.splitlines()[1:] for block in out.strip().split('\n\n')}


class TestShow:
    def test_exact_name_only(self, cli):
        cli.catalog({**CATALOG, 'git': {'managers': {'pacman': None}}})

        out, _ = cli('inv', 'show', 'git')

        assert list(show_blocks(out)) == ['git']
        assert cli.code == 0

    def test_names_in_the_given_order_once(self, cli):
        out, _ = cli('inv', 'show', 'tmux', 'Bat', 'tmux')

        assert list(show_blocks(out)) == ['tmux', 'Bat']

    def test_managed_line_follows_installed(self, cli):
        lines = show_blocks(cli('inv', 'show', 'tmux')[0])['tmux']

        assert lines[:4] == [
            '  installed           yes',
            "  managed             yes: pacman, package tmux, from 'user'",
            '  installed_versions  unknown',
            '  method              pacman (recorded)',
        ]

    def test_record_with_version_value(self, cli, modules):
        cli.catalog({'nodejs': {'managers': {'gitnest': {'candidate': 'github/nodejs/node'}}}})
        modules.state.StateStore().record_install(
            'nodejs', source='builtin', method='gitnest', version='20', version_value='v20.18.1',
        )

        lines = show_blocks(cli('inv', 'show', 'nodejs')[0])['nodejs']

        assert "  managed             yes: gitnest, version 20 (v20.18.1), from 'builtin'" in lines

    def test_version_value_equal_to_the_name_is_omitted(self, cli, modules):
        modules.state.StateStore().record_install('steam', source=None, method='pacman', version='1.0', version_value='1.0', venv='.venv')

        lines = show_blocks(cli('inv', 'show', 'steam')[0])['steam']

        assert '  managed             yes: pacman, version 1.0, venv .venv' in lines

    def test_installed_without_record(self, cli):
        lines = show_blocks(cli('inv', 'show', 'Bat')[0])['Bat']

        assert lines[:2] == ['  installed           yes', '  managed             no (installed outside Aplet)']

    def test_not_installed(self, cli):
        lines = show_blocks(cli('inv', 'show', 'steam')[0])['steam']

        assert lines[:2] == ['  installed           no', '  managed             no']

    def test_record_without_details(self, modules):
        record = modules.state.InstallRecord('demo', installed=True)

        assert modules.main.listing.record_label(record) == 'yes'
        assert modules.main.listing.managed_label(record, installed=True) == 'yes'

    def test_orphan_block(self, cli, modules):
        modules.state.StateStore().record_install('neovim', source='alice', method='apt', package='neovim', manager={})

        out, err = cli('inv', 'show', 'neovim')

        assert show_blocks(out) == {'neovim': [
            '  installed           yes (orphaned: no inventory defines it)',
            "  managed             yes: apt, package neovim, from 'alice'",
        ]}
        assert cli.code == 0
        assert '[!]' not in err

    def test_unknown_name_with_suggestions(self, cli, caplog):
        out, _ = cli('inv', 'show', 'tmux', 't')

        assert list(show_blocks(out)) == ['tmux']
        assert cli.code == 1
        assert "No app named 't' in the inventory; did you mean: aptonly, Bat, gitnest, steam, tmux?" in caplog.text

    def test_unknown_name_without_suggestions(self, cli, caplog):
        out, _ = cli('inv', 'show', 'nosuchapp')

        assert out == ''
        assert cli.code == 1
        assert "No app named 'nosuchapp' in the inventory" in caplog.text
        assert 'did you mean' not in caplog.text

    def test_unknown_name_stays_out_of_stdout(self, cli, caplog):
        out, _ = cli('inv', 'show', 'tmux', 'nosuchapp')

        assert 'nosuchapp' not in out
        assert any(r.levelname == 'ERROR' and 'nosuchapp' in r.getMessage() for r in caplog.records)

    def test_terminal_output_has_the_legend(self, cli):
        lines = plain(cli('inv', 'show', 'tool', tty=True)[0]).splitlines()

        assert lines[0] == 'tool'
        assert legend_rows(lines) == ['+gitnest manager not on this host yet: Aplet installs it first, then the app']

    def test_plain_output_has_no_colors_or_legend(self, cli):
        out, _ = cli('inv', 'show', 'tool', env={'FORCE_COLOR': '1'})

        assert ANSI.search(out) is None
        assert 'Aplet installs it first' not in out

    def test_icons_prefix_the_name(self, cli, modules):
        modules.utils.Config.data['ICON_OVERRIDES']['apps'] = {'tmux': '⚙'}

        out, _ = cli('inv', 'show', 'tmux', '--icons')

        assert out.startswith('⚙ tmux\n')

    def test_name_is_required(self, cli):
        with pytest.raises(SystemExit) as exc:
            cli('inv', 'show')

        assert exc.value.code == 2

    def test_listing_details_have_no_record_line(self, cli):
        for args in (['inv', 'list', '--details'], ['inv', 'search', '-d', '-n', 'tmux']):
            assert '  record ' not in cli(*args)[0]
        assert 'record' not in json.loads(cli('inv', 'list', '--json')[0])['result']['apps'][0]

    def test_json_document(self, cli, modules):
        modules.state.StateStore().record_install('neovim', source='alice', method='apt', package='neovim', manager={})

        out, _ = cli('inv', 'show', '--json', 'tmux', 'Bat', 'neovim')
        document = json.loads(out)

        assert (document['command'], document['status'], document['log'], cli.code) == ('inventory show', 'completed', None, 0)
        apps = document['result']['apps']
        assert [app['name'] for app in apps] == ['tmux', 'Bat']
        assert apps[0]['record'] == {
            'source': 'user', 'method': 'pacman', 'package': 'tmux', 'venv': None, 'version': None, 'version_value': None,
        }
        assert apps[1]['record'] is None
        assert document['result']['orphans'] == [{
            'name': 'neovim', 'source': 'alice', 'method': 'apt', 'package': 'neovim',
            'venv': None, 'version': None, 'version_value': None, 'excluded_by': [],
        }]
        assert document['result']['missing'] == []

    def test_json_unknown_name_fails(self, cli, caplog):
        out, _ = cli('inv', 'show', '--json', 'steam', 'stea')
        document = json.loads(out)

        assert (document['status'], cli.code) == ('failed', 1)
        assert [app['name'] for app in document['result']['apps']] == ['steam']
        assert document['result']['missing'] == [{'name': 'stea', 'suggestions': ['steam']}]
        assert "No app named 'stea'" in caplog.text

    def test_json_ignores_icons(self, cli):
        assert cli('inv', 'show', '--json', 'tmux')[0] == cli('inv', 'show', '--json', '--icons', 'tmux')[0]


class TestIcons:
    def test_bundled_icons_are_two_cells_wide(self, modules):
        icons = yaml.safe_load(modules.repo_root.joinpath('aplet', 'resources', 'icons.yml').read_text(encoding='utf-8'))
        values = [group['icon'] for group in icons.values() if group['icon']]
        resolver = modules.utils.IconResolver
        values.append(resolver.DEFAULT_APP_ICON)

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


class TestStaticView:
    def test_static_view_does_not_probe(self, modules, monkeypatch):
        listing = __import__('aplet.listing', fromlist=['build_static_view'])

        class Inventory:
            state = type('State', (), {'record': staticmethod(lambda name: None)})()

            def is_app_installed(self, app):
                raise AssertionError('probed')

            def hidden_by(self, name):
                return None

        app = modules.inventory.App('tmux', category=['system'], tags=['cli'])

        view = listing.build_static_view(Inventory(), app)

        assert view.detected is False
        assert view.installed is False
        assert view.method is None
        assert view.category == ('system',)
        assert view.tags == ('cli',)


class TestInstalledVersions:
    def test_column_after_the_method(self, cli):
        rows = [row.split('\t') for row in cli('inv', 'list', '-V')[0].splitlines()]

        assert rows == [['aptonly', 'none', '?'], ['Bat', 'pacman', '1.0'], ['tmux', 'pacman', '?']]

    def test_every_column_in_order(self, cli):
        out, _ = cli('inv', 'list', '--all', '--icons', '--all-methods', '--installed-versions', tty=True)

        header = plain(out).splitlines()[1].split()
        assert header == ['ICON', 'NAME', 'METHODS', 'UNAVAILABLE', 'METHODS', 'INSTALLED', 'VERSION']

    def test_other_managers_are_counted(self, cli, host):
        host.tool('apt')

        rows = {row.split('\t')[0]: row.split('\t')[-1] for row in cli('inv', 'list', '-V')[0].splitlines()}

        assert rows['Bat'] == '1.0 +1'
        assert rows['aptonly'] == '1.0'

    def test_column_is_empty_for_apps_not_installed(self, cli):
        rows = {row.split('\t')[1]: row.split('\t')[-1] for row in cli('inv', 'list', '--all', '-V')[0].splitlines()}

        assert rows['steam'] == ''

    def test_search_column_before_tags(self, cli):
        out, _ = cli('inv', 'search', '-n', 'tmux', '-V', '--show-tags', tty=True)

        assert plain(out).splitlines()[1].split() == ['NAME', 'METHOD', 'INSTALLED', 'VERSION', 'TAGS']

    def test_details_show_the_line(self, cli):
        blocks = show_blocks(cli('inv', 'list', '--details')[0])

        assert blocks['Bat'][:2] == ['  installed           yes', '  installed_versions  1.0 (pacman)']

    def test_details_of_an_app_not_installed(self, cli):
        blocks = show_blocks(cli('inv', 'list', '--details', '--all')[0])

        assert '  installed_versions  none' in blocks['steam']

    def test_details_with_installed_versions(self, cli):
        assert cli('inv', 'list', '--details', '-V')[0] == cli('inv', 'list', '--details')[0]

    def test_without_versions_no_manager_is_asked(self, cli, modules, monkeypatch):
        asked = []
        monkeypatch.setattr(modules.inventory.AppInventory, 'installed_versions', lambda self, app, **kwargs: asked.append(app.name) or [])

        cli('inv', 'list', '--all')
        cli('inv', 'search', '-n', 'tmux')
        cli('inv', 'list', '--json', '--details')

        assert asked == []

    def test_json_only_with_the_option(self, cli):
        without = json.loads(cli('inv', 'list', '--json')[0])['result']['apps']
        with_versions = {app['name']: app for app in json.loads(cli('inv', 'list', '--json', '-V')[0])['result']['apps']}

        assert all('installed_versions' not in app for app in without)
        assert with_versions['Bat']['installed_versions'] == [
            {'source': 'pacman', 'package': 'Bat', 'version': '1.0', 'active': True},
        ]
        assert with_versions['tmux']['installed_versions'] == []

    def test_search_json(self, cli):
        apps = json.loads(cli('inv', 'search', '-n', 'Bat', '--json', '-V')[0])['result']['apps']

        assert apps[0]['installed_versions'][0]['version'] == '1.0'

    def test_show_always_has_them(self, cli):
        app = json.loads(cli('inv', 'show', '--json', 'Bat')[0])['result']['apps'][0]
        block = show_blocks(cli('inv', 'show', 'Bat')[0])['Bat']

        assert app['installed_versions'] == [{'source': 'pacman', 'package': 'Bat', 'version': '1.0', 'active': True}]
        assert block[:3] == ['  installed           yes', '  managed             no (installed outside Aplet)', '  installed_versions  1.0 (pacman)']

    def test_state_file_unchanged(self, cli, modules):
        before = modules.state_path.read_bytes()

        cli('inv', 'list', '-V')

        assert modules.state_path.read_bytes() == before

    def test_help_tells_installed_from_declared_versions(self, cli, capsys):
        with pytest.raises(SystemExit):
            cli('inv', 'list', '--help')

        help_text = ' '.join(capsys.readouterr().out.split())
        assert '-V, --installed-versions' in help_text
        assert 'not the declared versions' in help_text
