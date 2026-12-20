import sys
from collections import Counter

import pytest
import yaml


INVENTORY_TEXT = '''### APLET INVENTORY ###
apps:
  # Terminal tools
  htop:
    candidate: htop  # process viewer
    managers:
      pacman:
  pyenv:
    # Python version manager
    installers:
      arch:
        - cmd: |
            # bootstrap
            curl -fsSL https://pyenv.run | bash
            pyenv install 3.14
  git:
    managers:
      pacman:
'''

SOURCE_TEXT = '''demo:
  # Demo app comment
  candidate: demo  # inline note
  installers:
    linux:
      - cmd: |
          echo one
          # inside script
          echo two
'''


def comment_lines(text: str) -> Counter:
    return Counter(line.strip() for line in text.splitlines() if line.strip().startswith('#'))


def write_inventory(modules, text=INVENTORY_TEXT):
    modules.inventory_path.write_text(text)
    modules.main.INVENTORY = modules.inventory.AppInventory().load(modules.inventory_path)


def run_cli(modules, monkeypatch, *args):
    monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', *args])
    modules.main.main()


class TestInventoryAdd:
    def test_add_keeps_existing_comments_and_blocks_and_carries_source_comments(self, modules, monkeypatch, tmp_path):
        write_inventory(modules)
        source = tmp_path / 'demo.yml'
        source.write_text(SOURCE_TEXT)

        run_cli(modules, monkeypatch, 'add', '--source', str(source))

        contents = modules.inventory_path.read_text()
        assert comment_lines(INVENTORY_TEXT) + comment_lines(SOURCE_TEXT) == comment_lines(contents)
        assert '        - cmd: |\n            # bootstrap\n' in contents
        assert '    # Demo app comment\n' in contents
        data = yaml.safe_load(contents)
        assert list(data['apps']) == ['htop', 'pyenv', 'git', 'demo']
        assert data['apps']['demo']['installers']['linux'][0]['cmd'] == 'echo one\n# inside script\necho two\n'

    def test_force_replaces_existing_entry_in_place(self, modules, monkeypatch, tmp_path):
        write_inventory(modules)
        source = tmp_path / 'pyenv.yml'
        source.write_text('pyenv:\n  # replaced\n  candidate: pyenv-new\n')

        run_cli(modules, monkeypatch, 'add', '--source', str(source), '--force')

        contents = modules.inventory_path.read_text()
        data = yaml.safe_load(contents)
        assert list(data['apps']) == ['htop', 'pyenv', 'git']
        assert data['apps']['pyenv'] == {'candidate': 'pyenv-new'}
        assert '# replaced' in contents
        assert '# Terminal tools' in contents
        assert '# process viewer' in contents

    def test_add_into_empty_inventory_uses_block_style(self, modules, monkeypatch, tmp_path):
        write_inventory(modules, '### APLET INVENTORY ###\napps: {}\n')
        source = tmp_path / 'demo.yml'
        source.write_text(SOURCE_TEXT)

        run_cli(modules, monkeypatch, 'add', '--source', str(source))

        contents = modules.inventory_path.read_text()
        assert contents.startswith('### APLET INVENTORY ###\napps:\n  demo:\n')
        assert modules.inventory.AppInventory().load(modules.inventory_path).get_app('demo') is not None


class TestInventoryRemove:
    def test_remove_only_target_and_keep_other_comments(self, modules, monkeypatch):
        write_inventory(modules)

        run_cli(modules, monkeypatch, 'rm', '-f', 'htop')

        contents = modules.inventory_path.read_text()
        data = yaml.safe_load(contents)
        assert list(data['apps']) == ['pyenv', 'git']
        assert '# Python version manager' in contents
        assert '# bootstrap' in contents
        assert '# process viewer' not in contents

    def test_block_scalar_style_survives_unrelated_removal(self, modules, monkeypatch):
        write_inventory(modules)

        run_cli(modules, monkeypatch, 'rm', '-f', 'git')

        contents = modules.inventory_path.read_text()
        assert '        - cmd: |\n            # bootstrap\n            curl -fsSL https://pyenv.run | bash\n' in contents

    def test_removing_last_app_keeps_a_loadable_inventory(self, modules, monkeypatch):
        write_inventory(modules, '### APLET INVENTORY ###\napps:\n  htop:\n    candidate: htop\n')

        run_cli(modules, monkeypatch, 'rm', '-f', 'htop')

        assert modules.inventory_path.read_text() == '### APLET INVENTORY ###\napps: {}\n'
        assert modules.inventory.AppInventory().load(modules.inventory_path).apps == []


class TestNonAsciiText:
    """Inventories are UTF-8 on every host, also where the locale encoding is a legacy code page (Windows)."""

    INVENTORY = '### APLET INVENTORY ###\napps:\n  htop:\n    description: Visor de procesos ñ 🔧\n  git:\n    candidate: git\n'
    SOURCE = 'demo:\n  description: Démo ✓\n  candidate: demo\n'

    def test_add_and_remove_keep_non_ascii_text(self, modules, monkeypatch, tmp_path):
        modules.inventory_path.write_bytes(self.INVENTORY.encode('utf-8'))
        modules.main.INVENTORY = modules.inventory.AppInventory().load(modules.inventory_path)
        source = tmp_path / 'demo.yml'
        source.write_bytes(self.SOURCE.encode('utf-8'))

        run_cli(modules, monkeypatch, 'add', '--source', str(source))
        run_cli(modules, monkeypatch, 'rm', '-f', 'git')

        data = yaml.safe_load(modules.inventory_path.read_bytes().decode('utf-8'))
        assert data['apps']['htop']['description'] == 'Visor de procesos ñ 🔧'
        assert data['apps']['demo']['description'] == 'Démo ✓'
        assert 'git' not in data['apps']


class TestBundledInventoryRoundTrip:
    def test_round_trip_preserves_comments_content_and_is_stable(self, modules, tmp_path):
        original = (modules.repo_root / 'aplet' / 'resources' / 'inventory.yml').read_text()
        path = tmp_path / 'bundled.yml'
        path.write_text(original)
        editor = modules.inventory_file.InventoryFile(path)

        editor._dump(editor._load())
        first = path.read_text()
        editor._dump(editor._load())
        second = path.read_text()

        # Indentation is normalized on the first write, so the result is not
        # byte-identical; comments, content, and block scalars are preserved.
        assert comment_lines(first) == comment_lines(original)
        assert yaml.safe_load(first) == yaml.safe_load(original)
        assert '      content: |\n' in first or '            content: |\n' in first
        assert second == first


HEADER = '### APLET INVENTORY ###\n'


class TestCheckInventoryText:
    def check(self, modules, text):
        import aplet

        return aplet.check_inventory_text(text)

    def test_valid_text_is_accepted(self, modules):
        assert self.check(modules, INVENTORY_TEXT) is None
        assert self.check(modules, HEADER + 'apps:\n') is None

    def test_invalid_yaml(self, modules):
        assert self.check(modules, HEADER + 'apps: [unclosed\n').startswith('Invalid YAML')

    def test_missing_header(self, modules):
        assert 'header' in self.check(modules, 'apps: {}\n')

    def test_missing_apps_mapping(self, modules):
        assert "'apps'" in self.check(modules, HEADER + 'other: 1\n')
        assert "'apps'" in self.check(modules, HEADER + 'apps: [a, b]\n')

    def test_invalid_entry_names_the_app(self, modules):
        message = self.check(modules, HEADER + 'apps:\n  mytool:\n    managers: apt\n')

        assert "'mytool'" in message
        assert 'managers' in message

    def test_self_dependency(self, modules):
        message = self.check(modules, HEADER + 'apps:\n  mytool:\n    dependencies: [mytool]\n')

        assert 'cannot depend on itself' in message

    def test_repeated_app_names_both_lines(self, modules):
        message = self.check(modules, HEADER + 'apps:\n  mytool: {}\n  git: {}\n  mytool:\n    managers: apt\n')

        assert message == "App 'mytool' is defined more than once, at lines 3, 5"

    def test_repeated_key_inside_an_entry(self, modules):
        message = self.check(modules, HEADER + 'apps:\n  mytool:\n    managers:\n      apt: {}\n      apt: {}\n')

        assert message == "App 'mytool' repeats the key 'apt' in 'managers' at line 6 (first at line 5)"

    def test_repeated_top_level_key(self, modules):
        message = self.check(modules, HEADER + 'apps: {}\napps: {}\n')

        assert message == "The key 'apps' is repeated at lines 2, 3"


REPEATED_APP_TEXT = INVENTORY_TEXT + '''  htop:
    managers:
      apt:
'''


class TestRepeatedKeysRefused:
    def test_add_refuses_a_target_with_a_repeated_app(self, modules, monkeypatch, tmp_path, caplog):
        write_inventory(modules, REPEATED_APP_TEXT)
        source = tmp_path / 'demo.yml'
        source.write_text(SOURCE_TEXT)

        run_cli(modules, monkeypatch, 'add', '--source', str(source))

        assert modules.inventory_path.read_text() == REPEATED_APP_TEXT
        assert "App 'htop' is defined more than once, at lines 4, 19" in caplog.text
        user_inventory = modules.inventory_path.relative_to(modules.home).as_posix()  # .config/aplet/... on Linux
        assert f"aplet doctor --inventory ~/{user_inventory}" in caplog.text

    def test_rm_refuses_a_target_with_a_repeated_app(self, modules, monkeypatch, caplog):
        write_inventory(modules, REPEATED_APP_TEXT)

        run_cli(modules, monkeypatch, 'rm', 'git', '--force')

        assert modules.inventory_path.read_text() == REPEATED_APP_TEXT
        assert "Cannot edit your user inventory: App 'htop' is defined more than once" in caplog.text

    def test_add_refuses_a_source_with_a_repeated_key(self, modules, monkeypatch, tmp_path, caplog):
        write_inventory(modules)
        source = tmp_path / 'mytool.yml'
        source.write_text('mytool:\n  managers:\n    apt: {}\n    apt: {}\n')

        run_cli(modules, monkeypatch, 'add', '--source', str(source))

        assert modules.inventory_path.read_text() == INVENTORY_TEXT
        assert "Source repeats the key 'apt' in 'mytool.managers' at line 4 (first at line 3)" in caplog.text


class TestInventoryEditRemoved:
    def test_inv_edit_is_rejected_and_changes_nothing(self, modules, monkeypatch, capsys):
        write_inventory(modules)

        with pytest.raises(SystemExit) as exit_info:
            modules.main.main(['inv', 'edit'])

        assert exit_info.value.code == 2
        assert "invalid choice: 'edit'" in capsys.readouterr().err
        assert modules.inventory_path.read_text() == INVENTORY_TEXT
