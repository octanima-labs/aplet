"""What the TUI catalog shows: entries, their state and actions, search, filters, and selection.

This module holds no widgets, so the catalog's behavior is testable without a
terminal. The screens render :meth:`CatalogModel.visible` and call the
model's methods when the user types, filters, or selects.
"""

from dataclasses import dataclass, field

from textual.fuzzy import Matcher

from ..listing import AppView, OrphanView


INSTALLED = 'installed'
NOT_INSTALLED = 'not installed'
ORPHANED = 'orphaned'
HIDDEN = 'hidden'
DETECTING = 'detecting'
UPSTREAM_CHANGED = 'upstream changed'

STATES = (INSTALLED, NOT_INSTALLED, ORPHANED, HIDDEN, UPSTREAM_CHANGED)
"""Values of the state filter; ``upstream changed`` matches user overrides with upstream changes."""

FILTER_KINDS = ('category', 'tag', 'inventory', 'method', 'state')
"""Filter kinds, in the order the filter dialog shows them."""

INSTALL = 'install'
UNINSTALL = 'uninstall'
SWITCH = 'switch'
EDIT = 'edit'

CATEGORY_SEPARATOR = ' > '

# Weights of each field in the search score: a name match ranks first.
NAME_WEIGHT = 1.0
TAXONOMY_WEIGHT = 0.8
DESCRIPTION_WEIGHT = 0.6


@dataclass
class CatalogEntry:
    """One row of the catalog: an app of the catalog or an orphan.

    Attributes:
        name: App name.
        view: What Aplet knows about the app; ``None`` for an orphan.
        orphan: The orphan's install record; ``None`` for a catalog app.
        switchable: The app is installed and can move to another version.
        orphan_uninstallable: Aplet can uninstall the orphan.
        override: The app's user-override review (the definitions it hides
            and whether they changed upstream), or ``None``.
    """

    name: str
    view: AppView | None = None
    orphan: OrphanView | None = None
    switchable: bool = False
    orphan_uninstallable: bool = False
    override: object | None = None

    @property
    def upstream_changed(self) -> bool:
        """Whether the app is a user override whose hidden definitions changed upstream."""
        return self.override is not None and self.override.changed

    @property
    def is_orphan(self) -> bool:
        return self.orphan is not None

    @property
    def detected(self) -> bool:
        """Whether the installed state is known."""
        return self.is_orphan or (self.view is not None and self.view.detected)

    @property
    def state(self) -> str:
        """``orphaned``, ``detecting``, ``installed``, or ``not installed``."""
        if self.is_orphan:
            return ORPHANED
        if not self.detected:
            return DETECTING
        return INSTALLED if self.view.installed else NOT_INSTALLED

    @property
    def hidden_by(self) -> str | None:
        return self.view.hidden_by if self.view is not None else None

    @property
    def category(self) -> tuple[str, ...]:
        return self.view.category if self.view is not None else ()

    @property
    def tags(self) -> tuple[str, ...]:
        return self.view.tags if self.view is not None else ()

    @property
    def layer(self) -> str | None:
        """Layer whose definition is in use; the recorded layer of an orphan."""
        if self.view is not None:
            return self.view.source
        return self.orphan.source

    @property
    def method(self) -> str | None:
        """Method Aplet would use (once detected); the recorded method of an orphan."""
        if self.view is not None:
            return self.view.method if self.view.detected else None
        return self.orphan.method

    @property
    def icon(self) -> str | None:
        return self.view.icon if self.view is not None else None

    def actions(self) -> tuple[str, ...]:
        """Return the actions that apply to the entry now, in display order."""
        if self.is_orphan:
            return (UNINSTALL,) if self.orphan_uninstallable else ()
        if not self.detected:
            return ()
        if self.view.installed:
            return (SWITCH, UNINSTALL) if self.switchable else (UNINSTALL,)
        return (INSTALL,) if self.view.method is not None else ()

    def category_paths(self) -> list[str]:
        """Return the entry's category path and each of its prefixes, such as ``a``, ``a > b``."""
        parts = list(self.category)
        return [CATEGORY_SEPARATOR.join(parts[:depth]) for depth in range(1, len(parts) + 1)]


@dataclass
class CatalogModel:
    """The catalog's entries and the user's search, filters, and selection.

    Attributes:
        entries: Entries by name.
        query: Search text.
        filters: Selected values per filter kind (see :data:`FILTER_KINDS`).
        selected: Names of the selected entries.
    """

    entries: dict[str, CatalogEntry] = field(default_factory=dict)
    query: str = ''
    filters: dict[str, set[str]] = field(default_factory=lambda: {kind: set() for kind in FILTER_KINDS})
    selected: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        self._matcher: Matcher | None = None

    # Entries

    def set_entries(self, entries: list[CatalogEntry]) -> None:
        """Replace every entry, keeping the selection of the names that still exist."""
        self.entries = {entry.name: entry for entry in entries}
        self.selected &= set(self.entries)

    def update(self, entry: CatalogEntry) -> None:
        """Add or replace one entry."""
        self.entries[entry.name] = entry

    def get(self, name: str) -> CatalogEntry | None:
        return self.entries.get(name)

    # Search

    def set_query(self, query: str) -> None:
        self.query = query.strip()
        self._matcher = Matcher(self.query) if self.query else None

    def score(self, entry: CatalogEntry) -> float:
        """Return how well ``entry`` matches the search: 1 without a search, 0 when it does not match."""
        if self._matcher is None:
            return 1.0
        match = self._matcher.match
        best = match(entry.name) * NAME_WEIGHT
        for text in (*entry.tags, *entry.category):
            best = max(best, match(text) * TAXONOMY_WEIGHT)
        description = entry.view.description if entry.view is not None else None
        if description:
            best = max(best, match(description) * DESCRIPTION_WEIGHT)
        return best

    # Filters

    @property
    def filtering(self) -> bool:
        """Whether any filter is active."""
        return any(self.filters.values())

    def set_filter(self, kind: str, values) -> None:
        self.filters[kind] = set(values)

    def clear_filters(self) -> None:
        for values in self.filters.values():
            values.clear()

    def passes_filters(self, entry: CatalogEntry) -> bool:
        """Return whether ``entry`` passes the filters: any value of a kind, and every active kind.

        Hidden apps pass only when the state filter asks for hidden apps.
        The installed, not installed, and orphaned states match only entries
        whose state is known; ``upstream changed`` matches user overrides
        with upstream changes, whatever their state.
        """
        states = self.filters['state']
        upstream = UPSTREAM_CHANGED in states and entry.upstream_changed
        if entry.hidden_by is not None:
            if HIDDEN not in states:
                return False
        elif states and entry.state not in states and not upstream:
            return False
        if self.filters['category'] and not self.filters['category'] & set(entry.category_paths()):
            return False
        if self.filters['tag'] and not self.filters['tag'] & set(entry.tags):
            return False
        if self.filters['inventory'] and entry.layer not in self.filters['inventory']:
            return False
        if self.filters['method'] and entry.method not in self.filters['method']:
            return False
        return True

    def facets(self) -> dict[str, list[str]]:
        """Return the values each filter kind can take in the current catalog, sorted."""
        values: dict[str, set[str]] = {kind: set() for kind in FILTER_KINDS}
        for entry in self.entries.values():
            values['category'].update(entry.category_paths())
            values['tag'].update(entry.tags)
            if entry.layer:
                values['inventory'].add(entry.layer)
            if entry.method:
                values['method'].add(entry.method)
        facets = {kind: sorted(found) for kind, found in values.items()}
        facets['state'] = list(STATES)
        return facets

    # Visible entries

    def visible(self) -> list[tuple[CatalogEntry, float]]:
        """Return the entries that pass the filters and match the search, with their score.

        Without a search, entries come by name; with one, by score, best first.
        """
        found = []
        for entry in self.entries.values():
            if not self.passes_filters(entry):
                continue
            score = self.score(entry)
            if score > 0:
                found.append((entry, score))
        if self._matcher is None:
            found.sort(key=lambda item: (item[0].name.casefold(), item[0].name))
        else:
            found.sort(key=lambda item: (-item[1], item[0].name.casefold()))
        return found

    # Selection

    def toggle(self, name: str) -> bool:
        """Select or deselect ``name``; return whether it is now selected."""
        if name in self.selected:
            self.selected.discard(name)
            return False
        if name in self.entries:
            self.selected.add(name)
            return True
        return False

    def clear_selection(self) -> None:
        self.selected.clear()

    def targets(self, highlighted: str | None) -> list[CatalogEntry]:
        """Return the entries an action applies to: the selection when not empty, else the highlighted entry."""
        if self.selected:
            return [self.entries[name] for name in sorted(self.selected) if name in self.entries]
        entry = self.entries.get(highlighted) if highlighted else None
        return [entry] if entry is not None else []
