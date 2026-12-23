"""The detail panel of the catalog: the highlighted app's fields, grouped by kind.

The panel shows the app's category path and tags side by side first, then its
description, then one section per kind of field (see :data:`SECTIONS`), each
with a title like the editor's section headers. Fields without a value are
left out, and a section without fields is hidden. Keys that no section claims
go to ``Other``, so a new field never goes unseen. When no app is highlighted,
the panel shows :func:`empty_state` instead. The homepage is in the catalog's
detail bar.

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
MANIFEST = 'Manifest'
RELATIONS = 'Relations'
ORIGIN = 'Origin'
OTHER = 'Other'

SECTIONS: dict[str, tuple[str, ...]] = {
    STATUS: ('installed', 'managed', 'installed_versions', 'hidden'),
    METHODS: ('available', 'unavailable'),
    MANIFEST: ('versions', 'managers', 'installers', 'uninstallers', 'post_install', 'probes', 'preference', 'commands'),
    RELATIONS: ('dependencies', 'provides'),
    ORIGIN: ('source', 'overrides', 'inventory', 'upstream', 'yours'),
    OTHER: (),
}
"""Sections of the panel, in display order, with the keys each one shows.

The catalog titles :data:`METHODS` ``Install methods`` or ``Uninstall methods``,
after the methods it shows."""

COLUMNS = ((STATUS, METHODS), (MANIFEST, RELATIONS, ORIGIN, OTHER))
"""Sections of each column when the panel is wide; a narrow panel stacks them in this order."""

SUMMARY_KEYS = frozenset(('description', 'homepage', 'category', 'tags'))
"""Keys shown above the sections (or, for the homepage, in the detail bar) instead of in one."""

METHOD_KEYS = frozenset(('method', 'methods', 'unavailable'))
"""Keys of :func:`aplet.listing.detail_fields` that the panel replaces with
:func:`aplet.listing.method_choices` rows."""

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

    def set_title(self, title: str) -> None:
        """Show ``title`` over the section."""
        self.query_one('.detail-section-title', Label).update(title)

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


class Columns(Horizontal):
    """Children of class ``detail-column`` side by side, stacked when narrower than ``wide`` cells."""

    def __init__(self, *, wide: int = WIDE, **kwargs):
        super().__init__(**kwargs)
        self.wide = wide
        self.add_class('detail-columns')

    def on_resize(self, event) -> None:
        self.set_class(event.size.width < self.wide, '-narrow')


class DetailSections(Columns):
    """Titled sections in columns, stacked in one column when narrower than ``wide`` cells.

    Attributes:
        plain: The text of the sections last shown, without styles.

    Args:
        columns: The section titles of each column, in order.
        wide: Width from which the columns sit side by side.
        warnings: Titles drawn in the warning color.
    """

    def __init__(self, columns: tuple[tuple[str, ...], ...], *, wide: int = WIDE, warnings=(), **kwargs):
        super().__init__(wide=wide, **kwargs)
        self.columns = columns
        self.warnings = set(warnings)
        self.plain = ''

    def compose(self) -> ComposeResult:
        for titles in self.columns:
            with Vertical(classes='detail-column'):
                for title in titles:
                    classes = 'detail-section -warning' if title in self.warnings else 'detail-section'
                    yield DetailSection(title, id=section_id(title), classes=classes)

    def show(
        self, sections: list[Section], tooltips: dict[str, Text] | None = None, titles: dict[str, str] | None = None,
    ) -> None:
        """Show the rows of ``sections`` and hide the sections without rows; :attr:`plain` gets their text.

        Args:
            sections: The sections to show.
            tooltips: Tooltip of each section title that has one; the others get none.
            titles: Title to show instead of a section's own; the others show theirs.
        """
        titles = titles or {}
        self.plain = '\n'.join(sections_plain([
            Section(titles.get(section.title, section.title), section.rows) for section in sections
        ]))
        by_title = {section.title: section.rows for section in sections}
        tooltips = tooltips or {}
        for column in self.columns:
            for title in column:
                section = self.query_one(f'#{section_id(title)}', DetailSection)
                section.set_title(titles.get(title, title))
                section.set_rows(by_title.get(title, []))
                section.tooltip = tooltips.get(title)


class DetailMeta(Columns):
    """The category path and the tags, in the columns of the sections below them.

    The tags keep the second column without a category; a narrow panel
    stacks them under the category instead.
    """

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.has_category = False

    def compose(self) -> ComposeResult:
        yield Static('', id='detail-category', classes='detail-column')
        yield Static('', id='detail-tags', classes='detail-column')

    def on_resize(self, event) -> None:
        super().on_resize(event)
        self._fit()

    def show(self, category: Text, tags: Content | None) -> None:
        """Show ``category`` and the ``tags`` chips; the row is hidden without both."""
        self.has_category = bool(category.plain)
        self.query_one('#detail-category', Static).update(category)
        tags_widget = self.query_one('#detail-tags', Static)
        tags_widget.update(tags or '')
        tags_widget.display = tags is not None
        self.display = self.has_category or tags is not None
        self._fit()

    def _fit(self) -> None:
        # Without a category, an empty first column keeps the tags in the second one, unless stacked.
        tags = self.query_one('#detail-tags').display
        self.query_one('#detail-category').display = self.has_category or (tags and not self.has_class('-narrow'))


class AppDetails(Vertical):
    """The highlighted app's summary and sections, or the empty state.

    Attributes:
        plain: The panel's text, without styles: the category path, the tags,
            the description, then each visible section's title and rows.
    """

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.plain = ''

    def compose(self) -> ComposeResult:
        yield Static('', id='detail-empty')
        with VerticalScroll(id='detail-scroll'):
            yield DetailMeta(id='detail-meta')
            yield Static('', id='detail-description')
            yield DetailSections(COLUMNS, id='detail-columns')

    def show_empty(self, text: Text) -> None:
        """Show ``text`` (see :func:`empty_state`) instead of an app."""
        self.query_one('#detail-empty', Static).update(text)
        self.query_one('#detail-empty').display = True
        self.query_one('#detail-scroll').display = False
        self.plain = text.plain

    def show(
        self, sections: list[Section], *, category: Text | None = None, tags: Content | None = None,
        description: Text | None = None, tooltips: dict[str, Text] | None = None, titles: dict[str, str] | None = None,
    ) -> None:
        """Show an app: its ``category`` path and ``tags`` chips, its ``description``, and ``sections``.

        Args:
            sections: The sections to show.
            category: The category path.
            tags: The tags as chips.
            description: The app's description.
            tooltips: Tooltip of each section title that has one.
            titles: Title to show instead of a section's own.
        """
        category = category or Text()
        description = description or Text()
        self.query_one('#detail-empty').display = False
        self.query_one('#detail-scroll', VerticalScroll).display = True
        self.query_one(DetailMeta).show(category, tags)
        description_widget = self.query_one('#detail-description', Static)
        description_widget.update(description)
        description_widget.display = bool(description.plain)
        body = self.query_one(DetailSections)
        body.show(sections, tooltips, titles)
        parts = [part for part in (category.plain, tags.plain if tags is not None else '', description.plain) if part]
        self.plain = '\n'.join([*parts, *([body.plain] if body.plain else [])])
