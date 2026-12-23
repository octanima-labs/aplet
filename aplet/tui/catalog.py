"""The catalog screen: browsing, searching, filtering, selecting, and acting on apps.

The navigation column shows the catalog as a tree of categories or a flat
list, in the same :class:`CatalogTree` widget. Each app row shows its
selection, state, icon, and name; the actions on the highlighted app are
the detail panel's buttons and the keyboard shortcuts.
"""

from rich.cells import cell_len
from rich.markup import escape
from rich.style import Style
from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.content import Content
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widgets import Label, Static, Tree
from textual.widgets.selection_list import Selection

from .. import listing
from .. import utils as ut
from . import model as m
from .details import MANIFEST, METHOD_KEYS, METHODS, ORIGIN, STATUS, AppDetails, Section, empty_state, group_fields
from .widgets import LOGO, LOGO_ASCII, Button, Input, SelectionList


TREE = 'tree'
LIST = 'list'
UNCATEGORIZED = 'Uncategorized'
ORPHANED_GROUP = 'Orphaned'
ACTION_KEYS = {m.INSTALL: 'i', m.SWITCH: 's', m.UNINSTALL: 'u'}
STATE_COLORS = {
    m.INSTALLED: ('success', 'green'),
    m.HIDDEN: ('warning', 'yellow'),
    m.ORPHANED: ('error', 'red'),
}
"""Theme variable (and fallback color) of each state marker; the other states are dimmed."""
NARROW_BAR = 72
"""Width, in cells, under which the detail bar shortens its buttons: ``✎``, and text without icons."""


def _action_label(symbol: str, text: str) -> str:
    """Return a detail-bar button label: ``symbol text``, or ``text`` alone when the symbol is empty (ASCII)."""
    return f'{symbol} {text}' if symbol else text


def _truncate_middle(text: str, width: int) -> str:
    """Return ``text`` shortened to ``width`` characters with ``…`` in the middle.

    The start keeps the extra character when the kept ones do not split
    evenly: ``understand-anything`` at 16 becomes ``understa…nything``. A
    ``text`` that fits comes back unchanged.
    """
    if len(text) <= width:
        return text
    kept = max(width - 1, 0)
    tail = kept // 2
    return text[: kept - tail] + '…' + (text[-tail:] if tail else '')


def _arg(value: str) -> str:
    """Quote ``value`` for an ``@click`` action argument."""
    return repr(str(value))


def is_web_url(url: str) -> bool:
    """Return whether ``url`` is an ``http(s)`` address, the only kind the TUI opens on a click."""
    return url.lower().startswith(('http://', 'https://'))


def short_url(url: str) -> str:
    """Return ``url`` without its ``http(s)://`` scheme and trailing ``/``, as the detail bar shows it."""
    for scheme in ('https://', 'http://'):
        if url.lower().startswith(scheme):
            url = url[len(scheme):]
            break
    return url.rstrip('/') or url


class HomepageLink(Label):
    """The highlighted app's homepage in the detail bar.

    It shows :func:`short_url`, shortened with ``…`` when it does not fit,
    has the whole URL as its tooltip, and opens web URLs on a click.
    """

    def __init__(self, **kwargs):
        super().__init__('', **kwargs)
        self.url = ''

    def show(self, url: str | None, symbol: str = '') -> None:
        """Show ``url`` after ``symbol``, or hide the link without a URL."""
        self.url = url or ''
        self.display = bool(url)
        self.tooltip = Text(url) if url else None  # a plain string would be read as markup
        if url:
            text = Text(f'{symbol} ' if symbol else '')
            text.append(short_url(url), style='underline' if is_web_url(url) else '')
            self.update(text)

    def on_click(self) -> None:
        if is_web_url(self.url):
            self.app.open_url(self.url)


def clickable_links(text: Text) -> Text:
    """Make the web links of ``text`` (Rich ``link`` styles) open in the browser on a click.

    Textual ignores Rich links, so each ``http(s)`` link gets a ``screen.open_url``
    click action; other schemes (``file:``, …) stay plain text.
    """
    for span in list(text.spans):
        url = getattr(span.style, 'link', None)
        if url and is_web_url(url):
            text.stylize(Style(underline=True, meta={'@click': ('screen.open_url', (url,))}), span.start, span.end)
    return text


#: Guides of :func:`category_tree`, as Rich's ``Tree`` draws them: branch, last branch, continuation, gap.
TREE_GUIDES = {True: ('├── ', '└── ', '│   ', '    '), False: ('|-- ', '`-- ', '|   ', '    ')}


def category_tree(paths: list[str], *, unicode: bool = True) -> list[tuple[str, Text]]:
    """Return category ``paths`` in tree order, each with its prompt: tree guides, then its last segment.

    ``paths`` holds every prefix of every path (see
    :meth:`~aplet.tui.model.CatalogEntry.category_paths`). Segments sort
    case-insensitively, as in the catalog tree; top-level categories have no
    guide.
    """
    split = {path: path.split(m.CATEGORY_SEPARATOR) for path in paths}
    ordered = sorted(paths, key=lambda path: [part.casefold() for part in split[path]])
    siblings: dict[tuple[str, ...], list[str]] = {}
    for path in ordered:
        siblings.setdefault(tuple(split[path][:-1]), []).append(path)
    last = {group[-1] for group in siblings.values()}
    branch, corner, pipe, gap = TREE_GUIDES[unicode]
    result = []
    for path in ordered:
        parts = split[path]
        guides = ''.join(
            gap if m.CATEGORY_SEPARATOR.join(parts[:depth + 1]) in last else pipe for depth in range(1, len(parts) - 1)
        )
        if len(parts) > 1:
            guides += corner if path in last else branch
        prompt = Text()
        prompt.append(guides, style='dim')
        prompt.append(parts[-1])
        result.append((path, prompt))
    return result


class CatalogTree(Tree):
    """The catalog in the navigation column: category groups (tree view) or a flat list.

    Node data is ``('group', path)`` or ``('app', name)``.
    """

    BINDINGS = [
        Binding('space', 'screen.select', 'Select', show=False),
        Binding('enter', 'toggle_group', 'Expand/collapse', show=False),
    ]

    def __init__(self, **kwargs):
        super().__init__('Catalog', **kwargs)
        self.show_root = False
        self.guide_depth = 2
        self.auto_expand = False

    def action_toggle_group(self) -> None:
        node = self.cursor_node
        if node is not None and node.data and node.data[0] == 'group':
            node.toggle()

    def highlighted_app(self) -> str | None:
        node = self.cursor_node
        if node is not None and node.data and node.data[0] == 'app':
            return node.data[1]
        return None


class FilterScreen(ModalScreen[dict | None]):
    """Lets the user choose the values of each filter kind."""

    BINDINGS = [Binding('escape', 'dismiss(None)', 'Cancel')]

    def __init__(self, facets: dict[str, list[str]], current: dict[str, set[str]]):
        super().__init__()
        self.facets = facets
        self.current = current

    #: Kinds with long value lists get a column each; the short ones share the last column.
    WIDE_KINDS = ('category', 'tag')

    def compose(self) -> ComposeResult:
        with Vertical(classes='dialog wide', id='filters-dialog'):
            yield Label('Filters', classes='dialog-title')
            with Horizontal(id='filter-columns'):
                for kind in self.WIDE_KINDS:
                    with Vertical(classes='filter-column'):
                        yield from self._filter(kind)
                with VerticalScroll(classes='filter-column', id='filter-short'):
                    for kind in m.FILTER_KINDS:
                        if kind not in self.WIDE_KINDS:
                            yield from self._filter(kind)
            with Horizontal(classes='dialog-buttons'):
                yield Button('Apply', id='apply')
                yield Button('Clear', id='clear')
                yield Button('Cancel', id='cancel')

    def on_mount(self) -> None:
        # Textual misjudges the auto height of these nested lists; size the
        # dialog from its content instead (CSS caps it at 90% of the screen).
        self.query_one('#filters-dialog').styles.height = self._content_height()

    def _content_height(self) -> int:
        """Return the rows the dialog needs to show every value without scrolling."""
        wide = max(len(self.facets[kind]) for kind in self.WIDE_KINDS) + 3  # title and list border
        short = sum(len(self.facets[kind]) + 4 for kind in m.FILTER_KINDS if kind not in self.WIDE_KINDS) - 1
        return max(wide, short) + 8  # dialog border and padding, title, buttons

    def _filter(self, kind: str) -> ComposeResult:
        yield Label(self._title(kind, len(self.current[kind])), classes='filter-title', id=f'filter-title-{kind}')
        if kind == 'category':
            options = category_tree(self.facets[kind], unicode=self.app.symbols.unicode)
        else:
            options = [(value, value) for value in self.facets[kind]]
        yield SelectionList(
            *(Selection(prompt, value, value in self.current[kind]) for value, prompt in options),
            id=f'filter-{kind}',
        )

    @staticmethod
    def _title(kind: str, chosen: int) -> str:
        return f"{kind.capitalize()} · {chosen}" if chosen else kind.capitalize()

    @on(SelectionList.SelectedChanged)
    def _chosen(self, event: SelectionList.SelectedChanged) -> None:
        kind = (event.selection_list.id or '').removeprefix('filter-')
        if kind in m.FILTER_KINDS:
            self.query_one(f'#filter-title-{kind}', Label).update(self._title(kind, len(event.selection_list.selected)))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == 'cancel':
            self.dismiss(None)
        elif event.button.id == 'clear':
            self.dismiss({kind: set() for kind in m.FILTER_KINDS})
        else:
            self.dismiss({
                kind: set(self.query_one(f'#filter-{kind}', SelectionList).selected) for kind in m.FILTER_KINDS
            })


class CatalogScreen(Screen):
    """Navigation column with the catalog, and the detail panel of the highlighted app."""

    BINDINGS = [
        Binding('slash', 'focus_search', 'Search'),
        Binding('f', 'filters', 'Filters'),
        Binding('ctrl+x', 'clear_filters', 'Clear filters'),
        Binding('v', 'toggle_view', 'Tree/list view'),
        Binding('space', 'select', 'Select/deselect'),
        Binding('escape', 'clear_selection', 'Clear selection'),
        Binding('i', 'install', 'Install'),
        Binding('u', 'uninstall', 'Uninstall'),
        Binding('s', 'switch', 'Switch version'),
        Binding('h', 'hide', 'Hide/unhide'),
        Binding('p', 'app.problems', 'Loading problems'),
        Binding('comma', 'app.settings', 'Settings'),
        Binding('e', 'edit', 'Edit the app'),
        Binding('n', 'new_app', 'New app'),
        Binding('plus', 'new_app', 'New app', show=False),
        Binding('r', 'rename', 'Rename the app'),
        Binding('delete', 'remove', 'Remove the app from its inventory'),
        Binding('o', 'compare', 'Compare the override with upstream'),
    ]

    def __init__(self):
        super().__init__()
        self.view_mode = TREE
        self.collapsed: set[str] = set()
        self.highlighted: str | None = None

    @property
    def model(self) -> m.CatalogModel:
        return self.app.model

    @property
    def symbols(self):
        return self.app.symbols

    def compose(self) -> ComposeResult:
        symbols = self.symbols
        with Horizontal(id='main'):
            with Vertical(id='nav'):
                with Horizontal(id='nav-bar', classes='bar'):
                    yield Static(LOGO if symbols.unicode else LOGO_ASCII, id='logo')
                    yield Button(symbols['views'], id='views', classes='icon', tooltip='Tree/list view (v)', compact=False)
                    yield Button('', id='problems', classes='icon badge', tooltip='Loading problems (p)', compact=False)
                    yield Button(symbols['new'], id='new-app', classes='icon', tooltip='New app (n)', compact=False)
                    yield Button(symbols['settings'], id='settings', classes='icon', tooltip='Settings (,)', compact=False)
                with Horizontal(id='search-row'):
                    yield Input(placeholder=f"{symbols['search']} Search", id='search')
                    yield Button(symbols['filter'], id='filters', classes='icon', tooltip='Filters (f)')
                yield CatalogTree(id='catalog', classes='panel nav-panel')
            with Vertical(id='detail'):
                with Horizontal(id='detail-bar', classes='bar'):
                    yield Label('', id='detail-title')
                    yield HomepageLink(id='detail-homepage')
                    yield Button(_action_label(symbols['edit'], 'Edit'), id='do-edit', classes='action', tooltip='Edit the app (e)')
                    yield Button(_action_label(symbols['switch'], 'Switch version'), id='do-switch', classes='action', variant='primary')
                    yield Button(_action_label(symbols['install'], 'Install'), id='do-install', classes='action', variant='success')
                    yield Button(_action_label(symbols['uninstall'], 'Uninstall'), id='do-uninstall', classes='action', variant='error')
                    yield Button(_action_label(symbols['hidden'], 'Hide'), id='do-hide', classes='action')
                yield AppDetails(id='detail-body')

    def on_mount(self) -> None:
        self.refresh_catalog()
        self.query_one(CatalogTree).focus()

    # Rendering

    def refresh_catalog(self) -> None:
        """Rebuild the navigation column and the detail panel from the model."""
        if not self.is_mounted:
            return
        tree = self.query_one(CatalogTree)
        visible = self.model.visible()
        tree.clear()
        if self.view_mode == LIST:
            for entry, _score in visible:
                tree.root.add_leaf(self._row(entry, depth=0), data=('app', entry.name))
        else:
            self._build_groups(tree, [entry for entry, _ in visible])
        tree.set_class(self.view_mode == TREE, '-tree')
        tree.root.expand()
        self._restore_cursor(tree)
        self._update_status(len(visible))
        self._update_badge()
        self.show_details()

    def _build_groups(self, tree: CatalogTree, entries: list[m.CatalogEntry]) -> None:
        searching = bool(self.model.query)
        groups: dict[str, object] = {}

        def group(path: tuple[str, ...]):
            key = m.CATEGORY_SEPARATOR.join(path)
            if key in groups:
                return groups[key]
            parent = group(path[:-1]) if len(path) > 1 else tree.root
            node = parent.add(self._group_label(path), data=('group', key), expand=searching or key not in self.collapsed)
            groups[key] = node
            return node

        categorized = sorted(
            (entry for entry in entries if entry.category and not entry.is_orphan),
            key=lambda entry: ([part.casefold() for part in entry.category], entry.name.casefold()),
        )
        for entry in categorized:
            node = group(tuple(entry.category))
            node.add_leaf(self._row(entry, depth=len(entry.category)), data=('app', entry.name))
        for title, members in (
            (UNCATEGORIZED, [entry for entry in entries if not entry.category and not entry.is_orphan]),
            (ORPHANED_GROUP, [entry for entry in entries if entry.is_orphan]),
        ):
            if not members:
                continue
            node = tree.root.add(Text(title, style='bold'), data=('group', title), expand=searching or title not in self.collapsed)
            for entry in members:
                node.add_leaf(self._row(entry, depth=1), data=('app', entry.name))

    @staticmethod
    def _group_label(path: tuple[str, ...]) -> Text:
        return Text(path[-1], style='bold')

    def _palette(self) -> dict[str, str]:
        """Return the theme colors of the row markers, by state (see :data:`STATE_COLORS`) and ``selected``."""
        theme = self.app.theme
        if getattr(self, '_palette_theme', None) != theme:
            variables = self.app.get_css_variables()
            self._palette_cache = {
                key: variables.get(name, fallback)
                for key, (name, fallback) in {**STATE_COLORS, 'selected': ('accent', 'magenta')}.items()
            }
            self._palette_theme = theme
        return self._palette_cache

    def _row(self, entry: m.CatalogEntry, *, depth: int) -> Text:
        """Return the label of ``entry``'s row at ``depth``: selection, state, icon, and name.

        The name takes the rest of the row, less one cell for the upstream-change
        marker, and is shortened in the middle when it does not fit.
        """
        symbols = self.symbols
        palette = self._palette()
        selected = symbols['selected'] if entry.name in self.model.selected else symbols['unselected']
        state = m.HIDDEN if entry.hidden_by else entry.state
        icon = symbols.icon(entry.icon)
        prefix = f"{selected}{symbols[state]} {icon + ' ' if icon else ''}"
        width = max(8, self._row_width(depth) - cell_len(prefix) - 1)  # one cell for the upstream marker
        name = _truncate_middle(entry.name, width)
        marker = symbols['upstream'] if entry.upstream_changed else ''
        state_style = palette.get(state, 'dim')
        label = (
            f"[{palette['selected']}]{escape(selected)}[/][{state_style}]{escape(symbols[state])}[/]"
            f" {escape(icon + ' ' if icon else '')}{escape(name)}{escape(marker)}"
        )
        text = Text.from_markup(label)
        if entry.hidden_by:
            text.stylize('dim')
            text.append(f" by {entry.hidden_by}", style='dim yellow')
        return text

    def _row_width(self, depth: int) -> int:
        """Return the cells a row label at ``depth`` can take: the tree's width
        minus the guides (two cells per level), the vertical scrollbar, and a
        one-cell right margin."""
        tree = self.query_one(CatalogTree)
        width = tree.content_region.width or 30
        return width - tree.styles.scrollbar_size_vertical - 1 - tree.guide_depth * (depth + 1)

    def _restore_cursor(self, tree: CatalogTree) -> None:
        target = self.highlighted
        line = None
        if target is not None:
            for node in self._walk(tree.root):
                if node.data == ('app', target):
                    line = node.line
                    break
        if line is not None and line >= 0:
            tree.cursor_line = line
        elif tree.cursor_line < 0:
            tree.cursor_line = 0
        node = tree.get_node_at_line(tree.cursor_line) if tree.cursor_line >= 0 else None
        if node is not None and node.data and node.data[0] == 'app':
            self.highlighted = node.data[1]
        elif line is None:
            self.highlighted = None

    def _walk(self, node):
        for child in node.children:
            yield child
            yield from self._walk(child)

    def _update_status(self, shown: int) -> None:
        """Show the app count in the catalog panel's title, the selection and detection under it, and the active filters on ``≡``."""
        model = self.model
        tree = self.query_one(CatalogTree)
        if model.query or model.filtering:
            total = sum(1 for entry in model.entries.values() if entry.hidden_by is None)
            tree.border_title = f"Apps · {shown}/{total}"
        else:
            tree.border_title = f"Apps · {shown}"
        parts = []
        if model.selected:
            parts.append(f"{len(model.selected)} selected")
        if self.app.detecting:
            parts.append(f"{self.symbols['detecting']} detecting")
        tree.border_subtitle = ' · '.join(parts)
        active = sum(len(values) for values in model.filters.values())
        filters = self.query_one('#filters', Button)
        filters.label = f"{self.symbols['filter']} {active}" if active else self.symbols['filter']
        filters.variant = 'primary' if active else 'default'

    def _update_badge(self) -> None:
        badge = self.query_one('#problems', Button)
        count = len(self.app.problems)
        badge.label = f"{self.symbols['warning']} {count}"
        badge.display = count > 0

    def show_details(self) -> None:
        """Show the highlighted entry in the detail panel, with its actions."""
        entry = self.model.get(self.highlighted) if self.highlighted else None
        title = self.query_one('#detail-title', Label)
        actions = entry.actions() if entry is not None else ()
        for action in (m.INSTALL, m.SWITCH, m.UNINSTALL):
            self.query_one(f'#do-{action}', Button).display = action in actions
        self.query_one('#do-hide', Button).display = entry is not None and not entry.is_orphan
        self.query_one('#do-edit', Button).display = entry is not None and not entry.is_orphan
        self._fit_bar(hidden=entry is not None and bool(entry.hidden_by))
        details = self.query_one(AppDetails)
        homepage = self.query_one(HomepageLink)
        if entry is None:
            title.update('')
            homepage.show(None)
            no_matches = not self.query_one(CatalogTree).root.children
            details.show_empty(empty_state(no_matches=no_matches, unicode=self.symbols.unicode))
            return
        icon = self.symbols.icon(entry.icon)
        title.update(f"{icon} {entry.name}" if icon else entry.name)
        if entry.is_orphan:
            homepage.show(None)
            reason = entry.orphan.excluded_text() or 'no inventory defines it'
            details.show([Section(STATUS, [
                ('installed', Text(f'yes (orphaned: {reason})', style='yellow')),
                ('managed', Text(listing.managed_label(entry.orphan, installed=True))),
            ])])
            return
        view = entry.view
        homepage.show(view.homepage, self.symbols['link'])
        # The inventory row names the source, and the upstream row the overridden layers with their status.
        dropped = {'source', 'overrides'} if entry.override is not None else {'source'}
        fields = []
        methods_shown = False
        for key, value in listing.detail_fields(view, record=True, empty=False):
            if key in METHOD_KEYS:
                # The method rows become ``available`` and ``unavailable``, where the first of them was.
                if not methods_shown:
                    fields.extend(listing.method_choices(view))
                    methods_shown = True
            elif key == 'managers':
                fields.append((key, listing.manager_labels(view)))
            elif key not in dropped:
                fields.append((key, value))
        if not entry.detected:
            detecting = Text(f"{self.symbols['detecting']} detecting", style='dim')
            fields = [(key, detecting if key == 'installed' else value) for key, value in fields]
        elif entry.view.installed and entry.view.installed_versions is None:
            # Installed versions are detected when the app is first highlighted, in the background.
            self.app.request_versions(entry.name)
            after = 'managed' if any(key == 'managed' for key, _ in fields) else 'installed'
            position = next(index for index, (key, _) in enumerate(fields) if key == after) + 1
            fields.insert(position, ('installed_versions', Text(f"{self.symbols['detecting']} detecting", style='dim')))
        origin, reasons = self._origin_rows(entry)
        tooltips = {
            METHODS: self._marker_tooltip(view, [*view.methods, *view.unavailable_methods], candidate=view.method),
            MANIFEST: self._marker_tooltip(view, view.managers),
            ORIGIN: reasons,
        }
        details.show(
            group_fields([*fields, *origin]),
            category=Text(f" {self.symbols['path']} ".join(view.category)),
            tags=self._tags(view),
            description=Text(view.description or ''),
            tooltips={title: text for title, text in tooltips.items() if text},
            titles={METHODS: 'Uninstall methods' if view.installed else 'Install methods'},
        )

    @staticmethod
    def _marker_tooltip(view, names, *, candidate: str | None = None) -> Text:
        """Return what the marked method names among ``names`` mean, one per line, and the bracketed ``candidate``."""
        notes = listing.marker_notes(view, names)
        if candidate:
            label = listing.marker_notes(view, [candidate])
            notes.append((f"[{label[0][0] if label else candidate}]", 'Preferred method'))
        width = max((len(label) for label, _ in notes), default=0)
        return Text('\n'.join(f'{label.ljust(width)}  {meaning}' for label, meaning in notes))

    def _fit_bar(self, *, hidden: bool) -> None:
        """Label the detail bar's buttons, ``Unhide`` for a ``hidden`` app.

        When the panel is narrow the buttons shorten so the title keeps some
        room: Edit shows only its icon, and the others only their text.
        """
        narrow = 0 < self.query_one('#detail').size.width < NARROW_BAR
        self.query_one('#detail-bar').set_class(narrow, '-narrow')
        symbols = self.symbols
        hide = 'Unhide' if hidden else 'Hide'
        labels = {
            'do-edit': symbols['edit'] if narrow else _action_label(symbols['edit'], 'Edit'),
            'do-switch': 'Switch' if narrow else _action_label(symbols['switch'], 'Switch version'),
            'do-install': 'Install' if narrow else _action_label(symbols['install'], 'Install'),
            'do-uninstall': 'Uninstall' if narrow else _action_label(symbols['uninstall'], 'Uninstall'),
            'do-hide': hide if narrow else _action_label(symbols['hidden'], hide),
        }
        for button, label in labels.items():
            self.query_one(f'#{button}', Button).label = label

    @staticmethod
    def _tags(view) -> Content | None:
        """Return the tags as chips, or ``None`` without tags."""
        if not view.tags:
            return None
        return Content(' ').join(Content.styled(f' {tag} ', '$text-primary on $primary-muted') for tag in view.tags)

    def _origin_rows(self, entry: m.CatalogEntry) -> tuple[list[tuple[str, Text]], Text]:
        """Return the Origin rows and the reasons its read-only layers are read-only, one per line.

        The rows are the inventory that defines the app, its override review,
        and a user entry it hides by exclusion. Each layer is marked ``(rw)``
        when Aplet can write it, ``(ro)`` otherwise.
        """
        from .overrides import excluded_user_entry

        def links(*items: tuple[str, str]) -> Text:
            return Text.from_markup('  '.join(f'[@click={action}][u]{label}[/u][/]' for action, label in items))

        reasons: dict[str, str] = {}

        def layer(name: str) -> Text:
            reason = self.app.editable.get(name, 'it is not loaded')
            if reason is not None:
                reasons[name] = reason
            return Text.assemble(name, (' (ro)' if reason is not None else ' (rw)', 'dim'))

        rows = []
        row = layer(entry.layer)
        if entry.layer not in reasons:
            row.append('  ')
            row.append_text(links(('screen.rename()', 'Rename'), ('screen.remove()', 'Remove')))
        rows.append(('inventory', row))
        review = entry.override
        if review is not None:
            row = Text(', ').join(
                Text.assemble(layer(item.layer), ' ', (item.status, 'yellow' if item.status == 'changed' else ''))
                for item in review.hidden
            )
            installer = self.app.inventory.user_only_installer(review)
            if installer is not None:
                row.append(f"\ninstalled with '{installer}', which only your definition provides", style='yellow')
            actions = [('compare', 'Compare'), ('try', 'Try upstream'), ('revert', 'Revert')]
            if review.changed:
                actions.insert(1, ('reviewed', 'Mark reviewed'))
            row.append('\n')
            row.append_text(links(*(
                (f'screen.override({_arg(action)},{_arg(entry.name)})', label) for action, label in actions
            )))
            rows.append(('upstream', row))
        pattern = excluded_user_entry(self.app, entry.name)
        if pattern is not None:
            row = Text(f"your user inventory defines '{entry.name}' but excludes it by '{pattern}'")
            if pattern == entry.name:
                row.append('  ')
                row.append_text(links((f"screen.override('mine',{_arg(entry.name)})", 'Use mine again')))
            rows.append(('yours', row))
        return rows, Text('\n'.join(f'{name}: {reason}' for name, reason in reasons.items()))

    # Events

    @on(Tree.NodeHighlighted)
    def _highlighted(self, event: Tree.NodeHighlighted) -> None:
        data = event.node.data
        if data and data[0] == 'app':
            self.highlighted = data[1]
            self.show_details()

    @on(Tree.NodeCollapsed)
    def _collapsed(self, event: Tree.NodeCollapsed) -> None:
        if event.node.data and event.node.data[0] == 'group' and not self.model.query:
            self.collapsed.add(event.node.data[1])

    @on(Tree.NodeExpanded)
    def _expanded(self, event: Tree.NodeExpanded) -> None:
        if event.node.data and event.node.data[0] == 'group':
            self.collapsed.discard(event.node.data[1])

    @on(Input.Changed, '#search')
    def _search(self, event: Input.Changed) -> None:
        self.model.set_query(event.value)
        self.refresh_catalog()

    @on(Input.Submitted, '#search')
    def _search_done(self, event: Input.Submitted) -> None:
        self.query_one(CatalogTree).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        handlers = {
            'views': self.action_toggle_view,
            'filters': self.action_filters,
            'problems': self.app.action_problems,
            'settings': self.app.action_settings,
            'new-app': self.action_new_app,
            'do-edit': self.action_edit,
            'do-install': self.action_install,
            'do-uninstall': self.action_uninstall,
            'do-switch': self.action_switch,
            'do-hide': self.action_hide,
        }
        handler = handlers.get(event.button.id)
        if handler is not None:
            handler()

    def on_resize(self, event) -> None:
        self.refresh_catalog()

    # Actions

    def _highlighted_app(self) -> str | None:
        entry = self.model.get(self.highlighted) if self.highlighted else None
        if entry is None or entry.is_orphan:
            self.notify('Highlight an app of the catalog first', severity='warning')
            return None
        return entry.name

    def action_edit(self) -> None:
        from .editor import open_editor

        name = self._highlighted_app()
        if name is not None:
            open_editor(self.app, name)

    def action_new_app(self) -> None:
        from .editor import open_new_app

        open_new_app(self.app)

    def action_rename(self) -> None:
        from .dialogs import start_rename

        name = self._highlighted_app()
        if name is not None:
            start_rename(self.app, name)

    def action_remove(self) -> None:
        from .dialogs import start_remove

        name = self._highlighted_app()
        if name is not None:
            start_remove(self.app, name)

    def action_compare(self) -> None:
        from .overrides import open_compare

        name = self._highlighted_app()
        if name is not None:
            open_compare(self.app, name)

    def action_override(self, action: str, name: str) -> None:
        """Run an override action from a link of the details."""
        from . import overrides

        if action == 'compare':
            overrides.open_compare(self.app, name)
        elif action == 'reviewed':
            overrides.mark_reviewed(self.app, name)
        elif action == 'try':
            overrides.try_upstream(self.app, name)
        elif action == 'mine':
            overrides.use_mine_again(self.app, name)
        elif action == 'revert':
            from .dialogs import start_remove

            start_remove(self.app, name, revert=True)

    def action_open_url(self, url: str) -> None:
        """Open a web link of the details in the browser."""
        if is_web_url(url):
            self.app.open_url(url)

    def action_focus_search(self) -> None:
        self.query_one('#search', Input).focus()

    def action_toggle_view(self) -> None:
        self.view_mode = LIST if self.view_mode == TREE else TREE
        self.refresh_catalog()

    def action_filters(self) -> None:
        def apply(chosen: dict | None) -> None:
            if chosen is None:
                return
            for kind, values in chosen.items():
                self.model.set_filter(kind, values)
            self.refresh_catalog()

        self.app.push_screen(FilterScreen(self.model.facets(), self.model.filters), apply)

    def action_clear_filters(self) -> None:
        self.model.clear_filters()
        self.refresh_catalog()

    def action_select(self) -> None:
        name = self.query_one(CatalogTree).highlighted_app()
        if name is None:
            return
        self.model.toggle(name)
        self.refresh_catalog()

    def action_clear_selection(self) -> None:
        if self.model.selected:
            self.model.clear_selection()
            self.refresh_catalog()

    def action_install(self) -> None:
        from .runs import start_action

        start_action(self.app, m.INSTALL, self.model.targets(self.highlighted))

    def action_uninstall(self) -> None:
        from .runs import start_action

        start_action(self.app, m.UNINSTALL, self.model.targets(self.highlighted))

    def action_switch(self) -> None:
        from .runs import start_switch

        entry = self.model.get(self.highlighted) if self.highlighted else None
        if entry is None or m.SWITCH not in entry.actions():
            self.notify('Highlight an installed app that can switch versions', severity='warning')
            return
        start_switch(self.app, entry)

    @work(exclusive=True, group='hide')
    async def action_hide(self) -> None:
        """Hide the highlighted or selected apps, or unhide them when they are hidden."""
        targets = [entry for entry in self.model.targets(self.highlighted) if not entry.is_orphan]
        if not targets:
            return
        if not await self.app.config_writable():
            return
        to_hide = [entry.name for entry in targets if entry.hidden_by is None]
        to_unhide = [entry for entry in targets if entry.hidden_by is not None]
        try:
            if to_hide:
                ut.Config.hide_patterns(to_hide)
            names = [entry.name for entry in to_unhide if entry.hidden_by == entry.name]
            if names:
                ut.Config.unhide_patterns(names)
            for entry in to_unhide:
                if entry.hidden_by != entry.name:
                    self.notify(
                        f"'{entry.name}' is hidden by '{entry.hidden_by}'; nothing changed for it",
                        severity='warning',
                    )
        except Exception as exc:
            self.notify(f"Unable to save the config file: {ut.error_text(exc)}", severity='error')
            return
        self.app.refresh_hidden()
