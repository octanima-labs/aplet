"""Settings: inventory sources and their filters, hidden apps, pins, preference, and diagnostics.

:class:`SettingsScreen` is pushed above the catalog, which keeps its state
until the user comes back. Every change goes to a :class:`~aplet.tui.draft.ConfigDraft`
and stays pending until saved; :meth:`SettingsScreen.save` writes them all at
once. Leaving Settings, quitting, or refreshing with pending changes asks
first (:meth:`SettingsScreen.confirm_leave`).
"""

from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen, Screen
from textual.widgets import ContentSwitcher, Label, OptionList, Static
from textual.widgets.option_list import Option

from .. import utils as ut
from ..inventory_file import InventoryFile
from . import draft as d
from .catalog import is_web_url
from .editor import help_renderable
from .settings_help import SETTINGS_HELP
from .theme import color
from .settings_panes import DoctorPane, HiddenPane, InfoPane, InventoriesPane, LogsPane, PinsPane, PreferencePane
from .widgets import Button, SectionHeader


#: Sections in navigation order: ``(id, title, pane class)``.
SECTIONS = (
    (d.INVENTORIES_SECTION, 'Inventories', InventoriesPane),
    (d.HIDDEN_SECTION, 'Hidden apps', HiddenPane),
    (d.PINS_SECTION, 'Version pins', PinsPane),
    (d.PREFERENCE_SECTION, 'Preference', PreferencePane),
    ('doctor', 'Doctor', DoctorPane),
    ('info', 'System info', InfoPane),
    ('logs', 'Session logs', LogsPane),
)

#: Section of each section-specific action; others apply everywhere.
ACTION_SECTIONS = {
    'add_source': d.INVENTORIES_SECTION,
    'new_app': d.INVENTORIES_SECTION,
    'move_up': d.INVENTORIES_SECTION,
    'move_down': d.INVENTORIES_SECTION,
    'toggle_source': d.INVENTORIES_SECTION,
    'unregister': d.INVENTORIES_SECTION,
    'edit_include': d.INVENTORIES_SECTION,
    'edit_exclude': d.INVENTORIES_SECTION,
    'reset_hidden': d.HIDDEN_SECTION,
    'add_pin': d.PINS_SECTION,
    'change_pin': d.PINS_SECTION,
    'remove_pin': d.PINS_SECTION,
    'preference_up': d.PREFERENCE_SECTION,
    'preference_down': d.PREFERENCE_SECTION,
    'reset_preference': d.PREFERENCE_SECTION,
    'reset_manager': d.PREFERENCE_SECTION,
    'reset_elevation': d.PREFERENCE_SECTION,
    'rerun_doctor': 'doctor',
    'rerun_info': 'info',
    'info_versions': 'info',
    'refresh_logs': 'logs',
}


class UnsavedChangesScreen(ModalScreen[str]):
    """Asks what to do with pending changes: ``save``, ``discard``, or ``stay``."""

    BINDINGS = [Binding('escape', "dismiss('stay')", 'Stay')]

    def __init__(
        self,
        message: str = 'Your settings have changes that are not saved yet.',
        *,
        save: str = 'Save all',
        discard: str = 'Discard all',
    ):
        super().__init__()
        self.message = message
        self.save_label = save
        self.discard_label = discard

    def compose(self) -> ComposeResult:
        with Vertical(classes='dialog'):
            yield Label('Unsaved changes', classes='dialog-title')
            yield Static(self.message)
            with Horizontal(classes='dialog-buttons'):
                yield Button(self.save_label, id='save', variant='success')
                yield Button(self.discard_label, id='discard')
                yield Button('Stay', id='stay')

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id)


class SettingsScreen(Screen):
    """Settings: the sections in the navigation column, the selected one in the main panel."""

    BINDINGS = [
        Binding('escape', 'back', 'Back to the catalog'),
        Binding('ctrl+s', 'save', 'Save all changes'),
        Binding('ctrl+r', 'discard', 'Discard all changes'),
        Binding('f2', 'toggle_help', 'Show or hide the help'),
        Binding('a', 'add_source', 'Register a source'),
        Binding('plus', 'add_source', 'Register a source', show=False),
        Binding('shift+up', 'move_up', 'Move the source up'),
        Binding('shift+down', 'move_down', 'Move the source down'),
        Binding('space', 'toggle_source', 'Enable/disable the source'),
        Binding('x', 'unregister', 'Unregister your source'),
        Binding('i', 'edit_include', 'Edit include patterns'),
        Binding('e', 'edit_exclude', 'Edit exclude patterns'),
        Binding('ctrl+t', 'reset_hidden', 'Reset hidden apps'),
        Binding('a', 'add_pin', 'Add a pin'),
        Binding('c', 'change_pin', 'Change the pin'),
        Binding('x', 'remove_pin', 'Remove your pin'),
        Binding('shift+up', 'preference_up', 'Move the method up'),
        Binding('shift+down', 'preference_down', 'Move the method down'),
        Binding('r', 'reset_preference', 'Reset the method order'),
        Binding('t', 'reset_manager', 'Reset the default manager'),
        Binding('e', 'reset_elevation', 'Reset the elevation tool'),
        Binding('r', 'rerun_doctor', 'Run doctor again'),
        Binding('r', 'rerun_info', 'Collect system info again'),
        Binding('v', 'info_versions', 'Include manager versions'),
        Binding('r', 'refresh_logs', 'List the logs again'),
        Binding('n', 'new_app', 'New app in this inventory'),
    ]

    def __init__(self):
        super().__init__()
        self.section = d.INVENTORIES_SECTION
        self.draft = d.ConfigDraft.load()
        self.error: str | None = None
        try:
            self.preview = self.draft.preview()
        except (TypeError, ValueError) as exc:  # the file changed since it was loaded
            self.error = ut.error_text(exc)
            self.preview = ut.ConfigPreview(dict(ut.Config.data), {})
        self.invalid: set[str] = set()
        self._discard_on_reload = False
        self._debounce = None

    def compose(self) -> ComposeResult:
        symbols = self.app.symbols
        with Horizontal(id='main'):
            with Vertical(id='settings-nav'):
                with Horizontal(classes='bar', id='settings-bar'):
                    yield Button(symbols['back'], id='back', classes='icon', tooltip='Back to the catalog (escape)')
                    yield Label('Settings', id='nav-title')
                    yield Label(symbols['modified'], id='settings-modified', classes='modified-mark')
                sections = OptionList(
                    *(Option(title, id=section) for section, title, _ in SECTIONS), id='sections', classes='panel nav-panel',
                )
                sections.border_title = 'Sections'
                yield sections
                yield Static('', id='settings-error', classes='callout -error')
                with Horizontal(id='settings-actions'):
                    yield Button('Save', id='save', variant='success', tooltip='Save all changes (ctrl+s)')
                    yield Button('Discard', id='discard', tooltip='Discard all changes (ctrl+r)')
            with Vertical(id='settings-panes'):
                yield SectionHeader(
                    self._title(self.section), help_renderable(SETTINGS_HELP[self.section]), open=self.app.help_open,
                    toggle_tooltip='Show or hide the help (f2)', id='section-header',
                )
                with ContentSwitcher(id='panes', initial=f'pane-{self.section}'):
                    for section, _title, pane in SECTIONS:
                        yield pane(id=f'pane-{section}')

    @staticmethod
    def _title(section: str) -> str:
        return next(title for name, title, _pane in SECTIONS if name == section)

    def on_mount(self) -> None:
        self.query_one('#sections', OptionList).focus()
        self.draft_changed()
        self.pane().activated()

    # Panes

    def pane(self, section: str | None = None):
        return self.query_one(f'#pane-{section or self.section}')

    @on(OptionList.OptionHighlighted, '#sections')
    def _section(self, event: OptionList.OptionHighlighted) -> None:
        if event.option.id != self.section:
            self.show_section(event.option.id)

    def show_section(self, section: str) -> None:
        """Show ``section`` in the main panel."""
        self.section = section
        sections = self.query_one('#sections', OptionList)
        index = next(i for i, (name, _title, _pane) in enumerate(SECTIONS) if name == section)
        if sections.highlighted != index:
            sections.highlighted = index
        self.query_one(SectionHeader).show(self._title(section), help_renderable(SETTINGS_HELP[section]))
        self.query_one('#panes', ContentSwitcher).current = f'pane-{section}'
        self.pane().activated()
        self.refresh_bindings()

    def action_toggle_help(self) -> None:
        self.query_one(SectionHeader).toggle()

    @on(SectionHeader.Toggled)
    def _help_toggled(self, event: SectionHeader.Toggled) -> None:
        self.app.help_open = event.open

    def action_open_url(self, url: str) -> None:
        """Open the documentation link of the help in the browser."""
        if is_web_url(url):
            self.app.open_url(url)

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        section = ACTION_SECTIONS.get(action)
        return section is None or section == self.section

    # Draft

    def set_invalid(self, key: str, invalid: bool) -> None:
        """Mark a field as holding invalid text, which blocks saving."""
        (self.invalid.add if invalid else self.invalid.discard)(key)
        self._update_actions()

    def draft_changed(self, *, debounce: bool = False) -> None:
        """Validate the draft as a whole, then redraw the navigation and the current pane.

        With ``debounce``, the validation waits until typing pauses.
        """
        if debounce:
            if self._debounce is not None:
                self._debounce.stop()
            self._debounce = self.set_timer(0.3, self.draft_changed)
            self._update_actions()
            return
        try:
            self.preview = self.draft.preview()
            self.error = None
        except (TypeError, ValueError) as exc:
            self.error = ut.error_text(exc)
        self._update_nav()
        self._update_actions()
        self.pane().refresh_view()

    def _update_nav(self) -> None:
        pending = self.draft.pending_sections()
        mark = self.app.symbols['modified']
        warning = color(self.app, 'warning') or 'yellow'
        option_list = self.query_one('#sections', OptionList)
        for index, (section, title, _pane) in enumerate(SECTIONS):
            label = Text(title)
            if section in pending:
                label.append(f" {mark}", style=warning)
            option_list.replace_option_prompt_at_index(index, label)

    def _update_actions(self) -> None:
        dirty = self.draft.dirty
        error = self.error or ('Fix the invalid patterns to save' if self.invalid else None)
        notice = self.query_one('#settings-error', Static)
        notice.update(error or '')
        notice.display = error is not None
        self.query_one('#settings-modified').display = dirty
        self.query_one('#save', Button).disabled = not dirty or error is not None
        self.query_one('#discard', Button).disabled = not dirty

    def reload_draft(self) -> None:
        """Start again from the configuration as loaded, dropping pending changes."""
        self.draft = d.ConfigDraft.load()
        self.invalid.clear()
        self.query_one(InventoriesPane).invalidate()
        self.draft_changed()
        self.query_one(HiddenPane).rebuild()

    def inventory_reloaded(self) -> None:
        """Called after the configuration and the inventories were loaded again."""
        self.query_one(InventoriesPane).invalidate()
        if self._discard_on_reload or not self.draft.dirty:
            self._discard_on_reload = False
            self.reload_draft()
        else:
            self.draft_changed()
        for pane in (self.query_one(DoctorPane), self.query_one(InfoPane)):
            pane.loaded = False
        if self.section in ('doctor', 'info'):
            self.pane().activated()

    # Saving

    async def save(self) -> bool:
        """Write every pending change, then load the configuration and the inventories again.

        Returns:
            Whether the changes were saved (or there were none).
        """
        if not self.draft.dirty:
            return True
        if self.invalid or self.error:
            self.notify(self.error or 'Fix the invalid patterns before saving', severity='error')
            return False
        if not await self.app.config_writable():
            self._discard_on_reload = True  # the reload the user chose drops these changes
            return False
        changes = self.draft.changes()
        try:
            ut.Config.preview(changes)
        except (TypeError, ValueError) as exc:
            self.notify(f"Unable to save: {ut.error_text(exc)}", severity='error')
            return False
        created = []
        try:
            for path in self.draft.new_files.values():
                if not path.exists():
                    InventoryFile.create(path)
                    created.append(path)
            ut.Config.save_changes(changes)
        except Exception as exc:
            for path in created:
                try:
                    path.unlink()
                except OSError:
                    pass
            self.notify(f"Unable to save the configuration: {ut.error_text(exc)}", severity='error')
            return False
        self.reload_draft()
        self.app.refresh_all()
        self.notify('Settings saved')
        return True

    def discard(self) -> None:
        """Drop every pending change."""
        self.reload_draft()

    def has_unsaved_changes(self) -> bool:
        """Whether Settings holds changes that are not saved yet."""
        return self.draft.dirty

    async def confirm_leave(self) -> bool:
        """Return whether Settings may be left, asking first when changes are pending.

        Must run in a worker, as it may wait for the user's answer.
        """
        if not self.draft.dirty:
            return True
        answer = await self.app.push_screen_wait(UnsavedChangesScreen())
        if answer == 'save':
            return await self.save()
        if answer == 'discard':
            self.discard()
            return True
        return False

    # Actions

    @work(exclusive=True, group='settings-leave')
    async def action_back(self) -> None:
        if await self.confirm_leave():
            self.app.pop_screen()

    @work(exclusive=True, group='settings-save')
    async def action_save(self) -> None:
        await self.save()

    def action_discard(self) -> None:
        if self.draft.dirty:
            self.discard()
            self.notify('Changes discarded')

    def on_button_pressed(self, event: Button.Pressed) -> None:
        handlers = {'back': self.action_back, 'save': self.action_save, 'discard': self.action_discard}
        handler = handlers.get(event.button.id)
        if handler is not None:
            event.stop()
            handler()

    def action_add_source(self) -> None:
        self.pane().add_source()

    def action_new_app(self) -> None:
        self.pane().new_app()

    def action_move_up(self) -> None:
        self.pane().move(+1)

    def action_move_down(self) -> None:
        self.pane().move(-1)

    def action_toggle_source(self) -> None:
        self.pane().toggle()

    def action_unregister(self) -> None:
        self.pane().unregister()

    def action_edit_include(self) -> None:
        self.pane().edit_patterns('include')

    def action_edit_exclude(self) -> None:
        self.pane().edit_patterns('exclude')

    def action_reset_hidden(self) -> None:
        self.pane().reset()

    def action_add_pin(self) -> None:
        self.pane().add()

    def action_change_pin(self) -> None:
        self.pane().change()

    def action_remove_pin(self) -> None:
        self.pane().remove()

    def action_preference_up(self) -> None:
        self.pane().move(-1)

    def action_preference_down(self) -> None:
        self.pane().move(+1)

    def action_reset_preference(self) -> None:
        self.pane().reset_order()

    def action_reset_manager(self) -> None:
        self.pane().reset_manager()

    def action_reset_elevation(self) -> None:
        self.pane().reset_elevation()

    def action_rerun_doctor(self) -> None:
        self.pane().run_report()

    def action_rerun_info(self) -> None:
        self.pane().run_report()

    def action_info_versions(self) -> None:
        self.pane().toggle_versions()

    def action_refresh_logs(self) -> None:
        self.pane().refresh_view()
