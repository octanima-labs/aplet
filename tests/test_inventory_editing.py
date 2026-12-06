import sys
from collections import Counter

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
        return modules.inventory.check_inventory_text(text)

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


class TestInventoryEdit:
    @staticmethod
    def stub_editor(modules, monkeypatch, decide):
        """Replace the embedded editor; ``decide(text, validator)`` returns the accepted text or ``None``."""
        import edital

        calls = []

        def edit_text(text, *, title, validator):
            calls.append((text, title))
            accepted = decide(text, validator)
            return edital.EditResult('cancelled') if accepted is None else edital.EditResult('accepted', accepted)

        monkeypatch.setattr(edital, 'edit_text', edit_text)
        monkeypatch.setattr(modules.main, '_require_terminal', lambda: True)
        return calls

    def test_accepted_text_is_saved_exactly(self, modules, monkeypatch):
        write_inventory(modules)
        edited = INVENTORY_TEXT + '  # trailing note\n  demo:\n    installers:\n      linux:\n        - cmd: |\n            echo hi\n'
        calls = self.stub_editor(modules, monkeypatch, lambda text, validator: edited)

        run_cli(modules, monkeypatch, 'edit')

        assert calls[0][0] == INVENTORY_TEXT
        assert modules.inventory_path.read_text() == edited

    def test_invalid_entry_is_reported_and_not_saved(self, modules, monkeypatch):
        write_inventory(modules)
        messages = []

        def reject(text, validator):
            messages.append(validator(HEADER + 'apps:\n  mytool:\n    managers: apt\n'))
            return None

        self.stub_editor(modules, monkeypatch, reject)

        run_cli(modules, monkeypatch, 'edit')

        assert "'mytool'" in messages[0]
        assert modules.inventory_path.read_text() == INVENTORY_TEXT

    def test_cancel_reports_and_exits_130(self, modules, monkeypatch, caplog):
        write_inventory(modules)
        self.stub_editor(modules, monkeypatch, lambda text, validator: None)

        assert modules.main.main(['inv', 'edit']) == 130

        assert modules.inventory_path.read_text() == INVENTORY_TEXT
        assert 'no changes were saved' in caplog.text

    def test_cancelled_first_edit_leaves_no_user_inventory(self, modules, monkeypatch):
        modules.inventory_path.unlink()
        calls = self.stub_editor(modules, monkeypatch, lambda text, validator: None)

        modules.main.main(['inv', 'edit'])

        assert calls[0][0] == HEADER + 'apps: {}\n'
        assert not modules.inventory_path.exists()

    def test_file_created_during_first_edit_is_not_overwritten(self, modules, monkeypatch, caplog):
        modules.inventory_path.unlink()

        def concurrent(text, validator):
            modules.inventory_path.write_text(INVENTORY_TEXT)
            return text

        self.stub_editor(modules, monkeypatch, concurrent)

        assert modules.main.main(['inv', 'edit']) == 1

        assert modules.inventory_path.read_text() == INVENTORY_TEXT
        assert 'was not saved' in caplog.text

    def test_dependency_from_another_source_is_not_warned(self, modules, monkeypatch, caplog):
        alice = modules.home.joinpath('shared', 'alice.yml')
        alice.parent.mkdir(parents=True)
        alice.write_text(HEADER + 'apps:\n  neovim:\n    managers:\n      pacman:\n')
        modules.utils.Config.data['INVENTORY_SOURCES'] = [modules.utils.InventorySource('alice', alice)]
        modules.main.INVENTORY = modules.inventory.AppInventory().load()
        edited = HEADER + 'apps:\n  mytool:\n    dependencies: [neovim]\n'
        self.stub_editor(modules, monkeypatch, lambda text, validator: edited)

        run_cli(modules, monkeypatch, 'edit')

        assert modules.inventory_path.read_text() == edited
        assert 'depends on the undefined app' not in caplog.text

    def test_undefined_dependency_is_saved_and_warned(self, modules, monkeypatch, caplog):
        write_inventory(modules)
        edited = HEADER + 'apps:\n  mytool:\n    dependencies: [ghost]\n'
        self.stub_editor(modules, monkeypatch, lambda text, validator: edited)

        run_cli(modules, monkeypatch, 'edit')

        assert modules.inventory_path.read_text() == edited
        assert "'mytool' depends on the undefined app 'ghost'" in caplog.text

    def test_inventory_option_edits_another_file(self, modules, monkeypatch):
        write_inventory(modules)
        alice = modules.home.joinpath('shared', 'alice.yml')
        alice.parent.mkdir(parents=True)
        alice.write_text(HEADER + 'apps: {}\n')
        edited = HEADER + 'apps:\n  neovim: {}\n'
        calls = self.stub_editor(modules, monkeypatch, lambda text, validator: edited)

        run_cli(modules, monkeypatch, 'edit', '--inventory', str(alice))

        assert calls[0][1] == str(alice)
        assert alice.read_text() == edited
        assert modules.inventory_path.read_text() == INVENTORY_TEXT

    def test_without_terminal_reports_and_changes_nothing(self, modules, monkeypatch, caplog):
        write_inventory(modules)
        monkeypatch.setattr(sys.stdin, 'isatty', lambda: False, raising=False)

        assert modules.main.main(['inv', 'edit']) == 1

        assert 'Editing needs an interactive terminal' in caplog.text
        assert modules.inventory_path.read_text() == INVENTORY_TEXT
