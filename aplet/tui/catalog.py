"""The catalog screen: browsing, searching, filtering, selecting, and acting on apps.

The navigation column shows the catalog as a tree of categories or a flat
list, in the same :class:`CatalogTree` widget. Each app row carries
clickable action glyphs; the same actions have keyboard shortcuts and
buttons in the detail panel.
"""

from rich.markup import escape
from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widgets import Button, Input, Label, SelectionList, Static, Tree
from textual.widgets.selection_list import Selection

from .. import listing
from .. import utils as ut
from . import model as m


TREE = 'tree'
LIST = 'list'
UNCATEGORIZED = 'Uncategorized'
ORPHANED_GROUP = 'Orphaned'
ACTION_KEYS = {m.INSTALL: 'i', m.SWITCH: 's', m.UNINSTALL: 'u'}


def _arg(value: str) -> str:
    """Quote ``value`` for an ``@click`` action argument."""
    return repr(str(value))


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

    def compose(self) -> ComposeResult:
        with Vertical(classes='dialog wide'):
            yield Label('Filters', classes='dialog-title')
            with Horizontal(id='filter-columns'):
                for kind in m.FILTER_KINDS:
                    with Vertical(classes='filter-column'):
                        yield Label(kind.capitalize(), classes='filter-title')
                        yield SelectionList(
                            *(Selection(value, value, value in self.current[kind]) for value in self.facets[kind]),
                            id=f'filter-{kind}',
                        )
            with Horizontal(classes='dialog-buttons'):
                yield Button('Apply', id='apply', variant='primary')
                yield Button('Clear', id='clear')
                yield Button('Cancel', id='cancel')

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
                    yield Label('Catalog', id='nav-title')
                    yield Button(symbols['views'], id='views', classes='icon', tooltip='Tree/list view (v)')
                    yield Button('', id='problems', classes='icon badge', tooltip='Loading problems (p)')
                    yield Button(symbols['settings'], id='settings', classes='icon', tooltip='Settings (,)')
                with Horizontal(id='search-row'):
                    yield Input(placeholder=f"{symbols['search']} Search", id='search')
                    yield Button(symbols['filter'], id='filters', classes='icon', tooltip='Filters (f)')
                yield Label('', id='status')
                yield CatalogTree(id='catalog')
            with Vertical(id='detail'):
                with Horizontal(id='detail-bar', classes='bar'):
                    yield Label('', id='detail-title')
                    yield Button('Switch version', id='do-switch', classes='action')
                    yield Button('Install', id='do-install', classes='action', variant='success')
                    yield Button('Uninstall', id='do-uninstall', classes='action', variant='error')
                    yield Button('Hide', id='do-hide', classes='action')
                with VerticalScroll(id='detail-scroll'):
                    yield Static('', id='detail-body')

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

    def _group_label(self, path: tuple[str, ...]) -> Text:
        name = path[-1]
        icon = self.symbols.icon(self.app.icons.category_icon(name))
        return Text(f"{icon} {name}" if icon else name, style='bold')

    def _row(self, entry: m.CatalogEntry, *, depth: int) -> Text:
        symbols = self.symbols
        selected = symbols['selected'] if entry.name in self.model.selected else symbols['unselected']
        state = m.HIDDEN if entry.hidden_by else entry.state
        icon = symbols.icon(entry.icon)
        actions = ' '.join(
            f"[@click=screen.act({_arg(action)},{_arg(entry.name)})]{escape(symbols[action])}[/]"
            for action in entry.actions()
        )
        width = max(8, self._name_width(depth))
        name = entry.name if len(entry.name) <= width else entry.name[: width - 1] + '…'
        label = f"{selected}{escape(symbols[state])} {escape(icon + ' ' if icon else '')}{escape(name.ljust(width))} {actions}"
        text = Text.from_markup(label)
        if entry.hidden_by:
            text.stylize('dim')
            text.append(f" by {entry.hidden_by}", style='dim yellow')
        return text

    def _name_width(self, depth: int) -> int:
        tree = self.query_one(CatalogTree)
        width = tree.size.width or 30
        return width - 2 * (depth + 1) - 12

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
        parts = [f"{shown} apps"]
        if self.model.selected:
            parts.append(f"{len(self.model.selected)} selected")
        if self.model.filtering:
            parts.append('filtered')
        if self.app.detecting:
            parts.append(f"{self.symbols['detecting']} detecting")
        self.query_one('#status', Label).update(' · '.join(parts))
        self.query_one('#filters', Button).variant = 'primary' if self.model.filtering else 'default'

    def _update_badge(self) -> None:
        badge = self.query_one('#problems', Button)
        count = len(self.app.problems)
        badge.label = f"{self.symbols['warning']} {count}"
        badge.display = count > 0

    def show_details(self) -> None:
        """Show the highlighted entry in the detail panel, with its actions."""
        entry = self.model.get(self.highlighted) if self.highlighted else None
        title = self.query_one('#detail-title', Label)
        body = self.query_one('#detail-body', Static)
        actions = entry.actions() if entry is not None else ()
        for action in (m.INSTALL, m.SWITCH, m.UNINSTALL):
            self.query_one(f'#do-{action}', Button).display = action in actions
        hide = self.query_one('#do-hide', Button)
        hide.display = entry is not None and not entry.is_orphan
        hide.label = 'Unhide' if entry is not None and entry.hidden_by else 'Hide'
        if entry is None:
            title.update('')
            body.update('Highlight an app to see its details.')
            return
        icon = self.symbols.icon(entry.icon)
        title.update(f"{icon} {entry.name}" if icon else entry.name)
        if entry.is_orphan:
            body.update(listing.orphan_block(entry.orphan))
        elif entry.detected:
            body.update(listing.detail_block(entry.view, record=True))
        else:
            body.update(self._static_details(entry))

    def _static_details(self, entry: m.CatalogEntry) -> Text:
        view = entry.view
        text = Text()
        if view.description:
            text.append(f"{view.description}\n\n")
        for key, value in (
            ('installed', f"{self.symbols['detecting']} detecting"),
            ('category', m.CATEGORY_SEPARATOR.join(view.category) or 'none'),
            ('tags', ', '.join(view.tags) or 'none'),
            ('versions', view.versions_label or 'latest'),
            ('source', view.source or 'none'),
        ):
            text.append(f"{key:<{listing.KEY_WIDTH}}  ", style='bold')
            text.append(f"{value}\n")
        if view.hidden_by:
            text.append(f"{'hidden':<{listing.KEY_WIDTH}}  ", style='bold')
            text.append(f"by '{view.hidden_by}'\n", style='yellow')
        return text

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

    def action_act(self, action: str, name: str) -> None:
        """Run a row action (from a clicked glyph) on ``name``."""
        self.highlighted = name
        self._restore_cursor(self.query_one(CatalogTree))
        self.show_details()
        {m.INSTALL: self.action_install, m.UNINSTALL: self.action_uninstall, m.SWITCH: self.action_switch}[action]()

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
