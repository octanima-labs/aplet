"""The detail panel of the catalog: the highlighted app's fields, grouped by kind.

The panel shows the app's description, category, homepage, and tags first,
then one section per kind of field (see :data:`SECTIONS`), each with a title
like the editor's section headers. Fields without a value are left out, and a
section without fields is hidden. Keys that no section claims go to
``Other``, so a new field never goes unseen. When no app is highlighted, the
panel shows :func:`empty_state` instead.

:func:`group_fields` and :func:`empty_state` hold no widgets, so they are
testable without a terminal; :class:`AppDetails` draws them.
"""

from dataclasses import dataclass, field

from rich.table import Table
from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.widgets import Label, Static

from .. import listing

STATUS = 'Status'
METHODS = 'Methods'
DEFINITION = 'Definition'
RELATIONS = 'Relations'
INVENTORY = 'Inventory'
OTHER = 'Other'

SECTIONS: dict[str, tuple[str, ...]] = {
    STATUS: ('installed', 'record', 'installed_versions', 'versions', 'hidden'),
    METHODS: ('method', 'methods', 'unavailable', 'preference'),
    DEFINITION: ('managers', 'installers', 'uninstallers', 'post_install', 'probes', 'commands'),
    RELATIONS: ('dependencies', 'provides'),
    INVENTORY: ('source', 'overrides', 'inventory', 'upstream', 'yours'),
    OTHER: (),
}
"""Sections of the panel, in display order, with the keys each one shows."""

COLUMNS = ((STATUS, METHODS), (DEFINITION, RELATIONS, INVENTORY, OTHER))
"""Sections of each column when the panel is wide; a narrow panel stacks them in this order."""

SUMMARY_KEYS = frozenset(('description', 'homepage', 'category', 'tags'))
"""Keys shown above the sections instead of in one."""

WIDE = 100
"""Width, in cells, from which the panel shows the sections in two columns."""

# "Sleeping cat" by Felix Lee <flee@cse.psu.edu>.
SLEEPING_CAT = (
    "      |\\      _,,,---,,_",
    "ZZZzz /,`.-'`'    -.  ;-;;,_",
    "     |,4-  ) )-,_. ,\\ (  `'-'",
    "    '---''(_/--'  `-'\\_)",
)

KEY_STYLE = 'dim'


@dataclass
class Section:
    """One section of the panel: its title and its ``key  value`` rows."""

    title: str
    rows: list[tuple[str, Text]] = field(default_factory=list)


def group_fields(fields: list[tuple[str, Text]]) -> list[Section]:
    """Return the sections of ``fields`` that have rows, in :data:`SECTIONS` order.

    Rows keep the order of ``fields``. :data:`SUMMARY_KEYS` are left out, and
    keys that no section lists go to ``Other``.
    """
    owner = {key: title for title, keys in SECTIONS.items() for key in keys}
    sections = {title: Section(title) for title in SECTIONS}
    for key, value in fields:
        if key in SUMMARY_KEYS:
            continue
        sections[owner.get(key, OTHER)].rows.append((key, value))
    return [section for section in sections.values() if section.rows]


def empty_state(*, no_matches: bool = False, unicode: bool = True) -> Text:
    """Return what the panel shows without a highlighted app: a sleeping cat, a message, and a hint.

    Args:
        no_matches: The search or the filters leave no app to highlight.
        unicode: Draw the hint's arrows; plain text otherwise.
    """
    if no_matches:
        lines = [('No apps match', 'bold'), ('Change the search, or clear the filters with ctrl+x', 'dim')]
    else:
        browse, separator = ('↑↓', '  ·  ') if unicode else ('up/down', '  |  ')
        lines = [
            ('Nothing to see here… yet' if unicode else 'Nothing to see here... yet', 'bold'),
            ('Highlight an app to wake the cat', 'dim'),
            ('', ''),
            (separator.join((f'{browse} browse', '/ search', 'f filters')), 'dim'),
        ]
    # Center each line by hand: Rich's centering strips the art's leading spaces.
    art = max(len(line) for line in SLEEPING_CAT)
    width = max(art, *(len(line) for line, _ in lines))
    text = Text(no_wrap=True)
    for line in SLEEPING_CAT:
        text.append(line.ljust(art).center(width).rstrip() + '\n', style='dim')
    for line, style in lines:
        text.append('\n' + line.center(width).rstrip(), style=style)
    return text


def rows_table(rows: list[tuple[str, Text]]) -> Table:
    """Return ``rows`` as two columns: the keys, and the values, which wrap under themselves."""
    table = Table.grid(padding=(0, 2))
    table.add_column(no_wrap=True, width=listing.KEY_WIDTH, style=KEY_STYLE)
    table.add_column(ratio=1, overflow='fold')
    for key, value in rows:
        table.add_row(key, value)
    return table


class DetailSection(Vertical):
    """A titled section of the detail panel."""

    def __init__(self, title: str, **kwargs):
        super().__init__(**kwargs)
        self.title = title

    def compose(self) -> ComposeResult:
        yield Label(self.title, classes='detail-section-title')
        yield Static('', classes='detail-section-body')

    def set_rows(self, rows: list[tuple[str, Text]]) -> None:
        """Show ``rows``, or hide the section without any."""
        self.display = bool(rows)
        if rows:
            self.query_one('.detail-section-body', Static).update(rows_table(rows))


def section_id(title: str) -> str:
    return 'details-' + title.lower().replace(' ', '-')


def sections_plain(sections: list[Section]) -> list[str]:
    """Return the lines of ``sections`` without styles: each title, then its ``key  value`` rows."""
    lines = []
    for section in sections:
        lines.append(section.title)
        lines.extend(f'{key}  {value.plain}' for key, value in section.rows)
    return lines


class DetailSections(Horizontal):
    """Titled sections in columns, stacked in one column when narrower than ``wide`` cells.

    Attributes:
        plain: The text of the sections last shown, without styles.

    Args:
        columns: The section titles of each column, in order.
        wide: Width from which the columns sit side by side.
        warnings: Titles drawn in the warning color.
    """

    def __init__(self, columns: tuple[tuple[str, ...], ...], *, wide: int = WIDE, warnings=(), **kwargs):
        super().__init__(**kwargs)
        self.columns = columns
        self.wide = wide
        self.warnings = set(warnings)
        self.plain = ''
        self.add_class('detail-columns')

    def compose(self) -> ComposeResult:
        for titles in self.columns:
            with Vertical(classes='detail-column'):
                for title in titles:
                    classes = 'detail-section -warning' if title in self.warnings else 'detail-section'
                    yield DetailSection(title, id=section_id(title), classes=classes)

    def on_resize(self, event) -> None:
        self.set_class(event.size.width < self.wide, '-narrow')

    def show(self, sections: list[Section]) -> None:
        """Show the rows of ``sections`` and hide the sections without rows; :attr:`plain` gets their text."""
        self.plain = '\n'.join(sections_plain(sections))
        by_title = {section.title: section.rows for section in sections}
        for titles in self.columns:
            for title in titles:
                self.query_one(f'#{section_id(title)}', DetailSection).set_rows(by_title.get(title, []))


class AppDetails(Vertical):
    """The highlighted app's summary and sections, or the empty state.

    Attributes:
        plain: The panel's text, without styles: the summary, then each
            visible section's title and rows.
    """

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.plain = ''

    def compose(self) -> ComposeResult:
        yield Static('', id='detail-empty')
        with VerticalScroll(id='detail-scroll'):
            yield Static('', id='detail-about')
            yield Static('', id='detail-tags')
            yield DetailSections(COLUMNS, id='detail-columns')

    def show_empty(self, text: Text) -> None:
        """Show ``text`` (see :func:`empty_state`) instead of an app."""
        self.query_one('#detail-empty', Static).update(text)
        self.query_one('#detail-empty').display = True
        self.query_one('#detail-scroll').display = False
        self.plain = text.plain

    def show(self, about: Text, tags: Content | None, sections: list[Section]) -> None:
        """Show an app: ``about`` (description, category, homepage), its tag chips, and ``sections``."""
        self.query_one('#detail-empty').display = False
        scroll = self.query_one('#detail-scroll', VerticalScroll)
        scroll.display = True
        about_widget = self.query_one('#detail-about', Static)
        about_widget.update(about)
        about_widget.display = bool(about.plain)
        tags_widget = self.query_one('#detail-tags', Static)
        tags_widget.update(tags or '')
        tags_widget.display = tags is not None
        self.query_one(DetailSections).show(sections)
        parts = [about.plain] if about.plain else []
        if tags is not None:
            parts.append(tags.plain)
        self.plain = '\n'.join([*parts, *sections_plain(sections)])
