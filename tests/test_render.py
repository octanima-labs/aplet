import importlib
import io
import logging
import threading
from pathlib import Path

import pytest
from rich.console import Console
from rich.logging import RichHandler


LOG = Path('/home/me/.local/state/aplet/log/sessions/2026-12-10T09-00-00_install.log')


@pytest.fixture
def render(modules):
    return importlib.import_module('aplet.render')


@pytest.fixture
def session(modules):
    return importlib.import_module('aplet.session')


@pytest.fixture
def outcomes(modules):
    return importlib.import_module('aplet.outcomes')


def app(outcomes, name, outcome, reason=None, **kwargs):
    return outcomes.AppResult(name, outcomes.Outcome(outcome), reason, **kwargs)


class TestSummary:
    def test_mixed_result(self, render, outcomes):
        result = outcomes.RunResult('install', [
            app(outcomes, 'tmux', 'skipped', "already installed via 'pacman'"),
            app(outcomes, 'pyenv', 'success', role='bootstrap', commands=['pyenv']),
            app(outcomes, 'nodejs', 'success', commands=['node', 'npm', 'npx']),
            app(outcomes, 'pipx', 'failed', '$ pipx ensurepath exited with status 1'),
            app(outcomes, 'httpie', 'not run', "needs 'pipx', which failed"),
        ], log_path=LOG)

        assert render.format_summary(result) == [
            '[!] Install failed',
            f'    Logs: {LOG}',
            '    Successful [2]: pyenv nodejs:node,npm,npx',
            '    Failed [1]:',
            '        pipx: $ pipx ensurepath exited with status 1',
            '    Skipped [1]:',
            "        tmux: already installed via 'pacman'",
            '    Not run [1]:',
            "        httpie: needs 'pipx', which failed",
        ]

    def test_cancelled_run(self, render, outcomes):
        result = outcomes.RunResult('install', [
            app(outcomes, 'pyenv', 'success'),
            app(outcomes, 'python', 'failed', 'interrupted by user'),
            app(outcomes, 'httpie', 'not run', 'the run was cancelled'),
        ], cancelled=True)

        lines = render.format_summary(result)

        assert lines[0] == '[-] Install cancelled'
        assert lines[-2:] == ['    Not run [1]:', '        httpie: the run was cancelled']

    def test_uninstall_shows_no_commands(self, render, outcomes):
        result = outcomes.RunResult('uninstall', [
            app(outcomes, 'nodejs', 'success', commands=['node']),
            app(outcomes, 'htop', 'skipped', 'not installed'),
        ])

        assert render.format_summary(result) == [
            '[+] Uninstall completed',
            '    Successful [1]: nodejs',
            '    Skipped [1]:',
            '        htop: not installed',
        ]

    def test_all_skipped(self, render, outcomes):
        result = outcomes.RunResult('install', [app(outcomes, 'tmux', 'skipped', "already installed via 'pacman'")])

        assert render.format_summary(result)[0] == '[+] Install completed'

    def test_run_level_failure_is_shown(self, render, outcomes):
        result = outcomes.RunResult('install', [app(outcomes, 'tmux', 'not run', 'administrator rights were not granted')],
                                    failure='administrator rights were not granted')

        assert '    Reason: administrator rights were not granted' in render.format_summary(result)

    def test_color_escapes_brackets(self, render, outcomes):
        result = outcomes.RunResult('install', [app(outcomes, 'tool', 'failed', 'see [docs]')])

        lines = render.format_summary(result, color=True)

        assert lines[0].startswith('[bold red]')
        assert '\\[docs]' in lines[-1]


def script(session, outcomes, sink, *, fail=False, warn=False):
    """Feed ``sink`` one install run: pyenv (patch_file, 12 output lines), then python (success or failure), then tmux not run."""
    with session.Run('install', [sink]):
        session.emit(session.PlanReady(lines=(), targets=('pyenv[bootstrap]', 'python@3.13', 'tmux'),
                                       names=('pyenv', 'python', 'tmux')))
        session.emit(session.AppStarted(name='pyenv', label='pyenv', role='bootstrap', method='arch'))
        session.emit(session.CommandStarted(id=1, command='pacman -Q git', kind=session.READ))
        session.emit(session.OutputLine(id=1, stream='stdout', text='git 2.47'))
        session.emit(session.CommandStarted(id=2, command='sudo pacman -S --noconfirm --needed git', kind=session.EXEC))
        for index in range(12):
            session.emit(session.OutputLine(id=2, stream='stdout', text=f'line {index}'))
        session.emit(session.ActionApplied(action='patch_file', params={
            'path': '~/.bashrc', 'id': 'pyenv-init', 'content': 'export PYENV_ROOT="$HOME/.pyenv"\n',
        }))
        if warn:
            logging.getLogger('aplet.inventory').warning('careful with PATH')
        session.emit(session.AppFinished(result=app(outcomes, 'pyenv', 'success', role='bootstrap')))
        session.emit(session.AppStarted(name='python', label='python@3.13', role='requested', method='pyenv'))
        session.emit(session.CommandStarted(id=3, command='pyenv install 3.13.1', kind=session.EXEC))
        session.emit(session.OutputLine(id=3, stream='stderr', text='BUILD FAILED' if fail else 'built'))
        python = app(outcomes, 'python', 'failed', 'BUILD FAILED') if fail else app(outcomes, 'python', 'success')
        session.emit(session.AppFinished(result=python))
        tmux = app(outcomes, 'tmux', 'not run', "needs 'python', which failed")
        session.emit(session.AppFinished(result=tmux))
        result = outcomes.RunResult('install', [app(outcomes, 'pyenv', 'success'), python, tmux], log_path=LOG)
        session.emit(session.RunFinished(result=result))


class TestPlainRenderer:
    def run(self, render, session, outcomes, **options):
        lines = []
        script(session, outcomes, render.PlainRenderer('install', render.Options(**options), write=lines.append), fail=True)
        return lines

    def test_ci_log(self, render, session, outcomes):
        lines = self.run(render, session, outcomes)

        assert lines[:4] == [
            '[*] Targets (3): pyenv[bootstrap] python@3.13 tmux',
            '[*] pyenv via arch',
            '$ sudo pacman -S --noconfirm --needed git',
            'line 0',
        ]
        assert 'patch_file' in lines and 'path: ~/.bashrc' in lines and 'id: pyenv-init' in lines
        assert '  export PYENV_ROOT="$HOME/.pyenv"' in lines
        assert '[+] pyenv (00:00)' in lines
        assert '[!] python (00:00) failed: BUILD FAILED' in lines
        assert "[-] tmux not run: needs 'python', which failed" in lines
        assert lines[lines.index('[!] Install failed') + 1] == f'    Logs: {LOG}'
        assert not any('\x1b' in line for line in lines)

    def test_read_only_checks_only_with_verbose(self, render, session, outcomes):
        assert '$ pacman -Q git' not in self.run(render, session, outcomes)
        verbose = self.run(render, session, outcomes, verbose=True)
        assert '$ pacman -Q git' in verbose and 'git 2.47' in verbose

    def test_quiet_shows_no_commands(self, render, session, outcomes):
        lines = self.run(render, session, outcomes, quiet=True)

        assert not any(line.startswith('$ ') or line.startswith('line ') for line in lines)
        assert '[+] pyenv (00:00)' in lines
        assert '[!] Install failed' in lines


class TestLiveRenderer:
    def renderer(self, render, monkeypatch, **options):
        console = Console(file=io.StringIO(), force_terminal=True, width=100)
        renderer = render.LiveRenderer('install', render.Options(**options), console=console, auto_refresh=False)
        printed = []
        original = renderer.print
        monkeypatch.setattr(renderer, 'print', lambda markup: (printed.append(markup), original(markup)))
        renderer.printed = printed
        return renderer

    def test_window_is_bounded_and_clears_on_success(self, render, session, outcomes, monkeypatch):
        renderer = self.renderer(render, monkeypatch, lines=5)
        windows = []
        original = renderer.app_finished
        monkeypatch.setattr(renderer, 'app_finished',
                            lambda result, seconds: (windows.append([line for line, _ in renderer.window]), original(result, seconds)))

        script(session, outcomes, renderer)

        assert len(windows[0]) == 5
        assert windows[0][-1] == '  export PYENV_ROOT="$HOME/.pyenv"'
        assert not any('line 0' in markup for markup in renderer.printed)
        assert not any('│' in markup for markup in renderer.printed)
        assert renderer.window == type(renderer.window)(maxlen=5)

    def test_failure_keeps_its_last_lines(self, render, session, outcomes, monkeypatch):
        renderer = self.renderer(render, monkeypatch)

        script(session, outcomes, renderer, fail=True)

        frozen = [markup for markup in renderer.printed if '│' in markup]
        assert any('$ pyenv install 3.13.1' in markup for markup in frozen)
        assert any('BUILD FAILED' in markup for markup in frozen)
        assert not any('line 3' in markup for markup in frozen)

    def test_verbose_keeps_every_line(self, render, session, outcomes, monkeypatch):
        renderer = self.renderer(render, monkeypatch, verbose=True)

        script(session, outcomes, renderer)

        text = '\n'.join(renderer.printed)
        assert 'line 0' in text and '$ pacman -Q git' in text and 'git 2.47' in text

    def test_quiet_shows_no_output(self, render, session, outcomes, monkeypatch):
        renderer = self.renderer(render, monkeypatch, quiet=True)

        script(session, outcomes, renderer)

        assert not renderer.window
        assert not any('line ' in markup or '$ ' in markup for markup in renderer.printed[:-8])

    def test_progress_counts_planned_apps_and_stops_with_the_summary(self, render, session, outcomes, monkeypatch):
        renderer = self.renderer(render, monkeypatch)

        script(session, outcomes, renderer, fail=True)

        task = renderer.progress.tasks[0]
        assert (task.completed, task.total) == (3, 3)
        assert renderer._live is None
        assert any('Install failed' in markup for markup in renderer.printed)

    def test_cancelled_run_stops_the_display(self, render, session, outcomes, monkeypatch):
        renderer = self.renderer(render, monkeypatch)

        with session.Run('install', [renderer]):
            session.emit(session.PlanReady(lines=(), targets=('a', 'b'), names=('a', 'b')))
            session.emit(session.AppStarted(name='a', label='a', role='requested'))
            result = outcomes.RunResult('install', [app(outcomes, 'a', 'failed', 'interrupted by user'),
                                                    app(outcomes, 'b', 'not run', 'the run was cancelled')], cancelled=True)
            session.emit(session.RunFinished(result=result))

        assert renderer._live is None
        assert any('Install cancelled' in markup for markup in renderer.printed)

    def test_output_from_many_threads(self, render, session, outcomes, monkeypatch):
        renderer = self.renderer(render, monkeypatch, lines=3)

        with session.Run('install', [renderer]) as run:
            session.emit(session.PlanReady(lines=(), targets=('a',), names=('a',)))
            session.emit(session.AppStarted(name='a', label='a', role='requested'))
            session.emit(session.CommandStarted(id=1, command='build', kind=session.EXEC))

            def flood():
                for index in range(300):
                    run.emit(session.OutputLine(id=1, stream='stdout', text=str(index)))
                    renderer.refresh()

            threads = [threading.Thread(target=flood) for _ in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            assert len(renderer.window) == 3
            session.emit(session.AppFinished(result=app(outcomes, 'a', 'success')))

        assert renderer._live is None


class TestLogRecords:
    @pytest.fixture
    def handler(self):
        console = Console(file=io.StringIO(), width=120)
        handler = RichHandler(console=console)
        root = logging.getLogger()
        root.addHandler(handler)
        yield handler
        root.removeHandler(handler)

    def test_warning_mid_install_shows_once_inside_the_window(self, render, session, outcomes, handler, monkeypatch):
        original_console = handler.console
        renderer = TestLiveRenderer().renderer(render, monkeypatch, verbose=True)

        script(session, outcomes, renderer, warn=True)

        assert sum('careful with PATH' in markup for markup in renderer.printed) == 1
        assert 'careful with PATH' not in original_console.file.getvalue()
        assert handler.console is original_console
        assert not handler.filters

    def test_records_outside_apps_still_print(self, render, session, handler):
        renderer = render.PlainRenderer('install', write=lambda line: None)

        with session.Run('install', [renderer]):
            logging.getLogger('aplet.cli').warning('config warning')

        assert 'config warning' in handler.console.file.getvalue()

    def test_result_records_are_left_to_the_renderer(self, render, session, handler, modules):
        lines = []
        renderer = render.PlainRenderer('install', write=lines.append)

        with session.Run('install', [renderer]):
            modules.inventory.AppInventory._log_decisions(
                [modules.inventory.AppResult('tmux', modules.inventory.Outcome.SKIPPED, "already installed via 'pacman'")]
            )

        assert "Skipped 'tmux'" not in handler.console.file.getvalue()
        assert lines == ["[-] tmux skipped: already installed via 'pacman'"]


class TestChoose:
    def test_json_shows_nothing(self, render):
        assert isinstance(render.choose('install', json=True, options=render.Options()), render.NullRenderer)

    def test_terminal_gets_the_live_display(self, render):
        console = Console(file=io.StringIO(), force_terminal=True)
        renderer = render.choose('install', json=False, options=render.Options(), console=console)
        renderer.close()

        assert isinstance(renderer, render.LiveRenderer)

    def test_pipe_gets_plain_output(self, render):
        console = Console(file=io.StringIO(), force_terminal=False)
        renderer = render.choose('install', json=False, options=render.Options(), console=console)
        renderer.close()

        assert isinstance(renderer, render.PlainRenderer)
