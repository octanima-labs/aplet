import io
import pytest
from pathlib import Path
import importlib
import subprocess
import sys


def python(code):
    """Return the arguments that run Python ``code``: a command every host can run, unlike bash or PowerShell."""
    return [sys.executable, '-c', code]


class TestUtils:
    def test_configure_logging_uses_requested_level(self, modules, monkeypatch, tmp_path):
        calls = []
        monkeypatch.setattr(modules.utils, 'log_dir', lambda: tmp_path / 'state')
        monkeypatch.setattr(modules.utils.tuning, 'basicConfig', lambda **kwargs: calls.append(kwargs))

        modules.utils.configure_logging(level='DEBUG')

        assert calls == [
            {
                'filename': str(tmp_path / 'state' / 'aplet.log'),
                'console': True,
                'level': 'DEBUG',
                'max_bytes': '10 MB',
                'backup_count': 3,
                'stream': None,
            }
        ]
        assert (tmp_path / 'state').exists()

    def test_configure_logging_forwards_console_stream(self, modules, monkeypatch, tmp_path):
        calls = []
        monkeypatch.setattr(modules.utils, 'log_dir', lambda: tmp_path / 'state')
        monkeypatch.setattr(modules.utils.tuning, 'basicConfig', lambda **kwargs: calls.append(kwargs))

        modules.utils.configure_logging(level='INFO', stream=sys.stderr)

        assert calls[0]['stream'] is sys.stderr

    def test_conf_loads_default_preference_list(self, modules):
        assert modules.utils.Config.data['PREFERENCE'] == modules.utils.Config.DEFAULT_PREFERENCE

    def test_utils_does_not_import_file_helper_at_module_load(self, modules):
        # Tests import every Aplet module up front, so only a fresh interpreter can tell.
        code = 'import sys, aplet.utils; print("aplet.file_helper" in sys.modules)'
        out = subprocess.run(python(code), capture_output=True, text=True, cwd=modules.repo_root)

        assert out.stdout.strip() == 'False'

    def test_inventory_icon_resolver_loads_icons_from_icons_file(self, modules, monkeypatch, tmp_path):
        icons_file = tmp_path / 'icons.yml'
        icons_file.write_text(
            'x:\n'
            '  icon: "X"\n'
            '  targets: [demo-app]\n'
            'y:\n'
            '  icon: "Y"\n'
            '  targets: [browser]\n'
        )
        monkeypatch.setattr(modules.utils.Icons, 'FILE', icons_file)

        resolver = modules.utils.IconResolver(overrides={})
        app = type('App', (), {'name': 'demo-app', 'candidate': '', 'category': [], 'tags': []})()
        other = type('App', (), {'name': 'other', 'candidate': '', 'category': ['browser tools'], 'tags': []})()

        assert resolver.app_icon(app) == 'X'
        assert resolver.app_icon(other) == 'Y'

    def test_inventory_icon_resolver_overrides_file_backed_icons(self, modules, monkeypatch, tmp_path):
        icons_file = tmp_path / 'icons.yml'
        icons_file.write_text(
            'f:\n'
            '  icon: "F"\n'
            '  targets: [firefox]\n'
            'b:\n'
            '  icon: "B"\n'
            '  targets: [browser]\n'
        )
        monkeypatch.setattr(modules.utils.Icons, 'FILE', icons_file)

        resolver = modules.utils.IconResolver(
            overrides={
                'apps': {'firefox': 'X'},
                'keywords': {'browser': 'Y'},
            }
        )
        app = type('App', (), {'name': 'firefox', 'candidate': '', 'category': ['browser'], 'tags': []})()
        other = type('App', (), {'name': 'other', 'candidate': '', 'category': ['browser tools'], 'tags': []})()

        assert resolver.app_icon(app) == 'X'
        assert resolver.app_icon(other) == 'Y'

    def test_inventory_icon_resolver_blank_exact_override_disables_icon(self, modules, monkeypatch, tmp_path):
        icons_file = tmp_path / 'icons.yml'
        icons_file.write_text(
            'f:\n'
            '  icon: "F"\n'
            '  targets: [firefox]\n'
            'b:\n'
            '  icon: "B"\n'
            '  targets: [browser]\n'
        )
        monkeypatch.setattr(modules.utils.Icons, 'FILE', icons_file)

        resolver = modules.utils.IconResolver(overrides={'apps': {'firefox': ''}})
        app = type('App', (), {'name': 'firefox', 'candidate': '', 'category': ['browser'], 'tags': []})()

        assert resolver.app_icon(app) is None

    def test_installer_platform_tokens_normalize_aliases(self, modules):
        assert modules.utils.Platform.installer_tokens('windows_archlinux') == ['win', 'arch']

    def test_installer_platform_tokens_allow_linux_with_cross_family_tokens(self, modules):
        assert modules.utils.Platform.installer_tokens('linux_macos') == ['linux', 'macos']
        assert modules.utils.Platform.installer_tokens('win_linux') == ['win', 'linux']

    def test_installer_platform_tokens_reject_linux_mixed_with_distro(self, modules):
        try:
            modules.utils.Platform.installer_tokens('linux_ubuntu')
        except ValueError as exc:
            assert str(exc) == "[-] Installer 'linux_ubuntu' cannot mix 'linux' with Linux distro-specific tokens"
        else:
            raise AssertionError('Expected invalid installer token mix to fail')

    def test_get_host_install_tokens_uses_linux_id_and_id_like(self, modules, monkeypatch, fake_platform):
        fake_platform('Linux')
        monkeypatch.setattr(
            modules.utils.platform,
            'freedesktop_os_release',
            lambda: {'ID': 'ubuntu', 'ID_LIKE': 'debian'},
        )

        assert modules.utils.Platform.host_install_tokens() == {'linux', 'ubuntu', 'debian'}

    def test_get_host_install_tokens_ignores_unknown_linux_id_and_uses_id_like(self, modules, monkeypatch, fake_platform):
        fake_platform('Linux')
        monkeypatch.setattr(
            modules.utils.platform,
            'freedesktop_os_release',
            lambda: {'ID': 'endeavouros', 'ID_LIKE': 'arch'},
        )

        assert modules.utils.Platform.host_install_tokens() == {'linux', 'arch'}

    def test_get_host_install_tokens_without_os_release_keeps_linux(self, modules, monkeypatch, fake_platform):
        def missing():
            raise OSError('no os-release')

        fake_platform('Linux')
        monkeypatch.setattr(modules.utils.platform, 'freedesktop_os_release', missing)

        assert modules.utils.Platform.os_release() == {}
        assert modules.utils.Platform.host_install_tokens() == {'linux'}

    def test_locate_package_managers_maps_every_manager_to_its_path(self, modules, monkeypatch):
        found = {'pacman': '/usr/bin/pacman', 'gitnest': '/usr/bin/gitnest'}
        monkeypatch.setattr(modules.utils.shutil, 'which', lambda name: found.get(name))

        located = modules.utils.Platform.locate_package_managers()

        assert set(located) == {*modules.utils.Platform.PACKAGE_MANAGERS, 'gitnest'}
        assert located['pacman'] == '/usr/bin/pacman'
        assert located['gitnest'] == '/usr/bin/gitnest'
        assert located['apt'] is None

    def test_patch_file_expands_path_and_creates_parent_dirs(self, modules):
        modules.utils.Files.patch_file('~/.config/demo/config.sh', 'demo-block', ['export DEMO=1'], app_name='demo')

        target = modules.home / '.config' / 'demo' / 'config.sh'
        assert target.read_text() == (
            '### APLET - demo:demo-block ###\n'
            'export DEMO=1\n'
            '### END - demo:demo-block ###\n'
        )

    @pytest.mark.parametrize('system, encoding', [('Windows', 'oem'), ('Linux', None)])
    def test_shell_output_encoding_follows_the_platform(self, modules, fake_platform, system, encoding):
        fake_platform(system)

        assert modules.utils.Shell.console_encoding() == encoding

    def test_commands_return_both_streams_and_detach_stdin(self, modules):
        result = modules.utils.Shell.run_args(python('''
import sys
print('out')
print('err', file=sys.stderr)
sys.stdout.write(sys.stdin.read())
print('after')
'''))

        assert result.stdout == 'out\nafter\n'
        assert result.stderr == 'err\n'

    def test_commands_receive_input_through_a_pipe(self, modules):
        result = modules.utils.Shell.run_args(python('import sys; sys.stdout.write(sys.stdin.read())'), input='payload')

        assert result.stdout == 'payload'

    @staticmethod
    def shell_path(monkeypatch, tmp_path, *, bash: bool) -> None:
        """Make ``PATH`` a directory that holds a ``bash`` stub only when ``bash`` is true."""
        directory = tmp_path.joinpath('bin')
        directory.mkdir()
        if bash:
            stub = directory.joinpath('bash.exe' if sys.platform == 'win32' else 'bash')
            stub.write_text('')
            stub.chmod(0o755)
        monkeypatch.setenv('PATH', str(directory))

    @staticmethod
    def recorded_shell_run(modules, monkeypatch, cmd='echo hi', **kwargs):
        calls = []
        monkeypatch.setattr(modules.utils.Shell, 'execute', lambda args, **kw: calls.append((args, kw)))
        modules.utils.Shell.run(cmd, **kwargs)
        return calls[0]

    @pytest.mark.parametrize('bash, executable', [(True, 'bash'), (False, '/bin/sh')])
    def test_shell_run_uses_bash_or_sh_on_posix(self, modules, monkeypatch, tmp_path, fake_platform, bash, executable):
        fake_platform('Linux')
        self.shell_path(monkeypatch, tmp_path, bash=bash)

        popen_args, kwargs = self.recorded_shell_run(modules, monkeypatch)

        assert popen_args == 'echo hi'
        assert kwargs['display'] == 'echo hi'
        assert (kwargs['shell'], kwargs['executable']) == (True, executable)

    def test_shell_run_looks_for_bash_on_each_call(self, modules, monkeypatch, tmp_path, fake_platform):
        fake_platform('Linux')
        self.shell_path(monkeypatch, tmp_path, bash=False)
        first = self.recorded_shell_run(modules, monkeypatch)[1]['executable']
        stub = tmp_path.joinpath('bin', 'bash.exe' if sys.platform == 'win32' else 'bash')
        stub.write_text('')
        stub.chmod(0o755)

        second = self.recorded_shell_run(modules, monkeypatch)[1]['executable']

        assert (first, second) == ('/bin/sh', 'bash')

    @pytest.mark.parametrize('bash', [True, False])
    def test_shell_run_keeps_a_caller_executable(self, modules, monkeypatch, tmp_path, fake_platform, bash):
        fake_platform('Linux')
        self.shell_path(monkeypatch, tmp_path, bash=bash)

        _, kwargs = self.recorded_shell_run(modules, monkeypatch, executable='/usr/bin/zsh')

        assert kwargs['executable'] == '/usr/bin/zsh'

    @pytest.mark.parametrize('bash', [True, False])
    def test_shell_run_uses_powershell_on_windows(self, modules, monkeypatch, tmp_path, fake_platform, bash):
        fake_platform('Windows')
        self.shell_path(monkeypatch, tmp_path, bash=bash)

        popen_args, kwargs = self.recorded_shell_run(modules, monkeypatch)

        assert popen_args == ['powershell.exe', '-NoProfile', '-Command', 'echo hi']
        assert kwargs['display'] == 'echo hi'
        assert 'shell' not in kwargs and 'executable' not in kwargs

    def test_commands_see_the_user_environment_without_the_launcher_marker(self, modules, monkeypatch, tmp_path):
        executable = tmp_path.joinpath('aplet')
        executable.write_text('')
        monkeypatch.setenv('PYAPP', str(executable))
        monkeypatch.setenv('PYAPP_COMMAND_NAME', 'self')
        monkeypatch.setenv('HTTPS_PROXY', 'http://proxy.example:3128')
        probe = (
            'import os; '
            "print(os.environ.get('PYAPP', '-'), os.environ.get('PYAPP_COMMAND_NAME', '-'), os.environ['HTTPS_PROXY'])"
        )

        modules.utils.detach_launcher_environment()
        result = modules.utils.Shell.run_args([sys.executable, '-c', probe])

        assert result.stdout.split() == ['-', '-', 'http://proxy.example:3128']
        assert modules.utils.standalone_executable() == executable

    @pytest.mark.parametrize('value', [None, '', '1', 'missing-file'])
    def test_python_package_installation_has_no_standalone_executable(self, modules, monkeypatch, value):
        if value is None:
            monkeypatch.delenv('PYAPP', raising=False)
        else:
            monkeypatch.setenv('PYAPP', value)

        modules.utils.detach_launcher_environment()

        assert modules.utils.standalone_executable() is None

    @pytest.mark.parametrize('system, quoted', [
        ('Linux', "'it'\"'\"'s here'"),
        ('Windows', "'it''s here'"),
    ])
    def test_shell_quote_follows_the_platform_shell(self, modules, fake_platform, system, quoted):
        fake_platform(system)

        assert modules.utils.Shell.quote("it's here") == quoted

    def test_command_error_names_command_status_and_last_line(self, modules):
        command = python("import sys; print('starting'); print('BUILD FAILED', file=sys.stderr); sys.exit(3)")

        with pytest.raises(modules.utils.CommandError) as exc:
            modules.utils.Shell.run_args(command, display='make build')

        assert str(exc.value) == '$ make build exited with status 3: BUILD FAILED'
        assert exc.value.returncode == 3

    def test_command_error_without_output(self, modules):
        with pytest.raises(modules.utils.CommandError) as exc:
            modules.utils.Shell.run('exit 2')

        assert str(exc.value) == '$ exit 2 exited with status 2'

    def test_shell_run_reports_lines_and_keeps_only_the_final_state_of_redrawn_lines(self, modules):
        session = importlib.import_module('aplet.session')
        events = []

        class Recorder(session.Sink):
            def handle(self, event):
                events.append(event)

        with session.Run('install', [Recorder()]):
            modules.utils.Shell.run_args(python(r"import sys; sys.stdout.write('0%\r50%\r100%\ndone\n')"))
            with session.read_only():
                modules.utils.Shell.run_args(python('pass'))

        kinds = [type(event).__name__ for event in events]
        assert kinds == ['CommandStarted', 'OutputLine', 'OutputLine', 'CommandFinished', 'CommandStarted', 'CommandFinished']
        assert [event.text for event in events if isinstance(event, session.OutputLine)] == ['100%', 'done']
        assert events[0].kind == session.EXEC and events[4].kind == session.READ
        assert events[3].returncode == 0

    class FakePopen:
        """Popen stand-in whose wait() is interrupted by the user."""

        pid = 1234
        returncode = None

        def __init__(self, events, *args, **kwargs):
            self.events = events
            self.args = args[0] if args else None
            self.stdout = io.BytesIO(b'')
            self.stderr = io.BytesIO(b'')
            self.stdin = None
            events.append(('popen', args, kwargs))

        def wait(self, timeout=None):
            self.events.append(('wait', timeout))
            if timeout is None:
                raise KeyboardInterrupt()
            self.returncode = -15
            return self.returncode

        def poll(self):
            return self.returncode

        def terminate(self):
            self.events.append(('terminate',))

        def kill(self):
            self.events.append(('kill',))

    def test_shell_run_terminates_child_on_keyboard_interrupt_by_default(self, modules, monkeypatch, fake_platform):
        fake_platform('Linux')
        events = []
        monkeypatch.setattr(modules.utils.subprocess, 'Popen', lambda *a, **k: self.FakePopen(events, *a, **k))
        monkeypatch.setattr(modules.utils.os, 'killpg', lambda pid, sig: events.append(('killpg', pid, sig)))

        with pytest.raises(KeyboardInterrupt):
            modules.utils.Shell.run('sleep 10')

        assert events[0][0] == 'popen'
        assert 'start_new_session' not in events[0][2]
        assert events[0][2]['stdin'] is modules.utils.subprocess.DEVNULL
        assert ('terminate',) in events
        assert ('killpg', 1234, modules.utils.signal.SIGTERM) not in events
        assert ('wait', 5) in events
        assert ('kill',) not in events

    def test_shell_run_terminates_process_group_when_new_session_requested(self, modules, monkeypatch, fake_platform):
        fake_platform('Linux')
        events = []
        monkeypatch.setattr(modules.utils.subprocess, 'Popen', lambda *a, **k: self.FakePopen(events, *a, **k))
        monkeypatch.setattr(modules.utils.os, 'killpg', lambda pid, sig: events.append(('killpg', pid, sig)))

        with pytest.raises(KeyboardInterrupt):
            modules.utils.Shell.run('sleep 10', start_new_session=True)

        assert events[0][2]['start_new_session'] is True
        assert ('killpg', 1234, modules.utils.signal.SIGTERM) in events
        assert ('terminate',) not in events
        assert ('wait', 5) in events
        assert ('kill',) not in events

    def test_new_session_on_windows_terminates_the_command_itself(self, modules, monkeypatch, fake_platform):
        fake_platform('Windows')
        # The 'oem' codec Windows output uses exists on Windows only.
        monkeypatch.setattr(modules.utils.Shell, 'console_encoding', staticmethod(lambda: 'utf-8'))
        events = []
        monkeypatch.setattr(modules.utils.subprocess, 'Popen', lambda *a, **k: self.FakePopen(events, *a, **k))

        with pytest.raises(KeyboardInterrupt):
            modules.utils.Shell.run('Start-Sleep 10', start_new_session=True)

        assert ('terminate',) in events
        assert ('wait', 5) in events

    def test_patch_file_replaces_existing_block_without_duplicates(self, modules, tmp_path):
        target = tmp_path / 'config.sh'
        target.write_text(
            'export KEEP=1\n'
            '### APPLET - demo:demo-block ###\n'
            'export DEMO=0\n'
            '### END - demo:demo-block ###\n'
        )

        modules.utils.Files.patch_file(target, 'demo-block', ['export DEMO=1'], app_name='demo')
        first_pass = target.read_text()
        modules.utils.Files.patch_file(target, 'demo-block', ['export DEMO=1'], app_name='demo')

        assert first_pass == (
            'export KEEP=1\n'
            '### APLET - demo:demo-block ###\n'
            'export DEMO=1\n'
            '### END - demo:demo-block ###\n'
        )
        assert target.read_text() == first_pass

    def test_patch_file_keeps_raw_shell_substitution_literal(self, modules, tmp_path):
        target = tmp_path / 'config.sh'

        modules.utils.Files.patch_file(target, 'demo-block', ['eval "$(pyenv init - bash)"'], app_name='demo')

        assert target.read_text() == (
            '### APLET - demo:demo-block ###\n'
            'eval "$(pyenv init - bash)"\n'
            '### END - demo:demo-block ###\n'
        )

    def test_patch_file_expands_explicit_cmd_placeholders(self, modules, monkeypatch, tmp_path):
        target = tmp_path / 'config.sh'
        commands = []
        monkeypatch.setattr(
            modules.utils.Shell,
            'run',
            lambda command, **kwargs: commands.append(command) or type('Result', (), {'stdout': 'amd64\n'})(),
        )

        modules.utils.Files.patch_file(
            target,
            'demo-block',
            ['Architectures: {{cmd:dpkg --print-architecture}}'],
            app_name='demo',
        )

        assert commands == ['dpkg --print-architecture']
        assert 'Architectures: amd64\n' in target.read_text()

    def test_patch_file_supports_multiple_placeholders_per_line(self, modules, monkeypatch, tmp_path):
        target = tmp_path / 'config.sh'
        outputs = {
            'whoami': 'alice\n',
            'uname -m': 'x86_64\n',
        }
        monkeypatch.setattr(
            modules.utils.Shell,
            'run',
            lambda command, **kwargs: type('Result', (), {'stdout': outputs[command]})(),
        )

        modules.utils.Files.patch_file(
            target,
            'demo-block',
            ['User={{cmd:whoami}} Arch={{cmd:uname -m}}'],
            app_name='demo',
        )

        assert 'User=alice Arch=x86_64\n' in target.read_text()

    def test_patch_file_rejects_malformed_placeholders(self, modules, tmp_path):
        target = tmp_path / 'config.sh'

        try:
            modules.utils.Files.patch_file(target, 'demo-block', ['Arch={{cmd:uname -m}'], app_name='demo')
        except ValueError as exc:
            assert 'Malformed patch placeholder' in str(exc)
        else:
            raise AssertionError('Expected malformed placeholder to fail')

    def test_patch_file_rejects_multiline_placeholder_output(self, modules, monkeypatch, tmp_path):
        target = tmp_path / 'config.sh'
        monkeypatch.setattr(
            modules.utils.Shell,
            'run',
            lambda command, **kwargs: type('Result', (), {'stdout': 'one\ntwo\n'})(),
        )

        try:
            modules.utils.Files.patch_file(target, 'demo-block', ['Arch={{cmd:uname -m}}'], app_name='demo')
        except ValueError as exc:
            assert 'returned multiple lines' in str(exc)
        else:
            raise AssertionError('Expected multiline placeholder output to fail')

    def test_patch_file_propagates_placeholder_command_failures(self, modules, monkeypatch, tmp_path):
        target = tmp_path / 'config.sh'
        monkeypatch.setattr(
            modules.utils.Shell,
            'run',
            lambda command, **kwargs: (_ for _ in ()).throw(RuntimeError('command failed')),
        )

        try:
            modules.utils.Files.patch_file(target, 'demo-block', ['Arch={{cmd:uname -m}}'], app_name='demo')
        except RuntimeError as exc:
            assert str(exc) == 'command failed'
        else:
            raise AssertionError('Expected placeholder command failure to propagate')

    def test_patch_file_expands_placeholders_before_helper_dispatch(self, modules, monkeypatch, tmp_path):
        target = tmp_path / 'config.sh'
        helper_calls = []
        monkeypatch.setattr(modules.utils.Files, '_can_patch_directly', lambda path: False)
        monkeypatch.setattr(
            modules.utils.Shell,
            'run',
            lambda command, **kwargs: type('Result', (), {'stdout': 'amd64\n'})(),
        )
        monkeypatch.setattr(modules.utils.Files, '_run_privileged_helper', lambda payload: helper_calls.append(payload))

        modules.utils.Files.patch_file(
            target,
            'demo-block',
            ['Architectures: {{cmd:dpkg --print-architecture}}'],
            app_name='demo',
        )

        assert helper_calls == [
            {
                'action': 'patch_file',
                'path': str(target),
                'app_name': 'demo',
                'block_id': 'demo-block',
                'lines': ['Architectures: amd64'],
            }
        ]

    def test_patch_file_falls_back_to_helper_on_permission_error(self, modules, monkeypatch, tmp_path):
        target = tmp_path / 'config.sh'
        helper_calls = []
        monkeypatch.setattr(modules.utils.Files, '_run_privileged_helper', lambda payload: helper_calls.append(payload))
        file_helper = importlib.import_module('aplet.file_helper')
        monkeypatch.setattr(
            file_helper,
            'patch_file_impl',
            lambda *args, **kwargs: (_ for _ in ()).throw(PermissionError('denied')),
        )

        modules.utils.Files.patch_file(target, 'demo-block', ['export DEMO=1'], app_name='demo')

        assert helper_calls == [
            {
                'action': 'patch_file',
                'path': str(target),
                'app_name': 'demo',
                'block_id': 'demo-block',
                'lines': ['export DEMO=1'],
            }
        ]


def _app(name, category=(), tags=()):
    return type('App', (), {'name': name, 'candidate': '', 'category': list(category), 'tags': list(tags)})()


class TestPrivilegedHelper:
    @pytest.mark.parametrize('installed, euid, expected', [
        (('sudo',), 1000, ['sudo']),
        (('doas',), 1000, ['doas']),
        (('sudo', 'doas'), 0, []),
    ])
    def test_helper_runs_through_the_elevation_tool(
        self, modules, monkeypatch, fake_platform, elevation_tools, installed, euid, expected
    ):
        calls = []
        monkeypatch.setattr(modules.utils.Shell, 'run_args', lambda args, **kwargs: calls.append((args, kwargs)))
        fake_platform('Linux', euid=euid)
        elevation_tools(*installed)

        modules.utils.Files._run_privileged_helper({'action': 'remove_path', 'path': '/etc/demo'})

        args, kwargs = calls[0]
        assert args == [*expected, sys.executable, '-m', 'aplet.file_helper']
        assert '"action": "remove_path"' in kwargs['input']

    def test_windows_refuses(self, modules, fake_platform):
        fake_platform('Windows')

        with pytest.raises(PermissionError, match='elevated PowerShell'):
            modules.utils.Files._run_privileged_helper({'action': 'remove_path', 'path': 'C:/x'})


class TestBundledIcons:
    @pytest.fixture
    def groups(self, modules):
        import yaml
        return yaml.safe_load(modules.utils.Icons.FILE.read_text(encoding='utf-8'))

    def test_each_icon_has_one_group(self, groups):
        icons = [group['icon'] for group in groups.values()]
        assert sorted(icons) == sorted(set(icons))

    def test_each_word_has_one_group(self, modules, groups):
        words = [word for group in groups.values() for word in group['targets']]
        assert len(words) == len(set(words)) == len(modules.utils.Icons.words())

    def test_no_word_is_the_plural_of_another(self, modules, groups):
        words = {word for group in groups.values() for word in group['targets']}
        forms = modules.utils.IconResolver._word_forms
        assert [word for word in words if any(form in words for form in forms(word)[1:])] == []


class TestIconLoader:
    @pytest.fixture
    def load(self, modules, monkeypatch, tmp_path):
        def load(text):
            icons_file = tmp_path.joinpath('icons.yml')
            icons_file.write_text(text, encoding='utf-8')
            monkeypatch.setattr(modules.utils.Icons, 'FILE', icons_file)
            return modules.utils.Icons.words()
        return load

    def test_words_are_normalized(self, load):
        assert load('a:\n  icon: " X "\n  targets: [" Foo "]\n') == {'foo': 'X'}

    @pytest.mark.parametrize('text', [
        'a: "X"\n',
        'a:\n  targets: [foo]\n',
        'a:\n  icon: "X"\n  targets: foo\n',
        'a:\n  icon: "X"\n  targets: [1]\n',
    ])
    def test_bad_group_shape_is_rejected(self, load, text):
        with pytest.raises(TypeError, match="Icon group 'a'"):
            load(text)

    def test_word_in_two_groups_is_rejected(self, load):
        with pytest.raises(ValueError, match="'foo' is listed in groups 'a' and 'b'"):
            load('a:\n  icon: "X"\n  targets: [foo]\nb:\n  icon: "Y"\n  targets: [Foo]\n')


class TestIconResolution:
    @pytest.fixture
    def resolver(self, modules):
        return lambda **overrides: modules.utils.IconResolver(overrides=overrides)

    def test_config_keyword_beats_bundled_app_name(self, resolver):
        assert resolver(keywords={'firefox': 'X'}).app_icon(_app('firefox')) == 'X'

    def test_name_beats_category(self, resolver):
        assert resolver(keywords={'browser': 'X'}).app_icon(_app('firefox', category=['Internet', 'Browser'])) == '🦊'

    def test_bundled_app_name_matches_inside_another_name(self, resolver):
        assert resolver().app_icon(_app('obs-studio')) == '🎥'

    @pytest.mark.parametrize(('tag', 'icon'), [('passwords', '🔑'), ('utilities', '🔧'), ('tools', '🔧'), ('redis', '🟥'), ('js', '🟨')])
    def test_plurals_match_and_words_ending_in_s_keep_their_icon(self, resolver, tag, icon):
        assert resolver().app_icon(_app('zzz', tags=[tag])) == icon

    def test_plural_category(self, resolver):
        assert resolver().app_icon(_app('zzz', category=['Utilities'])) == '🔧'

    def test_config_keyword_matches_plurals(self, resolver):
        assert resolver(keywords={'game': 'X'}).app_icon(_app('zzz', tags=['games'])) == 'X'

    def test_exact_sections_ignore_plurals(self, resolver):
        icons = resolver(apps={'zzz': 'X'}, tags={'foo': 'Y'})
        assert icons.app_icon(_app('zzzs')) == '📦'
        assert icons.app_icon(_app('yyy', tags=['foos'])) == '📦'
        assert icons.app_icon(_app('yyy', tags=['foo'])) == 'Y'

    def test_most_specific_category_segment_wins(self, resolver):
        assert resolver().app_icon(_app('zzz', category=['development', 'python', 'runtimes'])) == '🐍'
        assert resolver(categories={'runtimes': 'R'}).app_icon(_app('zzz', category=['development', 'python', 'runtimes'])) == 'R'

    def test_category_override_beats_its_keyword_and_the_parent(self, resolver):
        icons = resolver(categories={'browsers': 'B', 'internet': 'I'})
        assert icons.app_icon(_app('zzz', category=['internet', 'browsers'])) == 'B'
        assert icons.app_icon(_app('zzz', category=['internet', 'qqq'])) == 'I'

    def test_category_beats_tags_and_the_app_beats_both(self, resolver):
        assert resolver().app_icon(_app('zzz', category=['Utilities'], tags=['games'])) == '🔧'
        assert resolver().app_icon(_app('zzz', category=['qqq'], tags=['games'])) == '🎮'
        assert resolver(apps={'zzz': 'A'}).app_icon(_app('zzz', category=['Utilities'], tags=['games'])) == 'A'

    def test_blank_category_override_ends_the_lookup(self, resolver):
        icons = resolver(categories={'python': ''})
        assert icons.app_icon(_app('zzz', category=['development', 'python'], tags=['games'])) is None

    def test_default_icon(self, resolver):
        assert resolver().app_icon(_app('zzz')) == '📦'
        assert resolver(defaults={'app': 'D'}).app_icon(_app('zzz')) == 'D'
