"""The sections of Settings, one pane each.

Every pane reads the draft and its preview from the :class:`~aplet.tui.settings.SettingsScreen`
it belongs to (``self.screen``), changes the draft through it, and redraws in
:meth:`Pane.refresh_view`. The screen owns the shortcuts and calls the panes'
methods; buttons call the same methods.
"""

import io
import platform
from dataclasses import dataclass, field
from pathlib import Path

from rich.console import Console
from rich.style import Style
from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.binding import Binding
from textual.widgets import Label, OptionList, Static, TextArea
from textual.widgets.option_list import Option

from .. import elevation
from .. import utils as ut
from ..inventory import InventoryLayer, LoadIssue
from . import draft as d
from .details import DetailSections, Section
from .theme import color, origin_tag
from .pattern_editor import (
    EXCLUDE, HIDDEN, INCLUDE, RESET, ConfirmScreen, PatternEditor, PatternEditorScreen, Subject, AppPickerScreen,
    filter_split,
)
from .widgets import Button, Input, Select


LOADED = 'loaded'
DISABLED = 'disabled'
MISSING = 'missing'
UNREADABLE = 'unreadable'
AUTOMATIC = '__automatic__'

#: Marker symbol and theme color of each layer status; ``None`` dims the marker.
STATUS_MARKERS = {
    LOADED: ('installed', 'success'),
    DISABLED: ('not installed', None),
    MISSING: ('warning', 'warning'),
    UNREADABLE: ('failed', 'error'),
}

INVALID_ENTRIES = 'Invalid entries'
#: Sections of the highlighted layer's details, per column.
LAYER_COLUMNS = (('Source', 'Apps'), ('Filters', INVALID_ENTRIES))
LAYER_WIDE = 90
"""Width from which the layer's details sit in two columns."""


def render_rich(render, width: int = 100) -> Text:
    """Return what ``render(console)`` prints on a Rich console, as styled text."""
    buffer = io.StringIO()
    console = Console(file=buffer, force_terminal=True, color_system='truecolor', width=width, highlight=False)
    render(console)
    return Text.from_ansi(buffer.getvalue())


def _origin_label(app, origin: str | None, pending: bool) -> Text:
    """Return ``from ORIGIN`` with the origin as a chip, and ``●`` while the value is unsaved."""
    text = Text('from ', style='dim') if origin else Text()
    text.append_text(origin_tag(app, origin, pending=pending, modified=app.symbols['modified']))
    return text


def set_callout(widget: Static, text: Text | str) -> None:
    """Show ``text`` in a callout, or hide the callout when it is empty."""
    widget.update(text)
    widget.display = bool(str(text) if not isinstance(text, Text) else text.plain)


class Pane(Vertical):
    """A section of Settings."""

    #: Section id, as listed in :data:`aplet.tui.settings.SECTIONS`.
    SECTION = ''

    @property
    def settings(self):
        return self.screen

    def refresh_view(self) -> None:
        """Redraw from the draft and its preview."""

    def activated(self) -> None:
        """Called when the section is shown."""
        self.refresh_view()


# Inventories


@dataclass
class LayerRow:
    """One layer of the Inventories list.

    Attributes:
        name: Layer name (``user`` for the user inventory).
        path: Inventory file.
        origin: ``user``, ``system``, or ``default``: the lowest place that declares it.
        own: Only the user config file declares it (it can be reordered and unregistered).
        enabled: Whether it is enabled in the draft.
        status: :data:`LOADED`, :data:`DISABLED`, :data:`MISSING`, or :data:`UNREADABLE`.
        reason: Why the file is missing or unreadable.
        layer: The loaded or previewed layer, for its apps.
        issues: Invalid entries found while loading it.
        saved: Whether the saved configuration registers it.
    """

    name: str
    path: Path
    origin: str
    own: bool
    enabled: bool
    status: str
    reason: str | None
    layer: InventoryLayer | None
    issues: list[LoadIssue] = field(default_factory=list)
    saved: bool = True

    @property
    def is_user(self) -> bool:
        return self.name == ut.Config.USER_LAYER

    def subjects(self) -> list[Subject]:
        """Every entry of the layer: valid ones with their definition, invalid ones by name."""
        if self.layer is None:
            return []
        valid = {**self.layer.excluded, **self.layer.apps}
        names = self.layer.entries or list(valid)
        return [Subject(name, valid.get(name)) for name in names]


class InventoriesPane(Pane):
    """Inventory layers in descending priority, with the details of the highlighted one."""

    SECTION = d.INVENTORIES_SECTION

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.rows: list[LayerRow] = []
        self.highlighted: str | None = ut.Config.USER_LAYER
        self._cache: dict[tuple[str, str], tuple[InventoryLayer, list[LoadIssue]]] = {}

    def compose(self) -> ComposeResult:
        unicode = self.app.symbols.unicode
        with Horizontal(classes='pane-toolbar'):
            yield Button(f"{self.app.symbols['new']} Register", id='add-source', tooltip='Register a source (a)')
            yield Button('▲' if unicode else '^', id='move-up', tooltip='Move up (shift+up)')
            yield Button('▼' if unicode else 'v', id='move-down', tooltip='Move down (shift+down)')
        layers = OptionList(id='layers', classes='panel')
        layers.border_subtitle = 'highest priority first'
        yield layers
        with Horizontal(classes='pane-toolbar'):
            yield Button('Include…', id='edit-include', tooltip='Edit include patterns (i)')
            yield Button('Exclude…', id='edit-exclude', tooltip='Edit exclude patterns (e)')
            yield Button('Disable', id='toggle-source', tooltip='Enable or disable (space)')
            yield Button('Unregister', id='unregister', classes='-danger', tooltip='Unregister your source (x)')
            yield Button('New app', id='new-app', tooltip='Create an app in this inventory (n)')
        with VerticalScroll(id='layer-details'):
            yield DetailSections(LAYER_COLUMNS, wide=LAYER_WIDE, warnings=(INVALID_ENTRIES,), id='layer-body')

    def invalidate(self) -> None:
        """Forget the previewed layers (after the inventories were loaded again)."""
        self._cache.clear()

    # Data

    def _layer(self, name: str, path: Path) -> tuple[InventoryLayer, list[LoadIssue]]:
        inventory = self.app.inventory
        for layer in inventory.layers:
            if layer.name == name and layer.path.resolve() == path.resolve():
                issues = [issue for issue in inventory.load_issues if issue.layer == name and issue.kind == 'entry-invalid']
                return layer, issues
        key = (name, str(path))
        if key not in self._cache:
            layer, issues = inventory.preview_layer(name, path)
            self._cache[key] = (layer, [issue for issue in issues if issue.kind == 'entry-invalid'])
        return self._cache[key]

    def build_rows(self) -> list[LayerRow]:
        """Return the layers in descending priority: ``user``, the user's own sources, then the others."""
        settings = self.settings
        preview, draft = settings.preview, settings.draft
        saved = {source.name for source in ut.Config.sources()}
        user_path = ut.Config.user_inventory_path()
        user_layer, user_issues = self._layer(ut.Config.USER_LAYER, user_path)
        rows = [self._row(ut.Config.USER_LAYER, user_path, 'user', False, True, user_layer, user_issues, True)]
        sources = list(preview.settings[ut.Config.SOURCES_KEY])
        own = [source for source in sources if draft.is_own(source.name)]
        lower = [source for source in sources if not draft.is_own(source.name)]
        for source in [*reversed(own), *reversed(lower)]:
            layer, issues = self._layer(source.name, source.path)
            rows.append(self._row(
                source.name, source.path, preview.origin(f"{ut.Config.SOURCES_KEY}.{source.name}"),
                draft.is_own(source.name), source.enabled, layer, issues, source.name in saved,
            ))
        return rows

    def _row(self, name, path, origin, own, enabled, layer, issues, saved) -> LayerRow:
        reason = None
        if not enabled:
            status = DISABLED
        elif layer.status == 'missing':
            status = MISSING
            reason = 'created when you save' if name in self.settings.draft.new_files else 'file not found'
        elif layer.status == 'invalid':
            status, reason = UNREADABLE, layer.error
        else:
            status = LOADED
        if name == ut.Config.USER_LAYER and status == MISSING:
            status, reason = LOADED, 'no file yet: it is created when you add an app'
        return LayerRow(name, path, origin, own, enabled, status, reason, layer, issues, saved)

    def row(self, name: str | None = None) -> LayerRow | None:
        name = name or self.highlighted
        return next((row for row in self.rows if row.name == name), None)

    def patterns(self, row: LayerRow, field_name: str) -> list[str] | None:
        """Return the draft's patterns of ``field_name`` for ``row`` (``include`` is ``None`` for every app)."""
        if row.is_user:
            if field_name == INCLUDE:
                return None
            return list(self.settings.preview.settings['USER_INVENTORY'].get('exclude') or [])
        return self.settings.draft.patterns(row.name, field_name)

    def field_origin(self, row: LayerRow, field_name: str) -> str | None:
        key = ut.Config.USER_EXCLUDE_KEY if row.is_user else f"{ut.Config.SOURCES_KEY}.{row.name}.{field_name}"
        return self.settings.preview.origins.get(key)

    # Rendering

    def refresh_view(self) -> None:
        self.rows = self.build_rows()
        if self.row() is None:
            self.highlighted = self.rows[0].name
        option_list = self.query_one('#layers', OptionList)
        option_list.clear_options()
        width = max(len(row.name) for row in self.rows)
        option_list.add_options([Option(self._label(row, width), id=row.name) for row in self.rows])
        option_list.border_title = f"Inventories · {len(self.rows)}"
        index = next(i for i, row in enumerate(self.rows) if row.name == self.highlighted)
        option_list.highlighted = index
        self._details()

    def _label(self, row: LayerRow, width: int) -> Text:
        marker, theme = STATUS_MARKERS[row.status]
        text = Text()
        text.append(self.app.symbols[marker], style=Style(color=color(self.app, theme)) if theme else 'dim')
        text.append(' ')
        text.append(row.name.ljust(width), style='dim' if row.status == DISABLED else 'bold')
        text.append('  ')
        text.append_text(origin_tag(self.app, row.origin))
        if row.status not in (LOADED, DISABLED):
            text.append(f"  {row.status}", style=Style(color=color(self.app, theme)) if theme else 'yellow')
        if not row.saved:
            text.append('  new', style=Style(color=color(self.app, 'warning') or 'yellow'))
        return text

    def _details(self) -> None:
        row = self.row()
        body = self.query_one('#layer-body', DetailSections)
        if row is None:
            body.show([])
            return
        app = self.app
        location = 'built-in inventory' if ut.Config.is_read_only_inventory(row.path) else ut.Config._display_path(row.path)
        status = Text(row.status)
        if row.reason:
            status.append(f" ({row.reason})", style='dim')
        editable = app.editable.get(row.name, 'it is not loaded') if row.saved and row.enabled else 'save the settings first'
        source = Section('Source', [
            ('path', Text(location)),
            ('origin', origin_tag(app, row.origin)),
            ('status', status),
            ('editing', Text('editable: New app (n) creates an app here') if editable is None
                else Text(f"read-only: {editable}", style='dim')),
        ])
        include = self.patterns(row, INCLUDE)
        exclude = self.patterns(row, EXCLUDE) or []
        changes = self.settings.draft.changes()
        pending = (ut.Config.USER_EXCLUDE_KEY in changes) if row.is_user else (
            ut.Config.SOURCES_KEY in changes and self._entry_changed(row.name)
        )
        modified = app.symbols['modified']
        filters = []
        if not row.is_user:
            filters.append(('include', self._patterns_text(
                include, 'every app', origin_tag(app, self.field_origin(row, INCLUDE), pending=pending, modified=modified),
            )))
        filters.append(('exclude', self._patterns_text(
            exclude, 'nothing', origin_tag(app, self.field_origin(row, EXCLUDE), pending=pending, modified=modified),
        )))
        sections = [source, Section('Filters', filters)]
        subjects = row.subjects()
        if row.layer is not None and row.layer.loaded:
            _kept, left_out = filter_split(subjects, include, exclude)
            overridden = 0
            if not row.is_user:
                inventory = app.inventory
                for name in row.layer.apps:
                    active = inventory.get_app(name)
                    if active is not None and row.name in (active.hidden_sources or []):
                        overridden += 1
            sections.append(Section('Apps', [
                ('defined', Text(str(len(subjects)))),
                ('excluded', Text(str(len(left_out)))),
                ('overridden', Text(str(overridden))),
            ]))
        if row.issues:
            issues = []
            for issue in row.issues:
                value = Text(issue.extra.get('reason', issue.message))
                for where in issue.extra.get('locations') or []:
                    value.append(f"\nat {where}", style='dim')
                issues.append((issue.app, value))
            sections.append(Section(INVALID_ENTRIES, issues))
        body.show(sections)
        toggle = self.query_one('#toggle-source', Button)
        toggle.label = 'Enable' if not row.enabled else 'Disable'
        toggle.disabled = row.is_user or (row.own and row.enabled)
        self.query_one('#unregister', Button).disabled = not row.own
        self.query_one('#edit-include', Button).disabled = row.is_user
        self.query_one('#move-up', Button).disabled = not row.own
        self.query_one('#move-down', Button).disabled = not row.own
        self.query_one('#new-app', Button).disabled = editable is not None

    @staticmethod
    def _patterns_text(patterns: list[str] | None, empty: str, origin: Text) -> Text:
        """Return ``patterns`` comma-separated (or ``empty``), then where the value comes from."""
        text = Text(', '.join(patterns)) if patterns else Text(empty, style='dim')
        if origin:
            text.append('  ')
            text.append_text(origin)
        return text

    def _entry_changed(self, name: str) -> bool:
        draft = self.settings.draft
        before = next((entry for entry in draft._loaded.get(ut.Config.SOURCES_KEY) or [] if entry.get('name') == name), None)
        return before != draft.entry(name)

    @on(OptionList.OptionHighlighted, '#layers')
    def _highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if event.option.id != self.highlighted:
            self.highlighted = event.option.id
            self._details()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        handlers = {
            'add-source': self.add_source,
            'move-up': lambda: self.move(+1),
            'move-down': lambda: self.move(-1),
            'edit-include': lambda: self.edit_patterns(INCLUDE),
            'edit-exclude': lambda: self.edit_patterns(EXCLUDE),
            'toggle-source': self.toggle,
            'unregister': self.unregister,
            'new-app': self.new_app,
        }
        handler = handlers.get(event.button.id)
        if handler is not None:
            event.stop()
            handler()

    # Operations

    def add_source(self) -> None:
        def added(name: str | None) -> None:
            if name:
                self.highlighted = name
                self.settings.draft_changed()

        self.app.push_screen(RegisterSourceScreen(self.settings.draft), added)

    def move(self, delta: int) -> None:
        row = self.row()
        if row is None:
            return
        if not row.own:
            self.notify('Only your own sources can be reordered', severity='warning')
            return
        try:
            moved = self.settings.draft.move(row.name, delta)
        except d.DraftError as exc:
            self.notify(str(exc), severity='warning')
            return
        if moved:
            self.settings.draft_changed()

    def toggle(self) -> None:
        row = self.row()
        if row is None:
            return
        if row.is_user:
            self.notify('The user inventory is always enabled', severity='warning')
            return
        if row.own and row.enabled:
            self.notify(f"'{row.name}' is your own source: unregister it with x instead", severity='warning')
            return
        self.settings.draft.set_enabled(row.name, not row.enabled)
        self.settings.draft_changed()

    def unregister(self) -> None:
        row = self.row()
        if row is None:
            return
        if row.is_user:
            self.notify('The user inventory cannot be unregistered', severity='warning')
            return
        if not row.own:
            self.notify(f"'{row.name}' can be disabled but not unregistered", severity='warning')
            return

        def confirmed(answer: bool | None) -> None:
            if answer:
                self.settings.draft.unregister(row.name)
                self.highlighted = ut.Config.USER_LAYER
                self.settings.draft_changed()

        self.app.push_screen(ConfirmScreen(
            f"Unregister '{row.name}'?",
            f"'{row.name}' leaves the list when you save. Its file and your installed apps stay untouched.",
            confirm='Unregister',
        ), confirmed)

    def new_app(self) -> None:
        """Open the app editor on a new app in the highlighted inventory, after settling pending changes."""
        row = self.row()
        if row is None:
            return
        reason = self.app.editable.get(row.name, 'it is not loaded') if row.saved and row.enabled else 'save the settings first'
        if reason is not None:
            self.notify(f"'{row.name}' is read-only: {reason}", severity='warning')
            return
        self._new_app(row.name)

    @work(exclusive=True, group='settings-new-app')
    async def _new_app(self, layer: str) -> None:
        from .editor import open_new_app

        if not await self.settings.confirm_leave():
            return
        open_new_app(self.app, layer)

    def edit_patterns(self, field_name: str) -> None:
        row = self.row()
        if row is None:
            return
        if row.is_user and field_name == INCLUDE:
            self.notify('The user inventory accepts no include patterns', severity='warning')
            return
        origin = self.field_origin(row, field_name)
        can_reset = origin == 'user' and (row.is_user or not row.own)
        current = self.patterns(row, field_name) or []
        other = self.patterns(row, EXCLUDE if field_name == INCLUDE else INCLUDE)
        title = (
            'Exclude patterns of the user inventory' if row.is_user
            else f"{field_name.capitalize()} patterns of '{row.name}'"
        )

        def edited(result) -> None:
            if result is None:
                return
            draft = self.settings.draft
            if row.is_user:
                if result == RESET:
                    draft.reset(ut.Config.USER_EXCLUDE_KEY)
                else:
                    draft.set_value(ut.Config.USER_EXCLUDE_KEY, result)
            elif result == RESET:
                draft.reset_source_field(row.name, field_name)
            else:
                draft.set_patterns(row.name, field_name, result)
            self.settings.draft_changed()

        self.app.push_screen(PatternEditorScreen(
            title, field_name, current, row.subjects(),
            origin=origin or 'not set', can_reset=can_reset, other=other,
        ), edited)


class RegisterSourceScreen(ModalScreen[str | None]):
    """Asks for the name and path of a new source and registers it in the draft."""

    BINDINGS = [Binding('escape', 'dismiss(None)', 'Cancel')]

    def __init__(self, draft: d.ConfigDraft):
        super().__init__()
        self.draft = draft

    def compose(self) -> ComposeResult:
        with Vertical(classes='dialog'):
            yield Label('Register an inventory source', classes='dialog-title')
            yield Input(placeholder='Name (lowercase letters, digits, - or _)', id='source-name')
            yield Input(placeholder='Path of the inventory file; a new file is created when missing', id='source-path')
            yield Static('', id='source-error')
            with Horizontal(classes='dialog-buttons'):
                yield Button('Add', id='add')
                yield Button('Cancel', id='cancel')

    def on_mount(self) -> None:
        self.query_one('#source-name', Input).focus()

    @on(Input.Submitted)
    def _submitted(self, event: Input.Submitted) -> None:
        if event.input.id == 'source-name':
            self.query_one('#source-path', Input).focus()
        else:
            self._add()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == 'add':
            self._add()
        else:
            self.dismiss(None)

    def _add(self) -> None:
        name = self.query_one('#source-name', Input).value.strip()
        path = self.query_one('#source-path', Input).value.strip()
        try:
            self.draft.register(name, path)
        except d.DraftError as exc:
            self.query_one('#source-error', Static).update(Text(ut.error_text(exc), style='red'))
            return
        self.dismiss(name)


# Hidden apps


class HiddenPane(Pane):
    """``HIDDEN_APPS`` in the pattern editor, matched against the catalog."""

    SECTION = d.HIDDEN_SECTION

    def compose(self) -> ComposeResult:
        with Horizontal(classes='pane-toolbar'):
            yield Button('Reset', id='reset-hidden', tooltip='Remove your value (ctrl+t)')
            yield Label('', id='hidden-origin', classes='pane-origin')
        yield Vertical(id='hidden-editor-box')

    def _subjects(self) -> list[Subject]:
        return [Subject(app.name, app) for app in self.app.inventory.apps]

    def _effective(self) -> list[str]:
        return list(self.settings.preview.settings.get(ut.Config.HIDDEN_KEY) or [])

    def activated(self) -> None:
        box = self.query_one('#hidden-editor-box')
        if not box.children:
            box.mount(PatternEditor(HIDDEN, self._effective(), self._subjects(), id='hidden-editor'))
        self.refresh_view()

    def rebuild(self) -> None:
        """Show the draft's patterns again (after a discard, a reset, or a save)."""
        editors = self.query('#hidden-editor')
        if editors:
            editor = editors.first(PatternEditor)
            editor.subjects = self._subjects()
            editor.set_patterns(self._effective())
        self.refresh_view()

    def refresh_view(self) -> None:
        origin = self.settings.preview.origin(ut.Config.HIDDEN_KEY)
        pending = ut.Config.HIDDEN_KEY in self.settings.draft.changes()
        self.query_one('#hidden-origin', Label).update(_origin_label(self.app, origin, pending))
        self.query_one('#reset-hidden', Button).disabled = origin != 'user' and ut.Config.HIDDEN_KEY not in self.settings.draft.values

    @on(PatternEditor.Changed, '#hidden-editor')
    def _changed(self, event: PatternEditor.Changed) -> None:
        event.stop()
        self.settings.set_invalid(ut.Config.HIDDEN_KEY, not event.valid)
        if event.valid and event.patterns != self._effective():
            self.settings.draft.set_value(ut.Config.HIDDEN_KEY, event.patterns)
            self.settings.draft_changed(debounce=True)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == 'reset-hidden':
            event.stop()
            self.reset()

    def reset(self) -> None:
        self.settings.draft.reset(ut.Config.HIDDEN_KEY)
        self.settings.set_invalid(ut.Config.HIDDEN_KEY, False)
        self.settings.draft_changed()
        self.rebuild()


# Version pins


class PinsPane(Pane):
    """The pins in effect, with their origins."""

    SECTION = d.PINS_SECTION

    def compose(self) -> ComposeResult:
        with Horizontal(classes='pane-toolbar'):
            yield Button(f"{self.app.symbols['new']} Add", id='add-pin', tooltip='Pin an app (a)')
            yield Button('Change', id='change-pin', tooltip='Change the pinned version (c)')
            yield Button('Remove', id='remove-pin', classes='-danger', tooltip='Remove your pin (x)')
        yield OptionList(id='pins', classes='panel')
        yield Static('', id='pin-note', classes='callout')

    def pins(self) -> dict[str, str]:
        return dict(self.settings.preview.settings.get(ut.Config.VERSIONS_KEY) or {})

    def refresh_view(self) -> None:
        option_list = self.query_one('#pins', OptionList)
        previous = option_list.highlighted_option.id if option_list.highlighted_option is not None else None
        changes = self.settings.draft.changes()
        option_list.clear_options()
        pins = self.pins()
        width = max([len(app) for app in pins] + [8])
        version_width = max([len(str(version)) for version in pins.values()] + [7])
        warning = Style(color=color(self.app, 'warning') or 'yellow')
        for app in sorted(pins):
            text = Text(app.ljust(width), style='bold')
            text.append(f"  {str(pins[app]).ljust(version_width)}  ")
            text.append_text(origin_tag(
                self.app, self.settings.preview.origin(f'{ut.Config.VERSIONS_KEY}.{app}'),
                pending=f"{ut.Config.VERSIONS_KEY}.{app}" in changes, modified=self.app.symbols['modified'],
            ))
            if self.app.inventory.get_app(app) is None:
                text.append('  no effect: no inventory defines it', style=warning)
            option_list.add_option(Option(text, id=app))
        if not pins:
            option_list.add_option(Option(Text('No pins yet: Add pins an app to a version.', style='dim'), id='', disabled=True))
        option_list.border_title = f"Pins · {len(pins)}"
        names = sorted(pins)
        if previous in names:
            option_list.highlighted = names.index(previous)
        set_callout(self.query_one('#pin-note', Static), self._note())

    def _note(self) -> Text:
        app = self.selected()
        if app is None:
            return Text()
        origin = self.settings.preview.origin(f"{ut.Config.VERSIONS_KEY}.{app}")
        if origin == 'system':
            return Text(f"The system config file pins '{app}': you can change it but not remove it.")
        if app in self.settings.draft.lower.pins:
            return Text(f"Removing your pin restores the system pin {self.settings.draft.lower.pins[app]}.")
        return Text()

    def selected(self) -> str | None:
        option = self.query_one('#pins', OptionList).highlighted_option
        return option.id if option is not None and option.id else None

    @on(OptionList.OptionHighlighted, '#pins')
    def _highlighted(self, event) -> None:
        set_callout(self.query_one('#pin-note', Static), self._note())

    def on_button_pressed(self, event: Button.Pressed) -> None:
        handler = {'add-pin': self.add, 'change-pin': self.change, 'remove-pin': self.remove}.get(event.button.id)
        if handler is not None:
            event.stop()
            handler()

    def add(self) -> None:
        def picked(names: list[str] | None) -> None:
            if names:
                self._pick_version(names[0])

        names = sorted(app.name for app in self.app.inventory.apps)
        self.app.push_screen(AppPickerScreen(names, title='Pin which app?', multiple=False), picked)

    def change(self) -> None:
        app = self.selected()
        if app is None:
            self.notify('Highlight a pin first', severity='warning')
            return
        self._pick_version(app)

    def _pick_version(self, app_name: str) -> None:
        def chosen(version: str | None) -> None:
            if not version:
                return
            try:
                self.settings.draft.set_pin(app_name, version)
            except d.DraftError as exc:
                self.notify(str(exc), severity='error')
                return
            self.settings.draft_changed()

        self.app.push_screen(PinVersionScreen(app_name, self.pins().get(app_name)), chosen)

    def remove(self) -> None:
        app = self.selected()
        if app is None:
            return
        try:
            self.settings.draft.remove_pin(app)
        except d.DraftError as exc:
            self.notify(str(exc), severity='warning')
            return
        self.settings.draft_changed()


class PinVersionScreen(ModalScreen[str | None]):
    """Lists the versions an app can be pinned to, as the version picker offers them, and a typed version."""

    BINDINGS = [Binding('escape', 'dismiss(None)', 'Cancel')]

    def __init__(self, app_name: str, pin: str | None):
        super().__init__()
        self.app_name = app_name
        self.pin = pin
        self.choices = []
        self.any_version = False

    def compose(self) -> ComposeResult:
        with Vertical(classes='dialog'):
            yield Label(f"Pin '{self.app_name}' to", classes='dialog-title')
            yield OptionList(id='pin-versions')
            yield Input(placeholder='Or type a version', id='pin-typed')
            yield Static('', id='pin-help')
            with Horizontal(classes='dialog-buttons'):
                yield Button('Pin', id='pin')
                yield Button('Cancel', id='cancel')

    def on_mount(self) -> None:
        self.query_one('#pin-typed', Input).display = False
        self._load()

    @work(thread=True)
    def _load(self) -> None:
        from .version_choices import accepts_any_version, version_choices

        app = self.app.inventory.get_app(self.app_name)
        choices, any_version = [], app is None
        if app is not None:
            with self.app.backend_lock:
                try:
                    choices = version_choices(self.app.inventory, app, pin=self.pin)
                    any_version = accepts_any_version(self.app.inventory, app)
                except Exception as exc:  # a broken definition still allows a typed version
                    ut.get_logger(__name__).debug(f"Unable to list the versions of '{self.app_name}': {exc}")
                    any_version = True
        self.app.call_from_thread(self._loaded, choices, any_version)

    def _loaded(self, choices, any_version: bool) -> None:
        self.choices = choices
        self.any_version = any_version
        option_list = self.query_one('#pin-versions', OptionList)
        for choice in choices:
            text = Text(choice.name, style='bold')
            text.append(f"  via {choice.method}", style='dim')
            if choice.value and choice.value != choice.name:
                text.append(f"  → {choice.value}", style='dim')
            marks = [mark for mark, on_ in (('installed', choice.installed), ('default', choice.default), ('pinned', choice.pinned)) if on_]
            if marks:
                text.append(f"  [{', '.join(marks)}]", style='cyan')
            option_list.add_option(Option(text, id=choice.name))
        if not choices:
            option_list.display = False
        self.query_one('#pin-typed', Input).display = any_version
        if not choices and not any_version:
            self.query_one('#pin-help', Static).update(Text('No usable method installs a declared version here.', style='yellow'))
            self.query_one('#pin', Button).disabled = True
        (option_list if choices else self.query_one('#pin-typed', Input)).focus()

    @on(OptionList.OptionSelected, '#pin-versions')
    def _selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id)

    @on(Input.Submitted, '#pin-typed')
    def _typed(self, event: Input.Submitted) -> None:
        if event.value.strip():
            self.dismiss(event.value.strip())

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == 'cancel':
            self.dismiss(None)
            return
        typed = self.query_one('#pin-typed', Input).value.strip()
        if typed and self.any_version:
            self.dismiss(typed)
            return
        option = self.query_one('#pin-versions', OptionList).highlighted_option
        if option is not None:
            self.dismiss(option.id)


# Preference


class PreferencePane(Pane):
    """``PREFERENCE`` order, ``DEFAULT_PACKAGE_MANAGER``, and ``ELEVATION_TOOL`` (not on Windows).

    The elevation tool offers ``auto``, labeled with the tool it resolves to
    on this host, and ``sudo`` and ``doas``, marked unavailable when they are
    not installed.
    """

    SECTION = d.PREFERENCE_SECTION

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.managers: list[dict] | None = None
        self._options: list[tuple[str, str]] = []
        self._elevation_options: list[tuple[str, str]] = []
        self._active = False

    def compose(self) -> ComposeResult:
        with Horizontal(classes='pane-toolbar'):
            yield Label('Default manager', classes='pane-label')
            yield Select([('Automatic detection', AUTOMATIC)], id='default-manager', allow_blank=False, value=AUTOMATIC)
            yield Button('Reset', id='reset-manager', tooltip='Remove your choice (t)')
            yield Label('', id='manager-origin', classes='pane-origin')
        with Horizontal(classes='pane-toolbar', id='elevation-row') as row:
            row.display = platform.system() != 'Windows'
            yield Label('Elevation tool', classes='pane-label')
            yield Select([('auto', 'auto')], id='elevation-tool', allow_blank=False, value='auto')
            yield Button('Reset', id='reset-elevation', tooltip='Remove your choice (e)')
            yield Label('', id='elevation-origin', classes='pane-origin')
        with Horizontal(classes='pane-toolbar'):
            yield Button('Reset order', id='reset-preference', tooltip='Remove your order (r)')
            yield Label('', id='preference-origin', classes='pane-origin')
        order = OptionList(id='preference', classes='panel')
        order.border_subtitle = 'shift+up/down moves the highlighted method'
        yield order

    def activated(self) -> None:
        self._active = True
        if self.managers is None:
            self._load_managers()
        self.refresh_view()

    @work(thread=True)
    def _load_managers(self) -> None:
        from .. import sysinfo

        try:
            report = sysinfo.package_managers_report(quiet=True)
            managers = report['managers']
        except Exception:
            managers = []
        self.app.call_from_thread(self._managers_loaded, managers)

    def _managers_loaded(self, managers: list[dict]) -> None:
        self.managers = managers
        self.refresh_view()

    def order(self) -> list[str]:
        return list(self.settings.preview.settings.get(ut.Config.PREFERENCE_KEY) or [])

    def refresh_view(self) -> None:
        preview, draft = self.settings.preview, self.settings.draft
        changes = draft.changes()
        option_list = self.query_one('#preference', OptionList)
        previous = option_list.highlighted
        option_list.clear_options()
        order = self.order()
        width = len(str(len(order)))
        option_list.add_options([
            Option(Text.assemble((f"{index:>{width}}  ", 'dim'), token), id=token)
            for index, token in enumerate(order, start=1)
        ])
        option_list.border_title = f"Method order · {len(order)}"
        if previous is not None and order:
            option_list.highlighted = min(previous, len(order) - 1)
        self.query_one('#preference-origin', Label).update(
            _origin_label(self.app, preview.origin(ut.Config.PREFERENCE_KEY), ut.Config.PREFERENCE_KEY in changes)
        )
        self.query_one('#reset-preference', Button).disabled = ut.Config.PREFERENCE_KEY not in draft.values
        self.query_one('#manager-origin', Label).update(
            _origin_label(self.app, preview.origin(ut.Config.DEFAULT_MANAGER_KEY), ut.Config.DEFAULT_MANAGER_KEY in changes)
        )
        self.query_one('#reset-manager', Button).disabled = ut.Config.DEFAULT_MANAGER_KEY not in draft.values
        configured = preview.settings.get(ut.Config.DEFAULT_MANAGER_KEY) or None
        options = [('Automatic detection', AUTOMATIC)]
        available = [entry['name'] for entry in self.managers or [] if entry.get('available')]
        options += [(name, name) for name in available]
        if configured and configured not in available:
            options.append((f"{configured} (unavailable)", configured))
        select = self.query_one('#default-manager', Select)
        with select.prevent(Select.Changed):
            if options != self._options:
                self._options = options
                select.set_options(options)
            if select.value != (configured or AUTOMATIC):
                select.value = configured or AUTOMATIC
        self._refresh_elevation(preview, draft, changes)

    @staticmethod
    def elevation_options() -> list[tuple[str, str]]:
        """Return the elevation tool choices: ``auto`` with what it resolves to, then each tool, marked when missing."""
        resolved, _missing = elevation.resolve('auto')
        auto = f"auto (uses {resolved})" if resolved else 'auto (no sudo or doas)'
        tools = [(name if elevation.installed(name) else f"{name} (unavailable)", name) for name in elevation.TOOLS]
        return [(auto, 'auto'), *tools]

    def _refresh_elevation(self, preview, draft, changes) -> None:
        key = ut.Config.ELEVATION_KEY
        self.query_one('#elevation-origin', Label).update(
            _origin_label(self.app, preview.origin(key), key in changes)
        )
        self.query_one('#reset-elevation', Button).disabled = key not in draft.values
        configured = preview.settings.get(key) or 'auto'
        options = self.elevation_options()
        select = self.query_one('#elevation-tool', Select)
        with select.prevent(Select.Changed):
            if options != self._elevation_options:
                self._elevation_options = options
                select.set_options(options)
            if select.value != configured:
                select.value = configured

    @on(Select.Changed, '#elevation-tool')
    def _elevation_tool(self, event: Select.Changed) -> None:
        if not self._active or event.value is Select.BLANK:
            return
        current = self.settings.preview.settings.get(ut.Config.ELEVATION_KEY) or 'auto'
        if event.value != current:
            self.settings.draft.set_elevation_tool(event.value)
            self.settings.draft_changed()

    @on(Select.Changed, '#default-manager')
    def _manager(self, event: Select.Changed) -> None:
        if not self._active:
            return  # the initial value, set while composing
        value = None if event.value in (AUTOMATIC, Select.BLANK) else event.value
        current = self.settings.preview.settings.get(ut.Config.DEFAULT_MANAGER_KEY) or None
        if value != current:
            self.settings.draft.set_default_manager(value)
            self.settings.draft_changed()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == 'reset-preference':
            event.stop()
            self.reset_order()
        elif event.button.id == 'reset-manager':
            event.stop()
            self.reset_manager()
        elif event.button.id == 'reset-elevation':
            event.stop()
            self.reset_elevation()

    def move(self, delta: int) -> None:
        """Move the highlighted method ``delta`` places down the list (negative: up)."""
        option_list = self.query_one('#preference', OptionList)
        index = option_list.highlighted
        order = self.order()
        if index is None or not order:
            return
        target = max(0, min(len(order) - 1, index + delta))
        if target == index:
            return
        order.insert(target, order.pop(index))
        self.settings.draft.set_value(ut.Config.PREFERENCE_KEY, order)
        self.settings.draft_changed()
        option_list.highlighted = target

    def reset_order(self) -> None:
        self.settings.draft.reset(ut.Config.PREFERENCE_KEY)
        self.settings.draft_changed()

    def reset_manager(self) -> None:
        self.settings.draft.reset(ut.Config.DEFAULT_MANAGER_KEY)
        self.settings.draft_changed()

    def reset_elevation(self) -> None:
        self.settings.draft.reset(ut.Config.ELEVATION_KEY)
        self.settings.draft_changed()


# Doctor, system info, session logs


class ReportPane(Pane):
    """A read-only report produced in a worker: doctor or system info."""

    #: The CLI command that prints the same report, shown as the panel title.
    COMMAND = ''

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.loaded = False
        self.running = False

    def compose(self) -> ComposeResult:
        with Horizontal(classes='pane-toolbar'):
            yield from self.buttons()
        yield Static('', classes='report-note callout -warning')
        scroll = VerticalScroll(classes='report-scroll panel')
        scroll.border_title = self.COMMAND
        with scroll:
            yield Static('', classes='report-body')

    def on_mount(self) -> None:
        self.query_one('.report-note').display = False

    def buttons(self):
        yield Button('Run again', classes='rerun', tooltip='Run again (r)')

    def activated(self) -> None:
        if not self.loaded and not self.running:
            self.run_report()
        self.refresh_view()

    def run_report(self) -> None:
        if self.running:
            return
        self.running = True
        self.query_one('.report-body', Static).update(Text('Running…', style='dim'))
        self._work()

    @work(thread=True, exclusive=True)
    def _work(self) -> None:
        width = max(60, self.size.width - 4)
        try:
            with self.app.backend_lock:
                text = self.produce(width)
        except Exception as exc:
            text = Text(f"Unable to produce the report: {ut.error_text(exc)}", style='red')
        self.app.call_from_thread(self._done, text)

    def _done(self, text: Text) -> None:
        self.running = False
        self.loaded = True
        self.query_one('.report-body', Static).update(text)

    def produce(self, width: int) -> Text:
        raise NotImplementedError

    @on(Button.Pressed, '.rerun')
    def _rerun(self, event: Button.Pressed) -> None:
        event.stop()
        self.run_report()


class DoctorPane(ReportPane):
    """The findings of ``aplet doctor`` on what the TUI loaded."""

    SECTION = 'doctor'
    COMMAND = 'aplet doctor'

    def produce(self, width: int) -> Text:
        from .. import doctor

        report = doctor.run(catalog=self.app.inventory)
        self.report = report
        return render_rich(lambda console: doctor.render_text(report, console), width)

    def refresh_view(self) -> None:
        set_callout(self.query_one('.report-note', Static), Text(
            'These findings describe the saved configuration; your unsaved changes are not checked yet.'
        ) if self.settings.draft.dirty else Text())


class InfoPane(ReportPane):
    """The report of ``aplet info``."""

    SECTION = 'info'
    COMMAND = 'aplet info'

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.versions = False

    def buttons(self):
        yield Button('Versions', classes='versions', tooltip='Include package manager versions (v)')
        yield from super().buttons()

    def produce(self, width: int) -> Text:
        from .. import sysinfo

        report = sysinfo.collect_info(include_versions=self.versions)
        return render_rich(lambda console: sysinfo.render_text(report, console), width)

    def toggle_versions(self) -> None:
        self.versions = not self.versions
        self.query_one('.versions', Button).label = 'No versions' if self.versions else 'Versions'
        self.query_one('.report-scroll').border_title = self.COMMAND + (' --versions' if self.versions else '')
        self.run_report()

    @on(Button.Pressed, '.versions')
    def _versions(self, event: Button.Pressed) -> None:
        event.stop()
        self.toggle_versions()


class LogsPane(Pane):
    """The session logs, newest first, and the contents of the highlighted one."""

    SECTION = 'logs'

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.logs = []

    def compose(self) -> ComposeResult:
        with Horizontal(classes='pane-toolbar'):
            yield Button('Refresh', id='refresh-logs', tooltip='List the logs again (r)')
        yield Static('', id='logs-dir', classes='hint')
        yield OptionList(id='logs', classes='panel')
        yield TextArea('', id='log-text', classes='panel', read_only=True, soft_wrap=False)

    def activated(self) -> None:
        self.refresh_view()

    def refresh_view(self) -> None:
        from .. import session_log

        self.logs = session_log.list_logs()
        directory = ut.Config._display_path(session_log.sessions_dir())
        option_list = self.query_one('#logs', OptionList)
        previous = option_list.highlighted_option.id if option_list.highlighted_option is not None else None
        option_list.clear_options()
        if not self.logs:
            self.query_one('#logs-dir', Static).update(
                Text(f"No session logs yet. They will be written to {directory}", style='dim')
            )
            option_list.display = False
            self.query_one('#log-text', TextArea).display = False
            return
        self.query_one('#logs-dir', Static).update(Text(f"In {directory}", style='dim'))
        option_list.display = True
        self.query_one('#log-text', TextArea).display = True
        option_list.border_title = f"Logs · {len(self.logs)}"
        for info in self.logs:
            option_list.add_option(Option(
                Text.assemble((f"{info.started:%Y-%m-%d %H:%M:%S}", 'dim'), '  ', info.command), id=str(info.path),
            ))
        ids = [str(info.path) for info in self.logs]
        option_list.highlighted = ids.index(previous) if previous in ids else 0

    @on(OptionList.OptionHighlighted, '#logs')
    def _highlighted(self, event: OptionList.OptionHighlighted) -> None:
        self._read(event.option.id)

    @work(thread=True, exclusive=True, group='read-log')
    def _read(self, path: str) -> None:
        try:
            text = Path(path).read_text(encoding='utf-8', errors='replace')
        except OSError as exc:
            text = f"Unable to read the log: {exc}"
        self.app.call_from_thread(self._show, path, text)

    def _show(self, path: str, text: str) -> None:
        option = self.query_one('#logs', OptionList).highlighted_option
        if option is not None and option.id == path:
            viewer = self.query_one('#log-text', TextArea)
            viewer.border_title = Path(path).name
            viewer.load_text(text)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == 'refresh-logs':
            event.stop()
            self.refresh_view()
