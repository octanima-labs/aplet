import pytest
import json
import sys
import yaml
from pathlib import Path


DEMO_INVENTORY = '''### APLET INVENTORY ###
apps:
  other:
    # keep this comment
    candidate: other
  demo:
    candidate: demo
'''


def write_inventory(modules, text):
    modules.inventory_path.write_text(text)
    modules.main.INVENTORY = modules.inventory.AppInventory().load(modules.inventory_path)


class TestCLI:
    def test_cli_parser_parses_install_installer(self, modules):
        args = modules.main.cli_parser().parse_args(['install', '--installer', 'linux', '-f', '--needed', '--venv', '/tmp/demo', 'demo'])

        assert args.cmd == 'install'
        assert args.verbose == 0
        assert args.targets == ['demo']
        assert args.installer == 'linux'
        assert args.force is True
        assert args.needed is True
        assert args.venv == '/tmp/demo'

    def test_cli_parser_parses_root_verbosity(self, modules):
        parser = modules.main.cli_parser()

        assert parser.parse_args(['install', 'demo']).verbose == 0
        assert parser.parse_args(['-v', 'install', 'demo']).verbose == 1
        assert parser.parse_args(['-vv', 'install', 'demo']).verbose == 2
        assert parser.parse_args(['-vvv', 'install', 'demo']).verbose == 3

    def test_log_level_from_verbosity(self, modules):
        assert modules.main._log_level_from_verbosity(0) == 'INFO'
        assert modules.main._log_level_from_verbosity(1) == 'DEBUG'
        assert modules.main._log_level_from_verbosity(2) == 'TRACE'
        assert modules.main._log_level_from_verbosity(3) == 'TRACE'

    def test_cli_parser_parses_uninstall_remove_repo(self, modules):
        args = modules.main.cli_parser().parse_args(['uninstall', '-r', '--venv', '/tmp/demo', 'demo'])

        assert args.cmd == 'uninstall'
        assert args.targets == ['demo']
        assert args.remove_repo is True
        assert args.venv == '/tmp/demo'

    def test_cli_parser_parses_inventory_subcommands(self, modules):
        list_args = modules.main.cli_parser().parse_args(['inv', 'list', '--tags', '--installed'])
        all_args = modules.main.cli_parser().parse_args(['inv', 'list', '--all'])
        tree_args = modules.main.cli_parser().parse_args(['inv', 'list', '--categories', '--show-tags', '--show-methods'])
        tag_group_args = modules.main.cli_parser().parse_args(['inv', 'list', '--tag-groups'])
        search_args = modules.main.cli_parser().parse_args([
            'inv', 'search', '-d', '-n', 'http', '-c', 'dev > editors', '-t', 'favorite', 'cli', '-e'
        ])
        rm_args = modules.main.cli_parser().parse_args(['inv', 'rm', '-f', 'demo'])
        edit_args = modules.main.cli_parser().parse_args(['inv', 'edit'])
        add_args = modules.main.cli_parser().parse_args(['inv', 'add', '-f', '--source', 'item.yml'])

        assert list_args.cmd == 'inv'
        assert list_args.inv_cmd == 'list'
        assert list_args.tags is True
        assert list_args.installed is True
        assert all_args.inv_cmd == 'list'
        assert all_args.all is True
        assert tree_args.inv_cmd == 'list'
        assert tree_args.categories is True
        assert tree_args.show_tags is True
        assert tree_args.show_methods is True
        assert tag_group_args.inv_cmd == 'list'
        assert tag_group_args.tag_groups is True
        assert search_args.inv_cmd == 'search'
        assert search_args.details is True
        assert search_args.name == ['http']
        assert search_args.category == ['dev > editors']
        assert search_args.tags == ['favorite', 'cli']
        assert search_args.exclusive is True
        assert rm_args.cmd == 'inv'
        assert rm_args.inv_cmd == 'rm'
        assert rm_args.name == 'demo'
        assert rm_args.force is True
        assert edit_args.inv_cmd == 'edit'
        assert add_args.inv_cmd == 'add'
        assert add_args.force is True
        assert add_args.source == 'item.yml'

    def test_main_conf_read_only_prints_effective_settings(self, modules, monkeypatch, capsys):
        monkeypatch.setattr(sys, 'argv', ['aplet', 'conf', '-r'])

        assert modules.main.main() == 0

        assert 'PREFERENCE' in capsys.readouterr().out

    def test_main_install_calls_inventory_with_all_targets_and_installer(self, modules, monkeypatch):
        calls = []

        class FakeInventory:
            def install(self, *targets, installer=None, force=False, venv=None, needed=False, yes=False, confirm=None):
                calls.append((targets, installer, force, venv, needed))

        monkeypatch.setattr(sys, 'argv', ['aplet', 'install', '--installer', 'linux', '-f', '--needed', '--venv', '/tmp/demo', 'one', 'two'])
        monkeypatch.setattr(modules.main, 'INVENTORY', FakeInventory())

        modules.main.main()

        assert calls == [(('one', 'two'), 'linux', True, '/tmp/demo', True)]

    @pytest.mark.parametrize('tty', [True, False])
    def test_main_install_passes_yes_and_a_prompt_only_on_a_terminal(self, modules, monkeypatch, tty):
        calls = []

        class FakeInventory:
            def install(self, *targets, installer=None, force=False, venv=None, needed=False, yes=False, confirm=None):
                calls.append((targets, yes, confirm))

        monkeypatch.setattr(sys.stdin, 'isatty', lambda: tty, raising=False)
        monkeypatch.setattr(modules.main, 'INVENTORY', FakeInventory())

        modules.main.main(['install', '-y', 'nodejs@22'])

        assert calls[0][:2] == (('nodejs@22',), True)
        assert (calls[0][2] is modules.main._confirm_version_switches) is tty

    def test_switch_prompt_lists_every_switch_and_accepts_yes(self, modules, monkeypatch):
        prompts = []
        monkeypatch.setattr(modules.main.logger, 'prompt', lambda message: prompts.append(message) or 'y')
        app = modules.inventory.App('nodejs')
        plan = modules.inventory.SwitchPlan(
            app, modules.versions.VersionRequest('22', 'cli'), 'linux', '22.11.0', None, modules.versions.UPGRADE
        )

        assert modules.main._confirm_version_switches([plan]) is True
        assert plan.describe() == 'nodejs: unknown -> 22.11.0 (upgrade)'
        assert prompts == ['Switch these apps to the requested versions? [y/N]:']

    def test_main_configures_logging_from_verbosity(self, modules, monkeypatch):
        levels = []

        class FakeInventory:
            def install(self, *targets, installer=None, force=False, venv=None, needed=False, yes=False, confirm=None):
                return 0

        monkeypatch.setattr(modules.main, 'INVENTORY', FakeInventory())
        monkeypatch.setattr(
            modules.main.ut, 'configure_logging', lambda level='INFO', stream=None: levels.append(level)
        )

        modules.main.main(['install', 'demo'])
        modules.main.main(['-v', 'install', 'demo'])
        modules.main.main(['-vv', 'install', 'demo'])
        modules.main.main(['-vvv', 'install', 'demo'])

        assert levels == ['INFO', 'DEBUG', 'TRACE', 'TRACE']

    def test_main_install_returns_inventory_status(self, modules, monkeypatch):
        class FakeInventory:
            def install(self, *targets, installer=None, force=False, venv=None, needed=False, yes=False, confirm=None):
                return 1

        monkeypatch.setattr(sys, 'argv', ['aplet', 'install', 'demo'])
        monkeypatch.setattr(modules.main, 'INVENTORY', FakeInventory())

        assert modules.main.main() == 1

    def test_main_keyboard_interrupt_returns_interrupted(self, modules, monkeypatch, caplog):
        class FakeInventory:
            def install(self, *targets, installer=None, force=False, venv=None, needed=False, yes=False, confirm=None):
                raise KeyboardInterrupt()

        monkeypatch.setattr(sys, 'argv', ['aplet', 'install', 'demo'])
        monkeypatch.setattr(modules.main, 'INVENTORY', FakeInventory())

        assert modules.main.main() == modules.runners.SCRIPT_INTERRUPTED
        assert 'Execution interrupted by user' in caplog.text

    def test_main_uninstall_passes_remove_repo_flag(self, modules, monkeypatch):
        calls = []

        class FakeInventory:
            def uninstall(self, *targets, remove_repo=False, venv=None):
                calls.append((targets, remove_repo, venv))

        monkeypatch.setattr(sys, 'argv', ['aplet', 'uninstall', '-r', '--venv', '/tmp/demo', 'demo'])
        monkeypatch.setattr(modules.main, 'INVENTORY', FakeInventory())

        modules.main.main()

        assert calls == [(('demo',), True, '/tmp/demo')]

    def test_main_uninstall_returns_inventory_status(self, modules, monkeypatch):
        class FakeInventory:
            def uninstall(self, *targets, remove_repo=False, venv=None):
                return 2

        monkeypatch.setattr(sys, 'argv', ['aplet', 'uninstall', 'demo'])
        monkeypatch.setattr(modules.main, 'INVENTORY', FakeInventory())

        assert modules.main.main() == 2

    def test_main_inventory_default_list_uses_availability_labels(self, modules, monkeypatch):
        printed = []

        class FakeApp:
            def inventory_label(self, methods=None, *, installed=False, custom_methods=None, bootstrap_methods=None):
                state = 'installed' if installed else 'missing'
                return f"{state} demo ({', '.join(methods)})"

        class FakeInventory:
            _apps = [FakeApp()]

            def _ordered_available_methods_for_status(self, app, installed):
                return ['brew', 'linux'] if installed else ['apt']

            def _custom_method_names_for_status(self, app, installed):
                return {'linux'} if installed else set()

            def _bootstrap_method_names_for_status(self, app, installed):
                return set()

            def is_app_installed(self, app):
                return True

        monkeypatch.setattr(sys, 'argv', ['aplet', 'inv'])
        monkeypatch.setattr(modules.main, 'INVENTORY', FakeInventory())
        monkeypatch.setattr(modules.main.ut.Display, 'print_list', lambda values=None: printed.append(values if values is not None else []))

        modules.main.main()

        assert printed == [['installed demo (brew, linux)']]

    def test_main_inventory_list_installed_filters_apps(self, modules, monkeypatch):
        printed = []
        calls = []

        class FakeApp:
            def __init__(self, name):
                self.name = name

            def inventory_label(self, methods=None, *, installed=False, custom_methods=None, bootstrap_methods=None):
                return f"{self.name} ({', '.join(methods)}) installed={installed}"

        installed_app = FakeApp('installed-demo')
        missing_app = FakeApp('missing-demo')

        class FakeInventory:
            _apps = [installed_app, missing_app]

            def _ordered_available_methods_for_status(self, app, installed):
                return ['brew']

            def _custom_method_names_for_status(self, app, installed):
                return set()

            def _bootstrap_method_names_for_status(self, app, installed):
                return set()

            def is_app_installed(self, app):
                calls.append(app)
                return app is installed_app

        monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', 'list', '--installed'])
        monkeypatch.setattr(modules.main, 'INVENTORY', FakeInventory())
        monkeypatch.setattr(modules.main.ut.Display, 'print_list', lambda values=None: printed.append(values if values is not None else []))

        modules.main.main()

        assert printed == [['installed-demo (brew) installed=True']]
        assert calls == [installed_app, missing_app]

    def test_main_inventory_list_all_uses_defined_methods(self, modules, monkeypatch):
        printed = []

        class FakeApp:
            def inventory_all_methods_label(self, methods, available_methods, *, installed=False, custom_methods=None, bootstrap_methods=None):
                return f"demo methods={','.join(methods)} available={','.join(sorted(available_methods))} installed={installed}"

        class FakeInventory:
            _apps = [FakeApp()]

            def _ordered_defined_methods_for_status(self, app, installed):
                return ['brew', 'linux']

            def _available_method_names_for_status(self, app, installed):
                return {'brew'}

            def _custom_method_names_for_status(self, app, installed):
                return {'linux'}

            def _bootstrap_method_names_for_status(self, app, installed):
                return set()

            def is_app_installed(self, app):
                return True

        monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', 'list', '--all'])
        monkeypatch.setattr(modules.main, 'INVENTORY', FakeInventory())
        monkeypatch.setattr(modules.main.ut.Display, 'print_list', lambda values=None: printed.append(values if values is not None else []))

        modules.main.main()

        assert printed == [['demo methods=brew,linux available=brew installed=True']]

    def test_main_inventory_list_all_respects_installed_filter(self, modules, monkeypatch):
        printed = []
        calls = []

        class FakeApp:
            def __init__(self, name):
                self.name = name

            def inventory_all_methods_label(self, methods, available_methods, *, installed=False, custom_methods=None, bootstrap_methods=None):
                return f'{self.name} installed={installed}'

        installed_app = FakeApp('installed-demo')
        missing_app = FakeApp('missing-demo')

        class FakeInventory:
            _apps = [installed_app, missing_app]

            def _ordered_defined_methods_for_status(self, app, installed):
                return ['brew']

            def _available_method_names_for_status(self, app, installed):
                return {'brew'}

            def _custom_method_names_for_status(self, app, installed):
                return set()

            def _bootstrap_method_names_for_status(self, app, installed):
                return set()

            def is_app_installed(self, app):
                calls.append(app)
                return app is installed_app

        monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', 'list', '--all', '--installed'])
        monkeypatch.setattr(modules.main, 'INVENTORY', FakeInventory())
        monkeypatch.setattr(modules.main.ut.Display, 'print_list', lambda values=None: printed.append(values if values is not None else []))

        modules.main.main()

        assert printed == [['installed-demo installed=True']]
        assert calls == [installed_app, missing_app]

    def test_main_inventory_list_tags_uses_tag_labels(self, modules, monkeypatch):
        printed = []

        class FakeApp:
            def inventory_tag_label(self, *, installed=False):
                state = 'installed' if installed else 'missing'
                return f'{state} demo [favorite, cli]'

        class FakeInventory:
            _apps = [FakeApp()]

            def is_app_installed(self, app):
                return True

        monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', 'list', '--tags'])
        monkeypatch.setattr(modules.main, 'INVENTORY', FakeInventory())
        monkeypatch.setattr(modules.main.ut.Display, 'print_list', lambda values=None: printed.append(values if values is not None else []))

        modules.main.main()

        assert printed == [['installed demo [favorite, cli]']]

    def test_main_inventory_list_tags_respects_installed_filter_without_rechecking(self, modules, monkeypatch):
        printed = []
        calls = []

        class FakeApp:
            def __init__(self, name):
                self.name = name

            def inventory_tag_label(self, *, installed=False):
                return f'{self.name} installed={installed}'

        installed_app = FakeApp('installed-demo')
        missing_app = FakeApp('missing-demo')

        class FakeInventory:
            _apps = [installed_app, missing_app]

            def is_app_installed(self, app):
                calls.append(app)
                return app is installed_app

        monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', 'list', '--tags', '--installed'])
        monkeypatch.setattr(modules.main, 'INVENTORY', FakeInventory())
        monkeypatch.setattr(modules.main.ut.Display, 'print_list', lambda values=None: printed.append(values if values is not None else []))

        modules.main.main()

        assert printed == [['installed-demo installed=True']]
        assert calls == [installed_app, missing_app]

    def test_main_inventory_search_requires_at_least_one_filter(self, modules, monkeypatch, caplog):
        monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', 'search'])

        modules.main.main()

        assert "Specify at least one search filter with --name, --category, or --tags" in caplog.text

    def test_main_inventory_search_prints_availability_labels(self, modules, monkeypatch):
        printed = []

        class FakeApp:
            def inventory_label(self, methods=None, *, installed=False, custom_methods=None, bootstrap_methods=None):
                return f"demo ({', '.join(methods)})"

        class FakeInventory:
            def search_apps(self, names=None, categories=None, tags=None, exclusive=False):
                assert names == ['http']
                assert categories == ['dev > cli']
                assert tags == ['favorite']
                assert exclusive is True
                return [FakeApp()]

            def is_app_installed(self, app):
                return False

            def _ordered_available_methods_for_status(self, app, installed):
                return ['brew', 'linux']

            def _custom_method_names_for_status(self, app, installed):
                return {'linux'}

            def _bootstrap_method_names_for_status(self, app, installed):
                return set()

        monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', 'search', '-n', 'http', '-c', 'dev > cli', '-t', 'favorite', '-e'])
        monkeypatch.setattr(modules.main, 'INVENTORY', FakeInventory())
        monkeypatch.setattr(modules.main.ut.Display, 'print_list', lambda values=None: printed.append(values if values is not None else []))

        modules.main.main()

        assert printed == [['demo (brew, linux)']]

    def test_main_inventory_search_prints_uninstall_labels_for_installed_apps(self, modules, monkeypatch):
        printed = []

        class FakeApp:
            def inventory_label(self, methods=None, *, installed=False, custom_methods=None, bootstrap_methods=None):
                return f"installed={installed} methods={', '.join(methods)} custom={', '.join(sorted(custom_methods))}"

        class FakeInventory:
            def search_apps(self, names=None, categories=None, tags=None, exclusive=False):
                return [FakeApp()]

            def is_app_installed(self, app):
                return True

            def _ordered_available_methods_for_status(self, app, installed):
                return ['linux', 'brew']

            def _custom_method_names_for_status(self, app, installed):
                return {'linux'}

            def _bootstrap_method_names_for_status(self, app, installed):
                return set()

        monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', 'search', '-n', 'demo'])
        monkeypatch.setattr(modules.main, 'INVENTORY', FakeInventory())
        monkeypatch.setattr(modules.main.ut.Display, 'print_list', lambda values=None: printed.append(values if values is not None else []))

        modules.main.main()

        assert printed == [['installed=True methods=linux, brew custom=linux']]

    def test_main_inventory_search_prints_detailed_results(self, modules, monkeypatch):
        printed = []

        class FakeApp:
            def inventory_details(self, *, installed=False, bootstrap=None):
                return 'demo\n  - managers: brew\n  - installers: None\n  - preference: auto\n  - category: dev\n  - tags: favorite'

        class FakeInventory:
            def search_apps(self, names=None, categories=None, tags=None, exclusive=False):
                return [FakeApp()]

            def is_app_installed(self, app):
                return False

            def _bootstrap_providers_for_status(self, app, installed):
                return {}

        monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', 'search', '-d', '-n', 'demo'])
        monkeypatch.setattr(modules.main, 'INVENTORY', FakeInventory())
        monkeypatch.setattr(modules.main.ut.Display, 'print_list', lambda values=None: printed.append(values if values is not None else []))

        modules.main.main()

        assert printed == [['demo\n  - managers: brew\n  - installers: None\n  - preference: auto\n  - category: dev\n  - tags: favorite']]

    def test_main_inventory_edit_opens_default_inventory_path(self, modules, monkeypatch):
        import edital

        calls = []
        monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', 'edit'])
        monkeypatch.setattr(modules.main, '_require_terminal', lambda: True)
        monkeypatch.setattr(
            edital,
            'edit_text',
            lambda text, *, title, validator: calls.append(title) or edital.EditResult('cancelled'),
        )

        modules.main.main()

        assert calls == [str(modules.utils.Config.user_inventory_path())]

    def test_main_inventory_rm_confirms_and_removes_exact_app(self, modules, monkeypatch, capsys, caplog):
        write_inventory(modules, DEMO_INVENTORY)
        monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', 'rm', 'demo'])
        monkeypatch.setattr('builtins.input', lambda prompt='': 'y')

        modules.main.main()

        assert modules.main.INVENTORY.get_app('demo') is None
        contents = modules.inventory_path.read_text()
        assert 'demo:' not in contents
        assert '# keep this comment' in contents
        assert "Removed 'demo' from inventory" in caplog.text

    def test_main_inventory_rm_cancelled_without_force(self, modules, monkeypatch, capsys, caplog):
        write_inventory(modules, DEMO_INVENTORY)
        app = modules.main.INVENTORY.get_app('demo')
        monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', 'rm', 'demo'])
        monkeypatch.setattr('builtins.input', lambda prompt='': 'n')

        modules.main.main()

        assert modules.main.INVENTORY.get_app('demo') is app
        assert modules.inventory_path.read_text() == DEMO_INVENTORY
        assert 'Removal cancelled' in caplog.text

    def test_main_inventory_rm_force_skips_prompt(self, modules, monkeypatch):
        write_inventory(modules, DEMO_INVENTORY)
        monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', 'rm', '-f', 'demo'])
        monkeypatch.setattr('builtins.input', lambda prompt='': (_ for _ in ()).throw(AssertionError('should not prompt')))

        modules.main.main()

        assert modules.main.INVENTORY.get_app('demo') is None
        assert 'demo:' not in modules.inventory_path.read_text()

    def test_main_inventory_add_without_source_prints_todo(self, modules, monkeypatch, caplog):
        monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', 'add'])

        modules.main.main()

        assert 'Interactive inventory add is not implemented yet' in caplog.text

    def test_main_inventory_add_from_source_parses_and_saves(self, modules, monkeypatch, tmp_path):
        source = tmp_path / 'item.yml'
        source.write_text(
            yaml.safe_dump(
                {
                    'demo': {
                        'candidate': 'demo-app',
                        'managers': {'brew': {'candidate': '--cask demo'}},
                    }
                },
                sort_keys=False,
            )
        )
        monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', 'add', '--source', str(source)])

        modules.main.main()

        app = modules.main.INVENTORY.get_app('demo')
        assert app is not None
        assert app.candidate == 'demo-app'
        assert app.managers['brew']['candidate'] == '--cask demo'
        saved = modules.inventory.AppInventory().load(modules.inventory_path).get_app('demo')
        assert saved is not None
        assert saved.managers['brew']['candidate'] == '--cask demo'

    def test_main_inventory_add_from_source_rejects_non_yaml_file(self, modules, monkeypatch, tmp_path, caplog):
        source = tmp_path / 'item.txt'
        source.write_text('demo')
        monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', 'add', '--source', str(source)])

        modules.main.main()

        assert f"Source must be a YAML file: '{source}'" in caplog.text

    def test_main_inventory_add_from_source_rejects_missing_file(self, modules, monkeypatch, tmp_path, caplog):
        source = tmp_path / 'missing.yml'
        monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', 'add', '--source', str(source)])

        modules.main.main()

        assert f"Source file not found: '{source}'" in caplog.text

    def test_main_inventory_add_from_source_rejects_invalid_structure(self, modules, monkeypatch, tmp_path, caplog):
        source = tmp_path / 'item.yml'
        source.write_text(yaml.safe_dump({'demo': {}, 'extra': {}}))
        monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', 'add', '--source', str(source)])

        modules.main.main()

        assert f"Source must contain exactly one inventory item: '{source}'" in caplog.text

    def test_main_inventory_list_categories_renders_tree(self, modules, monkeypatch):
        printed = []

        class FakeInventory:
            _apps = []

            def render_category_tree(self, apps=None, show_tags=False, show_methods=False, icon_resolver=None, *, show_installed=False, installed_states=None, orphans=None):
                assert apps == []
                assert show_tags is False
                assert show_methods is False
                assert icon_resolver is None
                assert show_installed is True
                assert installed_states is None
                return 'tree-object'

        class FakeConsole:
            def print(self, value):
                printed.append(value)

        monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', 'list', '--categories'])
        monkeypatch.setattr(modules.main, 'INVENTORY', FakeInventory())
        monkeypatch.setattr(modules.main, 'Console', lambda: FakeConsole())

        modules.main.main()

        assert printed == ['tree-object']

    def test_main_inventory_list_categories_passes_tree_modifiers(self, modules, monkeypatch):
        printed = []

        class FakeInventory:
            _apps = []

            def render_category_tree(self, apps=None, show_tags=False, show_methods=False, icon_resolver=None, *, show_installed=False, installed_states=None, orphans=None):
                assert apps == []
                assert show_tags is True
                assert show_methods is True
                assert icon_resolver is None
                assert show_installed is True
                assert installed_states is None
                return 'tree-object'

        class FakeConsole:
            def print(self, value):
                printed.append(value)

        monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', 'list', '--categories', '--show-tags', '--show-methods'])
        monkeypatch.setattr(modules.main, 'INVENTORY', FakeInventory())
        monkeypatch.setattr(modules.main, 'Console', lambda: FakeConsole())

        modules.main.main()

        assert printed == ['tree-object']

    def test_main_inventory_list_categories_installed_filters_tree_apps(self, modules, monkeypatch):
        printed = []
        installed_app = object()
        missing_app = object()
        calls = []

        class FakeInventory:
            _apps = [installed_app, missing_app]

            def is_app_installed(self, app):
                calls.append(app)
                return app is installed_app

            def render_category_tree(self, apps=None, show_tags=False, show_methods=False, icon_resolver=None, *, show_installed=False, installed_states=None, orphans=None):
                assert apps == [installed_app]
                assert installed_states == {installed_app: True, missing_app: False}
                return 'tree-object'

        class FakeConsole:
            def print(self, value):
                printed.append(value)

        monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', 'list', '--categories', '--installed'])
        monkeypatch.setattr(modules.main, 'INVENTORY', FakeInventory())
        monkeypatch.setattr(modules.main, 'Console', lambda: FakeConsole())

        modules.main.main()

        assert printed == ['tree-object']
        assert calls == [installed_app, missing_app]

    def test_main_inventory_list_tag_groups_renders_panels(self, modules, monkeypatch):
        printed = []

        class FakeInventory:
            _apps = []

            def render_tag_groups(self, apps=None, icon_resolver=None, *, show_installed=False, installed_states=None, orphans=None):
                assert apps == []
                assert icon_resolver is None
                assert show_installed is True
                assert installed_states is None
                return 'tag-panels'

        class FakeConsole:
            def print(self, value):
                printed.append(value)

        monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', 'list', '--tag-groups'])
        monkeypatch.setattr(modules.main, 'INVENTORY', FakeInventory())
        monkeypatch.setattr(modules.main, 'Console', lambda: FakeConsole())

        modules.main.main()

        assert printed == ['tag-panels']

    def test_main_inventory_list_tag_groups_installed_filters_panel_apps(self, modules, monkeypatch):
        printed = []
        installed_app = object()
        missing_app = object()
        calls = []

        class FakeInventory:
            _apps = [installed_app, missing_app]

            def is_app_installed(self, app):
                calls.append(app)
                return app is installed_app

            def render_tag_groups(self, apps=None, icon_resolver=None, *, show_installed=False, installed_states=None, orphans=None):
                assert apps == [installed_app]
                assert installed_states == {installed_app: True, missing_app: False}
                return 'tag-panels'

        class FakeConsole:
            def print(self, value):
                printed.append(value)

        monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', 'list', '--tag-groups', '--installed'])
        monkeypatch.setattr(modules.main, 'INVENTORY', FakeInventory())
        monkeypatch.setattr(modules.main, 'Console', lambda: FakeConsole())

        modules.main.main()

        assert printed == ['tag-panels']
        assert calls == [installed_app, missing_app]

    def test_main_inventory_list_rejects_tree_modifiers_without_categories(self, modules, monkeypatch, caplog):
        monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', 'list', '--show-tags'])

        modules.main.main()

        assert '--show-tags and --show-methods can only be used with --categories' in caplog.text

    def test_cli_parser_parses_new_basic(self, modules):
        args = modules.main.cli_parser().parse_args(['inv', 'new', 'path.yml'])

        assert args.inv_cmd == 'new'
        assert args.path == 'path.yml'

    def test_main_new_rejects_non_yaml_extension(self, modules, monkeypatch, caplog):
        monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', 'new', 'path.txt'])

        modules.main.main()

        assert 'INVENTORY_PATH must end in .yml or .yaml' in caplog.text

    def test_main_new_rejects_existing_file(self, modules, monkeypatch, tmp_path, caplog):
        target = tmp_path / 'items.yml'
        target.write_text('apps: {}')
        monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', 'new', str(target)])

        modules.main.main()

        assert f"File already exists: '{target}'" in caplog.text
        assert target.read_text() == 'apps: {}'

    def test_main_new_creates_unregistered_inventory_and_suggests_source_add(self, modules, monkeypatch, tmp_path, caplog):
        target = tmp_path.joinpath('shared', 'alice.yml')
        monkeypatch.setattr(sys, 'argv', ['aplet', 'inv', 'new', str(target)])

        modules.main.main()

        assert target.read_text() == '### APLET INVENTORY ###\napps: {}\n'
        assert f"Created new inventory at '{target}'" in caplog.text
        assert f"aplet inv source add NAME {target}" in caplog.text
        assert modules.utils.Config.sources() == []

    def test_cli_parser_parses_info_flags(self, modules):
        args = modules.main.cli_parser().parse_args(['info', '--json', '--versions'])

        assert args.cmd == 'info'
        assert args.json is True
        assert args.versions is True
        assert modules.main.cli_parser().parse_args(['info']).json is False

    def test_info_json_skips_inventory_and_prints_only_json(self, modules, monkeypatch, capsys):
        monkeypatch.setattr(modules.main, 'INVENTORY', None)

        assert modules.main.main(['info', '--json']) == 0

        report = json.loads(capsys.readouterr().out)
        assert modules.main.INVENTORY is None
        assert report['schema_version'] == 1
        assert {'system', 'platform', 'package_managers', 'aplet'} <= set(report)

    def test_info_json_keeps_warnings_out_of_stdout(self, modules, monkeypatch, capsys):
        config = modules.utils.Config.FILE
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text('DEFAULT_INVENTORY_PATH: ~/old.yml\n')
        monkeypatch.setattr(modules.utils.Config, 'data', {})
        monkeypatch.setattr(modules.main, 'INVENTORY', None)
        streams = []
        monkeypatch.setattr(
            modules.main.ut, 'configure_logging', lambda level='INFO', stream=None: streams.append(stream)
        )

        assert modules.main.main(['info', '--json']) == 0

        json.loads(capsys.readouterr().out)
        assert streams == [sys.stderr]

    def test_info_text_without_terminal_has_no_escape_sequences(self, modules, monkeypatch, capsys):
        monkeypatch.setattr(modules.main, 'INVENTORY', None)

        assert modules.main.main(['info']) == 0

        out = capsys.readouterr().out
        assert '\x1b[' not in out
        for heading in ('System', 'Platform matching', 'Package managers', 'Aplet'):
            assert f"\n{heading}\n" in f"\n{out}"

    def test_info_tolerates_invalid_config(self, modules, monkeypatch, capsys):
        modules.utils.Config.FILE.write_text('PREFERENCE: [unclosed\n')
        monkeypatch.setattr(modules.utils.Config, 'data', {})
        monkeypatch.setattr(modules.main, 'INVENTORY', None)

        assert modules.main.main(['info', '--json']) == 0

        report = json.loads(capsys.readouterr().out)
        assert report['aplet']['config']['status'] == 'invalid'
        assert report['aplet']['sources'] is None

    def test_info_ignores_broken_inventory_source(self, modules, monkeypatch, capsys, caplog):
        broken = modules.home.joinpath('broken.yml')
        broken.write_text('apps: [unclosed\n')
        modules.utils.Config.data['INVENTORY_SOURCES'] = [
            modules.utils.InventorySource(name='broken', path=broken, builtin=False)
        ]
        monkeypatch.setattr(modules.main, 'INVENTORY', None)
        caplog.clear()

        assert modules.main.main(['info']) == 0

        assert modules.main.INVENTORY is None
        assert 'broken' not in caplog.text
        assert 'Sources         1' in capsys.readouterr().out
