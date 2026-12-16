import importlib
import logging
import threading

import pytest


@pytest.fixture
def session(modules):
    return importlib.import_module('aplet.session')


def recorder(session):
    class Recorder(session.Sink):
        def __init__(self):
            self.events = []
            self.closed = False

        def handle(self, event):
            self.events.append(event)

        def close(self):
            self.closed = True

    return Recorder()


class TestRun:
    def test_events_reach_every_sink_in_order(self, session):
        first, second = recorder(session), recorder(session)

        with session.Run('install', [first, second]):
            session.emit(session.AppStarted(name='tmux', label='tmux', role='requested'))
            session.emit(session.ActionApplied(action='patch_file', params={'path': '~/.bashrc'}))

        assert [type(event).__name__ for event in first.events] == ['AppStarted', 'ActionApplied']
        assert first.events == second.events
        assert first.closed and second.closed

    def test_emit_without_a_run_does_nothing(self, session):
        assert session.current() is None
        session.emit(session.AppStarted(name='tmux', label='tmux', role='requested'))

    def test_failing_sink_does_not_stop_others(self, session):
        class Broken(session.Sink):
            def handle(self, event):
                raise RuntimeError('broken sink')

        good = recorder(session)
        with session.Run('install', [Broken(), good]):
            session.emit(session.LogRecord(level='INFO', message='hello'))

        assert len(good.events) == 1

    def test_log_records_become_events_only_inside_the_run(self, session):
        sink = recorder(session)
        logger = logging.getLogger('aplet.test')
        logger.warning('before the run')

        with session.Run('install', [sink]):
            logger.warning('inside the run')
        logger.warning('after the run')

        messages = [event.message for event in sink.events if isinstance(event, session.LogRecord)]
        assert messages == ['inside the run']
        assert sink.events[0].level == 'WARNING'

    def test_events_from_worker_threads_are_delivered(self, session):
        sink = recorder(session)

        with session.Run('install', [sink]) as run:
            threads = [
                threading.Thread(
                    target=lambda n=n: [
                        run.emit(session.OutputLine(id=n, stream='stdout', text=str(i))) for i in range(100)
                    ]
                )
                for n in range(4)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

        assert len(sink.events) == 400

    def test_read_only_marks_commands_inside_the_block(self, session):
        assert session.command_kind() == session.EXEC
        with session.read_only():
            assert session.command_kind() == session.READ
        assert session.command_kind() == session.EXEC

    def test_command_ids_are_unique(self, session):
        run = session.Run('install')
        assert run.next_command_id() != run.next_command_id()


class TestStatus:
    def test_status_compares_as_its_code_and_keeps_the_reason(self, modules):
        runners = modules.runners
        status = runners.Status(runners.SCRIPT_ERROR, 'boom')

        assert status == runners.SCRIPT_ERROR
        assert status != runners.SCRIPT_OK
        assert status.reason == 'boom'
        assert runners.Status.of(None) == runners.SCRIPT_OK
        assert runners.Status.of(status) is status
        assert runners.Status.of(2) == runners.SCRIPT_INTERRUPTED


class TestCommandsWithoutInput:
    def test_a_command_waiting_for_an_answer_fails_at_once(self, modules):
        with pytest.raises(modules.utils.CommandError):
            modules.utils.Shell.run('read -r answer && test "$answer" = y', timeout=10)


class TestCancel:
    """A run cancelled from another thread stops like Ctrl+C."""

    def test_cancel_stops_the_running_command(self, session, modules):
        import sys
        import time

        run = session.Run('install')
        outcome = {}

        def work():
            with run:
                started = time.monotonic()
                try:
                    modules.utils.Shell.execute(
                        [sys.executable, '-c', 'import time; time.sleep(30)'], display='sleep'
                    )
                except KeyboardInterrupt:
                    outcome['interrupted'] = time.monotonic() - started

        worker = threading.Thread(target=work)
        worker.start()
        time.sleep(0.3)
        run.cancel()
        worker.join(timeout=10)

        assert not worker.is_alive()
        assert outcome['interrupted'] < 10
        assert run.cancelled

    def test_no_command_starts_after_cancel(self, session, modules, monkeypatch):
        import subprocess

        monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: pytest.fail('command started'))
        run = session.Run('install')
        run.cancel()

        with run, pytest.raises(KeyboardInterrupt):
            modules.utils.Shell.execute(['true'], display='true')

    def test_script_stops_between_actions(self, session, modules, monkeypatch):
        ran = []
        script = modules.runners.Script.from_data('linux', [{'cmd': ['first']}, {'cmd': ['second']}])
        run = session.Run('install')

        def execute(self, **kwargs):
            ran.append(self.to_dict())
            run.cancel()

        monkeypatch.setattr(modules.runners.Action, 'execute', execute)

        with run:
            status = script.run(app_name='tool', manager_map={})

        assert len(ran) == 1
        assert 'interrupted' in status.reason

    def test_cancel_outside_a_run_does_nothing(self, session):
        assert not session.cancelled()
        session.raise_if_cancelled()
