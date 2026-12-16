"""The app editor: create, edit, or copy one inventory entry with a form and YAML sections.

:class:`AppEditorScreen` is pushed above the catalog (or Settings) and edits an
:class:`~aplet.tui.entry_draft.EntryDraft`. Saving writes only that entry,
keeping every other line of the file (see :mod:`aplet.inventory_file`), then
loads the inventories again.

:func:`open_editor` and :func:`open_new_app` decide what is edited: an entry of
an editable inventory in place, a copy of a read-only definition added to the
user inventory as an override, or a new app.
"""

from pathlib import Path

import yaml
from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widgets import Button, ContentSwitcher, Label, OptionList, Select, Static
from textual.widgets.option_list import Option

from .. import utils as ut
from ..inventory import repeated_keys_problem
from ..inventory_file import InventoryFile, entry_names, entry_text, put_entry
from ..patterns import parse_patterns
from . import entry_draft as ed
from .editor_fields import FormField, VersionsTable, YamlSection


LABELS = {
    'name': 'Name',
    'description': 'Description',
    'homepage': 'Homepage',
    'candidate': 'Candidate (package name used by every manager)',
    'category': 'Category path (broad to specific)',
    'tags': 'Tags',
    'dependencies': 'Dependencies (apps installed first)',
    'provides': 'Provides (package managers this app installs)',
    'commands': 'Commands it puts on the PATH',
    'preference': 'Method preference',
}
HINTS = {
    'Managers': 'Package managers that install the app, with their settings (see the package manager docs).',
    'Installers': 'Custom installers: one list of actions per installer name.',
    'Uninstallers': 'Custom uninstallers: one list of actions per installer name.',
    'Post-install': 'Scripts run after any successful install.',
    'Probes': 'How Aplet detects whether the app is installed.',
    ed.OTHER: 'Keys the editor has no field for. They are kept as written.',
}


def section_id(section: str) -> str:
    return 'section-' + section.lower().replace(' ', '-').replace('_', '-')


def layer_named(inventory, name: str):
    return next((layer for layer in inventory.layers if layer.name == name), None)


def user_exclude_pattern(app) -> str | None:
    """Return the ``USER_INVENTORY.exclude`` pattern that matches ``app``, or ``None``."""
    for pattern in parse_patterns(ut.Config.user_inventory_exclude()):
        if pattern.matches_app(app):
            return pattern.text
    return None


def layer_label(name: str) -> str:
    return 'your user inventory' if name == ut.Config.USER_LAYER else f"the inventory '{name}'"


class EntryChangedScreen(ModalScreen[str]):
    """Asks whether to reload an entry changed outside the TUI or to overwrite it."""

    BINDINGS = [Binding('escape', "dismiss('cancel')", 'Cancel')]

    def __init__(self, name: str, path: Path, *, missing: bool = False):
        super().__init__()
        self.app_name = name
        self.path = path
        self.missing = missing

    def compose(self) -> ComposeResult:
        where = ut.Config._display_path(self.path)
        if self.missing:
            message = f"'{self.app_name}' was removed from '{where}' since the editor opened it.\nAdd it again with your changes?"
        else:
            message = (
                f"'{self.app_name}' changed in '{where}' since the editor opened it.\n"
                'Reload it and discard your changes, or overwrite it with your changes?'
            )
        with Vertical(classes='dialog'):
            yield Label('The entry changed outside Aplet', classes='dialog-title')
            yield Static(message)
            with Horizontal(classes='dialog-buttons'):
                if not self.missing:
                    yield Button('Reload', id='reload', variant='primary')
                yield Button('Overwrite', id='overwrite', variant='warning')
                yield Button('Cancel', id='cancel')

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id)


class AppEditorScreen(Screen):
    """Edits one app: sections in the navigation column, the selected one in the main panel.

    Args:
        draft: The entry being edited.
        notices: Lines shown above the sections (copy, exclusion).
    """

    BINDINGS = [
        Binding('escape', 'back_editor', 'Back'),
        Binding('ctrl+s', 'save_app', 'Save the app'),
        Binding('ctrl+r', 'discard_app', 'Discard the changes'),
        Binding('ctrl+down', 'next_section', 'Next section'),
        Binding('ctrl+up', 'previous_section', 'Previous section'),
    ]

    def __init__(self, draft: ed.EntryDraft, *, notices: list[str] | tuple[str, ...] = ()):
        super().__init__()
        self.draft = draft
        self.notices = list(notices)
        self.section = ed.GENERAL
        self.ready = False
        self.copy_offer: tuple[str, str] | None = None  # (layer, name) offered by the override warning

    # Layout

    def compose(self) -> ComposeResult:
        draft = self.draft
        data = draft.data()
        symbols = self.app.symbols
        with Horizontal(id='main'):
            with Vertical(id='editor-nav'):
                with Horizontal(classes='bar'):
                    yield Button(symbols['back'], id='back', classes='icon', tooltip='Back (escape)')
                    yield Label(self._title(), id='nav-title')
                yield OptionList(*(Option(section, id=section_id(section)) for section in ed.SECTIONS), id='editor-sections')
                yield Static('', id='editor-error')
                with Horizontal(id='settings-actions'):
                    yield Button('Save', id='save', variant='primary', tooltip='Save the app (ctrl+s)')
                    yield Button('Discard', id='discard', tooltip='Discard the changes (ctrl+r)')
            with Vertical(id='editor-panes'):
                with Horizontal(id='editor-notice'):
                    yield Static('', id='editor-notice-text', classes='hint')
                    yield Button('Edit a copy instead', id='copy-instead')
                with ContentSwitcher(id='editor-switcher', initial=section_id(ed.GENERAL)):
                    with VerticalScroll(id=section_id(ed.GENERAL)):
                        if draft.new:
                            yield Label('Inventory', classes='field-label')
                            yield Select(
                                [(name, name) for name in self._editable_names()], value=draft.layer,
                                allow_blank=False, id='inventory-choice',
                            )
                            yield FormField('name', LABELS['name'], draft.name, hint='mytool')
                        for key in ed.TEXT_FIELDS:
                            yield FormField(key, LABELS[key], data.get(key))
                        for key in ed.TOKEN_FIELDS:
                            value = data.get(key)
                            if isinstance(value, str):
                                value = [value]
                            yield FormField(key, LABELS[key], value, hint='comma-separated', token_list=True)
                    with VerticalScroll(id=section_id(ed.VERSIONS)):
                        yield VersionsTable(data.get('versions'), data.get('default_version'))
                    for section in (*ed.YAML_SECTIONS, ed.OTHER):
                        yield YamlSection(section, draft.section_text(section), HINTS[section], id=section_id(section))

    def _title(self) -> str:
        if self.draft.new:
            return 'New app'
        return f"Edit {self.draft.name}"

    def _editable_names(self) -> list[str]:
        return [name for name, reason in self.app.editable.items() if reason is None] or [ut.Config.USER_LAYER]

    def on_mount(self) -> None:
        self.refresh_errors()
        self.query_one('#editor-sections', OptionList).highlighted = 0
        self.call_after_refresh(self._ready)

    def _ready(self) -> None:
        self.ready = True
        focus = '#input-name' if self.draft.new else '#input-description'
        self.query_one(focus).focus()

    # Leaving

    def has_unsaved_changes(self) -> bool:
        """Whether the user changed the app since the editor opened."""
        return self.draft.edited

    async def confirm_leave(self) -> bool:
        """Return whether the editor may be left, asking first when it holds changes. Runs in a worker."""
        if not self.has_unsaved_changes():
            return True
        from .settings import UnsavedChangesScreen

        answer = await self.app.push_screen_wait(UnsavedChangesScreen(
            f"Your changes to '{self.draft.name or 'the new app'}' are not saved yet.", save='Save', discard='Discard',
        ))
        if answer == 'save':
            return await self.save(leave=False)
        return answer == 'discard'

    # Changes from the widgets

    def field_changed(self, key: str, value) -> None:
        if not self.ready:
            return
        if key == 'name':
            self.draft.set_name(value or '')
        else:
            self.draft.set_field(key, value)
        self.refresh_errors()

    def versions_changed(self, rows) -> None:
        if not self.ready:
            return
        self.draft.set_versions(rows)
        self.refresh_errors()

    def section_changed(self, section: str, text: str) -> None:
        if not self.ready:
            return
        self.draft.set_section_text(section, text)
        self.refresh_errors()

    @on(Select.Changed, '#inventory-choice')
    def _inventory_chosen(self, event: Select.Changed) -> None:
        layer = layer_named(self.app.inventory, event.value) if isinstance(event.value, str) else None
        if layer is None or layer.name == self.draft.layer:
            return
        self.draft.layer = layer.name
        self.draft.path = layer.path
        self.draft.file_names = tuple(InventoryFile(layer.path).app_names())
        self.draft.validate()
        self.refresh_errors()

    # Rendering

    def refresh_errors(self) -> None:
        """Show every error of the draft next to its field, mark sections, and update Save."""
        draft = self.draft
        for form in self.query(FormField):
            form.show_error(draft.error_for(ed.GENERAL, form.key))
        self.query_one(VersionsTable).show_errors(
            draft.error_for(ed.VERSIONS, 'versions'), draft.error_for(ed.VERSIONS, 'default_version'),
        )
        for section in self.query(YamlSection):
            section.show_error(draft.error_for(section.section))
        with_errors = draft.sections_with_errors()
        options = self.query_one('#editor-sections', OptionList)
        mark = self.app.symbols['warning']
        for index, section in enumerate(ed.SECTIONS):
            label = Text(section)
            if section in with_errors:
                label.append(f" {mark}", style='red')
            options.replace_option_prompt_at_index(index, label)
        banner = [error.message for error in draft.errors if error.section == ed.GENERAL and error.field is None]
        if draft.errors and not banner:
            banner = [f"Fix the errors in: {', '.join(section for section in ed.SECTIONS if section in with_errors)}"]
        self.query_one('#editor-error', Static).update(Text('\n'.join(banner), style='red') if banner else '')
        self.query_one('#save', Button).disabled = not draft.dirty or not draft.valid
        self.query_one('#discard', Button).disabled = not draft.edited
        self._refresh_notice()

    def _refresh_notice(self) -> None:
        lines = list(self.notices)
        self.copy_offer = None
        if self.draft.new and self.draft.name:
            lines.extend(self._override_warnings())
        lines.append(f"Saving writes to {layer_label(self.draft.layer)}.")
        self.query_one('#editor-notice-text', Static).update('\n'.join(lines))
        self.query_one('#copy-instead', Button).display = self.copy_offer is not None

    def _override_warnings(self) -> list[str]:
        """Warn when another layer defines the new app's name (spec: new overrides are announced)."""
        inventory = self.app.inventory
        names = [layer.name for layer in inventory.layers]
        if self.draft.layer not in names:
            return []
        target = names.index(self.draft.layer)
        lines = []
        name = self.draft.name
        for index, layer in enumerate(inventory.layers):
            if layer.name == self.draft.layer or (name not in layer.apps and name not in layer.excluded):
                continue
            if index < target:
                lines.append(f"The new app would override the definition of '{name}' from '{layer.name}'.")
                self.copy_offer = (layer.name, name)
            else:
                lines.append(f"The definition of '{name}' from '{layer.name}' would hide the new app.")
        return lines

    # Sections

    @on(OptionList.OptionHighlighted, '#editor-sections')
    def _section(self, event: OptionList.OptionHighlighted) -> None:
        section = next(section for section in ed.SECTIONS if section_id(section) == event.option.id)
        self.show_section(section)

    def show_section(self, section: str) -> None:
        self.section = section
        self.query_one('#editor-switcher', ContentSwitcher).current = section_id(section)
        options = self.query_one('#editor-sections', OptionList)
        index = ed.SECTIONS.index(section)
        if options.highlighted != index:
            options.highlighted = index

    def action_next_section(self) -> None:
        self.show_section(ed.SECTIONS[(ed.SECTIONS.index(self.section) + 1) % len(ed.SECTIONS)])

    def action_previous_section(self) -> None:
        self.show_section(ed.SECTIONS[(ed.SECTIONS.index(self.section) - 1) % len(ed.SECTIONS)])

    # Actions

    def on_button_pressed(self, event: Button.Pressed) -> None:
        handlers = {
            'back': self.action_back_editor,
            'save': self.action_save_app,
            'discard': self.action_discard_app,
            'copy-instead': self.edit_copy_instead,
        }
        handler = handlers.get(event.button.id)
        if handler is not None:
            event.stop()
            handler()

    @work(exclusive=True, group='editor-leave')
    async def action_back_editor(self) -> None:
        if await self.confirm_leave():
            self.app.pop_screen()

    @work(exclusive=True, group='editor-save')
    async def action_save_app(self) -> None:
        await self.save()

    def action_discard_app(self) -> None:
        if not self.draft.edited:
            return
        self.app.switch_screen(AppEditorScreen(self._fresh_draft(), notices=self.notices))
        self.notify('Changes discarded')

    def _fresh_draft(self) -> ed.EntryDraft:
        draft = self.draft
        return ed.EntryDraft(
            draft.inventory, draft.original_text, layer=draft.layer, path=draft.path,
            copied_from=draft.copied_from, file_names=draft.file_names,
        )

    def edit_copy_instead(self) -> None:
        """Replace the new app with a copy of the definition it would override."""
        if self.copy_offer is None:
            return
        layer_name, name = self.copy_offer
        layer = layer_named(self.app.inventory, layer_name)
        text = entry_text(InventoryFile(layer.path).read_text(), name) if layer is not None else None
        if text is None:
            self.notify(f"'{layer_name}' no longer defines '{name}'", severity='warning')
            return
        draft = ed.EntryDraft(
            self.app.inventory, text, layer=self.draft.layer, path=self.draft.path, copied_from=layer_name,
            file_names=self.draft.file_names,
        )
        self.app.switch_screen(AppEditorScreen(draft, notices=[copy_notice(layer_name, name, self.draft.layer)]))

    async def save(self, *, leave: bool = True) -> bool:
        """Write the entry to its inventory and load the inventories again.

        Args:
            leave: Close the editor after saving.

        Returns:
            Whether the entry was saved.
        """
        draft = self.draft
        if not draft.valid:
            self.notify('Fix the errors before saving', severity='error')
            return False
        target = InventoryFile(draft.path)
        problem = target.problem()
        if problem is not None:
            self.notify(
                f"Cannot edit '{ut.Config._display_path(draft.path)}': {problem}. Check it with "
                f"'aplet doctor --inventory {ut.Config._display_path(draft.path)}'",
                severity='error',
            )
            return False
        try:
            current = target.read_text()
            names = entry_names(current)
        except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
            self.notify(f"Unable to read '{draft.path}': {exc}", severity='error')
            return False
        key = draft.original_name if not draft.new and draft.copied_from is None else draft.name
        if draft.copied_from is None and not draft.new:
            on_disk = entry_text(current, key)
            if on_disk != draft.original_text:
                answer = await self.app.push_screen_wait(EntryChangedScreen(key, draft.path, missing=on_disk is None))
                if answer == 'reload':
                    fresh = ed.EntryDraft(
                        draft.inventory, on_disk, layer=draft.layer, path=draft.path, file_names=tuple(names),
                    )
                    self.app.switch_screen(AppEditorScreen(fresh, notices=self.notices))
                    return False
                if answer != 'overwrite':
                    return False
        elif draft.name in names:
            answer = await self.app.push_screen_wait(EntryChangedScreen(draft.name, draft.path))
            if answer != 'overwrite':
                return False
        blocking = draft.save_problems([*names, draft.name])
        if blocking:
            draft._entry_errors.extend(blocking)
            self.refresh_errors()
            self.notify(blocking[0].message, severity='error')
            return False
        text = put_entry(current, key, draft.render())
        try:
            document = ut.Yaml.document(text)
            problem = repeated_keys_problem(document)
            if problem is not None:
                raise ValueError(problem)
            target.write_text(text)
        except (OSError, ValueError, yaml.YAMLError) as exc:
            self.notify(f"Unable to save '{draft.name}': {ut.error_text(exc)}", severity='error')
            return False
        self.notify(f"Saved '{draft.name}' to {layer_label(draft.layer)}")
        if leave:
            self.app.pop_screen()
        highlight_after_reload(self.app, draft.name)
        return True


def highlight_after_reload(app, name: str | None) -> None:
    """Load everything again and highlight ``name`` in the catalog."""
    from .catalog import CatalogScreen

    for screen in app.screen_stack:
        if isinstance(screen, CatalogScreen) and name:
            screen.highlighted = name
    app.refresh_all()


def copy_notice(layer: str, name: str, target: str = ut.Config.USER_LAYER) -> str:
    return (
        f"You are editing a copy of '{layer}''s '{name}'. Saving adds it to {layer_label(target)}, "
        f"where it overrides the definition from '{layer}'."
    )


def open_editor(app, name: str) -> None:
    """Open the editor on the catalog app ``name``: in place, or on a copy for the user inventory."""
    inventory = app.inventory
    definition = inventory.get_app(name)
    if definition is None:
        app.notify(f"'{name}' is not defined by any inventory", severity='warning')
        return
    user = layer_named(inventory, ut.Config.USER_LAYER)
    notices: list[str] = []
    source = definition.source
    if app.editable.get(source) is None:
        layer = layer_named(inventory, source)
        path, copied_from = layer.path, None
        text = _entry(app, path, name)
    elif user is not None and name in user.excluded:
        pattern = user_exclude_pattern(user.excluded[name])
        notices.append(f"Your user inventory defines '{name}' but excludes it by '{pattern}'; this edits your entry.")
        path, copied_from, source = user.path, None, ut.Config.USER_LAYER
        text = _entry(app, path, name)
    else:
        if app.editable.get(ut.Config.USER_LAYER) is not None:
            app.notify(f"Your user inventory cannot be written: {app.editable[ut.Config.USER_LAYER]}", severity='error')
            return
        layer = layer_named(inventory, source)
        text = _entry(app, layer.path, name)
        path, copied_from = user.path, source
        notices.append(copy_notice(source, name))
        pattern = user_exclude_pattern(definition)
        if pattern is not None:
            notices.append(
                f"Your user inventory excludes '{name}' by '{pattern}', so the saved copy is not used until you "
                'remove that pattern.'
            )
        source = ut.Config.USER_LAYER
    if text is None:
        return
    draft = ed.EntryDraft(
        inventory, text, layer=source, path=path, copied_from=copied_from,
        file_names=tuple(InventoryFile(path).app_names()),
    )
    app.push_screen(AppEditorScreen(draft, notices=notices))


def _entry(app, path: Path, name: str) -> str | None:
    try:
        text = InventoryFile(path).entry_text(name)
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        app.notify(f"Unable to read '{path}': {exc}", severity='error')
        return None
    if text is None:
        app.notify(f"'{ut.Config._display_path(path)}' no longer defines '{name}'; refresh with F5", severity='warning')
    return text


def open_new_app(app, layer_name: str = ut.Config.USER_LAYER) -> None:
    """Open the editor on a new app in the inventory ``layer_name``."""
    if app.editable.get(layer_name, 'it is not loaded') is not None:
        app.notify(f"'{layer_name}' is read-only: {app.editable.get(layer_name, 'it is not loaded')}", severity='warning')
        return
    layer = layer_named(app.inventory, layer_name)
    draft = ed.EntryDraft(
        app.inventory, None, layer=layer_name, path=layer.path, file_names=tuple(InventoryFile(layer.path).app_names()),
    )
    app.push_screen(AppEditorScreen(draft))
