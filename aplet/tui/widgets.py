"""Compact form widgets and the logo of the TUI.

The TUI draws buttons, checkboxes, inputs, and selects one row high (Textual's
compact style). Screens import :class:`Button`, :class:`Checkbox`,
:class:`Input`, :class:`Select`, and :class:`SelectionList` from here instead
of :mod:`textual.widgets`; pass ``compact=False`` for the standard three-row
look. Their messages (``Button.Pressed``, ``Input.Changed``…) are Textual's, so
handlers and queries by the Textual classes still match.

Checkboxes and selection lists draw an outlined box, ``[✔]`` or ``[ ]``, with
no background, instead of Textual's filled block with an ``X``.

:class:`SectionHeader` is the title of a pane with a collapsible help below it.
"""

from rich.console import RenderableType
from rich.segment import Segment
from rich.style import Style
from textual import widgets
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.message import Message
from textual.strip import Strip
from textual.widgets.option_list import OptionDoesNotExist

LOGO = '\n'.join((
    '┏┓┏┓┓ ┏┓┏┳┓',
    '┣┫┣┛┃ ┣  ┃ ',
    '┛┗┛ ┗┛┗┛ ┻ ',
))
"""The three-row "APLET" logo; :data:`LOGO_ASCII` replaces it without Unicode."""

LOGO_ASCII = 'Aplet'

CHECK = '✔'
"""The glyph inside a checked box; ``CHECK_ASCII`` without Unicode."""

CHECK_ASCII = 'x'

BOX = ('[', ']')
"""The sides of a checkbox."""


def check_glyph(widget) -> str:
    """Return the check of ``widget``'s app: ``✔``, or ``x`` when it draws plain text."""
    symbols = getattr(widget.app, 'symbols', None)
    return CHECK if symbols is None or symbols.unicode else CHECK_ASCII


class Button(widgets.Button):
    """A Textual button, compact by default."""

    def __init__(self, *args, compact: bool = True, **kwargs):
        super().__init__(*args, compact=compact, **kwargs)


class Checkbox(widgets.Checkbox):
    """A Textual checkbox, compact by default, drawn as an outlined box."""

    COMPONENT_CLASSES = widgets.Checkbox.COMPONENT_CLASSES | {'checkbox--box', 'checkbox--check'}
    DEFAULT_CSS = """
    Checkbox {
        & > .checkbox--box { color: $foreground-muted; }
        & > .checkbox--check { color: $text-success; text-style: bold; }
    }
    """

    def __init__(self, *args, compact: bool = True, **kwargs):
        super().__init__(*args, compact=compact, **kwargs)

    @property
    def _button(self) -> Content:
        box = self.get_visual_style('checkbox--box', partial=True)
        check = self.get_visual_style('checkbox--check', partial=True)
        return Content.assemble(
            (BOX[0], box), (check_glyph(self) if self.value else ' ', check), (BOX[1], box), ' ',
        )


class Input(widgets.Input):
    """A Textual input, compact by default."""

    def __init__(self, *args, compact: bool = True, **kwargs):
        super().__init__(*args, compact=compact, **kwargs)


class Select(widgets.Select):
    """A Textual select, compact by default."""

    def __init__(self, *args, compact: bool = True, **kwargs):
        super().__init__(*args, compact=compact, **kwargs)



class SelectionList(widgets.SelectionList):
    """A Textual selection list whose options start with an outlined box."""

    COMPONENT_CLASSES = widgets.SelectionList.COMPONENT_CLASSES | {'selection-list--box', 'selection-list--check'}
    DEFAULT_CSS = """
    SelectionList {
        & > .selection-list--box { color: $foreground-muted; }
        & > .selection-list--check { color: $text-success; text-style: bold; }
    }
    """

    def render_line(self, y: int) -> Strip:
        # Textual starts each option with three button segments, then a space
        # in the option's own style; redraw the button over that style.
        strip = super().render_line(y)
        _, scroll_y = self.scroll_offset
        try:
            selection = self.get_option_at_index(scroll_y + y)
        except OptionDoesNotExist:
            return strip
        segments = list(strip)
        if len(segments) < 4:
            return strip
        under = segments[3].style or Style()
        meta = Style(meta=segments[1].style.meta) if segments[1].style else Style()
        box = under + self.get_component_rich_style('selection-list--box', partial=True) + meta
        check = under + self.get_component_rich_style('selection-list--check', partial=True) + meta
        selected = selection.value in self._selected
        return Strip([
            Segment(BOX[0], box), Segment(check_glyph(self) if selected else ' ', check), Segment(BOX[1], box),
            *segments[3:],
        ])


class SectionHeader(Vertical):
    """The title of a pane, with an info button that shows or hides the help below it.

    The screen sets the title and the help with :meth:`show` when the pane
    changes, and keeps :attr:`open` across panes. Pressing the button toggles
    the help and posts :class:`SectionHeader.Toggled`.

    Args:
        title: Title of the pane.
        help: Help shown below the title while open.
        open: Whether the help starts shown.
        toggle_tooltip: Tooltip of the info button.
    """

    class Toggled(Message):
        """The help was shown (``open``) or hidden."""

        def __init__(self, header: 'SectionHeader', open: bool):
            super().__init__()
            self.header = header
            self.open = open

    def __init__(
        self, title: str = '', help: RenderableType = '', *, open: bool = True,
        toggle_tooltip: str = 'Show or hide the help', id: str | None = None,
    ):
        super().__init__(id=id)
        self.title = title
        self.help = help
        self.toggle_tooltip = toggle_tooltip
        self.set_class(open, '-open')

    def compose(self) -> ComposeResult:
        symbols = getattr(self.app, 'symbols', None)
        with Horizontal(classes='section-bar'):
            yield widgets.Label(self.title, classes='section-title')
            yield Button(symbols['info'] if symbols else 'i', classes='section-info', tooltip=self.toggle_tooltip)
        with VerticalScroll(classes='section-help'):
            yield widgets.Static(self.help, classes='section-help-text')

    @property
    def open(self) -> bool:
        return self.has_class('-open')

    def set_open(self, open: bool) -> None:
        self.set_class(open, '-open')

    def toggle(self) -> None:
        """Show the help when hidden, or hide it."""
        self.set_open(not self.open)
        self.post_message(self.Toggled(self, self.open))

    def show(self, title: str, help: RenderableType) -> None:
        """Show ``title`` and its ``help``."""
        self.title = title
        self.help = help
        self.query_one('.section-title', widgets.Label).update(title)
        self.query_one('.section-help-text', widgets.Static).update(help)
        self.query_one('.section-help', VerticalScroll).scroll_home(animate=False)

    def on_button_pressed(self, event: widgets.Button.Pressed) -> None:
        if event.button.has_class('section-info'):
            event.stop()
            self.toggle()
