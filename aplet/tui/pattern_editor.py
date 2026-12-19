"""The pattern editor of Settings, and the app picker it shares with version pins.

:class:`PatternEditor` edits one list of app patterns (names, globs, ``tag:``
and ``category:`` patterns, see :mod:`aplet.patterns`), one per line. Each line
is validated as it is typed, and a preview lists the apps every pattern
matches and, for source filters, the apps the layer lets through and leaves
out. :class:`PatternEditorScreen` shows it in a dialog for source filters;
the Hidden apps section embeds it.
"""

from dataclasses import dataclass

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Label, OptionList, Static, TextArea
from textual.widgets.option_list import Option
from textual.widgets.selection_list import Selection

from .. import utils as ut
from ..inventory import InventoryLayer
from ..patterns import parse_pattern
from .widgets import Button, Input, SelectionList


#: Kinds of pattern lists: a source's ``include`` or ``exclude`` (and
#: ``USER_INVENTORY.exclude``), or ``HIDDEN_APPS``.
INCLUDE = 'include'
EXCLUDE = 'exclude'
HIDDEN = 'hidden'
#: What :class:`PatternEditorScreen` returns to reset the field.
RESET = 'reset'


@dataclass(frozen=True)
class Subject:
    """An app the patterns are matched against.

    Attributes:
        name: App name.
        app: The parsed definition, or ``None`` for an invalid entry, which
            only name patterns match.
    """

    name: str
    app: object | None = None


def parse_lines(text: str) -> tuple[list[str], list[str]]:
    """Return the patterns of ``text`` (one per non-blank line) and the errors, as ``line N: reason``."""
    patterns: list[str] = []
    errors: list[str] = []
    for number, line in enumerate(text.splitlines(), start=1):
        pattern = line.strip()
        if not pattern:
            continue
        try:
            parse_pattern(pattern)
        except (TypeError, ValueError) as exc:
            errors.append(f"line {number}: {ut.error_text(exc)}")
            continue
        if pattern not in patterns:
            patterns.append(pattern)
    return patterns, errors


def pattern_matches(pattern: str, subjects: list[Subject]) -> list[str]:
    """Return the names of ``subjects`` that ``pattern`` matches (tag and category patterns skip invalid entries)."""
    parsed = parse_pattern(pattern)
    if parsed.kind == 'name':
        return [subject.name for subject in subjects if parsed.matches(subject.name)]
    return [subject.name for subject in subjects if subject.app is not None and parsed.matches_app(subject.app)]


def filter_split(
    subjects: list[Subject], include: list[str] | None, exclude: list[str],
) -> tuple[list[str], list[str]]:
    """Return the names the filters let through and those they leave out, as the layer's filters would."""
    layer = InventoryLayer(name='preview', path=ut.Config.FILE, include=tuple(include) if include else None, exclude=tuple(exclude))
    kept, left_out = [], []
    for subject in subjects:
        (kept if layer.selects(subject.name, subject.app) else left_out).append(subject.name)
    return kept, left_out


def preview_text(
    kind: str,
    patterns: list[str],
    subjects: list[Subject],
    *,
    other: list[str] | None = None,
) -> Text:
    """Return the preview of ``patterns``: the apps each one matches, then the overall effect.

    Args:
        kind: :data:`INCLUDE`, :data:`EXCLUDE`, or :data:`HIDDEN`.
        patterns: Valid patterns being edited.
        subjects: The apps to match.
        other: For source filters, the layer's other filter list (the
            ``exclude`` patterns while editing ``include``, and the other way round).
    """
    text = Text()
    if not patterns:
        text.append('No patterns.\n', style='dim')
    for pattern in patterns:
        names = pattern_matches(pattern, subjects)
        text.append(pattern, style='bold')
        if names:
            text.append(f"  {len(names)} app{'s' if len(names) != 1 else ''}\n")
            text.append(f"    {', '.join(names)}\n", style='dim')
        else:
            text.append('  matches no app\n', style='yellow')
    if kind == HIDDEN:
        hidden = sorted({name for pattern in patterns for name in pattern_matches(pattern, subjects)})
        text.append(f"\nHidden ({len(hidden)}): ", style='bold')
        text.append(', '.join(hidden) or '-')
        return text
    include = patterns if kind == INCLUDE else other
    exclude = patterns if kind == EXCLUDE else (other or [])
    kept, left_out = filter_split(subjects, include or None, exclude)
    text.append(f"\nLet through ({len(kept)}): ", style='bold green')
    text.append(', '.join(kept) or '-')
    text.append(f"\nLeft out ({len(left_out)}): ", style='bold red')
    text.append(', '.join(left_out) or '-')
    return text


class PatternEditor(Vertical):
    """Edits a list of app patterns, one per line, with live validation and a preview.

    Args:
        kind: :data:`INCLUDE`, :data:`EXCLUDE`, or :data:`HIDDEN`.
        patterns: The patterns to start from.
        subjects: The apps the preview matches against.
        other: For source filters, the layer's other filter list.
    """

    BINDINGS = [Binding('ctrl+o', 'pick_apps', 'Pick apps by name')]

    class Changed(Message):
        """The patterns changed; ``valid`` tells whether every line is a valid pattern."""

        def __init__(self, editor: 'PatternEditor', patterns: list[str], valid: bool):
            super().__init__()
            self.editor = editor
            self.patterns = patterns
            self.valid = valid

        @property
        def control(self) -> 'PatternEditor':
            return self.editor

    def __init__(
        self,
        kind: str,
        patterns: list[str],
        subjects: list[Subject],
        *,
        other: list[str] | None = None,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self.kind = kind
        self.initial = list(patterns)
        self.subjects = subjects
        self.other = other
        self.patterns = list(patterns)
        self.errors: list[str] = []

    @property
    def valid(self) -> bool:
        return not self.errors

    def compose(self) -> ComposeResult:
        with Horizontal(classes='pattern-columns'):
            with Vertical(classes='pattern-input'):
                yield Static('One pattern per line: a name, a glob, tag:…, or category:…', classes='hint')
                text = TextArea('\n'.join(self.initial), classes='pattern-text panel', soft_wrap=False)
                text.border_title = 'Patterns'
                text.border_subtitle = 'ctrl+o picks apps'
                yield text
                yield Static('', classes='pattern-errors')
                yield Button('Pick apps…', classes='pick-apps')
            preview = VerticalScroll(classes='pattern-preview panel')
            preview.border_title = 'Preview'
            with preview:
                yield Static('', classes='pattern-preview-body')

    def on_mount(self) -> None:
        self._update(self.query_one(TextArea).text, notify=False)

    def set_patterns(self, patterns: list[str]) -> None:
        """Replace the text with ``patterns``."""
        self.query_one(TextArea).load_text('\n'.join(patterns))

    @on(TextArea.Changed)
    def _changed(self, event: TextArea.Changed) -> None:
        event.stop()
        self._update(event.text_area.text, notify=True)

    def _update(self, text: str, *, notify: bool) -> None:
        self.patterns, self.errors = parse_lines(text)
        errors = self.query_one('.pattern-errors', Static)
        errors.update(Text('\n'.join(self.errors), style='red') if self.errors else '')
        self.query_one('.pattern-preview-body', Static).update(
            preview_text(self.kind, self.patterns, self.subjects, other=self.other)
        )
        if notify:
            self.post_message(self.Changed(self, list(self.patterns), self.valid))

    @on(Button.Pressed, '.pick-apps')
    def _pick(self, event: Button.Pressed) -> None:
        event.stop()
        self.action_pick_apps()

    def action_pick_apps(self) -> None:
        """Open the list of apps and add the names picked as patterns."""

        def picked(names: list[str] | None) -> None:
            if not names:
                return
            added = [name for name in names if name not in self.patterns]
            if added:
                area = self.query_one(TextArea)
                text = area.text.rstrip('\n')
                area.load_text('\n'.join(filter(None, [text, *added])))

        names = sorted({subject.name for subject in self.subjects})
        self.app.push_screen(AppPickerScreen(names, title='Pick apps', multiple=True), picked)


class PatternEditorScreen(ModalScreen):
    """A dialog around :class:`PatternEditor` for a source filter.

    Dismisses with the new patterns, :data:`RESET` to remove the user's value,
    or ``None`` when cancelled.

    Args:
        title: Dialog title.
        origin: Origin label of the field.
        can_reset: Whether to offer the reset (the user file sets the value).
    """

    BINDINGS = [
        Binding('escape', 'dismiss(None)', 'Cancel'),
        Binding('ctrl+s', 'apply', 'Apply the patterns'),
        Binding('ctrl+t', 'reset', 'Reset to the system or default value'),
    ]

    def __init__(
        self,
        title: str,
        kind: str,
        patterns: list[str],
        subjects: list[Subject],
        *,
        origin: str,
        can_reset: bool,
        other: list[str] | None = None,
    ):
        super().__init__()
        self.title_text = title
        self.kind = kind
        self.patterns = patterns
        self.subjects = subjects
        self.origin = origin
        self.can_reset = can_reset
        self.other = other

    def compose(self) -> ComposeResult:
        with Vertical(classes='dialog wide'):
            yield Label(f"{self.title_text}  (from {self.origin})", classes='dialog-title')
            yield PatternEditor(self.kind, self.patterns, self.subjects, other=self.other, id='pattern-editor')
            with Horizontal(classes='dialog-buttons'):
                yield Button('Apply', id='apply')
                if self.can_reset:
                    yield Button('Reset', id='reset', tooltip='Remove your value; the system or default value applies')
                yield Button('Cancel', id='cancel')

    def on_mount(self) -> None:
        self.query_one(TextArea).focus()

    @on(PatternEditor.Changed)
    def _changed(self, event: PatternEditor.Changed) -> None:
        self.query_one('#apply', Button).disabled = not event.valid

    def action_apply(self) -> None:
        editor = self.query_one(PatternEditor)
        if editor.valid:
            self.dismiss(list(editor.patterns))

    def action_reset(self) -> None:
        if self.can_reset:
            self.dismiss(RESET)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == 'apply':
            self.action_apply()
        elif event.button.id == 'reset':
            self.action_reset()
        elif event.button.id == 'cancel':
            self.dismiss(None)


class AppPickerScreen(ModalScreen):
    """A searchable list of app names.

    Dismisses with the names picked (a list), or ``None`` when cancelled. With
    ``multiple=False`` the first name chosen closes the dialog.
    """

    BINDINGS = [Binding('escape', 'dismiss(None)', 'Cancel')]

    def __init__(self, names: list[str], *, title: str, multiple: bool):
        super().__init__()
        self.names = names
        self.title_text = title
        self.multiple = multiple
        self.shown = list(names)
        self.chosen: set[str] = set()

    def compose(self) -> ComposeResult:
        with Vertical(classes='dialog'):
            yield Label(self.title_text, classes='dialog-title')
            yield Input(placeholder='Filter', id='picker-filter')
            if self.multiple:
                yield SelectionList(*(Selection(name, name) for name in self.names), id='picker-list')
            else:
                yield OptionList(*(Option(name, id=name) for name in self.names), id='picker-list')
            with Horizontal(classes='dialog-buttons'):
                if self.multiple:
                    yield Button('Add', id='add')
                yield Button('Cancel', id='cancel')

    def on_mount(self) -> None:
        self.query_one('#picker-filter', Input).focus()

    @on(Input.Changed, '#picker-filter')
    def _filter(self, event: Input.Changed) -> None:
        text = event.value.strip().lower()
        shown = [name for name in self.names if text in name.lower()]
        widget = self.query_one('#picker-list')
        self.shown = shown
        if self.multiple:
            chosen = set(self.chosen)
            widget.clear_options()
            widget.add_options([Selection(name, name, name in chosen) for name in shown])
            self.chosen = chosen
        else:
            widget.clear_options()
            widget.add_options([Option(name, id=name) for name in shown])

    @on(Input.Submitted, '#picker-filter')
    def _submitted(self, event: Input.Submitted) -> None:
        self.query_one('#picker-list').focus()

    @on(SelectionList.SelectedChanged, '#picker-list')
    def _selected(self, event: SelectionList.SelectedChanged) -> None:
        visible = set(self.shown)
        self.chosen = {name for name in self.chosen if name not in visible} | set(event.selection_list.selected)

    @on(OptionList.OptionSelected, '#picker-list')
    def _chosen(self, event: OptionList.OptionSelected) -> None:
        self.dismiss([event.option.id])

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == 'add':
            self.dismiss([name for name in self.names if name in self.chosen])
        elif event.button.id == 'cancel':
            self.dismiss(None)


class ConfirmScreen(ModalScreen[bool]):
    """Asks a yes/no question; Escape answers no."""

    BINDINGS = [Binding('escape', 'dismiss(False)', 'Cancel')]

    def __init__(self, title: str, message: str, *, confirm: str = 'Confirm'):
        super().__init__()
        self.title_text = title
        self.message = message
        self.confirm = confirm

    def compose(self) -> ComposeResult:
        with Vertical(classes='dialog'):
            yield Label(self.title_text, classes='dialog-title')
            yield Static(self.message)
            with Horizontal(classes='dialog-buttons'):
                yield Button(self.confirm, id='yes', variant='error')
                yield Button('Cancel', id='no')

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == 'yes')

