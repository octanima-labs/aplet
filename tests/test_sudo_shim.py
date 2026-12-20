"""The ``sudo`` shim that runs scripts' ``sudo`` through ``doas``, or directly as root, during a run."""

import importlib
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from tests.conftest import posix_only


@pytest.fixture
def elevation(modules):
    return importlib.import_module('aplet.elevation')


def fake_program(directory: Path, name: str) -> Path:
    """Write a program ``name`` that prints its arguments, each followed by ``|``."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory.joinpath(name)
    path.write_text('#!/bin/sh\nprintf \'%s|\' "$@"\n', encoding='utf-8')
    path.chmod(0o755)
    return path


def run_sudo(modules, *args):
    return modules.utils.Shell.run_args(['sudo', *args], check=False)


@pytest.fixture
def doas_host(modules, elevation, elevation_tools, fake_platform, tmp_path):
    """A regular user whose host has only ``doas`` (a fake one that prints its arguments)."""
    fake_platform('Linux')
    doas = fake_program(tmp_path.joinpath('bin'), 'doas')
    elevation_tools(doas=str(doas))
    return doas


@pytest.fixture
def root_host(modules, elevation, elevation_tools, fake_platform, tmp_path, monkeypatch):
    """Aplet runs as root without ``sudo``; ``su`` is a fake that prints its arguments."""
    fake_platform('Linux', euid=0)
    elevation_tools()
    fake_program(tmp_path.joinpath('bin'), 'su')
    monkeypatch.setenv('PATH', os.pathsep.join([str(tmp_path.joinpath('bin')), os.environ.get('PATH', '')]))


@posix_only
class TestDoasMode:
    @pytest.mark.parametrize('args, expected', [
        (['apk', 'add', 'tree'], 'apk|add|tree|'),
        (['-u', 'bob', 'id', '-u'], '-u|bob|id|-u|'),
        (['-s'], '-s|'),
        (['-u', 'bob', '-s'], '-u|bob|-s|'),
        (['-s', 'echo', 'hi'], 'sh|-c|echo hi|'),
        (['-v'], 'true|'),
        (['-n', '-E', '-H', '-k', '--preserve-env', 'apk', 'add', 'x'], 'apk|add|x|'),
        (['--preserve-env=PATH', 'install', 'a', 'b'], 'install|a|b|'),
        (['-E', '--', 'ls', '-l'], 'ls|-l|'),
    ])
    def test_translation(self, modules, elevation, doas_host, args, expected):
        with elevation.sudo_shim() as directory:
            assert directory is not None
            result = run_sudo(modules, *args)

        assert result.returncode == 0, result.stderr
        assert result.stdout == expected

    def test_unsupported_option_fails_naming_it(self, modules, elevation, doas_host):
        with elevation.sudo_shim():
            result = run_sudo(modules, '-i', 'true')

        assert result.returncode == 1
        assert result.stdout == ''
        assert 'aplet: sudo option -i is not supported with doas' in result.stderr

    def test_no_command_fails(self, modules, elevation, doas_host):
        with elevation.sudo_shim():
            result = run_sudo(modules)

        assert result.returncode == 1
        assert 'sudo needs a command' in result.stderr

    def test_programs_started_by_a_script_see_it(self, modules, elevation, doas_host):
        with elevation.sudo_shim():
            result = modules.utils.Shell.run('echo "sudo -E install tool /usr/local/bin" | sh', check=False)

        assert result.stdout == 'install|tool|/usr/local/bin|'

    def test_wrappers_are_private(self, modules, elevation, doas_host):
        with elevation.sudo_shim() as directory:
            assert stat.S_IMODE(directory.stat().st_mode) == 0o700
            for name in ('sudo', 'doas'):
                script = directory.joinpath(name)
                assert stat.S_IMODE(script.stat().st_mode) == 0o700
                assert 'sudo_client.py' in script.read_text(encoding='utf-8')

    def test_doas_keeps_its_arguments(self, modules, elevation, doas_host):
        with elevation.sudo_shim():
            result = modules.utils.Shell.run('doas -u bob apk add x', check=False)

        assert result.stdout == '-u|bob|apk|add|x|'

    def test_aplet_starts_every_doas(self, modules, elevation, doas_host):
        # OpenDoas remembers the password per parent process: every doas must be Aplet's child.
        doas_host.write_text('#!/bin/sh\nprintf \'%s \' "$PPID"\n', encoding='utf-8')

        with elevation.sudo_shim():
            result = modules.utils.Shell.run(
                'sudo true && sudo -u root true; doas true | cat; sh -c "sudo -E true"', check=False
            )

        assert result.stdout.split() == [str(os.getpid())] * 4

    def test_streams_and_status_pass_through(self, modules, elevation, doas_host):
        doas_host.write_text('#!/bin/sh\ncat; echo "to stderr" >&2; exit 7\n', encoding='utf-8')

        with elevation.sudo_shim():
            result = modules.utils.Shell.run('echo hello | sudo cat', check=False)

        assert result.returncode == 7
        assert result.stdout == 'hello\n'
        assert result.stderr == 'to stderr\n'

    def test_signal_status(self, modules, elevation, doas_host):
        doas_host.write_text('#!/bin/sh\nkill -TERM $$\n', encoding='utf-8')

        with elevation.sudo_shim():
            result = modules.utils.Shell.run('sudo true', check=False)

        assert result.returncode == 128 + signal.SIGTERM

    def test_session_uses_the_real_doas(self, modules, elevation, doas_host):
        with elevation.sudo_shim():
            assert elevation.ElevationSession('doas')._doas() == str(doas_host)


@posix_only
class TestRootMode:
    @pytest.mark.parametrize('args', [['echo', 'hi'], ['-u', 'root', 'echo', 'hi'], ['-E', '-n', 'echo', 'hi']])
    def test_runs_directly(self, modules, elevation, root_host, args):
        with elevation.sudo_shim() as directory:
            assert directory is not None
            result = run_sudo(modules, *args)

        assert result.returncode == 0, result.stderr
        assert result.stdout == 'hi\n'

    def test_other_user_goes_through_su(self, modules, elevation, root_host):
        with elevation.sudo_shim():
            result = run_sudo(modules, '-u', 'bob', 'id', '-u')

        assert result.stdout == '-s|/bin/sh|-c|exec "$0" "$@"|bob|id|-u|'

    def test_validate_succeeds(self, modules, elevation, root_host):
        with elevation.sudo_shim():
            assert run_sudo(modules, '-v').returncode == 0

    def test_unsupported_option_fails_naming_it(self, modules, elevation, root_host):
        with elevation.sudo_shim():
            result = run_sudo(modules, '-i', 'true')

        assert result.returncode == 1
        assert 'aplet: sudo option -i is not supported when Aplet runs as root without sudo' in result.stderr


class TestActivation:
    @pytest.mark.parametrize('euid, installed, setting, mode', [
        (1000, ('sudo',), 'auto', None),
        (1000, ('doas',), 'auto', 'doas'),
        (1000, ('sudo', 'doas'), 'auto', None),
        (1000, ('sudo', 'doas'), 'doas', 'doas'),
        (1000, (), 'auto', None),
        (0, ('sudo',), 'auto', None),
        (0, ('doas',), 'auto', 'root'),
        (0, (), 'auto', 'root'),
    ])
    def test_mode(self, modules, elevation, elevation_tools, fake_platform, euid, installed, setting, mode):
        fake_platform('Linux', euid=euid)
        elevation_tools(*installed)
        modules.utils.Config.data['ELEVATION_TOOL'] = setting

        assert elevation.shim_mode() == mode

    def test_windows(self, modules, elevation, elevation_tools, fake_platform):
        fake_platform('Windows')
        elevation_tools('doas')

        assert elevation.shim_mode() is None

    def test_inactive_shim_leaves_path_alone(self, modules, elevation, fake_platform):
        fake_platform('Linux')
        before = os.environ.get('PATH')

        with elevation.sudo_shim() as directory:
            assert directory is None
            assert os.environ.get('PATH') == before


@posix_only
class TestLifetime:
    def test_path_restored_and_directory_removed_after_success(self, modules, elevation, doas_host):
        before = os.environ['PATH']

        with elevation.sudo_shim() as directory:
            assert os.environ['PATH'].split(os.pathsep)[0] == str(directory)
            assert shutil.which('sudo') == str(directory.joinpath('sudo'))

        assert os.environ['PATH'] == before
        assert not directory.exists()

    @pytest.mark.parametrize('error', [RuntimeError, KeyboardInterrupt])
    def test_path_restored_and_directory_removed_after_failure_or_cancellation(
        self, modules, elevation, doas_host, error
    ):
        before = os.environ['PATH']
        seen = []

        with pytest.raises(error):
            with elevation.sudo_shim() as directory:
                seen.append(directory)
                raise error()

        assert os.environ['PATH'] == before
        assert not seen[0].exists()

    def test_entries_added_during_the_run_stay(self, modules, elevation, doas_host, tmp_path):
        added = str(tmp_path.joinpath('later'))

        with elevation.sudo_shim():
            os.environ['PATH'] = os.pathsep.join([os.environ['PATH'], added])

        assert os.environ['PATH'].split(os.pathsep)[-1] == added
        assert not any('aplet-sudo-' in entry for entry in os.environ['PATH'].split(os.pathsep))

    def test_tool_lookups_ignore_the_shim(self, modules, elevation, doas_host, monkeypatch):
        with elevation.sudo_shim():
            monkeypatch.setattr(elevation, '_which', shutil.which)
            assert shutil.which('sudo') is not None
            assert elevation._find('sudo') == shutil.which('sudo', path=os.pathsep.join(
                entry for entry in os.environ['PATH'].split(os.pathsep) if 'aplet-sudo-' not in entry
            ))
            assert 'aplet-sudo-' not in (elevation._find('sudo') or '')

    def test_run_wraps_the_runner(self, modules, elevation, doas_host):
        runs = importlib.import_module('aplet.runs')
        outcomes = importlib.import_module('aplet.outcomes')
        before = os.environ['PATH']
        seen = []

        def runner(prepare):
            seen.append(shutil.which('sudo'))
            return outcomes.RunResult('install')

        runs.execute('install', runner, inventory=modules.main.INVENTORY, argv=('aplet', 'install'))

        assert seen[0] is not None and 'aplet-sudo-' in seen[0]
        assert os.environ['PATH'] == before
        assert not Path(seen[0]).exists()

    def test_run_on_a_sudo_host_has_no_shim(self, modules, elevation, fake_platform):
        fake_platform('Linux')
        runs = importlib.import_module('aplet.runs')
        outcomes = importlib.import_module('aplet.outcomes')
        seen = []

        def runner(prepare):
            seen.append(os.environ.get('PATH'))
            return outcomes.RunResult('install')

        before = os.environ.get('PATH')
        runs.execute('install', runner, inventory=modules.main.INVENTORY, argv=('aplet', 'install'))

        assert seen == [before]



class TestTranslation:
    @pytest.fixture
    def client(self, modules):
        return importlib.import_module('aplet.sudo_client')

    @pytest.mark.parametrize('args, doas, root', [
        (['apk', 'add', 'x'], ['apk', 'add', 'x'], ['apk', 'add', 'x']),
        (['-u', 'bob', 'id'], ['-u', 'bob', 'id'], ['su', '-s', '/bin/sh', '-c', 'exec "$0" "$@"', 'bob', 'id']),
        (['-u', 'root', 'id'], ['-u', 'root', 'id'], ['id']),
        (['-s', 'echo', 'hi'], ['sh', '-c', 'echo hi'], ['sh', '-c', 'echo hi']),
        (['-v'], ['true'], None),
        (['-n', '-E', '-H', '-k', '--preserve-env', '--preserve-env=PATH', '--', '-x'], ['-x'], ['-x']),
    ])
    def test_modes(self, client, args, doas, root):
        assert client.translate('doas', args) == doas
        assert client.translate('root', args) == root

    def test_shell_without_command(self, client, monkeypatch):
        monkeypatch.setenv('SHELL', '/bin/zsh')

        assert client.translate('doas', ['-u', 'bob', '-s']) == ['-u', 'bob', '-s']
        assert client.translate('root', ['-s']) == ['/bin/zsh']

    @pytest.mark.parametrize('args, message', [
        (['-i', 'true'], 'sudo option -i is not supported with doas'),
        (['-u'], 'sudo option -u needs a user'),
        ([], 'sudo needs a command'),
    ])
    def test_refused(self, client, args, message):
        with pytest.raises(client.Unsupported, match=message):
            client.translate('doas', args)

    def test_request_round_trip(self, client):
        args = [b'install', b'', b'caf\xe9', b'a=b']
        env = {b'PATH': b'/usr/bin', b'EMPTY': b'', b'LATIN': b'\xe9t\xe9', b'EQ': b'x=y'}

        assert client.decode_request(client.encode_request(args, b'/tmp/w\xe9', env)) == (args, b'/tmp/w\xe9', env)
        assert client.decode_request(client.encode_request([], b'/', {})) == ([], b'/', {})

    @pytest.mark.parametrize('data', [b'', b'x\0a', b'3\0a\0b', b'-1\0/', b'0\0/\0NOEQUALS'])
    def test_malformed_request(self, client, data):
        with pytest.raises(ValueError):
            client.decode_request(data)

    def test_client_imports_little(self, modules):
        # Every sudo call in a script starts the client: it must not pull in json or re.
        client = modules.repo_root.joinpath('aplet', 'sudo_client.py')
        code = (
            'import sys; source = open(sys.argv[1], encoding="utf-8").read(); exec(compile(source, sys.argv[1], "exec"), '
            '{"__name__": "client"}); print(sorted({"json", "re"} & set(sys.modules)))'
        )
        result = subprocess.run([sys.executable, '-I', '-c', code, str(client)], capture_output=True, text=True)
        assert result.stdout.strip() == '[]', result.stderr

    def test_root_mode_names_itself(self, client):
        with pytest.raises(client.Unsupported, match='when Aplet runs as root without sudo'):
            client.translate('root', ['-i'])


@posix_only
class TestBroker:
    @pytest.fixture
    def broker(self, modules, elevation, tmp_path):
        """A broker on a short socket path whose doas sleeps until it is stopped."""
        doas = tmp_path.joinpath('doas')
        doas.write_text('#!/bin/sh\necho started; exec sleep 30\n', encoding='utf-8')
        doas.chmod(0o755)
        directory = Path(tempfile.mkdtemp(prefix='aplet-test-'))
        broker = elevation.DoasBroker(directory.joinpath('broker.sock'), str(doas))
        yield broker
        broker.stop()
        shutil.rmtree(directory, ignore_errors=True)

    def client(self, elevation, broker):
        return subprocess.Popen(
            [sys.executable, '-I', str(elevation._client_path()), 'doas', str(broker.path), 'true'],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )

    @staticmethod
    def wait_for(condition):
        for _ in range(500):
            if condition():
                return True
            time.sleep(0.01)
        return False

    def test_client_that_ends_stops_its_command(self, elevation, broker):
        client = self.client(elevation, broker)
        assert client.stdout.readline() == 'started\n'
        assert self.wait_for(lambda: broker._processes)  # recorded right after the command starts
        [process] = list(broker._processes)

        client.terminate()
        client.wait()

        assert self.wait_for(lambda: process.poll() is not None)
        assert self.wait_for(lambda: not broker._processes)

    def test_stop_terminates_what_still_runs(self, elevation, broker):
        client = self.client(elevation, broker)
        assert client.stdout.readline() == 'started\n'
        assert self.wait_for(lambda: broker._processes)  # recorded right after the command starts
        [process] = list(broker._processes)

        broker.stop()

        assert process.poll() is not None
        assert client.wait(timeout=10) == 128 + signal.SIGTERM

    def test_other_users_are_refused(self, elevation, broker, monkeypatch, caplog):
        monkeypatch.setattr(elevation.DoasBroker, '_same_user', staticmethod(lambda connection: False))
        client = self.client(elevation, broker)

        assert client.wait(timeout=10) == 1
        assert client.stdout.read() == ''
        assert 'Refused a doas request from another user' in caplog.text

    def test_unreachable_broker(self, elevation, tmp_path):
        result = subprocess.run(
            [sys.executable, '-I', str(elevation._client_path()), 'doas', str(tmp_path.joinpath('gone.sock')), 'true'],
            capture_output=True, text=True,
        )

        assert result.returncode == 1
        assert 'cannot reach Aplet to run doas' in result.stderr
