"""Removing and renaming apps from the TUI.

:func:`start_remove` asks for a confirmation (with the custom-installer guard
of ``aplet inv rm``) and removes only the app's entry. :func:`start_rename`
asks for the new name, previews every reference with
:func:`aplet.renaming.plan_rename`, and applies the rename after confirmation.
"""

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, Static

from .. import renaming
from .. import utils as ut
from ..inventory_file import InventoryFile, remove_entry
from .editor import highlight_after_reload, layer_label, layer_named


class RemoveAppScreen(ModalScreen[bool]):
    """Confirms removing an app's entry; with ``guard``, explains why that strands an install. Escape cancels."""

    BINDINGS = [Binding('escape', 'dismiss(False)', 'Cancel')]

    def __init__(self, name: str, layer: str, *, guard: str | None = None, revert: bool = False):
        super().__init__()
        self.app_name = name
        self.layer_name = layer
        self.guard = guard
        self.revert = revert

    def compose(self) -> ComposeResult:
        title = f"Revert '{self.app_name}' to upstream?" if self.revert else f"Remove '{self.app_name}'?"
        message = f"This removes '{self.app_name}' from {layer_label(self.layer_name)}; other entries are unchanged."
        if self.guard:
            message += (
                f"\n\n'{self.app_name}' is installed with the custom installer '{self.guard}' from "
                f"{layer_label(self.layer_name)}; without this entry Aplet can no longer uninstall it. Uninstall it "
                f"first, then remove the entry, and install it again with the definition that becomes active."
            )
        with Vertical(classes='dialog'):
            yield Label(title, classes='dialog-title')
            yield Static(message, id='remove-message')
            with Horizontal(classes='dialog-buttons'):
                yield Button('Cancel', id='no', variant='primary' if self.guard else 'default')
                yield Button('Remove anyway' if self.guard else ('Revert' if self.revert else 'Remove'), id='yes', variant='error')

    def on_mount(self) -> None:
        self.query_one('#no' if self.guard else '#yes', Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == 'yes')


def start_remove(app, name: str, *, revert: bool = False) -> None:
    """Ask to remove the catalog app ``name`` from its editable inventory, then remove it."""
    definition = app.inventory.get_app(name)
    if definition is None:
        return
    layer = definition.source
    reason = app.editable.get(layer, 'it is not loaded')
    if reason is not None:
        app.notify(f"'{name}' comes from '{layer}', which is read-only: {reason}", severity='warning')
        return
    guard = app.inventory.custom_installer_guard(name, layer)
    hidden = list(definition.hidden_sources or [])

    def confirmed(answer: bool | None) -> None:
        if not answer:
            return
        path = layer_named(app.inventory, layer).path
        target = InventoryFile(path)
        problem = target.problem()
        if problem is not None:
            app.notify(f"Cannot edit '{ut.Config._display_path(path)}': {problem}", severity='error')
            return
        try:
            target.write_text(remove_entry(target.read_text(), name))
        except KeyError:
            app.notify(f"'{ut.Config._display_path(path)}' no longer defines '{name}'", severity='warning')
            return
        except Exception as exc:
            app.notify(f"Unable to remove '{name}': {ut.error_text(exc)}", severity='error')
            return
        app.notify(f"Removed '{name}' from {layer_label(layer)}")
        if guard:
            app.notify(f"'{name}' can no longer be uninstalled with '{guard}'", severity='warning')
        if hidden:
            app.notify(f"The definition of '{name}' from '{hidden[-1]}' is now active")
        highlight_after_reload(app, name if hidden else None)

    app.push_screen(RemoveAppScreen(name, layer, guard=guard, revert=revert), confirmed)


class RenameScreen(ModalScreen[renaming.RenamePlan | None]):
    """Asks for the new name, previews the references, and returns the confirmed plan."""

    BINDINGS = [Binding('escape', 'dismiss(None)', 'Cancel')]

    def __init__(self, inventory, name: str):
        super().__init__()
        self.inventory = inventory
        self.app_name = name
        self.plan: renaming.RenamePlan | None = None

    def compose(self) -> ComposeResult:
        with Vertical(classes='dialog wide'):
            yield Label(f"Rename '{self.app_name}'", classes='dialog-title')
            yield Input(placeholder='New name', id='new-name')
            with VerticalScroll(id='rename-preview'):
                yield Static('Type the new name to see what changes.', id='rename-body')
            with Horizontal(classes='dialog-buttons'):
                yield Button('Rename', id='yes', variant='warning', disabled=True)
                yield Button('Cancel', id='no')

    @on(Input.Changed, '#new-name')
    def _typed(self, event: Input.Changed) -> None:
        self.plan = renaming.plan_rename(self.inventory, self.app_name, event.value) if event.value.strip() else None
        self.query_one('#rename-body', Static).update(self.preview())
        self.query_one('#yes', Button).disabled = self.plan is None or not self.plan.allowed

    @on(Input.Submitted, '#new-name')
    def _submitted(self, event: Input.Submitted) -> None:
        if self.plan is not None and self.plan.allowed:
            self.dismiss(self.plan)

    def preview(self) -> Text:
        plan = self.plan
        text = Text()
        if plan is None:
            return Text('Type the new name to see what changes.')
        for refusal in plan.refusals:
            text.append(f"{refusal}\n", style='red')
        if plan.refusals:
            return text
        for warning in plan.warnings:
            text.append(f"{self.app.symbols['warning']} {warning}\n", style='yellow')
        text.append('Updated\n', style='bold')
        for ref in plan.references:
            if ref.updated:
                text.append(f"  {ref.where}: {ref.detail}\n")
        kept = [ref for ref in plan.references if not ref.updated]
        if kept:
            text.append('Not updated\n', style='bold yellow')
            for ref in kept:
                text.append(f"  {ref.where}: {ref.detail}", style='yellow')
                text.append(f" ({ref.reason})\n", style='dim')
        return text

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(self.plan if event.button.id == 'yes' and self.plan is not None and self.plan.allowed else None)


def start_rename(app, name: str) -> None:
    """Ask for a new name for the catalog app ``name``, then rename it everywhere Aplet controls."""
    refusals = renaming.rename_refusals(app.inventory, name)
    if refusals:
        app.notify(refusals[0], severity='warning')
        return
    _rename(app, name)


def _rename(app, name: str) -> None:
    async def flow() -> None:
        plan = await app.push_screen_wait(RenameScreen(app.inventory, name))
        if plan is None:
            return
        if plan.config_changes and not await app.config_writable():
            return
        try:
            renaming.apply_rename(plan)
        except Exception as exc:
            app.notify(f"Unable to rename '{name}': {ut.error_text(exc)}", severity='error')
            return
        app.notify(f"Renamed '{name}' to '{plan.new}'")
        highlight_after_reload(app, plan.new)

    app.run_worker(flow(), exclusive=True, group='rename')
