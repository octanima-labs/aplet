"""Uninstalling an app that provides a package manager uninstalls the apps installed through it first."""

import json
from types import SimpleNamespace

import pytest

from tests.test_manager_bootstrap import LINUX_INSTALLER, gitnest_entry, load_inventory


pytestmark = pytest.mark.host('Linux')

APPS = {
    'rustup': {'provides': ['cargo'], 'installers': LINUX_INSTALLER},
    'sd': {'managers': {'cargo': None}},
    'tokei': {'managers': {'cargo': None}},
    'htop': {'managers': {'pacman': None}},
}


def record(modules, name, method, package=None):
    """Record ``name`` as installed through ``method`` (a manager, or a custom installer)."""
    store = modules.state.StateStore()
    if method in modules.managers.MANAGERS:
        store.record_install(name, source='user', method=method, package=package or name, manager={})
    else:
        store.record_install(name, source='user', method=method)


def names(plan):
    return [entry.app.name for entry in plan.entries]


@pytest.fixture
def cargo(modules, monkeypatch):
    """A usable cargo whose installed crates are ``state['crates']``."""
    state = {'crates': set()}
    modules.managers.Cargo._status = modules.managers.CargoStatus(path='cargo', version='1.100.1')
    monkeypatch.setattr(modules.managers.Cargo, 'read_installed', classmethod(lambda cls, scope=None: set(state['crates'])))
    return state


@pytest.fixture
def removals(modules, monkeypatch):
    """The apps uninstalled, in order; apps named in ``removals.fail`` fail."""
    removed = SimpleNamespace(order=[], fail=set())
    error = modules.runners.SCRIPT_ERROR

    def uninstall_app(self, app, **kwargs):
        removed.order.append(app.name)
        return error if app.name in removed.fail else 0

    def uninstall_orphan(self, orphan, **kwargs):
        removed.order.append(orphan.name)
        return error if orphan.name in removed.fail else 0

    monkeypatch.setattr(modules.inventory.AppInventory, '_uninstall_app', uninstall_app)
    monkeypatch.setattr(modules.inventory.AppInventory, '_uninstall_orphan', uninstall_orphan)
    return removed


def rustup_with_crates(modules, *crates):
    record(modules, 'rustup', 'linux')
    for crate in crates:
        record(modules, crate, 'cargo')
    return load_inventory(modules, APPS)


class TestPlan:
    def test_dependents_come_before_the_provider(self, modules, cargo):
        api = rustup_with_crates(modules, 'sd', 'tokei')

        plan = api.plan_uninstall('rustup')

        assert names(plan) == ['sd', 'tokei', 'rustup']
        assert [entry.role for entry in plan.entries] == ['dependent', 'dependent', 'requested']
        assert [entry.header_label() for entry in plan.entries] == ['sd[dependent]', 'tokei[dependent]', 'rustup']
        assert plan.entries[2].needs == ['sd', 'tokei']

    def test_orphan_through_the_manager(self, modules, cargo):
        record(modules, 'oldtool', 'cargo')
        api = rustup_with_crates(modules, 'sd')

        plan = api.plan_uninstall('rustup')

        assert names(plan) == ['oldtool', 'sd', 'rustup']
        assert plan.entries[0].orphan is not None and plan.entries[0].role == 'dependent'
        assert '  Uninstalled first, through cargo: oldtool (orphaned), sd' in plan.warning

    def test_transitive_dependents(self, modules, monkeypatch):
        for manager in (modules.managers.Pipx, modules.managers.Gitnest):
            monkeypatch.setattr(manager, 'available_on_host', classmethod(lambda cls: False))
        record(modules, 'pipx', 'linux')
        record(modules, 'gitnest', 'pipx')
        record(modules, 'fzf', 'gitnest', package='github/o/fzf')
        api = load_inventory(modules, {
            'pipx': {'installers': LINUX_INSTALLER},
            'gitnest': {'managers': {'pipx': None}},
            'fzf': gitnest_entry('fzf'),
        })

        plan = api.plan_uninstall('pipx')

        assert names(plan) == ['fzf', 'gitnest', 'pipx']
        assert [entry.role for entry in plan.entries] == ['dependent', 'dependent', 'requested']

    @pytest.mark.parametrize('targets', [('rustup', 'sd'), ('sd', 'rustup')])
    def test_dependent_also_requested_appears_once(self, modules, cargo, targets):
        api = rustup_with_crates(modules, 'sd')

        plan = api.plan_uninstall(*targets)

        assert names(plan) == ['sd', 'rustup']
        assert plan.entries[0].role == 'requested'

    def test_custom_installer_records_are_not_dependents(self, modules, cargo):
        record(modules, 'tools', 'linux')
        api = rustup_with_crates(modules)

        assert names(api.plan_uninstall('rustup')) == ['rustup']

    def test_app_providing_no_manager_plans_alone(self, modules, cargo):
        record(modules, 'htop', 'pacman')
        api = rustup_with_crates(modules, 'sd')

        plan = api.plan_uninstall('htop')

        assert names(plan) == ['htop'] and plan.warning == []


class TestWarning:
    def test_managed_and_unmanaged_crates(self, modules, cargo):
        cargo['crates'] = {'sd', 'tokei'}
        record(modules, 'rustup', 'linux')
        record(modules, 'sd', 'cargo')
        api = load_inventory(modules, APPS)

        plan = api.plan_uninstall('rustup')

        assert plan.warning == [
            "Uninstalling 'rustup' removes the 'cargo' manager. This cannot be undone.",
            '  Uninstalled first, through cargo: sd',
            '  Also installed through cargo, not managed by Aplet: tokei',
            "  Aplet leaves them as they are; they may stop working or be deleted with 'rustup'.",
        ]

    def test_unmanaged_crates_alone_warn(self, modules, cargo):
        cargo['crates'] = {'tokei'}
        api = rustup_with_crates(modules)

        plan = api.plan_uninstall('rustup')

        assert names(plan) == ['rustup']
        assert any('not managed by Aplet: tokei' in line for line in plan.warning)

    def test_provider_without_packages_shows_no_warning(self, modules, cargo):
        api = rustup_with_crates(modules)

        assert api.plan_uninstall('rustup').warning == []

    def test_unavailable_manager_lists_no_unmanaged_packages(self, modules, cargo):
        modules.managers.Cargo._status = modules.managers.CargoStatus(path=None, reason='cargo is not installed')
        api = rustup_with_crates(modules, 'sd')

        warning = api.plan_uninstall('rustup').warning

        assert '  Uninstalled first, through cargo: sd' in warning
        assert not any('not managed by Aplet' in line for line in warning)

    def test_warning_reaches_the_plan_event(self, modules, cargo):
        api = rustup_with_crates(modules, 'sd')

        event = api.plan_uninstall('rustup').ready_event(uninstall=True)

        assert event.targets == ('sd[dependent]', 'rustup')
        assert event.warning[0].startswith("Uninstalling 'rustup'")
        assert event.warning[0] in event.lines

    def test_plain_renderer_shows_the_warning_after_the_targets(self, modules, cargo):
        render = pytest.importorskip('aplet.render')
        api = rustup_with_crates(modules, 'sd')
        lines = []
        renderer = render.PlainRenderer('uninstall', write=lines.append)

        renderer.handle(api.plan_uninstall('rustup').ready_event(uninstall=True))
        renderer.close()

        assert lines == [
            '[*] Targets (2): sd[dependent] rustup',
            "[!] Uninstalling 'rustup' removes the 'cargo' manager. This cannot be undone.",
            '    Uninstalled first, through cargo: sd',
        ]


class TestRun:
    def test_yes_uninstalls_dependents_then_the_provider(self, modules, cargo, removals):
        api = rustup_with_crates(modules, 'sd', 'tokei')

        result = api.uninstall('rustup', yes=True)

        assert removals.order == ['sd', 'tokei', 'rustup']
        assert result.status == 'completed'
        assert [(app.name, app.role) for app in result.apps] == [
            ('sd', 'dependent'), ('tokei', 'dependent'), ('rustup', 'requested'),
        ]

    def test_failed_dependent_blocks_the_provider_only(self, modules, cargo, removals):
        record(modules, 'htop', 'pacman')
        api = rustup_with_crates(modules, 'sd', 'tokei')
        removals.fail = {'sd'}

        result = api.uninstall('rustup', 'htop', yes=True)

        assert removals.order == ['sd', 'tokei', 'htop']
        assert str(result.get('sd').outcome) == 'failed'
        assert str(result.get('rustup').outcome) == 'not run'
        assert result.get('rustup').reason == "'sd' is still installed through 'cargo'"
        assert str(result.get('htop').outcome) == 'success'
        assert result.status == 'failed'

    def test_unavailable_manager_keeps_everything_recorded(self, modules, cargo, monkeypatch):
        modules.managers.Cargo._status = modules.managers.CargoStatus(path=None, reason='cargo is not installed')
        api = rustup_with_crates(modules, 'sd')
        monkeypatch.setattr(api, '_run_uninstaller', lambda *args, **kwargs: pytest.fail('rustup must not run'))

        result = api.uninstall('rustup', yes=True)

        assert str(result.get('sd').outcome) == 'failed'
        assert 'cargo' in result.get('sd').reason
        assert str(result.get('rustup').outcome) == 'not run'
        assert api.state.record('sd').installed and api.state.record('rustup').installed

    def test_declined_plan_removes_nothing(self, modules, cargo, removals):
        api = rustup_with_crates(modules, 'sd')

        result = api.uninstall('rustup', confirm=lambda plan: False)

        assert removals.order == []
        assert result.status == 'cancelled'

    def test_json_roles(self, modules, cargo, removals):
        api = rustup_with_crates(modules, 'sd')

        document = json.loads(json.dumps(api.uninstall('rustup', yes=True).apps[0].to_dict()))

        assert document['role'] == 'dependent'


class TestConfirmation:
    @pytest.fixture
    def confirm(self, modules, monkeypatch):
        """The CLI confirmation callback on an interactive terminal; ``prompts`` collects the questions."""
        from aplet import cli

        state = SimpleNamespace(answer='', prompts=[])
        monkeypatch.setattr(cli.sys.stdin, 'isatty', lambda: True, raising=False)
        monkeypatch.setattr(cli.logger, 'prompt', lambda text: state.prompts.append(text) or state.answer, raising=False)
        state.callback = cli._plan_confirmation(SimpleNamespace(json=False), 'uninstall')
        return state

    def test_enter_declines_a_provider_uninstall(self, modules, cargo, confirm):
        plan = rustup_with_crates(modules, 'sd').plan_uninstall('rustup')

        assert confirm.callback(plan) is False
        assert confirm.prompts == ['Confirm 2 uninstall? [y/N]:']

    def test_yes_answer_approves_it(self, modules, cargo, confirm):
        confirm.answer = 'y'
        plan = rustup_with_crates(modules, 'sd').plan_uninstall('rustup')

        assert confirm.callback(plan) is True

    def test_plain_uninstall_keeps_yes_as_default(self, modules, cargo, confirm):
        record(modules, 'htop', 'pacman')
        plan = load_inventory(modules, APPS).plan_uninstall('htop')

        assert confirm.callback(plan) is True
        assert confirm.prompts == ['Confirm 1 uninstall? [Y/n]:']
