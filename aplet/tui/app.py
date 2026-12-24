"""The TUI application: screens, global shortcuts, background detection, and problem reporting.

:class:`AppletApp` owns the loaded inventory and the :class:`~aplet.tui.model.CatalogModel`.
One lock (:attr:`AppletApp.backend_lock`) serializes everything that queries
package managers: installed-state detection, plan previews, and runs.
"""

from dataclasses import replace
import logging
import threading

from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widgets import Label, Static

from .. import doctor
from .. import listing
from .. import utils as ut
from ..inventory import AppInventory
from . import model as m
from ..symbols import Symbols
from .version_choices import can_switch
from .widgets import Button


logger = ut.get_logger(__name__)

MIN_WIDTH = 80
MIN_HEIGHT = 24
DETECTION_BATCH = 25

#: Cheatsheet areas, by action name. Actions not listed go to "General".
AREAS = {
    'focus_search': 'Search and filters',
    'filters': 'Search and filters',
    'clear_filters': 'Search and filters',
    'toggle_view': 'Views',
    'toggle_group': 'Views',
    'select': 'Selection',
    'clear_selection': 'Selection',
    'install': 'Apps',
    'uninstall': 'Apps',
    'switch': 'Apps',
    'hide': 'Apps',
    'problems': 'General',
    'refresh': 'General',
    'cheatsheet': 'General',
    'quit': 'General',
    'cancel_run': 'Runs',
    'close': 'Runs',
    'settings': 'General',
    'back': 'Settings',
    'save': 'Settings',
    'discard': 'Settings',
    'add_source': 'Sources',
    'move_up': 'Sources',
    'move_down': 'Sources',
    'toggle_source': 'Sources',
    'unregister': 'Sources',
    'edit_include': 'Patterns',
    'edit_exclude': 'Patterns',
    'reset_hidden': 'Patterns',
    'pick_apps': 'Patterns',
    'apply': 'Patterns',
    'reset': 'Patterns',
    'add_pin': 'Version pins',
    'change_pin': 'Version pins',
    'remove_pin': 'Version pins',
    'preference_up': 'Preference',
    'preference_down': 'Preference',
    'reset_preference': 'Preference',
    'reset_manager': 'Preference',
    'rerun_doctor': 'Doctor',
    'rerun_info': 'System info',
    'info_versions': 'System info',
    'refresh_logs': 'Session logs',
    'edit': 'Editing apps',
    'new_app': 'Editing apps',
    'rename': 'Editing apps',
    'remove': 'Editing apps',
    'compare': 'Overrides',
    'next_section': 'Editor',
    'previous_section': 'Editor',
    'save_app': 'Editor',
    'discard_app': 'Editor',
    'back_editor': 'Editor',
}


def override_of(inventory, name: str):
    """Return the user-override review of ``name``, or ``None`` when it is not a user override."""
    return next((review for review in inventory.override_reviews() if review.name == name), None)


def entry_for_app(inventory, app, *, icon_resolver=None, probe: bool) -> m.CatalogEntry:
    """Return the catalog entry of ``app``: the static view, or the probed one with ``probe``."""
    override = override_of(inventory, app.name)
    if not probe:
        return m.CatalogEntry(
            app.name, listing.build_static_view(inventory, app, icon_resolver=icon_resolver), override=override,
        )
    try:
        view = listing.build_view(inventory, app, icon_resolver=icon_resolver)
    except Exception as exc:  # one broken app must not stop detection
        logger.warning(f"Unable to detect whether '{app.name}' is installed: {ut.error_text(exc)}")
        view = replace(listing.build_static_view(inventory, app, icon_resolver=icon_resolver), detected=True)
        return m.CatalogEntry(app.name, view, override=override)
    switchable = False
    if view.installed:
        try:
            switchable = can_switch(inventory, app, pin=view.pinned_version)
        except Exception:
            logger.debug(f"Unable to list the versions of '{app.name}'", exc_info=True)
    return m.CatalogEntry(app.name, view, switchable=switchable, override=override)


def orphan_entries(inventory) -> list[m.CatalogEntry]:
    """Return the catalog entries of the orphans, with whether Aplet can uninstall each."""
    from ..managers import MANAGERS

    entries = []
    for orphan in listing.build_orphans(inventory.orphans, inventory.excluded_by):
        uninstallable = orphan.method in MANAGERS or inventory.excluded_definition(orphan.name, orphan.source) is not None
        entries.append(m.CatalogEntry(orphan.name, orphan=orphan, orphan_uninstallable=uninstallable))
    return entries


class TuiLogHandler(logging.Handler):
    """Shows warnings and errors logged outside runs as TUI notifications.

    During a run, the run's own log bridge reports them on the run screen,
    so this handler stays quiet.
    """

    def __init__(self, app: 'AppletApp'):
        super().__init__(level=logging.WARNING)
        self._app = app

    def emit(self, record: logging.LogRecord) -> None:
        from .. import session

        if session.current() is not None or self._app.running:
            return
        try:
            message = ut.error_text(Exception(record.getMessage()))
        except Exception:
            return
        severity = 'error' if record.levelno >= logging.ERROR else 'warning'
        try:
            if threading.current_thread() is threading.main_thread():
                self._app.notify(message, severity=severity)
            else:
                self._app.call_from_thread(self._app.notify, message, severity=severity)
        except Exception:
            pass


class TooSmallScreen(Screen):
    """Asks the user to enlarge the terminal."""

    def compose(self) -> ComposeResult:
        yield Static(
            f"Enlarge the terminal to at least {MIN_WIDTH}×{MIN_HEIGHT} cells to use Aplet.",
            id='too-small',
        )


class ProblemsScreen(ModalScreen):
    """Lists the problems found while loading, with their locations and hints."""

    BINDINGS = [Binding('escape', 'dismiss', 'Close')]

    def __init__(self, findings: list[doctor.Finding]):
        super().__init__()
        self.findings = findings

    def compose(self) -> ComposeResult:
        text = Text()
        for finding in self.findings:
            style = 'bold red' if finding.severity == doctor.ERROR else 'bold yellow'
            text.append(f"{finding.severity.upper()} ", style=style)
            text.append(f"{finding.subject}: {finding.message}\n")
            for location in finding.locations:
                text.append(f"    at {location}\n", style='dim')
            if finding.hint:
                text.append(f"    {finding.hint}\n", style='cyan')
        with Vertical(classes='dialog'):
            yield Label(f"Problems found while loading ({len(self.findings)})", classes='dialog-title')
            with VerticalScroll():
                yield Static(text or 'No problems.', id='problems-list')
            with Horizontal(classes='dialog-buttons'):
                yield Button('Close', id='close')

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss()


class CheatsheetScreen(ModalScreen):
    """Lists the shortcuts of the screen below, grouped by area."""

    BINDINGS = [Binding('escape', 'dismiss', 'Close'), Binding('f1', 'dismiss', 'Close', show=False)]

    def __init__(self, bindings: list[tuple[str, str, str]]):
        super().__init__()
        self.entries = bindings

    def compose(self) -> ComposeResult:
        groups: dict[str, list[tuple[str, str]]] = {}
        for area, key, description in self.entries:
            groups.setdefault(area, []).append((key, description))
        text = Text()
        for area in sorted(groups, key=lambda name: (name == 'General', name)):
            text.append(f"{area}\n", style='bold')
            for key, description in groups[area]:
                text.append(f"  {key:<14}", style='cyan')
                text.append(f"{description}\n")
            text.append('\n')
        with Vertical(classes='dialog'):
            yield Label('Keyboard shortcuts', classes='dialog-title')
            with VerticalScroll():
                yield Static(text, id='cheatsheet')
            with Horizontal(classes='dialog-buttons'):
                yield Button('Close', id='close')

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss()


class OverwriteScreen(ModalScreen[str]):
    """Asks whether to reload a config file changed elsewhere or to overwrite it."""

    BINDINGS = [Binding('escape', "dismiss('reload')", 'Reload')]

    def compose(self) -> ComposeResult:
        with Vertical(classes='dialog'):
            yield Label('The config file changed outside Aplet', classes='dialog-title')
            yield Static(
                f"'{ut.Config._display_path(ut.Config.FILE)}' changed since Aplet loaded it.\n"
                'Reload it and discard this change, or overwrite it with this change?'
            )
            with Horizontal(classes='dialog-buttons'):
                yield Button('Reload', id='reload')
                yield Button('Overwrite', id='overwrite')

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id)


class AppletApp(App):
    """Aplet's terminal user interface.

    Args:
        inventory: The loaded catalog.
        verbose: ``-v`` count; with it, run output also shows read-only checks.
        quiet: ``-q``; runs show only progress and the summary.
        symbols: Symbol set; chosen from the output encoding by default.
    """

    TITLE = 'Aplet'
    CSS = """
    Screen { layout: vertical; }
    * { scrollbar-size-vertical: 1; }
    Button.-textual-compact { height: 1; min-width: 8; padding: 0 1; }
    Button.-textual-compact.-style-default { background: $panel; }
    Button.-textual-compact.-style-default:hover { background: $panel-lighten-1; }
    Button.-textual-compact.-style-default.-primary { background: $primary-darken-1; }
    Button.-textual-compact.-style-default.-primary:hover { background: $primary; }
    Button.-textual-compact.-style-default.-success { background: $success-darken-1; }
    Button.-textual-compact.-style-default.-success:hover { background: $success; }
    Button.-textual-compact.-style-default.-error { background: $error-darken-1; }
    Button.-textual-compact.-style-default.-error:hover { background: $error; }
    Button.-textual-compact:focus { text-style: bold reverse; }
    Input.-textual-compact { background: $panel; padding: 0 1; }
    Input.-textual-compact:focus { background: $panel-lighten-1; }
    Select.-textual-compact > SelectCurrent { background: $panel; padding: 0 1; }
    Select.-textual-compact:focus > SelectCurrent { background: $panel-lighten-1; }
    Checkbox.-textual-compact { background: transparent; }
    Checkbox.-textual-compact:focus { border: none; }
    .bar { height: 1; align: left middle; padding: 0 1; margin-bottom: 1; }
    .bar Label { padding: 0 1 0 0; }
    #nav-bar, #detail-bar { height: 3; margin-bottom: 0; }
    #logo { width: 1fr; height: 3; color: $accent; text-style: bold; }
    #nav-bar Button, Button#back { min-width: 4; border: none; background: transparent; }
    #nav-bar Button { height: 3; }
    #nav-bar Button:hover, Button#back:hover { background: $panel; }
    #nav-bar Button:focus, Button#back:focus { background: $panel; text-style: bold; }
    SettingsScreen #main, AppEditorScreen #main { padding-top: 1; }
    #main { height: 1fr; }
    #nav { width: 1fr; min-width: 36; max-width: 60; }
    #detail { width: 3fr; }
    #nav-title { width: 1fr; text-style: bold; }
    #detail-title { width: auto; min-width: 6; max-width: 60%; text-style: bold; text-wrap: nowrap; text-overflow: ellipsis; }
    #detail-homepage { width: 1fr; min-width: 0; color: $text-muted; text-wrap: nowrap; text-overflow: ellipsis; }
    #detail-homepage:hover { color: $accent; }
    #detail-bar Button.action { min-width: 3; width: auto; }
    #detail-bar.-narrow Button.action { padding: 0; }
    Button.icon { min-width: 5; width: auto; }
    Button.icon.-textual-compact { min-width: 3; }
    Button.action { margin-left: 1; }
    Button.badge { color: $warning; }
    #search-row { height: 2; padding: 0 1 1 1; }
    #search-row Button { margin-left: 1; }
    #search { width: 1fr; }
    #catalog { width: 1fr; height: 1fr; }
    #catalog.-tree { padding-left: 1; }
    .panel {
        background: transparent; border: round $panel-lighten-2;
        border-title-color: $text-muted; border-title-style: bold;
        border-subtitle-color: $text-muted; border-subtitle-align: right;
    }
    .panel:focus, .panel:focus-within { border: round $accent; border-title-color: $accent; background-tint: $foreground 0%; }
    OptionList.panel, VerticalScroll.panel { padding: 0 1; }
    TextArea.panel { padding: 0 1; }
    .panel > .tree--cursor, .panel > .option-list--option-highlighted { color: $foreground; background: $primary 15%; text-style: none; }
    .panel:focus > .tree--cursor, .panel:focus > .option-list--option-highlighted { color: $foreground; background: $primary 30%; text-style: bold; }
    .panel > .tree--highlight-line, .panel > .option-list--option-hover { background: $panel 60%; }
    .panel > .tree--guides, .panel > .tree--guides-hover { color: $panel-lighten-2; }
    .panel > .tree--guides-selected { color: $primary 60%; }
    .panel:focus > .tree--guides, .panel:focus > .tree--guides-hover { color: $panel-lighten-2; }
    .panel:focus > .tree--guides-selected { color: $primary; }
    .nav-panel { height: 1fr; margin: 0 1 1 1; }
    Tree.nav-panel { padding: 0; }
    .callout { height: auto; margin-bottom: 1; padding: 0 1; border-left: thick $warning; background: $warning 10%; }
    .callout.-error { border-left: thick $error; background: $error 10%; }
    .pane-toolbar { height: 1; margin-bottom: 1; }
    .pane-toolbar Button.-textual-compact.-style-default { min-width: 0; width: auto; padding: 0; margin-right: 1; background: transparent; }
    .pane-toolbar Button.-textual-compact.-style-default:hover { background: $panel; }
    .pane-toolbar Button.-textual-compact.-style-default.-danger { color: $text-error; }
    .pane-toolbar Button.-textual-compact.-style-default.-danger:hover { background: $error 25%; }
    .pane-toolbar Select { width: 1fr; max-width: 36; margin-right: 1; }
    .pane-label { width: auto; padding: 0 1 0 0; text-style: bold; }
    .pane-origin { width: auto; height: 1; padding: 0 1; }
    #detail-body { height: 1fr; }
    #detail-empty { height: 1fr; content-align: center middle; color: $text-muted; }
    #detail-scroll { height: 1fr; padding: 0 2; }
    #detail-meta { margin-bottom: 1; }
    #detail-category { text-style: bold; }
    #detail-description { height: auto; margin-bottom: 1; }
    .detail-columns { height: auto; }
    .detail-column { width: 1fr; height: auto; }
    .detail-column:first-child { margin-right: 3; }
    .detail-columns.-narrow { layout: vertical; }
    .detail-columns.-narrow > .detail-column:first-child { margin-right: 0; }
    .detail-section { height: auto; margin-bottom: 1; }
    .detail-section-title { width: 1fr; text-style: bold; color: $accent; border-bottom: solid $panel-lighten-2; }
    .detail-section.-warning .detail-section-title { color: $warning; }
    .detail-section-body { height: auto; }
    #too-small { width: 100%; height: 100%; content-align: center middle; }
    ModalScreen { align: center middle; }
    .dialog { width: 80%; max-width: 110; height: auto; max-height: 90%; border: round $primary; background: $surface; padding: 1 2; }
    .dialog.wide { width: 95%; max-width: 160; }
    .dialog-title { text-style: bold; padding-bottom: 1; }
    .dialog-buttons { height: 1; align: right middle; margin-top: 1; }
    .dialog-buttons Button { margin-left: 1; }
    .dialog VerticalScroll { height: auto; max-height: 60vh; }
    #filter-columns { height: 1fr; }
    .filter-column { width: 1fr; height: 1fr; margin-right: 1; }
    #filter-short { margin-right: 0; }
    .filter-column SelectionList { height: 1fr; border: round $panel-lighten-2; padding: 0; }
    .filter-column SelectionList:focus { border: round $primary; }
    #filter-short SelectionList { height: auto; margin-bottom: 1; }
    .filter-title { text-style: bold; padding-left: 1; }
    .dialog > Input, .dialog > Select, .dialog > OptionList, .dialog > SelectionList, .dialog > Checkbox,
    #plan-options { margin-bottom: 1; }
    #plan-options { height: auto; }
    #plan-options Checkbox { margin-right: 2; }
    #versions { height: auto; max-height: 14; }
    #picker-note { color: $warning; }
    #run { height: 1fr; }
    #run-title { width: 1fr; text-style: bold; }
    #run-output { height: 1fr; border: round $panel-lighten-2; }
    #run-summary { height: auto; max-height: 40%; padding: 0 1; }
    #settings-nav { width: 24; }
    #settings-bar #nav-title { width: auto; }
    #settings-error { margin: 0 1; }
    #settings-actions { height: 1; align: center middle; margin: 1 0; }
    #settings-actions Button { min-width: 10; margin: 0 1; }
    #settings-panes { width: 1fr; }
    #panes { height: 1fr; }
    #panes > Vertical { padding: 0 1; }
    #panes OptionList { margin-bottom: 1; }
    #editor-nav { width: 26; }
    #editor-bar { margin-bottom: 0; }
    #editor-bar #nav-title { width: auto; }
    #editor-modified, .modified-mark { width: auto; color: $warning; padding: 0 0 0 1; }
    #editor-target { height: 1; padding: 0 1 0 6; margin-bottom: 1; color: $text-muted; text-overflow: ellipsis; }
    #editor-error { height: auto; max-height: 6; padding: 0 1; }
    #editor-panes { width: 1fr; }
    #editor-switcher { height: 1fr; }
    #editor-switcher > VerticalScroll, #editor-switcher > Vertical { padding: 0 1; }
    #editor-notice { height: auto; margin: 1 1; padding: 0 1; border-left: thick $warning; background: $warning 10%; }
    #editor-notice-text { width: 1fr; height: auto; }
    #editor-notice Button { margin-left: 1; min-width: 8; width: auto; }
    SectionHeader { height: auto; padding: 0 1; border-bottom: solid $panel-lighten-2; }
    /* A fixed height here makes Textual size the header from the help's full height, ignoring its max-height. */
    SectionHeader .section-bar { height: auto; margin-bottom: 1; }
    SectionHeader .section-title { width: auto; text-style: bold; color: $accent; }
    SectionHeader Button.section-info.-textual-compact { min-width: 3; margin-left: 1; background: transparent; color: $text-muted; }
    SectionHeader Button.section-info.-textual-compact:hover { background: $panel; color: $text; }
    SectionHeader.-open Button.section-info.-textual-compact { color: $accent; }
    SectionHeader .section-help { display: none; height: auto; max-height: 30vh; margin-bottom: 1; }
    SectionHeader.-open .section-help { display: block; }
    SectionHeader .section-help-text { height: auto; color: $text-muted; }
    .form-row { height: auto; }
    .form-row > .form-field { width: 1fr; }
    .form-row > .form-field:first-child { margin-right: 3; }
    .general-form.-narrow .form-row { layout: vertical; }
    .general-form.-narrow .form-row > .form-field:first-child { margin-right: 0; }
    .form-field { height: auto; padding-bottom: 1; }
    .form-field.-focused .field-label { color: $accent; }
    .field-label { padding-top: 1; text-style: bold; }
    .form-field .field-label { padding-top: 0; }
    .field-help { display: none; height: auto; color: $text-muted; }
    .form-field.-focused .field-help { display: block; }
    .field-text { height: 3; background: $panel; }
    .field-text:focus { background: $panel-lighten-1; }
    .field-error { color: $error; height: auto; }
    .field-error.empty { display: none; }
    .yaml-text { height: 1fr; min-height: 8; }
    #version-rows { height: auto; }
    .version-columns { height: 1; color: $text-muted; text-style: bold; }
    .version-columns Label { width: 1fr; padding: 0 1; }
    .version-columns .version-spacer { width: 5; padding: 0; }
    .version-row { height: 1; margin-bottom: 1; }
    .version-row Input { width: 1fr; }
    .version-row Button { min-width: 5; width: auto; }
    #rename-preview { height: auto; max-height: 50vh; }
    .compare-columns { height: 1fr; }
    .compare-pane { width: 1fr; height: 1fr; border: round $panel-lighten-2; }
    .dialog.full { width: 98%; max-width: 200; height: 90%; }
    #layers { height: auto; max-height: 12; }
    #layer-details { height: 1fr; }
    #pins { height: auto; max-height: 70%; }
    #preference { height: 1fr; }
    .report-scroll { height: 1fr; }
    #logs { height: auto; max-height: 10; }
    #log-text { height: 1fr; background: transparent; }
    #pin-versions { height: auto; max-height: 14; }
    .hint { color: $text-muted; width: 1fr; height: auto; }
    .pattern-columns { height: auto; max-height: 70vh; }
    .pattern-input { width: 1fr; height: auto; margin-right: 1; }
    .pattern-text { height: 12; background: transparent; }
    .pattern-errors { height: auto; }
    .pattern-preview { width: 1fr; height: 18; }
    #hidden-editor-box { height: 1fr; }
    #hidden-editor .pattern-columns { max-height: 100%; }
    #picker-list { height: auto; max-height: 50vh; }
    """
    BINDINGS = [
        Binding('f1', 'cheatsheet', 'Shortcuts'),
        Binding('f5', 'refresh', 'Refresh'),
        Binding('q', 'quit', 'Quit'),
        Binding('ctrl+q', 'quit', 'Quit', show=False, priority=True),
    ]

    def __init__(self, inventory: AppInventory, *, verbose: int = 0, quiet: bool = False, symbols: Symbols | None = None):
        super().__init__()
        self.inventory = inventory
        self.verbose = verbose
        self.quiet = quiet
        self.symbols = symbols or Symbols()
        self.icons = ut.IconResolver()
        self.model = m.CatalogModel()
        self.problems: list[doctor.Finding] = []
        self.running = False
        self.backend_lock = threading.Lock()
        self.detecting = False
        self.versions_pending: set[str] = set()
        self.editable: dict[str, str | None] = {}
        self.help_open = True  # the section help of the app editor and Settings, kept for the session
        self._log_handler: TuiLogHandler | None = None

    # Lifecycle

    def on_mount(self) -> None:
        from .catalog import CatalogScreen

        self._log_handler = TuiLogHandler(self)
        logging.getLogger().addHandler(self._log_handler)
        self.load_entries()
        self.push_screen(CatalogScreen())
        self.detect()
        self._check_size(self.size.width, self.size.height)

    def on_unmount(self) -> None:
        if self._log_handler is not None:
            logging.getLogger().removeHandler(self._log_handler)

    def on_resize(self, event) -> None:
        self._check_size(event.size.width, event.size.height)

    def _check_size(self, width: int, height: int) -> None:
        small = width < MIN_WIDTH or height < MIN_HEIGHT
        showing = isinstance(self.screen, TooSmallScreen)
        if small and not showing:
            self.push_screen(TooSmallScreen())
        elif not small and showing:
            self.pop_screen()

    # Catalog data

    def load_entries(self) -> None:
        """Fill the model with static entries and the orphans, and collect the loading problems."""
        from ..inventory_file import editable_layers

        try:
            self.editable = editable_layers(self.inventory)
        except Exception:  # an unreadable config never blocks the catalog
            logger.debug('Unable to tell which inventories are editable', exc_info=True)
            self.editable = {}
        entries = [entry_for_app(self.inventory, app, icon_resolver=self.icons, probe=False) for app in self.inventory.apps]
        entries.extend(orphan_entries(self.inventory))
        self.model.set_entries(entries)
        self.problems = doctor.load_problems(self.inventory)

    @work(thread=True, exclusive=True, group='detect')
    def detect(self) -> None:
        """Detect which apps are installed, posting the rows in batches as they become known."""
        from textual.worker import get_current_worker

        worker = get_current_worker()
        self.detecting = True
        self.call_from_thread(self.catalog_changed)
        try:
            with self.backend_lock:
                apps = list(self.inventory.apps)
                try:
                    self.inventory.prefetch_install_state(apps)
                except Exception:
                    logger.debug('Unable to prefetch the install state', exc_info=True)
                batch: list[m.CatalogEntry] = []
                for app in apps:
                    if worker.is_cancelled:
                        return
                    batch.append(entry_for_app(self.inventory, app, icon_resolver=self.icons, probe=True))
                    if len(batch) >= DETECTION_BATCH:
                        self.call_from_thread(self.apply_entries, batch)
                        batch = []
                if batch:
                    self.call_from_thread(self.apply_entries, batch)
        finally:
            self.detecting = False
            if not worker.is_cancelled:
                self.call_from_thread(self.catalog_changed)

    @work(thread=True, group='redetect')
    def redetect(self, names: list[str]) -> None:
        """Detect the state of ``names`` again (after a run), and refresh the orphans."""
        with self.backend_lock:
            entries = [
                entry_for_app(self.inventory, app, icon_resolver=self.icons, probe=True)
                for app in (self.inventory.get_app(name) for name in names)
                if app is not None
            ]
            orphans = orphan_entries(self.inventory)
        self.call_from_thread(self._apply_redetected, entries, orphans)

    def request_versions(self, name: str) -> None:
        """Detect the installed versions of ``name`` in the background, once until its entry changes."""
        if name in self.versions_pending:
            return
        entry = self.model.get(name)
        if entry is None or entry.view is None:
            return
        self.versions_pending.add(name)
        self.detect_versions(name, entry.view)

    @work(thread=True, group='versions')
    def detect_versions(self, name: str, view) -> None:
        """Detect the installed versions of ``name`` (whose entry shows ``view``) and post them."""
        versions: tuple = ()
        with self.backend_lock:
            app = self.inventory.get_app(name)
            if app is not None:
                try:
                    versions = tuple(self.inventory.installed_versions(app, installed=view.installed))
                except Exception as exc:  # the details show "unknown" rather than fail
                    logger.debug(f"Unable to detect the installed versions of '{name}': {ut.error_text(exc)}")
        self.call_from_thread(self._apply_versions, name, view, versions)

    def _apply_versions(self, name: str, view, versions: tuple) -> None:
        """Store ``versions`` in the entry of ``name`` unless it changed meanwhile, and redraw its details."""
        from .catalog import CatalogScreen

        self.versions_pending.discard(name)
        entry = self.model.get(name)
        if entry is None or entry.view is not view:
            return
        self.model.update(replace(entry, view=replace(view, installed_versions=versions)))
        for screen in self.screen_stack:
            if isinstance(screen, CatalogScreen) and screen.highlighted == name:
                screen.show_details()

    def _apply_redetected(self, entries: list[m.CatalogEntry], orphans: list[m.CatalogEntry]) -> None:
        for name in [name for name, entry in self.model.entries.items() if entry.is_orphan]:
            del self.model.entries[name]
            self.model.selected.discard(name)
        self.apply_entries([*entries, *orphans])

    def apply_entries(self, entries: list[m.CatalogEntry]) -> None:
        for entry in entries:
            self.model.update(entry)
        self.catalog_changed()

    def catalog_changed(self) -> None:
        """Tell the catalog screen to redraw from the model."""
        from .catalog import CatalogScreen

        for screen in self.screen_stack:
            if isinstance(screen, CatalogScreen):
                screen.refresh_catalog()

    # Actions

    def action_cheatsheet(self) -> None:
        if isinstance(self.screen, CheatsheetScreen):
            self.pop_screen()
            return
        seen: set[str] = set()
        entries: list[tuple[str, str, str]] = []
        for key, active in self.screen.active_bindings.items():
            binding = active.binding
            if not binding.description or binding.action in seen and binding.key != key:
                continue
            action = binding.action.split('(')[0].rsplit('.', 1)[-1]
            if action not in AREAS:
                continue  # widget internals such as cursor movement
            seen.add(binding.action)
            entries.append((AREAS[action], self.get_key_display(binding), binding.description))
        self.push_screen(CheatsheetScreen(entries))

    def action_settings(self) -> None:
        """Open Settings above the catalog."""
        from .settings import SettingsScreen

        if self.running or self.settings_screen() is not None:
            return
        self.push_screen(SettingsScreen())

    def action_problems(self) -> None:
        self.push_screen(ProblemsScreen(self.problems))

    def settings_screen(self):
        """Return the open Settings screen, or ``None``."""
        from .settings import SettingsScreen

        return next((screen for screen in self.screen_stack if isinstance(screen, SettingsScreen)), None)

    def editor_screen(self):
        """Return the open app editor, or ``None``."""
        from .editor import AppEditorScreen

        return next((screen for screen in self.screen_stack if isinstance(screen, AppEditorScreen)), None)

    def _unsaved_screens(self) -> list:
        """Return the screens holding unsaved changes (the app editor, Settings), topmost first."""
        return [
            screen for screen in reversed(self.screen_stack)
            if getattr(screen, 'has_unsaved_changes', None) is not None and screen.has_unsaved_changes()
        ]

    async def action_quit(self) -> None:
        if self.running:
            self.notify('A run is in progress: wait for it to end, or cancel it first', severity='warning')
            return
        screens = self._unsaved_screens()
        if screens:
            self._leave_screens_then(screens, lambda: self.exit(0))
            return
        self.exit(0)

    def action_refresh(self) -> None:
        if self.running:
            return
        screens = self._unsaved_screens()
        if screens:
            self._leave_screens_then(screens, self.refresh_all)
            return
        self.refresh_all()

    @work(exclusive=True, group='settings-leave')
    async def _leave_screens_then(self, screens, then) -> None:
        """Ask what to do with the unsaved changes of each screen, then call ``then`` unless the user stays."""
        for screen in screens:
            if not await screen.confirm_leave():
                return
        then()

    def refresh_all(self) -> None:
        """Load the configuration and the inventories again, and detect again, without asking anything."""
        self.workers.cancel_group(self, 'detect')
        self.reload()

    @work(thread=True, exclusive=True, group='reload')
    def reload(self) -> None:
        """Load the configuration and the inventories again, then detect again."""
        with self.backend_lock:
            try:
                ut.Config.load()
                inventory = AppInventory().load(quiet=True)
            except ut.ConfigError as exc:
                self.call_from_thread(
                    self.notify, f"Invalid config file: {exc.reason}. Fix it with 'aplet conf'", severity='error',
                )
                return
            except Exception as exc:
                self.call_from_thread(self.notify, f"Unable to reload: {ut.error_text(exc)}", severity='error')
                return
        self.inventory = inventory
        self.call_from_thread(self._after_reload)

    def _after_reload(self) -> None:
        self.load_entries()
        self.catalog_changed()
        self.detect()
        settings = self.settings_screen()
        if settings is not None:
            settings.inventory_reloaded()

    def refresh_hidden(self) -> None:
        """Match ``HIDDEN_APPS`` again after it changed, and redraw."""
        self.inventory.refresh_hidden()
        for entry in list(self.model.entries.values()):
            if entry.view is not None:
                hidden_by = self.inventory.hidden_by(entry.name)
                if hidden_by != entry.view.hidden_by:
                    self.model.update(replace(entry, view=replace(entry.view, hidden_by=hidden_by)))
        self.catalog_changed()

    async def config_writable(self) -> bool:
        """Return whether the user config file may be written now, asking when it changed elsewhere.

        Choosing reload loads the file again (and the catalog), and returns
        ``False``: the pending change is discarded.
        """
        if not ut.Config.user_file_changed():
            return True
        answer = await self.push_screen_wait(OverwriteScreen())
        if answer == 'overwrite':
            return True
        self.refresh_all()
        return False
