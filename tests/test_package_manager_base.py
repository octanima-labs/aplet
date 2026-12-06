import subprocess

from tests.conftest import completed


class TestPackageManagerBase:
    def test_select_installed_manager_prefers_configured_manager(self, modules):
        selected = modules.managers._select_installed_manager(['choco', 'scoop'], 'scoop')

        assert selected == 'scoop'

    def test_select_installed_manager_falls_back_when_default_missing(self, modules, caplog):
        selected = modules.managers._select_installed_manager(['choco', 'scoop'], 'winget')

        assert selected == 'choco'
        assert "using 'choco'" in caplog.text

    def test_select_installed_manager_prefers_os_manager_before_flatpak_snap_and_npm(self, modules):
        selected = modules.managers._select_installed_manager(['apt', 'flatpak', 'snap', 'npm'])

        assert selected == 'apt'

    def test_select_installed_manager_prefers_pacman_before_yay(self, modules):
        selected = modules.managers._select_installed_manager(['pacman', 'yay'])

        assert selected == 'pacman'

    def test_prepare_calls_gpg_repo_and_update_when_present(self, modules):
        calls = []

        class Dummy(modules.managers._PackageManager):
            @staticmethod
            def add_gpg(url):
                calls.append(('gpg', url))

            @staticmethod
            def add_repo(repo):
                calls.append(('repo', repo))

            @staticmethod
            def update():
                calls.append(('update', None))

        Dummy.prepare({'gpg': 'https://example.com/key', 'repo': 'demo-repo'})

        assert calls == [
            ('gpg', 'https://example.com/key'),
            ('repo', 'demo-repo'),
            ('update', None),
        ]

    def test_cleanup_uses_derived_repo_target(self, modules):
        calls = []

        class Dummy(modules.managers._PackageManager):
            @classmethod
            def _derive_repo_target(cls, target_mgr):
                return target_mgr.get('repo_name')

            @staticmethod
            def remove_repo(target):
                calls.append(target)

        Dummy.cleanup({'repo_name': 'demo-repo'}, remove_repo=True)

        assert calls == ['demo-repo']

    def test_run_cmd_prefixes_sudo_for_privileged_managers(self, modules, monkeypatch):
        commands = []
        monkeypatch.setattr(modules.managers.ut.Shell, 'run', lambda cmd: commands.append(cmd))
        monkeypatch.setattr(modules.managers.os, 'geteuid', lambda: 1000)

        modules.managers.Apt._run_cmd('apt-get update')
        modules.managers.Brew._run_cmd('brew update')

        assert commands == ['sudo apt-get update', 'brew update']

    def _available(self, modules, monkeypatch, manager, available=True):
        monkeypatch.setattr(manager, 'available_on_host', classmethod(lambda cls: available))

    def test_version_skips_unavailable_manager_without_running_commands(self, modules, monkeypatch):
        commands = []
        self._available(modules, monkeypatch, modules.managers.Apt, available=False)
        monkeypatch.setattr(modules.managers.ut.Shell, 'run', lambda cmd, **kwargs: commands.append(cmd))

        assert modules.managers.Apt.version() is None
        assert commands == []

    def test_version_runs_unelevated_with_timeout_and_closed_stdin(self, modules, monkeypatch):
        calls = []
        self._available(modules, monkeypatch, modules.managers.Apt)
        monkeypatch.setattr(modules.managers.os, 'geteuid', lambda: 1000)
        monkeypatch.setattr(
            modules.managers.ut.Shell,
            'run',
            lambda cmd, **kwargs: calls.append((cmd, kwargs)) or completed(stdout='apt 2.7.14 (amd64)\n'),
        )

        assert modules.managers.Apt.version() == '2.7.14'
        assert calls == [(
            'apt --version',
            {'check': False, 'timeout': 5, 'stdin': subprocess.DEVNULL},
        )]

    def test_version_uses_custom_command(self, modules, monkeypatch):
        commands = []

        class Dummy(modules.managers._PackageManager):
            NAME = 'dummy'
            VERSION_CMD = 'dummy -V'

        self._available(modules, monkeypatch, Dummy)
        monkeypatch.setattr(
            modules.managers.ut.Shell,
            'run',
            lambda cmd, **kwargs: commands.append(cmd) or completed(stdout='dummy 1.2\n'),
        )

        assert Dummy.version() == '1.2'
        assert commands == ['dummy -V']

    def test_version_reads_stderr(self, modules, monkeypatch):
        self._available(modules, monkeypatch, modules.managers.Apt)
        monkeypatch.setattr(
            modules.managers.ut.Shell, 'run', lambda cmd, **kwargs: completed(stderr='apt 2.7.14\n')
        )

        assert modules.managers.Apt.version() == '2.7.14'

    def test_version_is_none_on_non_zero_exit(self, modules, monkeypatch):
        self._available(modules, monkeypatch, modules.managers.Apt)
        monkeypatch.setattr(
            modules.managers.ut.Shell, 'run', lambda cmd, **kwargs: completed(stdout='apt 2.7.14', returncode=1)
        )

        assert modules.managers.Apt.version() is None

    def test_version_is_none_on_timeout(self, modules, monkeypatch):
        def timeout(cmd, **kwargs):
            raise subprocess.TimeoutExpired(cmd, kwargs['timeout'])

        self._available(modules, monkeypatch, modules.managers.Apt)
        monkeypatch.setattr(modules.managers.ut.Shell, 'run', timeout)

        assert modules.managers.Apt.version() is None

    def test_version_is_none_without_match(self, modules, monkeypatch):
        self._available(modules, monkeypatch, modules.managers.Apt)
        monkeypatch.setattr(
            modules.managers.ut.Shell, 'run', lambda cmd, **kwargs: completed(stdout='no digits here\n')
        )

        assert modules.managers.Apt.version() is None

    def test_parse_version_override_wins(self, modules):
        class Dummy(modules.managers._PackageManager):
            NAME = 'dummy'

            @classmethod
            def parse_version(cls, output):
                return output.split()[-1]

        assert Dummy.parse_version('build abc1234') == 'abc1234'

    def test_default_pattern_skips_digits_embedded_in_words(self, modules):
        assert modules.managers._PackageManager.parse_version('python3.13 tool v1.2.3') == '1.2.3'
