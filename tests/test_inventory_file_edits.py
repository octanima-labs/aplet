"""Tests for the line-preserving entry edits of :mod:`aplet.inventory_file` used by the TUI's app editor."""

import os
import sys
from collections import Counter

import pytest
import yaml

from tests.conftest import posix_only


HEADER = '### APLET INVENTORY ###\n'

TEXT = '''### APLET INVENTORY ###
apps:
  # Terminal tools

  # Above htop
  htop:
    candidate: htop  # process viewer
    managers:
      pacman:
  # Above pyenv
  pyenv:
    # Python version manager
    description: Python versions

    installers:
      arch:
        - cmd: |
            curl -fsSL https://pyenv.run | bash

            # inside the script
            echo done
  # Above git

  git:
    tags: [cli]
    managers:
      pacman:  # trailing
# tail comment
'''


def comments(text: str) -> Counter:
    return Counter(line.strip() for line in text.splitlines() if line.strip().startswith('#'))


def changed_lines(before: str, after: str) -> list[tuple[str, str]]:
    import difflib

    return [
        (line[:1], line[2:]) for line in difflib.ndiff(before.splitlines(), after.splitlines())
        if line[:1] in '+-'
    ]


@pytest.fixture
def f(modules):
    return modules.inventory_file


class TestEntryText:
    def test_entries_with_the_comments_right_above_them(self, f):
        assert f.entry_names(TEXT) == ['htop', 'pyenv', 'git']
        assert f.entry_text(TEXT, 'htop') == (
            '# Above htop\nhtop:\n  candidate: htop  # process viewer\n  managers:\n    pacman:\n'
        )
        pyenv = f.entry_text(TEXT, 'pyenv')
        assert pyenv.startswith('# Above pyenv\npyenv:\n  # Python version manager\n')
        assert '          # inside the script\n          echo done\n' in pyenv
        # A comment separated from the entry by a blank line is not part of it.
        assert f.entry_text(TEXT, 'git').startswith('git:\n')
        assert f.entry_text(TEXT, 'ghost') is None

    def test_last_entry_leaves_the_tail_comment(self, f):
        assert f.entry_text(TEXT, 'git') == 'git:\n  tags: [cli]\n  managers:\n    pacman:  # trailing\n'

    def test_flow_style_apps_read_as_blocks(self, f):
        text = HEADER + 'apps: {htop: {candidate: htop}}\n'
        assert f.entry_text(text, 'htop') == 'htop: {candidate: htop}\n'
        assert f.EntryBlocks(f.entry_text(text, 'htop')).data() == {'candidate': 'htop'}


class TestPutEntry:
    def test_replace_changes_only_the_edited_line(self, f):
        blocks = f.EntryBlocks(f.entry_text(TEXT, 'pyenv'))
        blocks.set_value('description', 'Manage Python versions')

        after = f.put_entry(TEXT, 'pyenv', blocks.render())

        assert changed_lines(TEXT, after) == [
            ('-', '    description: Python versions'),
            ('+', '    description: Manage Python versions'),
        ]
        assert list(yaml.safe_load(after)['apps']) == ['htop', 'pyenv', 'git']

    def test_append_keeps_the_tail_comment_last(self, f):
        after = f.put_entry(TEXT, 'mytool', 'mytool:\n  candidate: mytool\n')

        assert list(yaml.safe_load(after)['apps']) == ['htop', 'pyenv', 'git', 'mytool']
        assert after.endswith('  mytool:\n    candidate: mytool\n# tail comment\n')
        assert comments(after) == comments(TEXT)

    def test_append_to_an_empty_inventory(self, f):
        after = f.put_entry(HEADER + 'apps: {}\n', 'mytool', '# mine\nmytool: {}\n')

        assert after == HEADER + 'apps:\n  # mine\n  mytool: {}\n'

    def test_entry_copied_with_its_comments(self, f):
        copy = f.entry_text(TEXT, 'pyenv')

        after = f.put_entry(HEADER + 'apps: {}\n', 'pyenv', copy)

        assert comments(after) == comments(HEADER) + comments(copy)
        assert yaml.safe_load(after)['apps']['pyenv'] == yaml.safe_load(TEXT)['apps']['pyenv']

    def test_keeps_the_file_indentation(self, f):
        text = HEADER + 'apps:\n    htop:\n        candidate: htop\n'
        after = f.put_entry(text, 'tmux', 'tmux:\n  candidate: tmux\n')

        assert after == text + '    tmux:\n      candidate: tmux\n'
        assert set(yaml.safe_load(after)['apps']) == {'htop', 'tmux'}


class TestRemoveAndRename:
    def test_remove_drops_the_entry_and_its_comments_only(self, f):
        after = f.remove_entry(TEXT, 'pyenv')

        assert list(yaml.safe_load(after)['apps']) == ['htop', 'git']
        assert comments(TEXT) - comments(after) == Counter({
            '# Above pyenv': 1, '# Python version manager': 1, '# inside the script': 1,
        })

    def test_removing_the_last_app_leaves_an_empty_mapping(self, f):
        assert f.remove_entry(HEADER + 'apps:\n  a: {}\n', 'a') == HEADER + 'apps: {}\n'

    def test_rename_keeps_position_and_everything_else(self, f):
        after = f.rename_entry(TEXT, 'pyenv', 'py-env')

        assert changed_lines(TEXT, after) == [('-', '  pyenv:'), ('+', '  py-env:')]

    def test_rename_quotes_when_needed(self, f):
        after = f.rename_entry(TEXT, 'git', 'true')

        assert "  'true':\n" in after
        assert list(yaml.safe_load(after)['apps']) == ['htop', 'pyenv', 'true']

    def test_rename_dependency(self, f):
        text = HEADER + 'apps:\n  # stack\n  stack:\n    description: S\n    dependencies: [mytool, git]\n  other: {}\n'

        after, changed = f.rename_dependency(text, 'mytool', 'my-tool')

        assert changed == ['stack']
        assert changed_lines(text, after) == [
            ('-', '    dependencies: [mytool, git]'),
            ('+', '    dependencies: [my-tool, git]'),
        ]

    def test_unknown_names_raise(self, f):
        with pytest.raises(KeyError):
            f.remove_entry(TEXT, 'ghost')
        with pytest.raises(KeyError):
            f.rename_entry(TEXT, 'ghost', 'x')


class TestEntryBlocks:
    def test_untouched_entry_renders_as_written(self, f):
        for name in f.entry_names(TEXT):
            text = f.entry_text(TEXT, name)
            blocks = f.EntryBlocks(text)
            assert blocks.render() == text
            assert not blocks.dirty

    def test_same_value_changes_nothing(self, f):
        blocks = f.EntryBlocks(f.entry_text(TEXT, 'git'))
        blocks.set_value('tags', ['cli'])
        assert not blocks.dirty

    def test_new_keys_follow_the_canonical_order(self, f):
        blocks = f.EntryBlocks(f.entry_text(TEXT, 'pyenv'))
        blocks.set_value('tags', ['python', 'cli'])
        blocks.set_value('homepage', 'https://github.com/pyenv/pyenv')

        assert blocks.keys() == ['description', 'homepage', 'tags', 'installers']
        rendered = blocks.render()
        assert '  description: Python versions\n  homepage: https://github.com/pyenv/pyenv\n  tags: [python, cli]\n\n  installers:\n' in rendered
        assert blocks.dirty

    def test_replaced_value_keeps_the_comment_above_its_key(self, f):
        blocks = f.EntryBlocks(f.entry_text(TEXT, 'pyenv'))
        blocks.set_value('description', 'New')

        assert blocks.block_text('description') == '# Python version manager\ndescription: New\n'

    def test_yaml_block_kept_as_written(self, f):
        blocks = f.EntryBlocks(f.entry_text(TEXT, 'htop'))
        blocks.set_block('managers', 'managers:\n  # system first\n  pacman:\n  apt:\n')

        assert blocks.data()['managers'] == {'pacman': None, 'apt': None}
        assert '  managers:\n    # system first\n    pacman:\n    apt:\n' in blocks.render()

    def test_clearing_removes_the_key(self, f):
        blocks = f.EntryBlocks(f.entry_text(TEXT, 'git'))
        blocks.set_value('tags', None)
        blocks.set_block('managers', '')

        assert blocks.render() == 'git: {}\n'
        assert blocks.data() == {}

    def test_new_app(self, f):
        blocks = f.EntryBlocks.new('mytool')
        assert blocks.render() == 'mytool: {}\n'
        blocks.set_value('description', 'My tool')
        blocks.set_value('versions', {'latest': None, '20': None, 'lts': 'lts/*'})

        assert blocks.render() == (
            "mytool:\n  description: My tool\n  versions:\n    latest:\n    '20':\n    lts: lts/*\n"
        )
        assert blocks.data()['versions'] == {'latest': None, '20': None, 'lts': 'lts/*'}

    def test_unknown_keys_are_kept(self, f):
        blocks = f.EntryBlocks('mytool:\n  x-notes: keep me\n  candidate: m\n')
        blocks.set_value('description', 'D')

        assert blocks.data() == {'description': 'D', 'x-notes': 'keep me', 'candidate': 'm'}


class TestWrites:
    def test_write_is_atomic_and_keeps_crlf(self, modules, f, tmp_path):
        path = tmp_path.joinpath('shared', 'crlf.yml')
        path.parent.mkdir()
        path.write_bytes((HEADER + 'apps:\n  a: {}\n').replace('\n', '\r\n').encode())
        inventory = f.InventoryFile(path)

        inventory.write_text(f.put_entry(inventory.read_text(), 'b', 'b: {}\n'))

        assert path.read_bytes() == (HEADER + 'apps:\n  a: {}\n  b: {}\n').replace('\n', '\r\n').encode()
        assert [item.name for item in path.parent.iterdir()] == ['crlf.yml']

    def test_cli_round_trip_writes_through_the_atomic_path(self, modules, f, monkeypatch):
        calls = []
        original = f.InventoryFile.install_text.__func__
        monkeypatch.setattr(
            f.InventoryFile, 'install_text',
            classmethod(lambda cls, path, text, **kw: (calls.append(path), original(cls, path, text, **kw))[1]),
        )
        modules.inventory_path.write_text(HEADER + 'apps:\n  a: {}\n  b: {}\n')

        f.InventoryFile(modules.inventory_path).remove('a')

        assert calls == [modules.inventory_path]
        assert yaml.safe_load(modules.inventory_path.read_text())['apps'] == {'b': {}}

    def test_missing_file_reads_as_a_new_inventory(self, f, tmp_path):
        assert f.InventoryFile(tmp_path.joinpath('none.yml')).read_text() == HEADER + 'apps: {}\n'


class TestEditableLayers:
    def configure(self, modules, tmp_path, *, system: str = '', user: str = ''):
        utils = modules.utils
        for path, text in ((system_config(tmp_path), system), (utils.Config.FILE, user)):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        utils.Config.load()
        return modules.inventory.AppInventory().load()

    def test_user_and_own_sources_are_editable(self, modules, f, tmp_path):
        alice = tmp_path.joinpath('alice.yml')
        alice.write_text(HEADER + 'apps: {}\n')
        company = tmp_path.joinpath('company.yml')
        company.write_text(HEADER + 'apps: {}\n')
        inventory = self.configure(
            modules, tmp_path,
            system=f'INVENTORY_SOURCES:\n  - {{name: company, path: {company.as_posix()}}}\n',
            user=f'INVENTORY_SOURCES:\n  - {{name: alice, path: {alice.as_posix()}}}\n',
        )

        result = f.editable_layers(inventory)

        assert result['user'] is None
        assert result['alice'] is None
        assert 'system config file' in result['company']
        assert 'built-in' in result['builtin']

    def test_missing_user_inventory_is_editable(self, modules, f, tmp_path):
        inventory = self.configure(modules, tmp_path)
        modules.utils.Config.user_inventory_path().unlink(missing_ok=True)

        assert f.editable_layers(inventory)['user'] is None

    @posix_only
    @pytest.mark.skipif(hasattr(os, 'geteuid') and os.geteuid() == 0, reason='root ignores file permissions')
    def test_write_protected_source(self, modules, f, tmp_path):
        alice = tmp_path.joinpath('alice.yml')
        alice.write_text(HEADER + 'apps: {}\n')
        alice.chmod(0o444)
        inventory = self.configure(
            modules, tmp_path, user=f'INVENTORY_SOURCES:\n  - {{name: alice, path: {alice.as_posix()}}}\n',
        )

        assert f.editable_layers(inventory)['alice'] == 'its file cannot be written'


def system_config(tmp_path):
    if sys.platform == 'win32':
        return tmp_path.joinpath('ProgramData', 'aplet', 'config.yaml')
    return tmp_path.joinpath('etc', 'xdg', 'aplet', 'config.yaml')
