import importlib
import subprocess
from types import SimpleNamespace

import pytest
import yaml


@pytest.fixture
def elevation(modules):
    return importlib.import_module('aplet.elevation')


def load(modules, apps):
    modules.inventory_path.write_text('### APLET INVENTORY ###\n' + yaml.safe_dump({'apps': apps}, sort_keys=False))
    return modules.inventory.AppInventory().load(modules.inventory_path)


def entry(modules, api, name, method, **kwargs):
    return modules.inventory.PlanEntry(
        app=api.get_app(name), method=method, request=modules.versions.VersionRequest('latest', 'default'), **kwargs
    )


def plan(modules, *entries):
    result = modules.inventory.InstallPlan()
    for item in entries:
        result.add(item)
    return result


class FakeProcess:
    """A process for :class:`FakePopen`: exits with ``status``, or never ends when ``status`` is ``'hang'``."""

    def __init__(self, status):
        self.status = status
        self.terminated = False
        self.killed = False

    def wait(self, timeout=None):
        if self.status == 'hang' and not self.terminated:
            raise subprocess.TimeoutExpired('doas', timeout)
        return -15 if self.terminated else self.status

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True


class FakePopen:
    """``subprocess.Popen`` stand-in: each call takes the next status of ``statuses`` (the last one repeats)."""

    def __init__(self, *statuses):
        self.statuses = list(statuses) or [0]
        self.calls = []
        self.processes = []

    def __call__(self, args, **kwargs):
        index = min(len(self.calls), len(self.statuses) - 1)
        self.calls.append((list(args), kwargs))
        process = FakeProcess(self.statuses[index])
        self.processes.append(process)
        return process

    @property
    def argv(self):
        return [args for args, _ in self.calls]


def wait_for(condition):
    import time

    for _ in range(500):
        if condition():
            return True
        time.sleep(0.01)
    return False


class TestDetection:
    def test_elevating_manager(self, modules, elevation):
        api = load(modules, {'tmux': {'managers': {'pacman': None}}})

        assert elevation.plan_needs_elevation(plan(modules, entry(modules, api, 'tmux', 'pacman')), api)

    def test_pipx_only_needs_nothing(self, modules, elevation):
        api = load(modules, {'httpie': {'managers': {'pipx': None}}})

        assert not elevation.plan_needs_elevation(plan(modules, entry(modules, api, 'httpie', 'pipx')), api)

    def test_script_that_mentions_sudo(self, modules, elevation):
        api = load(modules, {'snap': {'installers': {'linux': [{'cmd': ['sudo systemctl enable --now snapd.socket']}]}}})

        assert elevation.plan_needs_elevation(plan(modules, entry(modules, api, 'snap', 'linux')), api)

    def test_word_inside_another_word_does_not_count(self, modules, elevation):
        api = load(modules, {'tool': {'installers': {'linux': [{'cmd': ['echo pseudo-sudoku']}]}}})

        assert not elevation.plan_needs_elevation(plan(modules, entry(modules, api, 'tool', 'linux')), api)

    def test_post_install_counts(self, modules, elevation):
        api = load(modules, {'tool': {
            'managers': {'pipx': None},
            'post_install': {'linux': [{'cmd': ['sudo ln -s a b']}]},
        }})

        assert elevation.plan_needs_elevation(plan(modules, entry(modules, api, 'tool', 'pipx')), api)

    def test_patch_file_the_user_cannot_write(self, modules, elevation, monkeypatch):
        api = load(modules, {'tool': {'installers': {'linux': [
            {'patch_file': {'path': '/etc/tool.conf', 'id': 'tool', 'content': 'x=1'}},
        ]}}})
        monkeypatch.setattr(modules.utils.Files, '_can_patch_directly', staticmethod(lambda path: False))

        assert elevation.plan_needs_elevation(plan(modules, entry(modules, api, 'tool', 'linux')), api)

    def test_uninstall_uses_the_recorded_method(self, modules, elevation):
        api = load(modules, {'tmux': {'managers': {'pacman': None, 'brew': None}}})
        api.state.record_install('tmux', source='user', method='brew')
        uninstall = modules.inventory.PlanEntry(app=api.get_app('tmux'))

        assert not elevation.plan_needs_elevation(plan(modules, uninstall), api)


    def test_script_that_calls_doas(self, modules, elevation):
        api = load(modules, {'foo': {'installers': {'linux': [{'cmd': ['doas apk add foo']}]}}})

        assert elevation.plan_needs_elevation(plan(modules, entry(modules, api, 'foo', 'linux')), api)


class TestToolChoice:
    @pytest.mark.parametrize('installed, expected', [
        (('sudo',), 'sudo'),
        (('doas',), 'doas'),
        (('sudo', 'doas'), 'sudo'),
        ((), None),
    ])
    def test_auto(self, modules, elevation, elevation_tools, fake_platform, installed, expected):
        fake_platform('Linux')
        elevation_tools(*installed)

        assert elevation.tool() == expected

    def test_explicit_tool_wins_over_auto(self, modules, elevation, elevation_tools, fake_platform):
        fake_platform('Linux')
        elevation_tools('sudo', 'doas')
        modules.utils.Config.data['ELEVATION_TOOL'] = 'doas'

        assert elevation.tool() == 'doas'

    def test_missing_explicit_tool_falls_back_with_one_warning(
        self, modules, elevation, elevation_tools, fake_platform, caplog
    ):
        fake_platform('Linux')
        elevation_tools('sudo')
        modules.utils.Config.data['ELEVATION_TOOL'] = 'doas'

        assert elevation.tool() == 'sudo'
        elevation._resolved = None  # look again: the warning is still given once
        assert elevation.tool() == 'sudo'

        warnings = [record for record in caplog.records if 'ELEVATION_TOOL is doas' in record.getMessage()]
        assert len(warnings) == 1
        assert 'doas is not installed; Aplet uses sudo instead' in warnings[0].getMessage()
        assert warnings[0].levelname == 'WARNING'

    def test_missing_explicit_tool_without_any_tool(self, modules, elevation, elevation_tools, fake_platform):
        fake_platform('Linux')
        elevation_tools()
        modules.utils.Config.data['ELEVATION_TOOL'] = 'sudo'

        assert elevation.resolve() == (None, 'sudo')
        assert elevation.missing_message('sudo', None).endswith('no sudo or doas is available')

    def test_changed_setting_is_seen(self, modules, elevation, elevation_tools, fake_platform):
        fake_platform('Linux')
        elevation_tools('sudo', 'doas')

        assert elevation.tool() == 'sudo'
        modules.utils.Config.data['ELEVATION_TOOL'] = 'doas'
        assert elevation.tool() == 'doas'

    def test_forget_looks_again(self, modules, elevation, elevation_tools, fake_platform, monkeypatch):
        fake_platform('Linux')
        elevation_tools('sudo')
        assert elevation.tool() == 'sudo'
        monkeypatch.setattr(elevation, '_which', lambda name, path=None: '/usr/bin/doas' if name == 'doas' else None)

        assert elevation.tool() == 'sudo'
        elevation.forget()
        assert elevation.tool() == 'doas'

    def test_windows_has_no_tool(self, modules, elevation, elevation_tools, fake_platform):
        fake_platform('Windows')
        elevation_tools('sudo', 'doas')
        modules.utils.Config.data['ELEVATION_TOOL'] = 'doas'

        assert elevation.tool() is None
        assert elevation.prefix('choco install x') == 'choco install x'


class TestPrefix:
    def test_sudo(self, modules, elevation, fake_platform):
        fake_platform('Linux')

        assert elevation.prefix('pacman -S tmux') == 'sudo pacman -S tmux'
        assert elevation.prefix_args(['python', '-m', 'x']) == ['sudo', 'python', '-m', 'x']

    def test_doas(self, modules, elevation, elevation_tools, fake_platform):
        fake_platform('Linux')
        elevation_tools('doas')

        assert elevation.prefix('apk add tree') == 'doas apk add tree'
        assert elevation.prefix_args(['python', '-m', 'x']) == ['doas', 'python', '-m', 'x']

    def test_root_adds_nothing(self, modules, elevation, elevation_tools, fake_platform):
        fake_platform('Linux', euid=0)
        elevation_tools('doas')

        assert elevation.prefix('apk add tree') == 'apk add tree'
        assert elevation.prefix_args(['python']) == ['python']

    def test_no_tool_adds_nothing(self, modules, elevation, elevation_tools, fake_platform):
        fake_platform('Linux')
        elevation_tools()

        assert elevation.prefix('apk add tree') == 'apk add tree'


class TestElevationSession:
    def test_sudo_granted_is_kept_fresh_until_stop(self, elevation):
        fake = FakePopen(0)
        session = elevation.ElevationSession('sudo', interval=0.01, popen=fake)

        assert session.start() is True
        assert session.active
        assert session.reason is None
        assert wait_for(lambda: ['sudo', '-n', '-v'] in fake.argv)
        session.stop()
        calls = len(fake.calls)

        assert fake.argv[0] == ['sudo', '-v']
        assert not session.active
        import time
        time.sleep(0.05)
        assert len(fake.calls) == calls

    def test_sudo_refused(self, elevation):
        fake = FakePopen(1)
        session = elevation.ElevationSession('sudo', popen=fake)

        assert session.start() is False
        assert session.reason == elevation.NOT_GRANTED
        assert not session.active
        assert fake.argv == [['sudo', '-v']]
        session.stop()

    @pytest.mark.parametrize('rule', ['persist', 'nopass'])
    def test_doas_that_remembers(self, elevation, rule):
        # With persist the first call asks and the second does not; with nopass neither asks.
        fake = FakePopen(0)
        session = elevation.ElevationSession('doas', interval=0.01, popen=fake)

        assert session.start() is True
        assert wait_for(lambda: len(fake.calls) >= 3)
        session.stop()

        first, check, refresh = fake.calls[:3]
        assert first == (['doas', 'true'], {})
        assert check[0] == ['doas', 'true']
        assert check[1]['stdin'] == subprocess.DEVNULL
        assert refresh[0] == ['doas', 'true']
        assert refresh[1]['stdout'] == subprocess.DEVNULL

    def test_doas_without_persist_is_refused(self, elevation, capsys):
        fake = FakePopen(0, 'hang')
        session = elevation.ElevationSession('doas', popen=fake)

        assert session.start() is False

        assert session.reason == elevation.DOAS_NOT_REMEMBERED
        assert 'permit persist :wheel' in session.reason
        assert '/etc/doas.conf' in session.reason
        assert '/etc/doas.d/' in session.reason
        assert not session.active
        check = fake.processes[1]
        assert check.terminated and not check.killed
        assert capsys.readouterr().err == '\n'

    def test_doas_wrong_password(self, elevation):
        fake = FakePopen(1)
        session = elevation.ElevationSession('doas', popen=fake)

        assert session.start() is False
        assert session.reason == elevation.NOT_GRANTED
        assert fake.argv == [['doas', 'true']]

    def test_doas_refresh_that_hangs_is_stopped(self, elevation, caplog):
        fake = FakePopen(0, 0, 'hang')
        session = elevation.ElevationSession('doas', interval=0.01, popen=fake)

        assert session.start() is True
        assert wait_for(lambda: len(fake.calls) >= 4)
        session.stop()

        assert all(process.terminated for process in fake.processes[2:])
        assert 'took too long' in caplog.text

    def test_without_tool(self, elevation):
        fake = FakePopen(0)
        session = elevation.ElevationSession(None, popen=fake)

        assert session.start() is False
        assert session.reason == elevation.NOT_GRANTED
        assert fake.calls == []

    def test_missing_program(self, elevation):
        def popen(args, **kwargs):
            raise FileNotFoundError(args[0])

        session = elevation.ElevationSession('doas', popen=popen)

        assert session.start() is False
        assert session.reason == elevation.NOT_GRANTED


class TestApplies:
    @pytest.mark.parametrize('installed', [('sudo',), ('doas',)])
    def test_regular_user_with_a_tool_and_a_terminal(
        self, elevation, elevation_tools, monkeypatch, fake_platform, installed
    ):
        fake_platform('Linux', euid=1000)
        elevation_tools(*installed)
        monkeypatch.setattr(elevation.sys.stdin, 'isatty', lambda: True, raising=False)

        assert elevation.applies()

    @pytest.mark.parametrize('uid, installed, tty', [
        (0, ('sudo', 'doas'), True),
        (1000, (), True),
        (1000, ('doas',), False),
    ])
    def test_skipped(self, elevation, elevation_tools, monkeypatch, fake_platform, uid, installed, tty):
        fake_platform('Linux', euid=uid)
        elevation_tools(*installed)
        monkeypatch.setattr(elevation.sys.stdin, 'isatty', lambda: tty, raising=False)

        assert not elevation.applies()

    def test_windows(self, elevation, fake_platform):
        fake_platform('Windows')

        assert not elevation.applies()


class TestPrepareHook:
    def _refused_install(self, modules, elevation, monkeypatch, session):
        api = load(modules, {'tmux': {'managers': {'pacman': None}}})
        monkeypatch.setattr(modules.managers.ut.Platform, 'detect_package_managers', lambda announce=True: ['pacman'])
        monkeypatch.setattr(modules.managers.Pacman, 'is_installed_target', classmethod(lambda cls, target, candidate: False))
        monkeypatch.setattr(modules.managers.Pacman, 'install_target', classmethod(lambda cls, *a, **k: pytest.fail('installed')))
        monkeypatch.setattr(elevation, 'applies', lambda: True)
        return api.install('tmux', yes=True, prepare=elevation.prepare_hook(api, session))

    def test_refused_password_installs_nothing(self, modules, elevation, monkeypatch):
        result = self._refused_install(
            modules, elevation, monkeypatch, elevation.ElevationSession('sudo', popen=FakePopen(1))
        )

        assert result.status == 'failed'
        assert result.failure == 'administrator rights were not granted'
        assert str(result.get('tmux').outcome) == 'not run'

    def test_doas_without_persist_installs_nothing(self, modules, elevation, monkeypatch):
        result = self._refused_install(
            modules, elevation, monkeypatch, elevation.ElevationSession('doas', popen=FakePopen(0, 'hang'))
        )

        assert result.status == 'failed'
        assert result.failure == elevation.DOAS_NOT_REMEMBERED
        assert str(result.get('tmux').outcome) == 'not run'

    def test_no_prompt_when_nothing_needs_elevation(self, modules, elevation, monkeypatch):
        api = load(modules, {'httpie': {'managers': {'pipx': None}}})
        monkeypatch.setattr(elevation, 'applies', lambda: True)
        fake = FakePopen(0)
        prepare = elevation.prepare_hook(api, elevation.ElevationSession('sudo', popen=fake))

        prepare(plan(modules, entry(modules, api, 'httpie', 'pipx')))

        assert fake.calls == []

    def test_nothing_asked_when_it_does_not_apply(self, modules, elevation, monkeypatch):
        api = load(modules, {'tmux': {'managers': {'pacman': None}}})
        monkeypatch.setattr(elevation, 'applies', lambda: False)
        fake = FakePopen(0)

        elevation.prepare_hook(api, elevation.ElevationSession('sudo', popen=fake))(
            plan(modules, entry(modules, api, 'tmux', 'pacman'))
        )

        assert fake.calls == []
