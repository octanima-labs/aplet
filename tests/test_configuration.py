import sys
from pathlib import Path

import pytest
import yaml


HEADER = '### APLET INVENTORY ###\n'


def system_config(modules) -> Path:
    """Return the system config file of the isolated test environment, creating its directory."""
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


def write_inventory(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(HEADER + 'apps: {}\n')
    return path


def setting_line(output: str, key: str) -> str:
    return next(line for line in output.splitlines() if line.split()[0] == key)


@pytest.fixture
def editor(modules, monkeypatch):
    """Replace the embedded editor with a scripted one; ``editor.script`` decides the outcome."""
    import edital

    class ScriptedEditor:
        def __init__(self):
            self.calls = []
            self.script = lambda text, validator: edital.EditResult('cancelled')

        def __call__(self, text, *, title, validator=None):
            self.calls.append((text, title))
            return self.script(text, validator)

    scripted = ScriptedEditor()
    monkeypatch.setattr(edital, 'edit_text', scripted)
    monkeypatch.setattr(modules.main, '_require_terminal', lambda: True)
    return scripted


class TestDefaults:
    def test_load_without_files_uses_defaults_and_creates_nothing(self, modules):
        config = modules.utils.Config

        data = config.load()

        assert not config.FILE.exists()
        assert data['PREFERENCE'] == config.DEFAULT_PREFERENCE
        assert 'DEFAULT_REPO_DIR' not in data
        assert data['DEFAULT_PACKAGE_MANAGER'] is None
        assert [source.name for source in data['INVENTORY_SOURCES']] == ['builtin']

    def test_inventory_listing_creates_no_config_file(self, modules, monkeypatch):
        monkeypatch.setattr(modules.utils.Config, 'data', {})
        monkeypatch.setattr(modules.main, 'INVENTORY', None)

        assert modules.main.main(['inv']) == 0

        assert not modules.utils.Config.FILE.exists()

    def test_custom_xdg_config_home(self, modules, monkeypatch):
        if sys.platform == 'win32':
            pytest.skip('XDG_CONFIG_HOME applies to Linux and macOS')
        custom = modules.home.joinpath('cfg')
        monkeypatch.setenv('XDG_CONFIG_HOME', str(custom))

        modules.utils.Config.load()

        assert modules.utils.Config.FILE == custom.joinpath('aplet', 'config.yaml')
        assert modules.utils.Config.user_inventory_path() == custom.joinpath('aplet', 'inventory.yml')


class TestLayering:
    def test_system_value_applies_when_user_file_omits_it(self, modules):
        system_config(modules).write_text('DEFAULT_PACKAGE_MANAGER: flatpak\n')

        data = modules.utils.Config.load()

        assert data['DEFAULT_PACKAGE_MANAGER'] == 'flatpak'

    def test_user_value_overrides_system_value(self, modules):
        system_config(modules).write_text('DEFAULT_PACKAGE_MANAGER: flatpak\n')
        user_config(modules).write_text('DEFAULT_PACKAGE_MANAGER: pacman\n')

        data = modules.utils.Config.load()

        assert data['DEFAULT_PACKAGE_MANAGER'] == 'pacman'

    def test_lists_come_whole_from_the_highest_file(self, modules):
        system_config(modules).write_text('PREFERENCE: [apt, pip]\n')
        user_config(modules).write_text('PREFERENCE: [snap]\n')

        assert modules.utils.Config.load()['PREFERENCE'] == ['snap']

    def test_system_file_presets_sources(self, modules):
        company = write_inventory(modules.home.joinpath('company.yml'))
        system_config(modules).write_text(
            f'INVENTORY_SOURCES:\n  - name: builtin\n    path: builtin\n  - name: company\n    path: {company}\n'
        )

        modules.utils.Config.load()

        assert [source.name for source in modules.utils.Config.sources()] == ['builtin', 'company']

    def test_malformed_system_file_is_warned_and_skipped(self, modules, monkeypatch, caplog):
        system = system_config(modules)
        system.write_text('PREFERENCE: [unclosed\n')
        user_config(modules).write_text('DEFAULT_PACKAGE_MANAGER: pacman\n')
        monkeypatch.setattr(modules.utils.Config, 'data', {})
        monkeypatch.setattr(modules.main, 'INVENTORY', None)

        assert modules.main.main(['inv']) == 0

        assert str(system) in caplog.text
        assert modules.utils.Config.data['DEFAULT_PACKAGE_MANAGER'] == 'pacman'
        assert modules.utils.Config.data['PREFERENCE'] == modules.utils.Config.DEFAULT_PREFERENCE


class TestCommandWrites:
    def test_first_source_add_writes_only_the_sources(self, modules, monkeypatch):
        modules.utils.Config.load()
        alice = write_inventory(modules.home.joinpath('shared', 'alice.yml'))

        assert modules.main.main(['inv', 'source', 'add', 'alice', str(alice)]) == 0

        assert yaml.safe_load(modules.utils.Config.FILE.read_text()) == {
            'INVENTORY_SOURCES': [{'name': 'alice', 'path': '~/shared/alice.yml'}]
        }
        assert [source.name for source in modules.utils.Config.sources()] == ['builtin', 'alice']

    def test_source_rm_keeps_comments_and_other_settings(self, modules):
        write_inventory(modules.home.joinpath('shared', 'alice.yml'))
        user_config(modules).write_text(
            '# Personal settings\n'
            'INVENTORY_SOURCES:\n'
            '  - name: builtin\n    path: builtin\n'
            '  - name: alice\n    path: ~/shared/alice.yml\n'
            '\n'
            'DEFAULT_PACKAGE_MANAGER: pacman  # my favourite\n'
        )
        modules.utils.Config.load()

        modules.utils.Config.remove_source('alice')

        text = modules.utils.Config.FILE.read_text()
        assert '# Personal settings' in text
        assert 'DEFAULT_PACKAGE_MANAGER: pacman  # my favourite' in text
        assert [entry['name'] for entry in yaml.safe_load(text)['INVENTORY_SOURCES']] == ['builtin']

    def test_add_over_system_sources_writes_only_the_new_entry(self, modules):
        company = write_inventory(modules.home.joinpath('company.yml'))
        alice = write_inventory(modules.home.joinpath('shared', 'alice.yml'))
        system = system_config(modules)
        system.write_text(
            f'INVENTORY_SOURCES:\n  - name: builtin\n    path: builtin\n  - name: company\n    path: {company}\n'
        )
        before = system.read_text()
        modules.utils.Config.load()

        modules.utils.Config.add_source('alice', alice)

        saved = yaml.safe_load(modules.utils.Config.FILE.read_text())['INVENTORY_SOURCES']
        assert [entry['name'] for entry in saved] == ['alice']
        assert [source.name for source in modules.utils.Config.sources()] == ['builtin', 'company', 'alice']
        assert system.read_text() == before

    def test_rejected_write_leaves_the_file_unchanged(self, modules):
        from confease import ConfigRejected

        user_config(modules).write_text('DEFAULT_PACKAGE_MANAGER: pacman\n')
        modules.utils.Config.load()
        conf = modules.utils.Config._source_state()[0]

        with pytest.raises(ConfigRejected, match="Inventory source 'alice' needs a 'path'"):
            modules.utils.Config._save_user_sources(conf, [{'name': 'alice', 'exclude': ['docker']}])

        assert modules.utils.Config.FILE.read_text() == 'DEFAULT_PACKAGE_MANAGER: pacman\n'


class TestConfEditor:
    def test_missing_file_opens_commented_defaults(self, modules, editor):
        import edital

        editor.script = lambda text, validator: edital.EditResult('accepted', text)

        assert modules.main.main(['conf']) == 0

        initial, title = editor.calls[0]
        assert title == str(modules.utils.Config.FILE)
        assert initial.startswith('# Built-in defaults.')
        assert '# PREFERENCE:' in initial
        assert 'DEFAULT_REPO_DIR' not in initial
        assert '# DEFAULT_PACKAGE_MANAGER:' in initial
        assert modules.utils.Config.FILE.read_text() == initial
        assert modules.utils.Config.load()['PREFERENCE'] == modules.utils.Config.DEFAULT_PREFERENCE

    def test_accepted_override_is_saved(self, modules, editor):
        import edital

        def override(text, validator):
            candidate = 'DEFAULT_PACKAGE_MANAGER: flatpak\n'
            assert validator(candidate) is None
            return edital.EditResult('accepted', candidate)

        editor.script = override

        assert modules.main.main(['conf']) == 0

        assert modules.utils.Config.FILE.read_text() == 'DEFAULT_PACKAGE_MANAGER: flatpak\n'
        data = modules.utils.Config.load()
        assert data['DEFAULT_PACKAGE_MANAGER'] == 'flatpak'
        assert data['PREFERENCE'] == modules.utils.Config.DEFAULT_PREFERENCE

    def test_unknown_preference_is_reported_in_the_editor(self, modules, editor):
        import edital

        messages = []

        def reject(text, validator):
            messages.append(validator('PREFERENCE: [aptt]\n'))
            return edital.EditResult('cancelled')

        editor.script = reject

        modules.main.main(['conf'])

        assert 'aptt' in messages[0]
        assert not modules.utils.Config.FILE.exists()

    def test_cancel_keeps_the_file_and_exits_130(self, modules, editor, caplog):
        user_config(modules).write_text('DEFAULT_PACKAGE_MANAGER: pacman\n')

        assert modules.main.main(['conf']) == 130

        assert modules.utils.Config.FILE.read_text() == 'DEFAULT_PACKAGE_MANAGER: pacman\n'
        assert 'no changes were saved' in caplog.text

    def test_broken_file_opens_with_its_exact_text(self, modules, editor, monkeypatch):
        user_config(modules).write_bytes(b'PREFERENCE: [unclosed\n')
        monkeypatch.setattr(modules.utils.Config, 'data', {})

        modules.main.main(['conf'])

        assert editor.calls[0][0] == 'PREFERENCE: [unclosed\n'

    def test_without_terminal_reports_and_changes_nothing(self, modules, monkeypatch, caplog):
        monkeypatch.setattr(sys.stdin, 'isatty', lambda: False, raising=False)

        assert modules.main.main(['conf']) == 1

        assert 'Editing needs an interactive terminal' in caplog.text
        assert not modules.utils.Config.FILE.exists()


class TestInvalidConfig:
    def test_other_commands_name_the_file_and_suggest_conf(self, modules, monkeypatch, caplog):
        user_config(modules).write_text('PREFERENCE: [unclosed\n')
        monkeypatch.setattr(modules.utils.Config, 'data', {})
        monkeypatch.setattr(modules.main, 'INVENTORY', None)

        assert modules.main.main(['inv']) == 1

        assert 'Invalid config file' in caplog.text
        assert 'config.yaml' in caplog.text
        assert 'aplet conf' in caplog.text

    def test_unusable_setting_is_reported_the_same_way(self, modules, monkeypatch, caplog):
        user_config(modules).write_text('PREFERENCE: [aptt]\n')
        monkeypatch.setattr(modules.utils.Config, 'data', {})
        monkeypatch.setattr(modules.main, 'INVENTORY', None)

        assert modules.main.main(['inv']) == 1

        assert 'Invalid PREFERENCE entries: aptt' in caplog.text

    def test_removed_git_preference_suggests_gitnest(self, modules, monkeypatch, caplog):
        user_config(modules).write_text('PREFERENCE: [pacman, git]\n')
        monkeypatch.setattr(modules.utils.Config, 'data', {})
        monkeypatch.setattr(modules.main, 'INVENTORY', None)

        assert modules.main.main(['inv']) == 1

        assert 'Invalid PREFERENCE entries: git' in caplog.text
        assert "use 'gitnest'" in caplog.text
        assert 'aplet conf' in caplog.text


class TestObsoleteRepoDir:
    def test_old_key_is_warned_and_everything_else_works(self, modules, monkeypatch, caplog):
        user_config(modules).write_text('DEFAULT_REPO_DIR: ~/Apps\nDEFAULT_PACKAGE_MANAGER: pacman\n')
        monkeypatch.setattr(modules.utils.Config, 'data', {})
        monkeypatch.setattr(modules.main, 'INVENTORY', None)

        assert modules.main.main(['inv']) == 0

        assert "Config key 'DEFAULT_REPO_DIR' is no longer used" in caplog.text
        assert 'aplet conf' in caplog.text
        assert 'DEFAULT_REPO_DIR' not in modules.utils.Config.data
        assert modules.utils.Config.data['DEFAULT_PACKAGE_MANAGER'] == 'pacman'

    def test_editor_accepts_the_old_key(self, modules, editor):
        import edital

        user_config(modules).write_text('DEFAULT_REPO_DIR: ~/Apps\n')

        def accept(text, validator):
            assert validator(text) is None
            return edital.EditResult('accepted', text)

        editor.script = accept

        assert modules.main.main(['conf']) == 0

        assert modules.utils.Config.FILE.read_text() == 'DEFAULT_REPO_DIR: ~/Apps\n'
        modules.utils.Config.load()
        assert modules.utils.Config.obsolete_repo_dir is True

    def test_effective_view_omits_the_old_key(self, modules, capsys):
        user_config(modules).write_text('DEFAULT_REPO_DIR: ~/Apps\n')

        assert modules.main.main(['conf', '-r']) == 0

        assert 'DEFAULT_REPO_DIR' not in capsys.readouterr().out


class TestEffectiveView:
    def test_origins_are_labeled(self, modules, capsys):
        system_config(modules).write_text('DEFAULT_PACKAGE_MANAGER: flatpak\n')
        user_config(modules).write_text('PREFERENCE: [snap]\n')

        assert modules.main.main(['conf', '-r']) == 0

        out = capsys.readouterr().out
        assert setting_line(out, 'DEFAULT_PACKAGE_MANAGER').endswith('(system)')
        assert 'flatpak' in setting_line(out, 'DEFAULT_PACKAGE_MANAGER')
        assert setting_line(out, 'PREFERENCE').endswith('(user)')
        assert '[snap]' in setting_line(out, 'PREFERENCE')
        assert setting_line(out, 'INVENTORY_SOURCES.builtin.path').endswith('(default)')

    def test_nested_settings_use_dotted_keys(self, modules, capsys):
        user_config(modules).write_text('ICON_OVERRIDES:\n  apps:\n    firefox: "F"\n')

        modules.main.main(['conf', '-r'])

        out = capsys.readouterr().out
        assert setting_line(out, 'ICON_OVERRIDES.apps.firefox').endswith('(user)')
        assert setting_line(out, 'ICON_OVERRIDES.tags').endswith('(default)')

    def test_without_files_everything_is_default_and_nothing_is_created(self, modules, capsys):
        assert modules.main.main(['conf', '-r']) == 0

        lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
        assert lines and all(line.endswith('(default)') for line in lines)
        assert not modules.utils.Config.FILE.exists()

    def test_invalid_file_is_reported(self, modules, caplog):
        user_config(modules).write_text('PREFERENCE: [unclosed\n')

        assert modules.main.main(['conf', '-r']) == 1

        assert 'Invalid config file' in caplog.text


class TestElevationTool:
    def test_default_is_auto_with_default_origin(self, modules, capsys):
        assert modules.utils.Config.load()['ELEVATION_TOOL'] == 'auto'

        assert modules.main.main(['conf', '-r']) == 0

        line = setting_line(capsys.readouterr().out, 'ELEVATION_TOOL')
        assert 'auto' in line
        assert line.endswith('(default)')

    def test_value_is_case_insensitive(self, modules):
        user_config(modules).write_text('ELEVATION_TOOL: DoAs\n')

        assert modules.utils.Config.load()['ELEVATION_TOOL'] == 'doas'

    def test_system_value_shows_its_origin(self, modules, capsys):
        system_config(modules).write_text('ELEVATION_TOOL: doas\n')

        assert modules.main.main(['conf', '-r']) == 0

        line = setting_line(capsys.readouterr().out, 'ELEVATION_TOOL')
        assert 'doas' in line
        assert line.endswith('(system)')

    @pytest.mark.parametrize('value', ['pkexec', 3, ['sudo']])
    def test_invalid_value_names_the_accepted_values(self, modules, value):
        with pytest.raises(ValueError, match='ELEVATION_TOOL accepts auto, sudo, or doas'):
            modules.utils.Config._normalize({'ELEVATION_TOOL': value})

    def test_invalid_value_is_reported_in_the_editor(self, modules, editor):
        import edital

        messages = []

        def reject(text, validator):
            messages.append(validator('ELEVATION_TOOL: pkexec\n'))
            return edital.EditResult('cancelled')

        editor.script = reject

        modules.main.main(['conf'])

        assert 'ELEVATION_TOOL accepts auto, sudo, or doas' in messages[0]
        assert not modules.utils.Config.FILE.exists()

    def test_preview_reports_the_origin(self, modules):
        config = modules.utils.Config

        preview = config.preview({'ELEVATION_TOOL': 'doas'})

        assert preview.settings['ELEVATION_TOOL'] == 'doas'
        assert preview.origin('ELEVATION_TOOL') == 'user'
        assert config.preview({}).origin('ELEVATION_TOOL') == 'default'
