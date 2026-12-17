"""Form widgets of the app editor: text and token fields, the versions table, and YAML sections.

Each widget reports user edits to the :class:`~aplet.tui.editor.AppEditorScreen`
(``self.screen``), which updates the :class:`~aplet.tui.entry_draft.EntryDraft`
and then tells every widget which error to show.
"""

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Label, Static, TextArea

from .. import utils as ut
from .entry_draft import FieldError
from .widgets import Button, Input, Select


def yaml_language() -> str | None:
    """Return ``'yaml'`` when the YAML grammar is available (``textual[syntax]``), else ``None`` (plain text)."""
    try:
        return 'yaml' if 'yaml' in TextArea().available_languages else None
    except Exception:
        return None


def tokens(text: str) -> list[str]:
    """Split a comma- or space-separated list typed in a form field."""
    return [token for token in text.replace(',', ' ').split() if token]


def error_text(error: FieldError | None) -> str:
    if error is None:
        return ''
    return f"Line {error.line}: {error.message}" if error.line else error.message


class FieldErrorLabel(Static):
    """The error under a field; hidden when there is none."""

    def show(self, error: FieldError | None) -> None:
        self.update(Text(error_text(error)))
        self.set_class(error is None, 'empty')


class FieldBox(Vertical):
    """A form field: label, input, help, and error; ``-focused`` while one of them has the focus.

    Textual does not restyle descendants on ``:focus-within``, so the class
    shows the help line and colors the label instead.
    """

    DEFAULT_CSS = 'FieldBox { height: auto; }'

    def on_descendant_focus(self) -> None:
        self.add_class('-focused')

    def on_descendant_blur(self) -> None:
        self.remove_class('-focused')


class FormField(FieldBox):
    """A labelled text input for one entry key, with its help and its error.

    The help line shows while the field has the focus, and on hover as a tooltip.

    Args:
        key: Entry key (``description``…), or ``name``.
        label: Label shown above the input.
        value: Initial value; lists are shown comma-separated.
        hint: Placeholder text: an example value.
        help: What the field holds, in one line.
        token_list: The value is a list of tokens.
        multiline: Edit the value in a three-line text area (line breaks kept).
    """

    def __init__(
        self, key: str, label: str, value, *, hint: str = '', help: str = '', token_list: bool = False,
        multiline: bool = False,
    ):
        super().__init__(id=f'field-{key}', classes='form-field')
        self.key = key
        self.label = label
        self.token_list = token_list
        self.multiline = multiline
        if token_list:
            self.initial = ', '.join(str(item) for item in (value or []))
        else:
            self.initial = '' if value is None else str(value)
        self.hint = hint
        self.help = help
        if help:
            self.tooltip = help

    def compose(self) -> ComposeResult:
        yield Label(self.label, classes='field-label')
        if self.multiline:
            yield TextArea(
                self.initial, soft_wrap=True, compact=True, placeholder=self.hint, id=f'input-{self.key}',
                classes='field-text',
            )
        else:
            yield Input(self.initial, placeholder=self.hint, id=f'input-{self.key}')
        if self.help:
            yield Static(self.help, classes='field-help')
        yield FieldErrorLabel('', classes='field-error empty')

    @property
    def editor(self) -> Input | TextArea:
        return self.query_one(f'#input-{self.key}')

    def value(self):
        editor = self.editor
        text = editor.text if isinstance(editor, TextArea) else editor.value
        if self.token_list:
            return tokens(text)
        return text.strip()

    @on(Input.Changed)
    @on(TextArea.Changed)
    def _changed(self, event) -> None:
        event.stop()
        self.screen.field_changed(self.key, self.value())

    def show_error(self, error: FieldError | None) -> None:
        self.query_one(FieldErrorLabel).show(error)
        self.editor.set_class(error is not None, '-invalid')


def _flow(value) -> str:
    import yaml

    return yaml.safe_dump(value, default_flow_style=True, sort_keys=False, width=4096).strip()


def parse_version_value(text: str):
    """Return a versions-table value: ``None`` when empty, a mapping for ``{…}`` text, else the text."""
    text = text.strip()
    if not text:
        return None
    if text.startswith('{'):
        try:
            loaded = ut.Yaml.loads(text)
        except Exception:
            return text
        return loaded
    return text


class VersionRow(Horizontal):
    """One row of the versions table: name, value, remove."""

    def __init__(self, name: str, value, index: int):
        super().__init__(classes='version-row')
        self.version_name = name
        self.version_value = value
        self.index = index

    def compose(self) -> ComposeResult:
        yield Input(self.version_name, placeholder='name (20, lts…)', classes='version-name')
        value = '' if self.version_value is None else (
            self.version_value if isinstance(self.version_value, str) else _flow(self.version_value)
        )
        yield Input(value, placeholder='value (optional)', classes='version-value')
        yield Button('✕' if self.app.symbols.unicode else 'x', classes='version-remove', tooltip='Remove this version')

    def row(self) -> tuple[str, object]:
        name = self.query_one('.version-name', Input).value.strip()
        return name, parse_version_value(self.query_one('.version-value', Input).value)


class VersionsTable(Vertical):
    """The ``versions`` table and the ``default_version`` choice."""

    DEFAULT_CSS = 'VersionsTable { height: auto; }'

    def __init__(self, versions, default_version):
        super().__init__(id='versions-table')
        if isinstance(versions, list):
            versions = {str(name): None for name in versions}
        self.versions = dict(versions or {})
        self.default_version = default_version or 'latest'

    def compose(self) -> ComposeResult:
        with Horizontal(classes='version-columns'):
            yield Label('Name', classes='version-name')
            yield Label('Value (optional)', classes='version-value')
            yield Label('', classes='version-spacer')
        with Vertical(id='version-rows'):
            for index, (name, value) in enumerate(self.versions.items()):
                yield VersionRow(str(name), value, index)
        yield Button('Add version', id='add-version')
        yield FieldErrorLabel('', classes='field-error empty', id='versions-error')
        yield Label('Default version', classes='field-label')
        yield Select(self._options(), value=self.default_version, allow_blank=False, id='default-version')
        yield FieldErrorLabel('', classes='field-error empty', id='default-error')

    def _options(self) -> list[tuple[str, str]]:
        names = ['latest', *(name for name, _ in self.rows() if name and name != 'latest')] if self.is_mounted else [
            'latest', *(str(name) for name in self.versions if str(name) != 'latest'),
        ]
        if self.default_version not in names:
            names.append(self.default_version)
        return [(name, name) for name in names]

    def rows(self) -> list[tuple[str, object]]:
        return [row.row() for row in self.query(VersionRow)]

    def _changed(self) -> None:
        self.screen.versions_changed(self.rows())
        select = self.query_one('#default-version', Select)
        current = select.value
        self.default_version = current if isinstance(current, str) else 'latest'
        select.set_options(self._options())
        select.value = self.default_version

    @on(Input.Changed)
    def _input(self, event: Input.Changed) -> None:
        event.stop()
        self._changed()

    @on(Select.Changed, '#default-version')
    def _default(self, event: Select.Changed) -> None:
        event.stop()
        if isinstance(event.value, str):
            self.default_version = event.value
            self.screen.field_changed('default_version', None if event.value == 'latest' else event.value)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == 'add-version':
            rows = self.query_one('#version-rows', Vertical)
            rows.mount(VersionRow('', None, len(self.rows())))
            self.call_after_refresh(lambda: self.query(VersionRow).last().query_one(Input).focus())
            self.call_after_refresh(self._show_columns)
        elif event.button.has_class('version-remove'):
            row = next(ancestor for ancestor in event.button.ancestors if isinstance(ancestor, VersionRow))
            row.remove()
            self.call_after_refresh(self._changed)
            self.call_after_refresh(self._show_columns)

    def on_mount(self) -> None:
        self._show_columns()

    def _show_columns(self) -> None:
        """Show the column titles only above rows."""
        self.query_one('.version-columns').display = bool(self.query(VersionRow))

    def show_errors(self, versions: FieldError | None, default: FieldError | None) -> None:
        self.query_one('#versions-error', FieldErrorLabel).show(versions)
        self.query_one('#default-error', FieldErrorLabel).show(default)


class YamlSection(Vertical):
    """A section of the entry edited as YAML text, with its error.

    Args:
        section: Editor section (``Managers``…).
        text: Initial text, key line and comments included.
    """

    def __init__(self, section: str, text: str, **kwargs):
        super().__init__(**kwargs)
        self.section = section
        self.initial = text

    def compose(self) -> ComposeResult:
        yield TextArea(
            self.initial, language=yaml_language(), show_line_numbers=True, tab_behavior='indent',
            soft_wrap=False, classes='yaml-text',
        )
        yield FieldErrorLabel('', classes='field-error empty')

    @property
    def text(self) -> str:
        return self.query_one(TextArea).text

    @on(TextArea.Changed)
    def _changed(self, event: TextArea.Changed) -> None:
        event.stop()
        self.screen.section_changed(self.section, self.text)

    def show_error(self, error: FieldError | None) -> None:
        self.query_one(FieldErrorLabel).show(error)
        self.query_one(TextArea).set_class(error is not None, '-invalid')
