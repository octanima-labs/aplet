import importlib

import pytest

from tests.test_manager_bootstrap import LINUX_INSTALLER, gitnest_entry, host, load_inventory  # noqa: F401


def names(plan):
    return [entry.app.name for entry in plan.entries]


def pipx_chain(modules, host):
    """python (custom installer), pipx (provides the pipx manager, needs python), httpie (pipx), tmux (pacman)."""
    host.tool('pacman')
    host.installs_to('pipx', 'pipx', host.local_bin())
    return load_inventory(modules, {
        'python': {'versions': ['3.13'], 'default_version': '3.13', 'installers': {'linux': [{'cmd': ['build {{app:version}}']}]}},
        'pipx': {'dependencies': ['python'], 'installers': LINUX_INSTALLER},
        'httpie': {'managers': {'pipx': None}},
        'tmux': {'managers': {'pacman': None}},
    })


class TestPlanner:
    def test_shared_provider_appears_once(self, modules, host):
        host.tool('pipx')
        api = load_inventory(modules, {
            'gitnest': {'managers': {'pipx': None}},
            'tool1': gitnest_entry('tool1'),
            'tool2': gitnest_entry('tool2'),
        })

        plan = api.plan_install('tool1', 'tool2', needed=True)

        assert names(plan) == ['gitnest', 'tool1', 'tool2']
        assert [entry.role for entry in plan.entries] == ['bootstrap', 'requested', 'requested']
        assert plan.entry('tool1').needs == ['gitnest']

    def test_dependency_of_a_provider_comes_first(self, modules, host):
        api = pipx_chain(modules, host)

        plan = api.plan_install('python@3.13', 'httpie', needed=True)

        assert names(plan) == ['python', 'pipx', 'httpie']
        assert plan.describe_lines() == ['python@3.13 via linux', 'pipx [bootstrap] via linux', 'httpie via pipx']

    def test_dependency_is_planned_before_the_app(self, modules, host):
        api = pipx_chain(modules, host)

        plan = api.plan_install('pipx', needed=True)

        assert names(plan) == ['python', 'pipx']
        assert plan.entry('python').role == 'dependency'
        assert plan.entry('pipx').describe() == 'pipx via linux'
        assert plan.entry('python').describe() == 'python [dep] via linux'

    def test_without_needed_nothing_is_added(self, modules, host):
        api = pipx_chain(modules, host)

        plan = api.plan_install('pipx', 'httpie')

        assert plan.entries == []
        assert [(result.name, str(result.outcome)) for result in plan.results] == [
            ('pipx', 'skipped'), ('httpie', 'skipped'),
        ]
        assert 'missing dependencies: python' in plan.result('pipx').reason
        assert "needs the 'pipx' manager" in plan.result('httpie').reason

    def test_dependency_cycle_fails_before_anything_runs(self, modules, host):
        api = load_inventory(modules, {
            'a': {'dependencies': ['b'], 'installers': LINUX_INSTALLER},
            'b': {'dependencies': ['a'], 'installers': LINUX_INSTALLER},
        })

        result = api.install('a', needed=True, yes=True)

        assert host.installs == []
        assert result.status == 'failed'
        assert 'dependency cycle: a -> b -> a' in result.get('a').reason

    def test_unknown_target_fails(self, modules, host):
        api = load_inventory(modules, {})

        result = api.install('nosuchapp', yes=True)

        assert result.get('nosuchapp').outcome == 'failed'
        assert 'no inventory defines it' in result.get('nosuchapp').reason
        assert result.exit_code == 1

    def test_nothing_to_do_asks_nothing(self, modules, host):
        host.tool('pacman')
        api = load_inventory(modules, {'tmux': {'managers': {'pacman': None}}})
        api.state.set_installed('tmux', True)
        api.reload()

        result = api.install('tmux', confirm=lambda plan: pytest.fail('nothing to confirm'))

        assert result.status == 'completed'
        assert result.get('tmux').outcome == 'skipped'

    def test_plan_changes_nothing(self, modules, host):
        api = pipx_chain(modules, host)

        api.plan_install('httpie', needed=True)

        assert host.installs == []


class TestExecutor:
    def test_failed_app_blocks_only_the_apps_that_need_it(self, modules, host):
        api = pipx_chain(modules, host)
        host.failing.add('pipx')

        result = api.install('httpie', 'tmux', needed=True, yes=True)

        outcomes = {app.name: str(app.outcome) for app in result.apps}
        assert outcomes == {'python': 'success', 'pipx': 'failed', 'httpie': 'not run', 'tmux': 'success'}
        assert result.get('httpie').reason == "the 'pipx' manager could not be installed"
        assert ('httpie', 'pipx') not in host.installs
        assert result.status == 'failed'

    def test_blocked_app_in_json(self, modules, host):
        api = pipx_chain(modules, host)
        host.failing.add('pipx')

        apps = {app['name']: app for app in api.install('httpie', needed=True, yes=True).to_dict()['apps']}

        assert apps['pipx']['outcome'] == 'failed' and apps['pipx']['role'] == 'bootstrap'
        assert apps['python']['role'] == 'dependency'
        assert apps['httpie']['outcome'] == 'not run'
        assert 'pipx' in apps['httpie']['reason']
        assert 'commands' not in apps['httpie']

    def test_fail_fast_stops_at_the_first_failure(self, modules, host):
        api = pipx_chain(modules, host)
        host.failing.add('python')

        result = api.install('pipx', 'tmux', needed=True, yes=True, fail_fast=True)

        outcomes = {app.name: str(app.outcome) for app in result.apps}
        assert outcomes == {'python': 'failed', 'pipx': 'not run', 'tmux': 'not run'}
        assert "--fail-fast" in result.get('tmux').reason
        assert host.installs == [('python', 'linux')]

    def test_incomplete_dependency_still_unblocks(self, modules, host, monkeypatch):
        api = pipx_chain(modules, host)
        runners = modules.runners
        api.get_app('python').add_post_install(runners.Script.from_data('linux', [{'cmd': ['false']}]))
        original = modules.inventory.AppInventory._run_post_install

        def post_install(self, app, name, script, context=None):
            if app.name == 'python':
                return runners.Status(runners.SCRIPT_ERROR, "Post-install 'linux' for 'python' failed")
            return original(self, app, name, script, context)

        monkeypatch.setattr(modules.inventory.AppInventory, '_run_post_install', post_install)

        result = api.install('pipx', needed=True, yes=True)

        assert str(result.get('python').outcome) == 'incomplete'
        assert "Post-install 'linux' for 'python' failed" in result.get('python').reason
        assert str(result.get('pipx').outcome) == 'success'
        assert api.state.record('python').installed
        assert result.status == 'failed'

    def test_interrupt_cancels_the_rest(self, modules, host, monkeypatch):
        api = pipx_chain(modules, host)
        original = host.install

        def install(app, method):
            if app.name == 'pipx':
                raise KeyboardInterrupt()
            return original(app, method)

        monkeypatch.setattr(host, 'install', install)

        result = api.install('pipx', 'tmux', needed=True, yes=True)

        outcomes = {app.name: str(app.outcome) for app in result.apps}
        assert outcomes == {'python': 'success', 'pipx': 'failed', 'tmux': 'not run'}
        assert 'interrupted' in result.get('pipx').reason
        assert result.status == 'cancelled'
        assert result.exit_code == 130

    def test_successful_apps_report_their_commands(self, modules, host):
        host.tool('pacman')
        api = load_inventory(modules, {'nodejs': {'commands': ['node', 'npm'], 'managers': {'pacman': None}}})

        result = api.install('nodejs', yes=True)

        assert result.get('nodejs').commands == ['node', 'npm']
        assert result.get('nodejs').method == 'pacman'

    def test_run_events_follow_the_plan(self, modules, host):
        session = importlib.import_module('aplet.session')
        host.tool('pacman')
        api = load_inventory(modules, {'tmux': {'managers': {'pacman': None}}})
        events = []

        class Recorder(session.Sink):
            def handle(self, event):
                events.append(event)

        with session.Run('install', [Recorder()]):
            api.install('tmux', yes=True)

        kinds = [type(event).__name__ for event in events if not isinstance(event, session.LogRecord)]
        assert kinds == ['PlanReady', 'PlanAnswered', 'AppStarted', 'AppFinished']
        assert events[-1].result.name == 'tmux' or any(
            isinstance(event, session.AppFinished) and event.result.name == 'tmux' for event in events
        )


    def test_previewed_plan_runs_as_shown(self, modules, host):
        session = importlib.import_module('aplet.session')
        api = pipx_chain(modules, host)
        api.reset_resolutions()
        preview = api.plan_install('httpie', needed=True)
        events = []

        class Recorder(session.Sink):
            def handle(self, event):
                events.append(event)

        with session.Run('install', [Recorder()]):
            result = api.install(plan=preview, confirm=lambda plan: plan is preview)

        assert [app.name for app in result.apps if str(app.outcome) == 'success'] == ['python', 'pipx', 'httpie']
        ready = next(event for event in events if isinstance(event, session.PlanReady))
        assert ready.names == ('python', 'pipx', 'httpie')
        answered = next(event for event in events if isinstance(event, session.PlanAnswered))
        assert answered.approved

    def test_previewed_plan_skips_planning(self, modules, host, monkeypatch):
        api = pipx_chain(modules, host)
        preview = api.plan_install('tmux')
        monkeypatch.setattr(api, 'plan_install', lambda *a, **k: pytest.fail('planned again'))

        result = api.install(plan=preview, yes=True)

        assert str(result.get('tmux').outcome) == 'success'


class TestUninstallPlan:
    def test_not_installed_is_skipped(self, modules, host):
        host.tool('pacman')
        api = load_inventory(modules, {'htop': {'managers': {'pacman': None}}})

        result = api.uninstall('htop', confirm=lambda plan: pytest.fail('nothing to confirm'))

        assert str(result.get('htop').outcome) == 'skipped'
        assert result.get('htop').reason == 'not installed'
        assert result.status == 'completed'

    def test_previewed_uninstall_plan_runs_as_shown(self, modules, host, monkeypatch):
        host.tool('pacman')
        api = load_inventory(modules, {'tmux': {'managers': {'pacman': None}}})
        api.get_app('tmux').installed = True
        preview = api.plan_uninstall('tmux')
        removed = []
        monkeypatch.setattr(api, 'plan_uninstall', lambda *a, **k: pytest.fail('planned again'))
        monkeypatch.setattr(api, '_uninstall_app', lambda app, **k: removed.append(app.name) or 0)

        result = api.uninstall(plan=preview, yes=True)

        assert removed == ['tmux']
        assert result.status == 'completed'

    def test_declined_removes_nothing(self, modules, host, monkeypatch):
        host.tool('pacman')
        api = load_inventory(modules, {'tmux': {'managers': {'pacman': None}}})
        api.get_app('tmux').installed = True
        monkeypatch.setattr(api, '_uninstall_app', lambda *a, **k: pytest.fail('removed'))

        result = api.uninstall('tmux', confirm=lambda plan: False)

        assert result.status == 'cancelled'
        assert str(result.get('tmux').outcome) == 'not run'


class TestCancelledRun:
    def test_apps_after_a_cancel_do_not_run(self, modules, host, monkeypatch):
        session = importlib.import_module('aplet.session')
        api = pipx_chain(modules, host)
        run = session.Run('install')
        original = host.install

        def install(app, method):
            outcome = original(app, method)
            if app.name == 'python':
                run.cancel()
            return outcome

        monkeypatch.setattr(host, 'install', install)

        with run:
            result = api.install('httpie', 'tmux', needed=True, yes=True)

        outcomes = {app.name: str(app.outcome) for app in result.apps}
        assert outcomes == {'python': 'success', 'pipx': 'not run', 'httpie': 'not run', 'tmux': 'not run'}
        assert result.status == 'cancelled'


class TestChosenMethod:
    def test_chosen_manager_is_planned_and_used(self, modules, host):
        host.tool('pacman')
        host.tool('flatpak')
        api = load_inventory(modules, {'firefox': {'managers': {'pacman': None, 'flatpak': None}}})

        assert api.plan_install('firefox').entry('firefox').method == 'pacman'
        plan = api.plan_install('firefox', method='flatpak')

        assert plan.entry('firefox').method == 'flatpak'
        result = api.install(plan=plan, yes=True)
        assert result.get('firefox').method == 'flatpak'

    def test_unusable_method_fails(self, modules, host):
        host.tool('pacman')
        api = load_inventory(modules, {'firefox': {'managers': {'pacman': None, 'flatpak': None}}})

        plan = api.plan_install('firefox', method='flatpak')

        assert plan.entries == []
        assert "'flatpak' is not usable on this host" in plan.result('firefox').reason

    def test_undefined_method_fails(self, modules, host):
        host.tool('pacman')
        api = load_inventory(modules, {'firefox': {'managers': {'pacman': None}}})

        plan = api.plan_install('firefox', method='snap')

        assert "'snap' is not a method of 'firefox'" in plan.result('firefox').reason
