import importlib
import subprocess
import sys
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


class FakeSudo:
    def __init__(self, granted=True):
        self.granted = granted
        self.calls = []

    def __call__(self, args, **kwargs):
        self.calls.append(args)
        return SimpleNamespace(returncode=0 if self.granted or args != ['sudo', '-v'] else 1)


class TestDetection:
    def test_elevating_manager(self, modules, elevation):
        api = load(modules, {'tmux': {'managers': {'pacman': None}}})

        assert elevation.plan_needs_sudo(plan(modules, entry(modules, api, 'tmux', 'pacman')), api)

    def test_pipx_only_needs_nothing(self, modules, elevation):
        api = load(modules, {'httpie': {'managers': {'pipx': None}}})

        assert not elevation.plan_needs_sudo(plan(modules, entry(modules, api, 'httpie', 'pipx')), api)

    def test_script_that_mentions_sudo(self, modules, elevation):
        api = load(modules, {'snap': {'installers': {'linux': [{'cmd': ['sudo systemctl enable --now snapd.socket']}]}}})

        assert elevation.plan_needs_sudo(plan(modules, entry(modules, api, 'snap', 'linux')), api)

    def test_word_inside_another_word_does_not_count(self, modules, elevation):
        api = load(modules, {'tool': {'installers': {'linux': [{'cmd': ['echo pseudo-sudoku']}]}}})

        assert not elevation.plan_needs_sudo(plan(modules, entry(modules, api, 'tool', 'linux')), api)

    def test_post_install_counts(self, modules, elevation):
        api = load(modules, {'tool': {
            'managers': {'pipx': None},
            'post_install': {'linux': [{'cmd': ['sudo ln -s a b']}]},
        }})

        assert elevation.plan_needs_sudo(plan(modules, entry(modules, api, 'tool', 'pipx')), api)

    def test_patch_file_the_user_cannot_write(self, modules, elevation, monkeypatch):
        api = load(modules, {'tool': {'installers': {'linux': [
            {'patch_file': {'path': '/etc/tool.conf', 'id': 'tool', 'content': 'x=1'}},
        ]}}})
        monkeypatch.setattr(modules.utils.Files, '_can_patch_directly', staticmethod(lambda path: False))

        assert elevation.plan_needs_sudo(plan(modules, entry(modules, api, 'tool', 'linux')), api)

    def test_uninstall_uses_the_recorded_method(self, modules, elevation):
        api = load(modules, {'tmux': {'managers': {'pacman': None, 'brew': None}}})
        api.state.record_install('tmux', source='user', method='brew')
        uninstall = modules.inventory.PlanEntry(app=api.get_app('tmux'))

        assert not elevation.plan_needs_sudo(plan(modules, uninstall), api)


class TestSudoSession:
    def test_granted_credential_is_kept_fresh_until_stop(self, elevation):
        fake = FakeSudo()
        sudo = elevation.SudoSession(interval=0.01, runner=fake)

        assert sudo.start() is True
        assert sudo.active
        for _ in range(200):
            if ['sudo', '-n', '-v'] in fake.calls:
                break
            import time
            time.sleep(0.01)
        sudo.stop()
        calls = len(fake.calls)

        assert fake.calls[0] == ['sudo', '-v']
        assert ['sudo', '-n', '-v'] in fake.calls
        assert not sudo.active
        import time
        time.sleep(0.05)
        assert len(fake.calls) == calls

    def test_refused_credential(self, elevation):
        sudo = elevation.SudoSession(runner=FakeSudo(granted=False))

        assert sudo.start() is False
        assert not sudo.active
        sudo.stop()


class TestApplies:
    @pytest.mark.skipif(sys.platform == 'win32', reason='POSIX only')
    def test_regular_user_with_sudo_and_a_terminal(self, elevation, monkeypatch):
        monkeypatch.setattr(elevation.os, 'geteuid', lambda: 1000)
        monkeypatch.setattr(elevation.shutil, 'which', lambda name: '/usr/bin/sudo')
        monkeypatch.setattr(elevation.sys.stdin, 'isatty', lambda: True, raising=False)

        assert elevation.applies()

    @pytest.mark.skipif(sys.platform == 'win32', reason='POSIX only')
    @pytest.mark.parametrize('uid, sudo, tty', [(0, True, True), (1000, False, True), (1000, True, False)])
    def test_skipped(self, elevation, monkeypatch, uid, sudo, tty):
        monkeypatch.setattr(elevation.os, 'geteuid', lambda: uid)
        monkeypatch.setattr(elevation.shutil, 'which', lambda name: '/usr/bin/sudo' if sudo else None)
        monkeypatch.setattr(elevation.sys.stdin, 'isatty', lambda: tty, raising=False)

        assert not elevation.applies()

    def test_windows(self, elevation, monkeypatch):
        monkeypatch.setattr(elevation.os, 'name', 'nt')

        assert not elevation.applies()


class TestPrepareHook:
    def test_refused_password_installs_nothing(self, modules, elevation, monkeypatch):
        api = load(modules, {'tmux': {'managers': {'pacman': None}}})
        monkeypatch.setattr(modules.managers.ut.Platform, 'detect_package_managers', lambda announce=True: ['pacman'])
        monkeypatch.setattr(modules.managers.Pacman, 'is_installed_target', classmethod(lambda cls, target, candidate: False))
        monkeypatch.setattr(modules.managers.Pacman, 'install_target', classmethod(lambda cls, *a, **k: pytest.fail('installed')))
        monkeypatch.setattr(elevation, 'applies', lambda: True)
        sudo = elevation.SudoSession(runner=FakeSudo(granted=False))

        result = api.install('tmux', yes=True, prepare=elevation.prepare_hook(api, sudo))

        assert result.status == 'failed'
        assert result.failure == 'administrator rights were not granted'
        assert str(result.get('tmux').outcome) == 'not run'

    def test_no_prompt_when_nothing_needs_sudo(self, modules, elevation, monkeypatch):
        api = load(modules, {'httpie': {'managers': {'pipx': None}}})
        monkeypatch.setattr(elevation, 'applies', lambda: True)
        fake = FakeSudo()
        prepare = elevation.prepare_hook(api, elevation.SudoSession(runner=fake))

        prepare(plan(modules, entry(modules, api, 'httpie', 'pipx')))

        assert fake.calls == []

    def test_nothing_asked_when_it_does_not_apply(self, modules, elevation, monkeypatch):
        api = load(modules, {'tmux': {'managers': {'pacman': None}}})
        monkeypatch.setattr(elevation, 'applies', lambda: False)
        fake = FakeSudo()

        elevation.prepare_hook(api, elevation.SudoSession(runner=fake))(plan(modules, entry(modules, api, 'tmux', 'pacman')))

        assert fake.calls == []
