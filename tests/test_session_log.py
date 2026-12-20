import importlib
import os
import sys
from datetime import datetime, timedelta

import pytest

from tests.conftest import posix_only


START = datetime(2026, 12, 9, 10, 22, 31)


@pytest.fixture
def log(modules):
    return importlib.import_module('aplet.session_log')


@pytest.fixture
def session(modules):
    return importlib.import_module('aplet.session')


def lines(path):
    return path.read_text(encoding='utf-8').splitlines()


def tags(path):
    return [line.split()[1] for line in lines(path)]


class TestFile:
    def test_name_and_location(self, modules, log):
        sink = log.SessionLogSink.create('install', now=START)
        sink.close()

        assert log.sessions_dir() == modules.utils.log_dir().joinpath('sessions')
        assert sink.path == log.sessions_dir().joinpath('2026-12-09T10-22-31_install.log')
        assert sink.path.is_file()

    def test_runs_in_the_same_second_get_their_own_file(self, log, tmp_path):
        tmp_path = tmp_path.joinpath('sessions')
        first = log.SessionLogSink.create('install', directory=tmp_path, now=START)
        second = log.SessionLogSink.create('install', directory=tmp_path, now=START)
        first.close()
        second.close()

        assert second.path == tmp_path.joinpath('2026-12-09T10-22-31_install-2.log')
        assert sorted(path.name for path in tmp_path.iterdir()) == [
            '2026-12-09T10-22-31_install-2.log', '2026-12-09T10-22-31_install.log',
        ]

    @posix_only
    def test_only_the_owner_can_read_it(self, log, tmp_path):
        sink = log.SessionLogSink.create('uninstall', directory=tmp_path, now=START)
        sink.close()

        assert sink.path.stat().st_mode & 0o777 == 0o600


class TestContent:
    def test_the_whole_run_is_recorded(self, modules, log, session, tmp_path):
        sink = log.SessionLogSink.create('install', directory=tmp_path, now=START)
        outcomes = modules.inventory

        with session.Run('install', [sink]):
            session.emit(session.RunStarted(command='install', argv=('install', 'pyenv'), version='9.9.9',
                                            platform_tokens=('arch', 'linux'), admin=False))
            session.emit(session.PlanReady(lines=('pyenv via arch',)))
            session.emit(session.PlanAnswered(approved=True, answer='--yes'))
            session.emit(session.AppStarted(name='pyenv', label='pyenv', role='requested', method='arch'))
            with session.read_only():
                modules.utils.Shell.run_args([sys.executable, '-c', 'pass'], display='true')
            with pytest.raises(modules.utils.CommandError):
                # The pause keeps standard output ahead of standard error in the log.
                modules.utils.Shell.run_args([sys.executable, '-c', (
                    "import sys, time; print('building', flush=True); time.sleep(0.2); "
                    "print('\\x1b[31mBUILD FAILED\\x1b[0m', file=sys.stderr); sys.exit(1)"
                )], display='make')
            session.emit(session.ActionApplied(action='patch_file', params={
                'path': '~/.bashrc', 'id': 'pyenv-init', 'content': 'export PYENV_ROOT="$HOME/.pyenv"\neval "$(pyenv init -)"\n',
            }))
            modules.inventory.logger.warning('careful')
            result = outcomes.RunResult('install', [outcomes.AppResult('pyenv', outcomes.Outcome.FAILED, 'it broke')])
            session.emit(session.AppFinished(result=result.apps[0]))
            session.emit(session.RunFinished(result=result))

        text = sink.path.read_text()
        assert tags(sink.path) == [
            'RUN', 'PLAN', 'ANSWER', 'APP', 'READ', 'EXIT', 'EXEC', 'OUT', 'ERR', 'EXIT',
            'ACTION', 'ACTION', 'ACTION', 'ACTION', 'ACTION', 'ACTION', 'LOG', 'RESULT', 'END',
        ]
        assert 'aplet 9.9.9 | argv: install pyenv | platform: arch linux | admin: no' in text
        assert 'READ   $ true' in text
        assert 'ERR    BUILD FAILED' in text
        assert '\x1b' not in text
        assert 'ACTION path: ~/.bashrc' in text
        assert 'ACTION id: pyenv-init' in text
        assert 'ACTION   eval "$(pyenv init -)"' in text
        assert 'LOG    WARNING careful' in text
        assert 'RESULT pyenv failed: it broke' in text
        assert lines(sink.path)[-1].endswith('END    failed')
        stamp = lines(sink.path)[0].split()[0]
        assert datetime.fromisoformat(stamp).utcoffset() is not None
        assert len(stamp.split('T')[1].split('.')[1]) >= 3

    def test_tui_run_header(self, log, session, tmp_path):
        sink = log.SessionLogSink.create('install', directory=tmp_path, now=START)

        with session.Run('install', [sink]):
            session.emit(session.RunStarted(command='install', argv=('install', '--force', 'nodejs@22'),
                                            version='9.9.9', platform_tokens=('linux',), origin='tui'))

        assert 'aplet 9.9.9 | tui, as install --force nodejs@22 | platform: linux | admin: no' in sink.path.read_text()

    def test_redrawn_lines_keep_their_final_state(self, modules, log, session, tmp_path):
        sink = log.SessionLogSink.create('install', directory=tmp_path, now=START)

        with session.Run('install', [sink]):
            modules.utils.Shell.run('printf "0%%\\r50%%\\r100%%\\n"')

        assert [line.split(None, 2)[2] for line in lines(sink.path) if line.split()[1] == 'OUT'] == ['100%']

    def test_forge_tokens_are_masked(self, modules, log, session, tmp_path, monkeypatch):
        monkeypatch.setenv('GITHUB_TOKEN', 'ghp_supersecret123')
        sink = log.SessionLogSink.create('install', directory=tmp_path, now=START)

        with session.Run('install', [sink]):
            modules.utils.Shell.run('echo https://x:ghp_supersecret123@github.com/o/r')

        text = sink.path.read_text()
        assert 'ghp_supersecret123' not in text
        assert 'https://x:***@github.com/o/r' in text


class TestRetention:
    def old_log(self, directory, days):
        directory.mkdir(parents=True, exist_ok=True)
        path = directory.joinpath(f'old-{days}.log')
        path.write_text('old\n')
        stamp = (START - timedelta(days=days)).timestamp()
        os.utime(path, (stamp, stamp))
        return path

    def test_logs_older_than_the_limit_are_deleted(self, log, tmp_path):
        old = self.old_log(tmp_path, 40)
        recent = self.old_log(tmp_path, 10)

        sink = log.SessionLogSink.create('install', directory=tmp_path, retention_days=30, now=START)
        sink.close()

        assert not old.exists()
        assert recent.exists()
        assert sink.path.exists()

    def test_null_keeps_every_log(self, log, tmp_path):
        old = self.old_log(tmp_path, 400)

        log.SessionLogSink.create('install', directory=tmp_path, retention_days=None, now=START).close()

        assert old.exists()

    def test_setting_defaults_to_30_days(self, modules):
        assert modules.utils.Config.data['LOG_RETENTION_DAYS'] == 30

    @pytest.mark.parametrize('value, expected', [(None, None), (7, 7)])
    def test_setting_accepts_days_or_null(self, modules, value, expected):
        assert modules.utils.Config._normalize({'LOG_RETENTION_DAYS': value})['LOG_RETENTION_DAYS'] == expected

    @pytest.mark.parametrize('value', [0, -1, 'thirty', 1.5, True])
    def test_setting_rejects_other_values(self, modules, value):
        with pytest.raises((TypeError, ValueError), match='LOG_RETENTION_DAYS'):
            modules.utils.Config._normalize({'LOG_RETENTION_DAYS': value})


class TestCommandLine:
    def install_inventory(self, modules, monkeypatch):
        modules.inventory_path.write_text('### APLET INVENTORY ###\napps:\n  tmux:\n    managers:\n      pacman:\n')
        modules.main.INVENTORY = modules.inventory.AppInventory().load(modules.inventory_path)
        monkeypatch.setattr(modules.managers.ut.Platform, 'detect_package_managers', lambda announce=True: ['pacman'])
        monkeypatch.setattr(modules.managers.Pacman, 'is_installed_target', classmethod(lambda cls, target, candidate: False))
        monkeypatch.setattr(modules.managers.Pacman, 'install_target', classmethod(lambda cls, *a, **k: None))

    def test_declined_run_still_writes_its_log(self, modules, log, monkeypatch):
        self.install_inventory(modules, monkeypatch)
        monkeypatch.setattr(sys.stdin, 'isatty', lambda: True, raising=False)
        monkeypatch.setattr(modules.main.logger, 'prompt', lambda message: 'n')

        assert modules.main.main(['install', 'tmux']) == 130

        [path] = log.sessions_dir().glob('*_install.log')
        text = path.read_text()
        assert 'ANSWER not approved (declined)' in text
        assert 'RESULT tmux not run: the plan was declined' in text
        assert text.splitlines()[-1].endswith('END    cancelled')

    def test_json_run_writes_its_log(self, modules, log, monkeypatch, capsys):
        self.install_inventory(modules, monkeypatch)

        assert modules.main.main(['install', '--yes', '--json', 'tmux']) == 0

        [path] = log.sessions_dir().glob('*_install.log')
        assert 'RESULT tmux success' in path.read_text()
