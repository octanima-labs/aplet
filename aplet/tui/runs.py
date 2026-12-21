"""Install, uninstall, and version-switch runs started from the TUI.

The flow is: :func:`start_action` or :func:`start_switch` → (version picker)
→ :class:`PlanScreen`, which previews the plan outside any run and plans
again whenever an option changes → :class:`RunScreen`, which executes the
confirmed plan through :func:`aplet.runs.execute` in a thread and shows the
run's events as they arrive. Nothing runs, and no session log is written,
until the user confirms the plan.
"""

from dataclasses import dataclass, field
import time

from rich.markup import escape
from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import ModalScreen, Screen
from textual.widgets import Label, OptionList, RichLog, Static
from textual.widgets.option_list import Option

from .. import elevation
from .. import render
from .. import runs
from .. import session
from .. import utils as ut
from .. import versions as vs
from ..inventory import RunAborted
from ..outcomes import Outcome
from . import model as m
from .version_choices import accepts_any_version, install_methods, version_choices
from .widgets import Button, Checkbox, Input, Select


logger = ut.get_logger(__name__)

SKIP_REASONS = {
    m.INSTALL: {
        m.INSTALLED: 'already installed',
        m.ORPHANED: 'no inventory defines it',
        m.DETECTING: 'its installed state is still being detected',
    },
    m.UNINSTALL: {
        m.NOT_INSTALLED: 'not installed',
        m.DETECTING: 'its installed state is still being detected',
    },
}
DIRECTION_LABELS = {
    vs.EQUAL: 'installed',
    vs.UPGRADE: 'upgrade',
    vs.DOWNGRADE: 'downgrade',
    vs.UNKNOWN: 'not comparable',
}


@dataclass
class RunRequest:
    """What the user asked for: the action, its targets, and the options.

    Attributes:
        command: ``install`` or ``uninstall``; a version switch is an install.
        targets: App names, as ``APP@VERSION`` for a version switch.
        skipped: Targets the action does not apply to, with the reason.
        needed: Install missing dependencies and package managers.
        force: Reinstall, and allow downgrades and unknown directions.
        method: Method chosen for a single-app install, or ``None``.
        remove_repo: Also remove the repository definition on uninstall.
        pin: ``(app, version)`` to pin once the switch succeeds.
    """

    command: str
    targets: list[str]
    skipped: list[tuple[str, str]] = field(default_factory=list)
    needed: bool = True
    force: bool = False
    method: str | None = None
    remove_repo: bool = False
    pin: tuple[str, str] | None = None

    @property
    def single_app(self) -> bool:
        return self.command == m.INSTALL and len(self.targets) == 1 and '@' not in self.targets[0]

    def argv(self) -> tuple[str, ...]:
        """Return the equivalent command line, for the session log."""
        args = [self.command]
        if self.command == m.INSTALL:
            if self.needed:
                args.append('--needed')
            if self.force:
                args.append('--force')
            if self.method:
                args += ['--method', self.method]
        elif self.remove_repo:
            args.append('--remove-repo')
        return (*args, *self.targets)


def start_action(app, action: str, entries: list[m.CatalogEntry]) -> None:
    """Open the plan dialog for installing or uninstalling ``entries``."""
    if not entries:
        app.notify('Highlight an app, or select some, first', severity='warning')
        return
    targets: list[str] = []
    skipped: list[tuple[str, str]] = []
    for entry in entries:
        applies = action in entry.actions()
        if applies:
            targets.append(entry.name)
            continue
        reason = SKIP_REASONS[action].get(entry.state)
        if reason is None:
            reason = 'no installation method on this host' if action == m.INSTALL else 'Aplet cannot uninstall it'
        skipped.append((entry.name, reason))
    app.push_screen(PlanScreen(RunRequest(action, targets, skipped)), app_open_run(app))


def start_switch(app, entry: m.CatalogEntry) -> None:
    """Open the version picker for ``entry``, then the plan dialog."""
    def picked(request: RunRequest | None) -> None:
        if request is not None:
            app.push_screen(PlanScreen(request), app_open_run(app))

    app.push_screen(VersionPickerScreen(entry), picked)


def app_open_run(app):
    """Return the callback that starts the run once the plan dialog is confirmed."""
    def confirmed(result) -> None:
        if result is not None:
            request, plan = result
            app.push_screen(RunScreen(request, plan))

    return confirmed


class VersionPickerScreen(ModalScreen[RunRequest | None]):
    """Lists the versions an installed app can switch to, and the switch options."""

    BINDINGS = [Binding('escape', 'dismiss(None)', 'Cancel')]

    def __init__(self, entry: m.CatalogEntry):
        super().__init__()
        self.entry = entry
        self.choices = []
        self.any_version = False

    def compose(self) -> ComposeResult:
        view = self.entry.view
        self.pin = view.pinned_version
        record = view.record
        installed = 'unknown version'
        if record is not None and record.version:
            installed = record.version + (f" ({record.version_value})" if record.version_value else '')
        with Vertical(classes='dialog'):
            yield Label(f"Switch {self.entry.name} · installed: {installed}", classes='dialog-title')
            yield OptionList(Option('Loading versions…', disabled=True), id='versions')
            yield Input(placeholder='Or type a version', id='typed', disabled=True)
            yield Checkbox('Force (downgrades and unknown directions)', id='force')
            if self.pin is not None:
                yield Checkbox(f"Also pin the chosen version (now pinned to '{self.pin}')", id='pin')
            yield Static('', id='picker-note')
            with Horizontal(classes='dialog-buttons'):
                yield Button('Continue', id='continue', disabled=True)
                yield Button('Cancel', id='cancel')

    def _label(self, choice) -> Text:
        marks = [mark for mark, on_ in (('installed', choice.installed), ('default', choice.default), ('pinned', choice.pinned)) if on_]
        value = 'resolved at install' if choice.resolved_later else (choice.value or 'newest')
        direction = '' if choice.direction is None else DIRECTION_LABELS[choice.direction]
        text = Text(f"{choice.name:<12}", style='bold')
        text.append(f" {value:<20} via {choice.method:<10} ")
        if direction:
            style = {'upgrade': 'green', 'downgrade': 'red', 'not comparable': 'yellow'}.get(direction, 'dim')
            text.append(direction, style=style)
        if marks:
            text.append(f"  ({', '.join(marks)})", style='dim')
        return text

    @work(thread=True, exclusive=True, group='versions')
    def _load(self) -> None:
        inventory = self.app.inventory
        app = inventory.get_app(self.entry.name)
        with self.app.backend_lock:
            choices = version_choices(inventory, app, pin=self.pin)
            any_version = accepts_any_version(inventory, app, install_methods(inventory, app))
        self.app.call_from_thread(self._loaded, choices, any_version)

    def _loaded(self, choices, any_version: bool) -> None:
        self.choices = choices
        self.any_version = any_version
        option_list = self.query_one('#versions', OptionList)
        option_list.clear_options()
        option_list.add_options([Option(self._label(choice), id=choice.name) for choice in choices])
        typed = self.query_one('#typed', Input)
        typed.disabled = not any_version
        typed.display = any_version
        if choices:
            option_list.highlighted = 0
        option_list.focus()
        self._update()

    def _chosen(self) -> tuple[str | None, str | None]:
        """Return the chosen version name and its direction (``None`` when unknown here)."""
        if self.any_version:
            typed = self.query_one('#typed', Input).value.strip()
            if typed:
                choice = next((c for c in self.choices if c.name == typed), None)
                return typed, choice.direction if choice is not None else None
        option_list = self.query_one('#versions', OptionList)
        if option_list.highlighted is None or not self.choices:
            return None, None
        choice = self.choices[option_list.highlighted]
        return choice.name, choice.direction

    def _update(self) -> None:
        name, direction = self._chosen()
        force = self.query_one('#force', Checkbox).value
        note = self.query_one('#picker-note', Static)
        button = self.query_one('#continue', Button)
        if name is None:
            note.update('Choose a version.')
            button.disabled = True
            return
        if not vs.is_version_name(name):
            note.update('A version name cannot contain spaces or @.')
            button.disabled = True
            return
        messages = []
        allowed = True
        if direction == vs.EQUAL and not force:
            messages.append('This version is installed: nothing to do unless Force is on.')
            allowed = False
        elif direction in (vs.DOWNGRADE, vs.UNKNOWN) and not force:
            what = 'a downgrade' if direction == vs.DOWNGRADE else 'a switch whose direction is unknown'
            messages.append(f"This is {what}: turn on Force to continue.")
            allowed = False
        elif direction is None:
            messages.append('The plan shows the direction of this switch.')
        if self.pin is not None and name != self.pin:
            messages.append(
                f"'{self.entry.name}' is pinned to '{self.pin}': a later plain install moves it back, "
                'unless you also pin this version.'
            )
        note.update('\n'.join(messages))
        button.disabled = not allowed

    @on(OptionList.OptionHighlighted)
    @on(Checkbox.Changed)
    @on(Input.Changed)
    def _changed(self, event) -> None:
        self._update()

    def on_mount(self) -> None:
        self._update()
        self._load()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == 'cancel':
            self.dismiss(None)
            return
        name, _ = self._chosen()
        if name is None:
            return
        pin = None
        if self.pin is not None and name != self.pin and self.query_one('#pin', Checkbox).value:
            pin = (self.entry.name, name)
        self.dismiss(RunRequest(
            m.INSTALL,
            [f"{self.entry.name}@{name}"],
            force=self.query_one('#force', Checkbox).value,
            pin=pin,
        ))


class PlanScreen(ModalScreen):
    """Shows the run's plan and its options; plans again whenever an option changes."""

    BINDINGS = [Binding('escape', 'dismiss(None)', 'Cancel')]

    def __init__(self, request: RunRequest):
        super().__init__()
        self.request = request
        self.plan = None
        self.methods: list[str] | None = None

    def compose(self) -> ComposeResult:
        request = self.request
        title = {m.INSTALL: 'Install', m.UNINSTALL: 'Uninstall'}[request.command]
        with Vertical(classes='dialog'):
            yield Label(f"{title}: plan", classes='dialog-title')
            with Horizontal(id='plan-options'):
                if request.command == m.INSTALL:
                    yield Checkbox('Install missing dependencies', request.needed, id='needed')
                    yield Checkbox('Force', request.force, id='force')
                else:
                    yield Checkbox('Also remove the repository', request.remove_repo, id='remove_repo')
            if request.single_app:
                yield Select([], prompt='Method', id='method', disabled=True)
            with VerticalScroll(id='plan-scroll'):
                yield Static('Planning…', id='plan-body')
            with Horizontal(classes='dialog-buttons'):
                yield Button('Confirm', id='confirm', variant='success' if request.command == m.INSTALL else 'error', disabled=True)
                yield Button('Cancel', id='cancel')

    def on_mount(self) -> None:
        self.replan()

    @on(Checkbox.Changed)
    def _option(self, event: Checkbox.Changed) -> None:
        setattr(self.request, event.checkbox.id, event.value)
        self.replan()

    @on(Select.Changed, '#method')
    def _method(self, event: Select.Changed) -> None:
        if event.value is Select.BLANK or not self.methods:
            return
        method = None if event.value == self.methods[0] else str(event.value)
        if method != self.request.method:
            self.request.method = method
            self.replan()

    def replan(self) -> None:
        self.query_one('#confirm', Button).disabled = True
        busy = 'Finishing detection…' if self.app.detecting else 'Planning…'
        self.query_one('#plan-body', Static).update(busy)
        self._plan()

    @work(thread=True, exclusive=True, group='plan')
    def _plan(self) -> None:
        from textual.worker import get_current_worker

        worker = get_current_worker()
        request = self.request
        inventory = self.app.inventory
        methods = None
        try:
            with self.app.backend_lock:
                if request.single_app and self.methods is None:
                    methods = install_methods(inventory, inventory.get_app(request.targets[0]))
                if not request.targets:
                    plan = None
                elif request.command == m.INSTALL:
                    inventory.reset_resolutions()
                    plan = inventory.plan_install(
                        request.targets, force=request.force, needed=request.needed, method=request.method,
                    )
                else:
                    plan = inventory.plan_uninstall(request.targets)
        except Exception as exc:
            if not worker.is_cancelled:
                self.app.call_from_thread(self._show_error, ut.error_text(exc))
            return
        if not worker.is_cancelled:
            self.app.call_from_thread(self._show_plan, plan, methods)

    def _show_error(self, message: str) -> None:
        self.query_one('#plan-body', Static).update(Text(f"Unable to plan: {message}", style='red'))

    def _show_methods(self, methods: list[str]) -> None:
        self.methods = methods
        select = self.query_one('#method', Select)
        select.set_options([(method, method) for method in methods])
        if methods:
            select.value = methods[0]
        select.disabled = len(methods) < 2

    def _show_plan(self, plan, methods: list[str] | None = None) -> None:
        if methods is not None and self.methods is None:
            self._show_methods(methods)
        self.plan = plan
        text = Text()
        decided = list(self.request.skipped)
        if plan is not None:
            decided += [(result.name, f"{result.outcome}: {result.reason}") for result in plan.results]
        for name, reason in decided:
            text.append(f"{name}", style='bold')
            text.append(f": {reason}\n", style='yellow')
        entries = plan.entries if plan is not None else []
        if entries:
            if decided:
                text.append('\n')
            verb = 'uninstall' if self.request.command == m.UNINSTALL else 'install'
            text.append(f"Apps to {verb} ({len(entries)}):\n", style='bold')
            for entry in entries:
                text.append(f"  {entry.describe(uninstall=self.request.command == m.UNINSTALL)}\n")
        else:
            text.append('Nothing to do.\n', style='bold')
        warning = plan.warning if plan is not None and entries else []
        if warning:
            text.append('\n')
            for line in warning:
                if line.startswith(' '):
                    text.append(f"  {line.strip()}\n", style='yellow')
                else:
                    text.append(f"[!] {line}\n", style='bold yellow')
        self.query_one('#plan-body', Static).update(text)
        self.query_one('#confirm', Button).disabled = not entries
        if warning:
            # Destructive plans: Enter closes the dialog unless the user moves to Confirm.
            self.query_one('#cancel', Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == 'cancel':
            self.dismiss(None)
        elif event.button.id == 'confirm' and self.plan is not None and self.plan.entries:
            self.dismiss((self.request, self.plan))


class TuiSink(session.Sink):
    """Forwards the events of a run to the run screen; called from the run's threads."""

    class Event(Message):
        def __init__(self, event: session.Event):
            super().__init__()
            self.event = event

    def __init__(self, screen: 'RunScreen'):
        self.screen = screen

    def handle(self, event: session.Event) -> None:
        self.screen.post_message(TuiSink.Event(event))


class RunScreen(Screen):
    """Shows a run as it happens, lets the user cancel it, and ends with its summary."""

    BINDINGS = [
        Binding('ctrl+c', 'cancel_run', 'Cancel the run', priority=True),
        Binding('escape', 'close', 'Close (after the run)'),
    ]

    def __init__(self, request: RunRequest, plan):
        super().__init__()
        self.request = request
        self.plan = plan
        self.run_session = session.Run(request.command)
        self.finished = False
        self.result = None
        self.total = len(plan.entries)
        self.done = 0
        self.started_at: dict[str, float] = {}
        self.read_commands: set[int] = set()

    def compose(self) -> ComposeResult:
        title = 'Uninstalling' if self.request.command == m.UNINSTALL else 'Installing'
        with Vertical(id='run'):
            with Horizontal(classes='bar'):
                yield Label(f"{title} {self.total} app{'s' if self.total != 1 else ''}", id='run-title')
                yield Label('', id='run-progress')
            yield RichLog(id='run-output', wrap=True, markup=True, highlight=False, max_lines=20000)
            yield Static('', id='run-summary')
            with Horizontal(classes='dialog-buttons'):
                yield Button('Cancel', id='cancel-run', variant='error')
                yield Button('Close', id='close-run', disabled=True)

    def on_mount(self) -> None:
        self.app.running = True
        self.execute()

    @work(thread=True, exclusive=True, group='run')
    def execute(self) -> None:
        """Run the confirmed plan through the shared run pipeline."""
        app = self.app
        inventory = app.inventory
        request = self.request
        plan = self.plan

        def runner(prepare):
            if request.command == m.UNINSTALL:
                return inventory.uninstall(
                    plan=plan, confirm=lambda _plan: True, prepare=prepare, remove_repo=request.remove_repo,
                )
            return inventory.install(plan=plan, confirm=lambda _plan: True, prepare=prepare, force=request.force)

        with app.backend_lock:
            result = runs.execute(
                request.command,
                runner,
                inventory=inventory,
                sinks=[TuiSink(self)],
                argv=request.argv(),
                prepare=self._prepare_factory,
                run=self.run_session,
                origin='tui',
            )
        app.call_from_thread(self._finished, result)

    def _prepare_factory(self, credential: elevation.ElevationSession):
        """Return the ``prepare`` hook: obtain the credential with the TUI suspended, so sudo or doas can ask on the terminal."""
        inventory = self.app.inventory

        def prepare(plan) -> None:
            if not (elevation.applies() and elevation.plan_needs_elevation(plan, inventory)):
                return
            if not self.app.call_from_thread(self._suspended_elevation, credential):
                raise RunAborted(credential.reason or elevation.NOT_GRANTED)

        return prepare

    def _suspended_elevation(self, credential: elevation.ElevationSession) -> bool:
        """Suspend the TUI, say which tool needs the password, and start ``credential``; return whether it was granted."""
        try:
            with self.app.suspend():
                print(f"Aplet needs administrator rights for this run ({credential.tool}).", flush=True)
                return credential.start()
        except Exception:
            logger.debug(f"Unable to suspend the TUI for {credential.tool}", exc_info=True)
            return credential.start()

    # Events from the run

    def on_tui_sink_event(self, message: TuiSink.Event) -> None:
        event = message.event
        log = self.query_one('#run-output', RichLog)
        if isinstance(event, session.AppStarted):
            self.started_at[event.name] = time.monotonic()
            method = f" via {event.method}" if event.method else ''
            log.write(Text(f"{self.app.symbols['running']} {event.label}{method}", style='bold'))
            self._progress(event.label)
        elif isinstance(event, session.CommandStarted):
            if event.kind == session.READ and not self.app.verbose:
                self.read_commands.add(event.id)
                return
            if not self.app.quiet:
                for line in render.command_lines(event.command):
                    log.write(Text(f"  {line}", style='cyan'))
        elif isinstance(event, session.OutputLine):
            if event.id in self.read_commands or self.app.quiet:
                return
            log.write(Text(f"  {event.text}", style='dim'))
        elif isinstance(event, session.ActionApplied):
            if not self.app.quiet:
                for line in render.action_lines(event.action, event.params):
                    log.write(Text(f"  {line}", style='cyan'))
        elif isinstance(event, session.LogRecord):
            if event.level in ('WARNING', 'ERROR', 'CRITICAL'):
                style = 'red' if event.level != 'WARNING' else 'yellow'
                log.write(Text(f"  {event.message}", style=style))
        elif isinstance(event, session.AppFinished):
            result = event.result
            started = self.started_at.get(result.name)
            seconds = time.monotonic() - started if started is not None else None
            log.write(Text.from_markup(render.finished_line(result, seconds, color=True)))
            if Outcome(result.outcome) != Outcome.NOT_RUN or result.name in self.started_at:
                self.done += 1
            self._progress(None)

    def _progress(self, current: str | None) -> None:
        text = f"{self.done}/{self.total}"
        if current:
            text += f" · {current}"
        if self.run_session.cancelled and not self.finished:
            text += ' · cancelling…'
        self.query_one('#run-progress', Label).update(text)

    def _finished(self, result) -> None:
        self.finished = True
        self.result = result
        self.app.running = False
        summary = '\n'.join(render.format_summary(result, color=True))
        self.query_one('#run-summary', Static).update(Text.from_markup(summary))
        self.query_one('#cancel-run', Button).display = False
        close = self.query_one('#close-run', Button)
        close.disabled = False
        close.focus()
        self._progress(None)
        if self.request.pin is not None:
            self._save_pin(result)

    @work(exclusive=True, group='pin')
    async def _save_pin(self, result) -> None:
        app_name, version = self.request.pin
        app_result = result.get(app_name) if hasattr(result, 'get') else None
        if app_result is None or Outcome(app_result.outcome) not in (Outcome.SUCCESS, Outcome.INCOMPLETE):
            return
        if not await self.app.config_writable():
            return
        try:
            ut.Config.set_pin(app_name, version)
        except Exception as exc:
            self.notify(f"Unable to pin '{app_name}': {ut.error_text(exc)}", severity='error')
            return
        self.notify(f"Pinned '{app_name}' to '{version}'")

    # Actions

    def action_cancel_run(self) -> None:
        if not self.finished:
            self.run_session.cancel()
            self._progress(None)

    def action_close(self) -> None:
        if not self.finished:
            return
        self.app.pop_screen()
        names = [entry.app.name for entry in self.plan.entries]
        self.app.redetect(names)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == 'cancel-run':
            self.action_cancel_run()
        elif event.button.id == 'close-run':
            self.action_close()
