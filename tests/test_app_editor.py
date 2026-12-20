"""Tests for the library side of the TUI's app editor: field checks, guards, the entry draft, and renames.

Nothing here installs anything; the TUI screens are tested in ``test_tui_app_editor.py``.
"""

import pytest
import yaml


HEADER = '### APLET INVENTORY ###\n'


def write_inventory(path, apps=None, text=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text if text is not None else HEADER + yaml.safe_dump({'apps': apps or {}}, sort_keys=False))
    return path


def register(modules, *sources):
    """Set the configured sources: ``(name, path)`` pairs or ``(name, path, options)`` triples."""
    modules.utils.Config.data['INVENTORY_SOURCES'] = [
        modules.utils.InventorySource(source[0], source[1], **(source[2] if len(source) > 2 else {}))
        for source in sources
    ]


def load(modules):
    return modules.inventory.AppInventory().load()


class TestCheckField:
    def test_valid_and_invalid_values(self, modules):
        inventory = load(modules)

        assert inventory.check_field('mytool', 'homepage', 'https://example.com') is None
        assert 'homepage' in inventory.check_field('mytool', 'homepage', 'example.com')
        assert inventory.check_field('mytool', 'tags', ['cli']) is None
        assert inventory.check_field('mytool', 'tags', 'cli') is not None
        assert 'itself' in inventory.check_field('mytool', 'dependencies', ['mytool'])

    def test_dependent_fields_are_left_to_the_whole_entry(self, modules):
        inventory = load(modules)
        assert inventory.check_field('mytool', 'preference', ['nope']) is None
        assert inventory.check_field('mytool', 'default_version', 'nope') is None


class TestUndefinedDependencies:
    def test_defined_by_a_layer_or_the_file(self, modules):
        base = write_inventory(modules.home.joinpath('base.yml'), {'git': {}, 'steam': {}})
        register(modules, ('base', base, {'exclude': ('steam',)}))
        write_inventory(modules.inventory_path, {'mytool': {}})
        inventory = load(modules)

        assert inventory.undefined_dependencies(['git', 'steam', 'mytool', 'ghost', 'other'], {'other'}) == ['ghost']


class TestCustomInstallerGuard:
    def test_only_custom_installers_of_that_layer(self, modules):
        store = modules.state.StateStore()
        store.record_install('abc', source='user', method='script')
        store.record_install('docker', source='user', method='apt', package='docker', manager={})
        store.record_install('htop', source='builtin', method='script')
        inventory = load(modules)

        assert inventory.custom_installer_guard('abc', 'user') == 'script'
        assert inventory.custom_installer_guard('docker', 'user') is None
        assert inventory.custom_installer_guard('htop', 'user') is None
        assert inventory.custom_installer_guard('ghost', 'user') is None


ENTRY = '''# My tool
mytool:
  # what it is
  description: My tool
  tags: [cli]
  managers:
    # system package
    apt:
  installers:
    linux:
      - cmd: |
          echo install
  x-notes: keep me
'''


@pytest.fixture
def draft_module(modules):
    import importlib

    return importlib.import_module('aplet.tui.entry_draft')


def make_draft(modules, draft_module, text=ENTRY, **kwargs):
    inventory = load(modules)
    kwargs.setdefault('layer', 'user')
    kwargs.setdefault('path', modules.inventory_path)
    return draft_module.EntryDraft(inventory, text, **kwargs)


class TestFieldOf:
    CASES = [
        ({'managers': 'apt'}, ('Managers', None)),
        ({'installers': 'x'}, ('Installers', None)),
        ({'uninstallers': 'x'}, ('Uninstallers', None)),
        ({'post_install': 'x'}, ('Post-install', None)),
        ({'probes': 'x'}, ('Probes', None)),
        ({'preference': 'apt'}, ('General', 'preference')),
        ({'preference': ['nope']}, ('General', 'preference')),
        ({'managers': {'apt': 'x'}}, ('Managers', None)),
        ({'managers': {'apt': {'post_install': 'x'}}}, ('Managers', None)),
        ({'managers': {'pip': {}}, 'probes': {'apt': None}}, ('Probes', None)),
        ({'installers': {'linux': 'x'}}, ('Installers', None)),
        ({'uninstallers': {'linux': 'x'}}, ('Uninstallers', None)),
        ({'probes': {'check': 'x'}}, ('Probes', None)),
        ({'default_version': 'nope'}, ('Versions', 'default_version')),
        ({'versions': 'x'}, ('Versions', 'versions')),
        ({'versions': {'lts': ''}}, ('Versions', 'versions')),
        ({'dependencies': ['mytool']}, ('General', 'dependencies')),
        ({'dependencies': 'x'}, ('General', 'dependencies')),
        ({'tags': ['Bad Tag']}, ('General', 'tags')),
        ({'category': 'x'}, ('General', 'category')),
        ({'provides': ['nope']}, ('General', 'provides')),
        ({'commands': 3}, ('General', 'commands')),
        ({'description': ' '}, ('General', 'description')),
        ({'homepage': 'example.com'}, ('General', 'homepage')),
    ]

    @pytest.mark.parametrize('data, expected', CASES)
    def test_loader_messages_map_to_fields(self, modules, draft_module, data, expected):
        with pytest.raises((TypeError, ValueError)) as caught:
            load(modules).parse_app_item('mytool', data)

        assert draft_module.field_of(modules.utils.error_text(caught.value)) == expected

    def test_invalid_name(self, modules, draft_module):
        with pytest.raises(ValueError) as caught:
            load(modules).parse_app_item('my@tool', {})
        assert draft_module.field_of(str(caught.value)) == ('General', 'name')

    def test_unknown_message_goes_to_the_banner(self, draft_module):
        assert draft_module.field_of('something else') == ('General', None)


class TestEntryDraft:
    def test_opened_entry_is_clean_and_valid(self, modules, draft_module):
        draft = make_draft(modules, draft_module)

        assert not draft.dirty
        assert draft.valid
        assert draft.render() == ENTRY
        assert draft.other_keys() == ['x-notes']
        assert draft.section_text('Managers') == 'managers:\n  # system package\n  apt:\n'
        assert draft.section_text('Other') == 'x-notes: keep me\n'

    def test_form_field_keeps_other_fields_untouched(self, modules, draft_module):
        draft = make_draft(modules, draft_module)
        draft.set_field('homepage', 'https://example.com')
        draft.set_field('tags', ['cli', 'tools'])

        rendered = draft.render()
        assert draft.dirty and draft.valid
        assert '  # what it is\n  description: My tool\n  homepage: https://example.com\n  tags: [cli, tools]\n' in rendered
        assert rendered.endswith('  installers:\n    linux:\n      - cmd: |\n          echo install\n  x-notes: keep me\n')

    def test_invalid_field_is_reported_and_not_applied(self, modules, draft_module):
        draft = make_draft(modules, draft_module)
        draft.set_field('homepage', 'example.com')

        error = draft.error_for('General', 'homepage')
        assert error is not None and 'http' in error.message
        assert draft.value('homepage') is None
        assert draft.sections_with_errors() == {'General'}
        draft.set_field('homepage', '')
        assert draft.valid

    def test_yaml_section_with_a_repeated_key(self, modules, draft_module):
        draft = make_draft(modules, draft_module)
        draft.set_section_text('Managers', 'managers:\n  apt:\n  apt:\n')

        error = draft.error_for('Managers')
        assert "'apt'" in error.message and '2, 3' in error.message and error.line == 3
        assert draft.section_text('Managers') == 'managers:\n  apt:\n  apt:\n'
        assert draft.value('managers') == {'apt': None}

    def test_yaml_section_with_invalid_yaml(self, modules, draft_module):
        draft = make_draft(modules, draft_module)
        draft.set_section_text('Installers', 'installers:\n  linux: [\n')

        assert draft.error_for('Installers').message.startswith('Invalid YAML')
        assert not draft.valid

    def test_yaml_section_must_define_its_own_key(self, modules, draft_module):
        draft = make_draft(modules, draft_module)
        draft.set_section_text('Probes', 'managers:\n  apt:\n')
        assert "'managers' belongs elsewhere" in draft.error_for('Probes').message
        draft.set_section_text('Other', 'tags: [x]\n')
        assert 'own section' in draft.error_for('Other').message

    def test_loader_rules_across_fields(self, modules, draft_module):
        draft = make_draft(modules, draft_module)
        draft.set_versions([('20', None), ('22', None)])
        draft.set_field('default_version', '20')
        assert draft.valid
        draft.set_versions([('22', None)])

        assert 'declared version' in draft.error_for('Versions', 'default_version').message

    def test_versions_table_rules(self, modules, draft_module):
        draft = make_draft(modules, draft_module)
        draft.set_versions([('20', None), ('20', 'x')])
        assert 'twice' in draft.error_for('Versions', 'versions').message
        draft.set_versions([('lts', 'lts/*'), ('20', None)])
        assert draft.valid
        assert "  versions:\n    lts: lts/*\n    '20':\n" in draft.render()

    def test_other_section_round_trip(self, modules, draft_module):
        draft = make_draft(modules, draft_module)
        draft.set_section_text('Other', '# notes\nx-notes: changed\nx-more: 1\n')

        assert draft.data()['x-notes'] == 'changed' and draft.data()['x-more'] == 1
        assert '  # notes\n  x-notes: changed\n  x-more: 1\n' in draft.render()

    def test_new_app_name_rules(self, modules, draft_module):
        draft = make_draft(modules, draft_module, text=None, file_names=['htop'])
        assert draft.dirty
        assert draft.error_for('General', 'name').message == 'The app needs a name'
        draft.set_name('my@tool')
        assert "'@'" in draft.error_for('General', 'name').message
        draft.set_name('htop')
        assert 'already defines' in draft.error_for('General', 'name').message
        draft.set_name('mytool')
        assert draft.valid
        assert draft.render() == 'mytool: {}\n'
        draft.set_field('description', 'Mine')
        assert draft.render() == 'mytool:\n  description: Mine\n'

    def test_undefined_dependency_blocks_the_save(self, modules, draft_module):
        draft = make_draft(modules, draft_module)
        draft.set_field('dependencies', ['ghost', 'other'])

        problems = draft.save_problems(['mytool', 'other'])
        assert [(problem.field, problem.message) for problem in problems] == [('dependencies', "No inventory defines 'ghost'")]

    def test_copy_is_a_change(self, modules, draft_module):
        draft = make_draft(modules, draft_module, copied_from='builtin')
        assert draft.dirty


def system_config(modules):
    import sys

    if sys.platform == 'win32':
        path = modules.home.joinpath('ProgramData', 'aplet', 'config.yaml')
    else:
        path = modules.home.joinpath('etc', 'xdg', 'aplet', 'config.yaml')
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def user_config(modules, text):
    path = modules.utils.Config.FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    modules.utils.Config.load()
    return path


class TestStateRename:
    def test_record_moves(self, modules):
        store = modules.state.StateStore()
        store.record_uninstall('mytool')

        assert store.rename('mytool', 'my-tool') is True
        assert store.record('mytool') is None
        assert store.record('my-tool').installed is False
        assert store.rename('ghost', 'x') is False


class TestIconOverrideKeys:
    def test_one_app_icon_is_written(self, modules):
        path = user_config(modules, '# mine\nICON_OVERRIDES:\n  apps:\n    mytool: "🔧"\n')

        modules.utils.Config.save_changes({
            'ICON_OVERRIDES.apps.mytool': modules.utils.Config.DELETE,
            'ICON_OVERRIDES.apps.my-tool': '🔧',
        })

        text = path.read_text(encoding='utf-8')
        assert '# mine\n' in text
        assert yaml.safe_load(text)['ICON_OVERRIDES']['apps'] == {'my-tool': '🔧'}
        assert modules.utils.Config.user_values()[0]['ICON_OVERRIDES.apps'] == {'my-tool': '🔧'}

    def test_dotted_names_refused(self, modules):
        with pytest.raises(ValueError, match='dot'):
            modules.utils.Config.save_changes({'ICON_OVERRIDES.apps.my.tool': 'x'})


@pytest.fixture
def renaming(modules):
    import importlib

    return importlib.import_module('aplet.renaming')


def kinds(plan):
    return [(ref.kind, ref.where, ref.detail, ref.updated, ref.reason) for ref in plan.references]


class TestPlanRename:
    def test_refusals(self, modules, renaming):
        base = write_inventory(modules.home.joinpath('base.yml'), {'docker': {}, 'git': {}})
        register(modules, ('base', base))
        write_inventory(modules.inventory_path, {'docker': {}, 'mytool': {}, 'abc': {}})
        modules.state.StateStore().record_install('abc', source='user', method='script')
        inventory = load(modules)

        assert 'also defines' in renaming.plan_rename(inventory, 'docker', 'docker-ce').refusals[0]
        assert "already defines 'git'" in renaming.plan_rename(inventory, 'mytool', 'git').refusals[0]
        assert "'@'" in renaming.plan_rename(inventory, 'mytool', 'my@tool').refusals[0]
        installed = renaming.plan_rename(inventory, 'abc', 'abcd').refusals[0]
        assert 'installed' in installed and "aplet uninstall abc" in installed
        assert 'read-only' in renaming.plan_rename(inventory, 'git', 'git-scm').refusals[0]
        assert renaming.plan_rename(inventory, 'mytool', 'my-tool').allowed

    def test_excluded_definition_counts(self, modules, renaming):
        base = write_inventory(modules.home.joinpath('base.yml'), {'mytool': {}})
        register(modules, ('base', base, {'exclude': ('mytool',)}))
        write_inventory(modules.inventory_path, {'mytool': {}})

        assert not renaming.plan_rename(load(modules), 'mytool', 'my-tool').allowed

    def test_references(self, modules, renaming):
        system_config(modules).write_text("VERSIONS: {mytool: '1.0'}\nHIDDEN_APPS: [mytool]\n")
        user_config(modules, (
            "VERSIONS: {mytool: '2.0'}\nUSER_INVENTORY: {exclude: ['toolb*', 'tag:games']}\n"
            "ICON_OVERRIDES: {apps: {mytool: x}}\n"
        ))
        modules.utils.Config.data['INVENTORY_SOURCES'] = []
        write_inventory(modules.inventory_path, {'mytool': {'tags': ['cli']}, 'stack': {'dependencies': ['mytool']}})
        modules.state.StateStore().record_uninstall('mytool')

        plan = renaming.plan_rename(load(modules), 'mytool', 'toolbox')

        assert plan.allowed
        assert kinds(plan) == [
            ('entry', 'user', 'mytool → toolbox', True, None),
            ('state', 'install state', 'not installed', True, None),
            ('pin', 'VERSIONS', 'mytool: 2.0', True, None),
            ('icon', 'ICON_OVERRIDES.apps', 'mytool: x', True, None),
            ('hidden', 'HIDDEN_APPS', 'mytool', False, 'the system config file sets it'),
            ('user-exclude', 'USER_INVENTORY.exclude', 'toolb*', False, "it matches 'toolbox' but not 'mytool'"),
            ('dependency', 'user: stack', 'mytool → toolbox', True, None),
        ]
        assert plan.config_changes == {
            'VERSIONS.mytool': modules.utils.Config.DELETE, 'VERSIONS.toolbox': '2.0',
            'ICON_OVERRIDES.apps.mytool': modules.utils.Config.DELETE, 'ICON_OVERRIDES.apps.toolbox': 'x',
        }

    def test_read_only_dependents_and_shared_warning(self, modules, renaming):
        alice = write_inventory(modules.home.joinpath('alice.yml'), {'myvim': {}})
        company = write_inventory(modules.home.joinpath('company.yml'), {'ide': {'dependencies': ['myvim']}})
        system_config(modules).write_text(f"INVENTORY_SOURCES:\n  - {{name: company, path: {company.as_posix()}}}\n")
        user_config(modules, f"INVENTORY_SOURCES:\n  - {{name: alice, path: {alice.as_posix()}}}\n")

        plan = renaming.plan_rename(load(modules), 'myvim', 'mvim')

        assert plan.allowed
        assert ('dependency', 'company: ide', 'myvim', False, "'company' is read-only") in kinds(plan)
        assert "other people's configurations" in plan.warnings[0]


class TestApplyRename:
    TEXT = HEADER + 'apps:\n  # mine\n  mytool:\n    tags: [cli]\n  stack:\n    dependencies: [mytool]  # needs it\n'

    def test_everything_follows(self, modules, renaming):
        config = user_config(modules, "# keep\nVERSIONS: {mytool: '2.0'}\nHIDDEN_APPS: [mytool, tag:games]\n")
        modules.utils.Config.data['INVENTORY_SOURCES'] = []
        alice = write_inventory(modules.home.joinpath('alice.yml'), text=HEADER + 'apps:\n  ide:\n    dependencies: [mytool]\n')
        modules.utils.Config.save_changes({'INVENTORY_SOURCES': [{'name': 'alice', 'path': alice.as_posix()}]})
        write_inventory(modules.inventory_path, text=self.TEXT)
        modules.state.StateStore().record_uninstall('mytool')
        inventory = load(modules)

        renaming.apply_rename(renaming.plan_rename(inventory, 'mytool', 'my-tool'))

        assert modules.inventory_path.read_text() == self.TEXT.replace('  mytool:', '  my-tool:').replace(
            '    dependencies: [mytool]  # needs it', '    dependencies: [my-tool]',
        )
        assert yaml.safe_load(alice.read_text())['apps']['ide']['dependencies'] == ['my-tool']
        saved = config.read_text()
        assert '# keep\n' in saved
        assert yaml.safe_load(saved)['VERSIONS'] == {'my-tool': '2.0'}
        assert yaml.safe_load(saved)['HIDDEN_APPS'] == ['my-tool', 'tag:games']
        assert modules.state.StateStore().record('my-tool') is not None

    def test_failed_config_save_restores_the_files(self, modules, renaming, monkeypatch):
        user_config(modules, "VERSIONS: {mytool: '2.0'}\n")
        modules.utils.Config.data['INVENTORY_SOURCES'] = []
        write_inventory(modules.inventory_path, text=self.TEXT)
        modules.state.StateStore().record_uninstall('mytool')
        plan = renaming.plan_rename(load(modules), 'mytool', 'my-tool')

        def fail(changes):
            raise OSError('disk full')

        monkeypatch.setattr(modules.utils.Config, 'save_changes', fail)
        with pytest.raises(OSError, match='disk full'):
            renaming.apply_rename(plan)

        assert modules.inventory_path.read_text() == self.TEXT
        assert modules.state.StateStore().record('mytool') is not None
