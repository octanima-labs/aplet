"""Hidden apps: ``HIDDEN_APPS``, listings, ``inv show``, JSON, the catalog guarantees, and ``inv hide``/``unhide``.

Listings run on the catalog and fake host of the listing tests: ``tmux`` (tagged
``cli``) is installed by Aplet, ``Bat`` and ``aptonly`` outside it, ``steam`` is
not installed.
"""

import json
import logging

import yaml

from tests.conftest import system_config_path
from tests.test_listing import cli  # noqa: F401  (fixture)
from tests.test_manager_bootstrap import gitnest_entry, host, load_inventory  # noqa: F401  (fixture and helpers)


def hide(modules, *patterns):
    modules.utils.Config.data['HIDDEN_APPS'] = list(patterns)


class TestListings:
    def test_list_leaves_hidden_apps_out_and_counts_them(self, modules, cli):
        hide(modules, 'tag:cli', 'aptonly')

        out, err = cli('inv', 'list')

        assert out.splitlines() == ['Bat\tpacman']
        assert "[i] 2 installed apps are hidden (run 'aplet inv list --hidden')" in err

    def test_list_all_counts_every_hidden_app(self, modules, cli):
        hide(modules, 'steam')

        out, err = cli('inv', 'list', '--all')

        assert 'steam' not in out
        assert '[i] 1 app is hidden' in err

    def test_no_note_without_hidden_apps(self, modules, cli):
        _, err = cli('inv', 'list', '--all')

        assert 'hidden' not in err

    def test_hidden_lists_only_hidden_apps_with_the_pattern(self, modules, cli):
        hide(modules, 'steam', 'tag:cli')

        installed, _ = cli('inv', 'list', '--hidden')
        every, _ = cli('inv', 'list', '--hidden', '--all')

        assert installed.splitlines() == ['tmux\tpacman\ttag:cli']
        assert [line.split('\t')[1:] for line in every.splitlines()] == [
            ['steam', 'pacman', 'steam'], ['tmux', 'pacman', 'tag:cli'],
        ]

    def test_hidden_header_in_a_terminal(self, modules, cli):
        hide(modules, 'steam', 'tag:cli')

        out, _ = cli('inv', 'list', '--hidden', '--all', tty=True)

        assert 'Showing all 2 hidden apps (1 installed)' in out
        assert 'HIDDEN BY' in out

    def test_search_leaves_hidden_apps_out(self, modules, cli):
        hide(modules, 'tmux')

        out, _ = cli('inv', 'search', '-t', 'cli')

        assert out == ''

    def test_show_names_the_pattern(self, modules, cli):
        hide(modules, 'tag:cli')

        hidden, _ = cli('inv', 'show', 'tmux')
        visible, _ = cli('inv', 'show', 'Bat')

        assert "hidden              by 'tag:cli'" in hidden
        assert 'hidden' not in visible

    def test_json(self, modules, cli):
        hide(modules, 'tag:cli')

        visible = json.loads(cli('inv', 'list', '--all', '--json')[0])['result']['apps']
        hidden = json.loads(cli('inv', 'list', '--all', '--hidden', '--json')[0])['result']['apps']
        shown = json.loads(cli('inv', 'show', 'tmux', '--json')[0])['result']['apps']

        assert 'tmux' not in [app['name'] for app in visible]
        assert all(app['hidden'] is None for app in visible)
        assert [(app['name'], app['hidden']) for app in hidden] == [('tmux', 'tag:cli')]
        assert shown[0]['hidden'] == 'tag:cli'


class TestCatalogUnchanged:
    def test_hidden_provider_is_still_bootstrapped(self, modules, host):
        host.tool('pipx')
        hide(modules, 'gitnest', 'tool')
        api = load_inventory(modules, {'gitnest': {'managers': {'pipx': None}}, 'tool': gitnest_entry()})

        plan = api.plan_install('tool', needed=True)

        assert [entry.app.name for entry in plan.entries] == ['gitnest', 'tool']
        assert api.hidden_by('gitnest') == 'gitnest'

    def test_hidden_dependency_is_resolved(self, modules):
        hide(modules, 'lib')
        api = load_inventory(modules, {'lib': {}, 'app': {'dependencies': ['lib']}})

        assert api.get_app('lib') is not None
        assert api.dependency_issues() == []

    def test_matched_against_the_active_definition(self, modules):
        base = modules.home.joinpath('base.yml')
        base.write_text('### APLET INVENTORY ###\n' + yaml.safe_dump({'apps': {'tool': {'tags': ['beta']}}}))
        modules.utils.Config.data['INVENTORY_SOURCES'] = [modules.utils.InventorySource('base', base)]
        modules.inventory_path.write_text('### APLET INVENTORY ###\n' + yaml.safe_dump({'apps': {'tool': {}}}))
        hide(modules, 'tag:beta')

        api = modules.inventory.AppInventory().load()

        assert api.get_app('tool').source == 'user'
        assert api.hidden_by('tool') is None
        assert api.hidden_unmatched == ['tag:beta']


class TestHideCommands:
    def run(self, modules, *args):
        modules.main.INVENTORY = modules.inventory.AppInventory().load()
        return modules.main.main(['inv', *args])

    def user_file(self, modules):
        return modules.utils.Config.FILE

    def test_hide_writes_only_hidden_apps_and_keeps_comments(self, modules, caplog):
        path = self.user_file(modules)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('# my settings\nOUTPUT_LINES: 5\n')
        modules.utils.Config.load()

        assert self.run(modules, 'hide', 'nosuchapp', 'tag:nosuchtag') == 0

        text = path.read_text()
        assert '# my settings' in text
        assert yaml.safe_load(text) == {'OUTPUT_LINES': 5, 'HIDDEN_APPS': ['nosuchapp', 'tag:nosuchtag']}
        assert "Hidden pattern 'nosuchapp' matches no app" in caplog.text
        assert "Hidden pattern 'tag:nosuchtag' matches no app" in caplog.text

    def test_hide_keeps_the_system_patterns(self, modules, tmp_path):
        system = system_config_path(tmp_path)
        system.parent.mkdir(parents=True, exist_ok=True)
        system.write_text("HIDDEN_APPS: ['tag:beta']\n")
        modules.utils.Config.load()

        assert self.run(modules, 'hide', 'docker') == 0

        assert yaml.safe_load(self.user_file(modules).read_text())['HIDDEN_APPS'] == ['tag:beta', 'docker']

    def test_invalid_pattern_saves_nothing(self, modules, caplog):
        assert self.run(modules, 'hide', 'docker', 'tgas:games') == 1

        assert not self.user_file(modules).exists()
        assert "'tgas:' in pattern 'tgas:games' is not a valid pattern prefix" in caplog.text

    def test_unhide_removes_patterns(self, modules):
        self.run(modules, 'hide', 'docker', 'steam')

        assert self.run(modules, 'unhide', 'docker') == 0

        assert yaml.safe_load(self.user_file(modules).read_text())['HIDDEN_APPS'] == ['steam']

    def test_unhide_of_an_app_hidden_by_a_tag(self, modules, caplog):
        modules.inventory_path.write_text(
            '### APLET INVENTORY ###\n' + yaml.safe_dump({'apps': {'steam': {'tags': ['games']}}})
        )
        self.run(modules, 'hide', 'tag:games')
        before = self.user_file(modules).read_text()

        assert self.run(modules, 'unhide', 'steam') == 1

        assert self.user_file(modules).read_text() == before
        assert "'steam' is hidden by 'tag:games'" in caplog.text


class TestUnmatchedHiddenPatterns:
    def test_conf_warns_after_an_accepted_edit(self, modules, monkeypatch, caplog):
        import edital

        monkeypatch.setattr(
            edital, 'edit_text',
            lambda text, *, title, validator=None: edital.EditResult('accepted', "HIDDEN_APPS: ['dokcer']\n"),
        )
        monkeypatch.setattr(modules.main, '_require_terminal', lambda: True)

        assert modules.main.main(['conf']) == 0

        assert "Hidden pattern 'dokcer' matches no app" in caplog.text

    def test_other_commands_stay_quiet(self, modules, cli, caplog):
        hide(modules, 'dokcer')

        with caplog.at_level(logging.DEBUG):
            cli('inv', 'list')

        assert "Hidden pattern 'dokcer'" not in caplog.text
