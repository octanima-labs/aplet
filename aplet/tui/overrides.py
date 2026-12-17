"""Reviewing user overrides in the TUI: comparison with upstream, mark reviewed, try upstream, revert.

A user override is an app of the user inventory that hides definitions from
registered sources (see :meth:`aplet.inventory.AppInventory.override_reviews`).
:class:`OverrideCompareScreen` shows the user's definition next to a hidden one
with the differing lines marked; differences of comments, blank lines,
indentation, quoting, or key order never show, as for the fingerprints.
"""

import difflib

import yaml
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, ScrollableContainer, Vertical
from textual.screen import ModalScreen
from textual.widgets import Label, Static

from .. import utils as ut
from ..inventory_file import InventoryFile, entry_text
from .editor import highlight_after_reload, layer_named, user_exclude_pattern
from .widgets import Button, Select


def definition_text(path, name: str) -> str:
    """Return the loaded entry ``name`` of the file at ``path`` as YAML with sorted keys and no comments."""
    text = entry_text(InventoryFile(path).read_text(), name)
    if text is None:
        return ''
    data = ut.Yaml.loads(text).get(name) or {}
    return yaml.safe_dump(data, sort_keys=True, default_flow_style=False, allow_unicode=True, width=4096)


def compare_lines(left: str, right: str) -> tuple[Text, Text]:
    """Return both texts with the lines that differ marked."""
    a, b = left.splitlines(), right.splitlines()
    left_text, right_text = Text(), Text()
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
        for line in a[i1:i2]:
            left_text.append(f"{'  ' if tag == 'equal' else '- '}{line}\n", style='' if tag == 'equal' else 'red')
        for line in b[j1:j2]:
            right_text.append(f"{'  ' if tag == 'equal' else '+ '}{line}\n", style='' if tag == 'equal' else 'green')
    return left_text, right_text


class OverrideCompareScreen(ModalScreen[str | None]):
    """Shows the user's definition and a hidden one side by side.

    Dismisses with ``reviewed``, ``try``, ``revert``, or ``None``.
    """

    BINDINGS = [Binding('escape', 'dismiss(None)', 'Close')]

    def __init__(self, inventory, review):
        super().__init__()
        self.inventory = inventory
        self.review = review
        self.layer_name = review.hidden[-1].layer

    def compose(self) -> ComposeResult:
        review = self.review
        with Vertical(classes='dialog full'):
            yield Label(f"'{review.name}': your definition and upstream", classes='dialog-title')
            with Horizontal(classes='bar'):
                yield Label('Compare with', classes='field-label')
                yield Select(
                    [(f"{item.layer} ({item.status})", item.layer) for item in reversed(review.hidden)],
                    value=self.layer_name, allow_blank=False, id='compare-layer',
                )
            with Horizontal(classes='compare-columns'):
                with ScrollableContainer(classes='compare-pane'):
                    yield Static('', id='compare-mine')
                with ScrollableContainer(classes='compare-pane'):
                    yield Static('', id='compare-upstream')
            with Horizontal(classes='dialog-buttons'):
                if review.changed:
                    yield Button('Mark reviewed', id='reviewed')
                yield Button('Try upstream', id='try')
                yield Button('Revert to upstream', id='revert', variant='error')
                yield Button('Close', id='close')

    def on_mount(self) -> None:
        self.show()

    def show(self) -> None:
        user = layer_named(self.inventory, ut.Config.USER_LAYER)
        hidden = layer_named(self.inventory, self.layer_name)
        left, right = compare_lines(
            definition_text(user.path, self.review.name), definition_text(hidden.path, self.review.name),
        )
        mine = Text('Your user inventory\n', style='bold')
        mine.append_text(left)
        upstream = Text(f"{self.layer_name}\n", style='bold')
        upstream.append_text(right)
        self.query_one('#compare-mine', Static).update(mine)
        self.query_one('#compare-upstream', Static).update(upstream)

    @on(Select.Changed, '#compare-layer')
    def _layer(self, event: Select.Changed) -> None:
        if isinstance(event.value, str) and event.value != self.layer_name:
            self.layer_name = event.value
            self.show()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(None if event.button.id == 'close' else event.button.id)


def open_compare(app, name: str) -> None:
    """Open the comparison of the user override ``name``, then run the action chosen there."""
    review = next((item for item in app.inventory.override_reviews() if item.name == name), None)
    if review is None:
        app.notify(f"'{name}' is not a user override", severity='warning')
        return

    def chosen(action: str | None) -> None:
        if action == 'reviewed':
            mark_reviewed(app, name)
        elif action == 'try':
            try_upstream(app, name)
        elif action == 'revert':
            from .dialogs import start_remove

            start_remove(app, name, revert=True)

    app.push_screen(OverrideCompareScreen(app.inventory, review), chosen)


def mark_reviewed(app, name: str) -> None:
    """Remember the current upstream definitions of the override ``name``, like ``aplet inv overrides --reviewed``."""
    try:
        app.inventory.mark_overrides_reviewed([name])
    except OSError as exc:
        app.notify(f"Unable to save the review: {exc}", severity='error')
        return
    app.notify(f"'{name}' marked as reviewed")
    highlight_after_reload(app, name)


def _save_user_exclude(app, name: str, patterns: list[str], message: str) -> None:
    async def flow() -> None:
        if not await app.config_writable():
            return
        try:
            ut.Config.save_changes({ut.Config.USER_EXCLUDE_KEY: patterns})
        except Exception as exc:
            app.notify(f"Unable to save the config file: {ut.error_text(exc)}", severity='error')
            return
        app.notify(message)
        highlight_after_reload(app, name)

    app.run_worker(flow(), exclusive=True, group='user-exclude')


def try_upstream(app, name: str) -> None:
    """Exclude the user's ``name`` (``USER_INVENTORY.exclude``) so the upstream definition becomes active."""
    patterns = list(ut.Config.user_inventory_exclude())
    if name not in patterns:
        patterns.append(name)
    _save_user_exclude(
        app, name, patterns,
        f"Trying the upstream '{name}'. Your entry stays in your user inventory; use it again from the app details",
    )


def use_mine_again(app, name: str) -> None:
    """Remove ``name`` from ``USER_INVENTORY.exclude`` so the user's definition is used again."""
    user = layer_named(app.inventory, ut.Config.USER_LAYER)
    definition = user.excluded.get(name) if user is not None else None
    if definition is None:
        app.notify(f"Your user inventory does not exclude '{name}'", severity='warning')
        return
    pattern = user_exclude_pattern(definition)
    if pattern != name:
        app.notify(f"'{name}' is excluded by '{pattern}'; nothing changed", severity='warning')
        return
    patterns = [text for text in ut.Config.user_inventory_exclude() if text != name]
    _save_user_exclude(app, name, patterns, f"Using your definition of '{name}' again")


def excluded_user_entry(app, name: str) -> str | None:
    """Return the pattern that excludes the user's own ``name`` when another layer's definition is active."""
    user = layer_named(app.inventory, ut.Config.USER_LAYER)
    if user is None or name not in user.excluded:
        return None
    return user_exclude_pattern(user.excluded[name])
