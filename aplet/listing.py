"""Inventory listings: the table, plain rows, detail blocks, and JSON of ``aplet inv list``, ``search`` and ``show``.

Every output is built from the same :class:`AppView` per app, so they always
agree:

- :func:`table` for an interactive terminal: a borderless Rich table whose
  columns depend on the options (see :func:`columns`).
- :func:`plain_rows` when standard output is not a terminal: one line per app,
  cells separated by tabs, no header and no colors.
- :func:`detail_blocks` for ``--details``: one block of aligned
  ``key  value`` lines per app.
- :func:`to_json` for ``--json``.

Installed versions (what the host has, unlike the declared ``versions``) are
detected only when asked for (``-V/--installed-versions``, ``--details``,
``inv show``): see :func:`installed_versions_label` and :func:`primary_installed_version`.

``aplet inv show`` uses the detail blocks with the ``managed`` line
(``record=True``), :func:`orphan_block` for orphaned apps, and :func:`show_json`.

Colors only reinforce what the text says: the status column marks apps
``●`` installed or ``○`` not installed (the TUI's state symbols, see
:mod:`aplet.symbols`), unavailable methods have their own column, custom
installers are written ``x:NAME`` and managers Aplet installs first ``+NAME``.
"""

from dataclasses import dataclass, field, replace

from rich import box
from rich.panel import Panel
from rich.style import Style
from rich.table import Table
from rich.text import Text

from .state import InstallRecord
from .symbols import Symbols
from .versions import MULTI_VERSION_SOURCES, InstalledVersion


STATUS = ''
"""The install-state column; its header stays empty and the legend explains its marks."""
ICON = 'ICON'
NAME = 'NAME'
METHOD = 'METHOD'
METHODS = 'METHODS'
UNAVAILABLE = 'UNAVAILABLE METHODS'
INSTALLED_VERSION = 'INSTALLED VERSION'
TAGS = 'TAGS'
HIDDEN_BY = 'HIDDEN BY'

NONE = 'none'
UNKNOWN = 'unknown'
UNKNOWN_VERSION = '?'
# U+FE0F asks for the emoji presentation; terminals disagree on its width.
VARIATION_SELECTOR = '️'

DETAIL_KEYS = (
    'description', 'homepage', 'installed', 'managed', 'installed_versions', 'method', 'methods', 'unavailable', 'versions',
    'managers', 'installers',
    'uninstallers', 'post_install', 'probes', 'dependencies', 'provides', 'preference',
    'category', 'tags', 'commands', 'source', 'overrides',
)
KEY_WIDTH = max(len(key) for key in DETAIL_KEYS)


@dataclass(frozen=True)
class AppView:
    """What the listings show about one catalog app.

    For an installed app the method fields describe uninstall methods;
    otherwise install methods (see :meth:`aplet.inventory.AppInventory.method_overview`).

    Attributes:
        name: App name.
        installed: Whether the app is detected as installed on this host.
        managed: Whether Aplet has an install record for the app.
        description: What the app is, as the inventory declares it, or ``None``.
        homepage: The app's web page or repository URL, or ``None``.
        method: The method Aplet would use now, or ``None``.
        method_recorded: Whether ``method`` comes from the install record.
        methods: Methods usable on this host, in preference order, starting with ``method``.
        unavailable_methods: Other defined methods.
        custom_methods: Names among the methods that are custom installers or uninstallers.
        bootstrap: Managers Aplet would install first, mapped to their provider app.
        icon: Icon shown with ``--icons``, or ``None``.
        versions: Declared version names.
        default_version: Version installed when none is requested.
        pinned_version: Version pinned in ``VERSIONS``, or ``None``.
        versions_label: Version names with the default and the pin marked.
        managers: Declared package managers.
        installers: Custom installer names.
        uninstallers: Custom uninstaller names.
        post_install: Post-install script names (``MANAGER/NAME`` for manager-specific ones).
        probes: Probe names.
        dependencies: Apps installed first with ``--needed``.
        provides: Package managers the app installs.
        preference: Per-app method preference.
        category: Category path.
        tags: Tags.
        commands: Commands the app puts on the ``PATH``.
        source: Layer that defines the app.
        overrides: Lower-priority layers whose definition this one hides.
        record: Aplet's install record when it marks the app installed, else ``None``.
        hidden_by: The ``HIDDEN_APPS`` pattern that hides the app, or ``None``.
        detected: ``False`` for a view built without probing the host (see
            :func:`build_static_view`): ``installed`` and the method fields
            are then unknown and left empty.
        installed_versions: The versions found on the host (see
            :meth:`aplet.inventory.AppInventory.installed_versions`), or
            ``None`` when they were not detected for this view.
    """

    name: str
    installed: bool
    managed: bool
    method: str | None
    description: str | None = None
    homepage: str | None = None
    method_recorded: bool = False
    methods: tuple[str, ...] = ()
    unavailable_methods: tuple[str, ...] = ()
    custom_methods: frozenset[str] = frozenset()
    bootstrap: dict[str, str] = field(default_factory=dict)
    icon: str | None = None
    versions: tuple[str, ...] = ()
    default_version: str = 'latest'
    pinned_version: str | None = None
    versions_label: str = ''
    managers: tuple[str, ...] = ()
    installers: tuple[str, ...] = ()
    uninstallers: tuple[str, ...] = ()
    post_install: tuple[str, ...] = ()
    probes: tuple[str, ...] = ()
    dependencies: tuple[str, ...] = ()
    provides: tuple[str, ...] = ()
    preference: tuple[str, ...] = ()
    category: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    commands: tuple[str, ...] = ()
    source: str | None = None
    overrides: tuple[str, ...] = ()
    record: InstallRecord | None = None
    hidden_by: str | None = None
    detected: bool = True
    installed_versions: tuple[InstalledVersion, ...] | None = None


@dataclass(frozen=True)
class OrphanView:
    """An app recorded as installed that no inventory layer defines without excluding it.

    The fields from ``source`` to ``version_value`` are the recorded
    provenance, ``None`` when not recorded. ``excluded_by`` names the layers
    that still define the app but exclude it.
    """

    name: str
    source: str | None = None
    method: str | None = None
    package: str | None = None
    venv: str | None = None
    version: str | None = None
    version_value: str | None = None
    excluded_by: tuple[str, ...] = ()

    def excluded_text(self) -> str:
        """Return ``excluded by 'user'`` when layers exclude the app, otherwise an empty string."""
        if not self.excluded_by:
            return ''
        return f"excluded by {', '.join(f'{layer!r}' for layer in self.excluded_by)}"

    def origin(self) -> str:
        """Describe where the app was installed from, e.g. ``installed from 'alice' via apt``."""
        parts = []
        if self.source:
            parts.append(f"from '{self.source}'")
        if self.method:
            parts.append(f"via {self.method}")
        return f"installed {' '.join(parts)}" if parts else ''


def _icon(resolver, app) -> str | None:
    icon = resolver.app_icon(app) if resolver is not None else None
    return icon.replace(VARIATION_SELECTOR, '') or None if icon else None


def build_static_view(inventory, app, *, icon_resolver=None) -> AppView:
    """Return the :class:`AppView` of ``app`` from its definition and the install state, without probing the host.

    ``installed`` is ``False`` and the method fields are empty, with
    ``detected`` set to ``False``; :func:`build_view` fills them in. Front ends
    show this view while the probed one is being computed.
    """
    from . import utils as ut

    record = inventory.state.record(app.name)
    post_install = [
        *app.post_install,
        *(f'{manager}/{name}' for manager, scripts in app.manager_post_install.items() for name in scripts),
    ]
    return AppView(
        name=app.name,
        installed=False,
        managed=record is not None and record.installed,
        method=None,
        description=app.description,
        homepage=app.homepage,
        icon=_icon(icon_resolver, app),
        versions=tuple(app.versions),
        default_version=app.default_version,
        pinned_version=ut.Config.version_pin(app.name),
        versions_label=app.versions_label(),
        managers=tuple(app.managers),
        installers=tuple(app.installers),
        uninstallers=tuple(app.uninstallers),
        post_install=tuple(post_install),
        probes=tuple(app.probes),
        dependencies=tuple(app.dependencies),
        provides=tuple(app.provides),
        preference=tuple(app.preference),
        category=tuple(app.category),
        tags=tuple(app.tags),
        source=app.source,
        overrides=tuple(app.hidden_sources),
        record=record if record is not None and record.installed else None,
        hidden_by=inventory.hidden_by(app.name) if hasattr(inventory, 'hidden_by') else None,
        detected=False,
    )


def build_view(inventory, app, *, icon_resolver=None, versions: bool = False) -> AppView:
    """Return the :class:`AppView` of ``app``, probing whether it is installed.

    With ``versions``, also detect its installed versions (see
    :meth:`aplet.inventory.AppInventory.installed_versions`).
    """
    static = build_static_view(inventory, app, icon_resolver=icon_resolver)
    installed = inventory.is_app_installed(app)
    if versions:
        static = replace(static, installed_versions=tuple(inventory.installed_versions(app, installed=installed)))
    choice, methods, unavailable, bootstrap = inventory.method_overview(app, installed)
    custom = set(app.uninstallers if installed else app.installers)
    return replace(
        static,
        installed=installed,
        method=choice.method,
        method_recorded=choice.recorded and choice.method is not None,
        methods=tuple(methods),
        unavailable_methods=tuple(unavailable),
        custom_methods=frozenset(name for name in (*methods, *unavailable) if name in custom),
        bootstrap={name: provider for name, provider in bootstrap.items() if name in methods},
        commands=tuple(app.effective_commands(choice.method)),
        detected=True,
    )


def build_views(inventory, apps, *, icon_resolver=None, versions: bool = False) -> list[AppView]:
    """Return the views of ``apps`` sorted by name, case-insensitively; ``versions`` as for :func:`build_view`."""
    views = [build_view(inventory, app, icon_resolver=icon_resolver, versions=versions) for app in apps]
    return sorted(views, key=lambda view: (view.name.casefold(), view.name))


def build_orphans(records: list[InstallRecord], excluded_by=None) -> list[OrphanView]:
    """Return the views of orphaned install records sorted by name.

    Args:
        records: The orphaned install records.
        excluded_by: Called with an app name, returns the layers that define
            the app but exclude it (see :meth:`AppInventory.excluded_by`).
    """
    views = [
        OrphanView(
            record.name, record.source, record.method, record.package,
            record.venv, record.version, record.version_value,
            tuple(excluded_by(record.name)) if excluded_by is not None else (),
        )
        for record in records
    ]
    return sorted(views, key=lambda view: (view.name.casefold(), view.name))


def columns(
    *, status: bool = False, icons: bool = False, all_methods: bool = False, tags: bool = False, hidden: bool = False,
    versions: bool = False,
) -> list[str]:
    """Return the table columns, in display order, for the given options.

    Args:
        status: Show the :data:`STATUS` column (``--all`` and search).
        icons: Show the ``ICON`` column.
        all_methods: Show ``METHODS`` and ``UNAVAILABLE METHODS`` instead of ``METHOD``.
        tags: Show the ``TAGS`` column (search ``--show-tags``).
        hidden: Show the ``HIDDEN BY`` column (``inv list --hidden``).
        versions: Show the ``INSTALLED VERSION`` column (``-V/--installed-versions``).
    """
    result = []
    if status:
        result.append(STATUS)
    if icons:
        result.append(ICON)
    result.append(NAME)
    result.extend([METHODS, UNAVAILABLE] if all_methods else [METHOD])
    if versions:
        result.append(INSTALLED_VERSION)
    if tags:
        result.append(TAGS)
    if hidden:
        result.append(HIDDEN_BY)
    return result


def _method_label(view: AppView, name: str) -> str:
    if name in view.custom_methods:
        return f'x:{name}'
    if name in view.bootstrap:
        return f'+{name}'
    return name


def _method_text(view: AppView, name: str, *, unavailable: bool = False) -> Text:
    if unavailable:
        style = 'red'
    elif name in view.custom_methods:
        style = 'yellow'
    elif name in view.bootstrap:
        style = 'magenta'
    else:
        style = 'cyan'
    return Text(_method_label(view, name), style=style)


def _join(items: list[Text]) -> Text:
    return Text(', ').join(items)


def method_choices(view: AppView) -> list[tuple[str, Text]]:
    """Return the ``available`` and ``unavailable`` methods of ``view``, with the candidate as ``[name]``.

    The TUI shows these rows instead of ``method``, ``methods``, and
    ``unavailable``. The candidate is bold and in brackets in the list that
    holds it; a candidate in neither list ends ``available``. Rows without
    methods are left out.
    """
    available = list(view.methods)
    if view.method and view.method not in available and view.method not in view.unavailable_methods:
        available.append(view.method)
    rows = []
    for key, names, unavailable in (('available', available, False), ('unavailable', view.unavailable_methods, True)):
        items = []
        for name in names:
            text = _method_text(view, name, unavailable=unavailable)
            if name == view.method:
                text = Text.assemble('[', text, ']', style='bold')
            items.append(text)
        if items:
            rows.append((key, _join(items)))
    return rows


def _name_text(view: AppView) -> Text:
    return Text(view.name, style='bold green' if view.installed else 'bold')


def _status_text(view: AppView, symbols: Symbols) -> Text:
    if view.installed:
        return Text(symbols['installed'], style='green')
    return Text(symbols['not installed'], style='dim')


def _cell(view: AppView, column: str, symbols: Symbols) -> Text:
    if column == STATUS:
        return _status_text(view, symbols)
    if column == ICON:
        return Text(view.icon or '')
    if column == NAME:
        return _name_text(view)
    if column == METHOD:
        return _method_text(view, view.method) if view.method else Text(NONE, style='dim')
    if column == METHODS:
        return _join([_method_text(view, name) for name in view.methods])
    if column == UNAVAILABLE:
        return _join([_method_text(view, name, unavailable=True) for name in view.unavailable_methods])
    if column == INSTALLED_VERSION:
        return Text(installed_version_cell(view))
    if column == TAGS:
        return Text(', '.join(view.tags), style='green')
    if column == HIDDEN_BY:
        return Text(view.hidden_by or '', style='yellow')
    raise ValueError(f'unknown listing column: {column}')


def table(views: list[AppView], column_names: list[str], *, symbols: Symbols | None = None) -> Table:
    """Return the borderless table of ``views`` with ``column_names``.

    ``symbols`` draws the status marks; by default, Unicode when standard
    output's encoding supports it. The table is indented one cell, so its first
    column stays clear of the terminal's edge.
    """
    symbols = symbols or Symbols()
    result = Table(box=None, show_edge=False, pad_edge=True, header_style='bold')
    for name in column_names:
        wraps = name in (METHODS, UNAVAILABLE, TAGS)
        result.add_column(name, no_wrap=not wraps, overflow='fold' if wraps else 'ellipsis')
    for view in views:
        result.add_row(*(_cell(view, name, symbols) for name in column_names))
    return result


def _version_text(version: str | None) -> str:
    return version if version else UNKNOWN_VERSION


def primary_installed_version(entries) -> tuple[InstalledVersion | None, int]:
    """Return the installed version to show where only one fits, and how many other sources report the app.

    ``entries`` come in source order (the recorded method first, then the
    preference order, then ``version_check``; see
    :meth:`aplet.inventory.AppInventory.installed_versions`). The primary
    entry is the first source's active entry, its first package for a
    multi-package candidate.
    """
    entries = list(entries or ())
    if not entries:
        return None, 0
    source = entries[0].source
    own = [entry for entry in entries if entry.source == source]
    primary = next((entry for entry in own if entry.active), own[0])
    return primary, len({entry.source for entry in entries} - {source})


def installed_version_cell(view: AppView) -> str:
    """Return the ``INSTALLED VERSION`` cell: the primary version, ``+N`` for other sources, ``?`` when unknown.

    Empty for an app that is not installed.
    """
    if not view.installed:
        return ''
    primary, others = primary_installed_version(view.installed_versions)
    text = _version_text(primary.version if primary is not None else None)
    return f'{text} +{others}' if others else text


def installed_versions_label(entries, *, installed: bool) -> str:
    """Return the installed versions as text, such as ``1.2.4-1 (apt), 1.3.0 (snap)``.

    Each source appears once with its version when all its packages share
    it; otherwise as ``PACKAGE VERSION, PACKAGE VERSION (SOURCE)``. Sources
    that keep several versions write each one, the active one as
    ``VERSION (SOURCE, active)``. ``?`` stands for an unknown version,
    ``unknown`` for an installed app without entries, and ``none`` for an app
    that is not installed.
    """
    if not installed:
        return NONE
    entries = list(entries or ())
    if not entries:
        return UNKNOWN
    groups: dict[str, list[InstalledVersion]] = {}
    for entry in entries:
        groups.setdefault(entry.source, []).append(entry)
    parts: list[str] = []
    for source, items in groups.items():
        if source in MULTI_VERSION_SOURCES or any(not item.active for item in items):
            parts.extend(
                f"{_version_text(item.version)} ({source}, active)" if item.active else f"{_version_text(item.version)} ({source})"
                for item in items
            )
        elif len({item.version for item in items}) == 1:
            parts.append(f"{_version_text(items[0].version)} ({source})")
        else:
            packages = ', '.join(f"{item.package} {_version_text(item.version)}" for item in items)
            parts.append(f"{packages} ({source})")
    return ', '.join(parts)


def plain_rows(views: list[AppView], column_names: list[str], *, symbols: Symbols | None = None) -> list[str]:
    """Return one tab-separated line per view, without header or colors; ``symbols`` as for :func:`table`."""
    symbols = symbols or Symbols()
    return ['\t'.join(_cell(view, name, symbols).plain for name in column_names) for view in views]


def record_label(record) -> str:
    """Return what an install record holds, as the ``managed`` line of ``aplet inv show`` shows it.

    Args:
        record: An :class:`~aplet.state.InstallRecord`, an :class:`OrphanView`, or ``None``.

    Returns:
        The recorded values separated by commas, each only when recorded: the
        method, ``package P``, ``version N`` followed by ``(VALUE)`` when the
        value the method received differs from the name, ``venv PATH``, and
        ``from 'LAYER'``. ``yes`` when none of them is recorded; ``none``
        without a record.
    """
    if record is None:
        return NONE
    parts = []
    if record.method:
        parts.append(record.method)
    if record.package:
        parts.append(f'package {record.package}')
    if record.version:
        value = record.version_value
        parts.append(f'version {record.version}' + (f' ({value})' if value and value != record.version else ''))
    if record.venv:
        parts.append(f'venv {record.venv}')
    if record.source:
        parts.append(f"from '{record.source}'")
    return ', '.join(parts) or 'yes'


OUTSIDE_APLET = 'no (installed outside Aplet)'


def managed_label(record, *, installed: bool) -> str | None:
    """Return the ``managed`` line: whether Aplet installed the app, and what it recorded then.

    Args:
        record: Aplet's install record of the app (see :func:`record_label`), or ``None``.
        installed: Whether the app is installed on the host.

    Returns:
        ``yes: VALUES`` (``yes`` when nothing else is recorded) with a record;
        :data:`OUTSIDE_APLET` for an installed app without one; ``None``
        otherwise.
    """
    if record is not None:
        label = record_label(record)
        return 'yes' if label == 'yes' else f'yes: {label}'
    return OUTSIDE_APLET if installed else None


METHOD_MARKERS = {
    'x:': "custom installer or uninstaller: the inventory's own commands, no package manager",
    '+': 'manager not on this host yet: Aplet installs it first, then the app',
}
"""What the ``x:`` and ``+`` prefixes of method names mean, as the legend says."""


def marker_notes(view: AppView, names) -> list[tuple[str, str]]:
    """Return each marked name among ``names`` as shown (``x:NAME``, ``+NAME``), with what it means for ``view``.

    Custom methods are installers, or uninstallers for an installed app;
    a manager Aplet installs first names the app that provides it. Names
    without a marker are left out.
    """
    notes = []
    for name in dict.fromkeys(names):
        if name in view.custom_methods:
            kind = 'uninstaller' if view.installed else 'installer'
            notes.append((_method_label(view, name), f'Custom {kind}'))
        elif name in view.bootstrap:
            notes.append((_method_label(view, name), f"Installs '{view.bootstrap[name]}' first"))
    return notes


def manager_labels(view: AppView) -> Text | None:
    """Return the declared managers, ``+NAME`` for those Aplet installs first, or ``None`` without managers."""
    if not view.managers:
        return None
    return _join([
        Text(f'+{name}', style='magenta') if name in view.bootstrap else Text(name) for name in view.managers
    ])


def _managed_text(view: AppView, *, empty: bool) -> Text | None:
    label = managed_label(view.record, installed=view.installed)
    if label is None:
        return Text('no') if empty else None
    return Text(label)


def detail_fields(view: AppView, *, record: bool = False, empty: bool = True) -> list[tuple[str, Text]]:
    """Return the ``key  value`` fields of the detail block of ``view``, in display order.

    Args:
        view: The app to describe.
        record: Add the ``managed`` field (see :func:`managed_label`) right
            after ``installed``; ``no`` for an app that is not installed.
        empty: Keep the fields without a value, shown as ``none``; with
            ``False`` they are left out. ``installed`` and ``versions`` always
            have a value; ``managed`` is left out for an app that is not installed.

    ``installed_versions`` follows ``installed`` (and ``managed``) when the
    view's installed versions were detected.
    """
    method = None
    if view.method:
        method = _method_text(view, view.method)
        if view.method_recorded:
            method.append(' (recorded)', style='dim')
    managers = [
        f"{name} (installs '{view.bootstrap[name]}' first)" if name in view.bootstrap else name
        for name in view.managers
    ]

    def listed(items) -> Text | None:
        return Text(', '.join(items)) if items else None

    # ``None`` marks a field without a value.
    fields: list[tuple[str, Text | None]] = []
    if view.description:
        fields.append(('description', Text(view.description)))
    if view.homepage:
        fields.append(('homepage', Text(view.homepage, style=Style(link=view.homepage))))
    fields += [
        ('installed', Text('yes', style='green') if view.installed else Text('no')),
        *([('managed', _managed_text(view, empty=empty))] if record else []),
        *([('installed_versions', Text(installed_versions_label(view.installed_versions, installed=view.installed)))]
          if view.installed_versions is not None else []),
        ('method', method),
        ('methods', _join([_method_text(view, name) for name in view.methods]) if view.methods else None),
        ('unavailable', _join([_method_text(view, name, unavailable=True) for name in view.unavailable_methods])
            if view.unavailable_methods else None),
        ('versions', Text(view.versions_label)),
        ('managers', listed(managers)),
        ('installers', listed(view.installers)),
        ('uninstallers', listed(view.uninstallers)),
        ('post_install', listed(view.post_install)),
        ('probes', listed(view.probes)),
        ('dependencies', listed(view.dependencies)),
        ('provides', listed(view.provides)),
        ('preference', listed(view.preference)),
        ('category', Text(' > '.join(view.category)) if view.category else None),
        ('tags', listed(view.tags)),
    ]
    if view.commands and list(view.commands) != [view.name]:
        fields.append(('commands', listed(view.commands)))
    fields.append(('source', Text(view.source) if view.source else None))
    if view.overrides:
        fields.append(('overrides', listed(view.overrides)))
    if view.hidden_by:
        fields.append(('hidden', Text(f"by '{view.hidden_by}'", style='yellow')))
    if not empty:
        return [(key, value) for key, value in fields if value is not None]
    return [(key, Text(NONE, style='dim') if value is None else value) for key, value in fields]


def _block(name: Text, lines: list[tuple[str, Text]], icon: str | None = None) -> Text:
    block = Text()
    if icon:
        block.append(f'{icon} ')
    block.append_text(name)
    # Further lines of a multi-line value start under the value column.
    indent = ' ' * (2 + KEY_WIDTH + 2)
    for key, value in lines:
        block.append(f'\n  {key.ljust(KEY_WIDTH)}  ', style='green')
        for index, line in enumerate(value.split('\n', allow_blank=True)):
            if index:
                block.append('\n' + (indent if line.plain else ''))
            block.append_text(line)
    return block


def detail_block(view: AppView, *, record: bool = False) -> Text:
    """Return the detail block of ``view``: its name, then one aligned ``key  value`` line per field.

    Args:
        view: The app to describe.
        record: Add the ``managed`` line (see :func:`managed_label`) right after
            ``installed``, as ``aplet inv show`` does.
    """
    return _block(_name_text(view), detail_fields(view, record=record), view.icon)


def detail_blocks(views: list[AppView], *, record: bool = False) -> list[Text]:
    """Return the detail block of every view; callers separate them with an empty line.

    ``record`` is passed on to :func:`detail_block`.
    """
    return [detail_block(view, record=record) for view in views]


def orphan_block(orphan: OrphanView) -> Text:
    """Return the ``aplet inv show`` block of an orphaned app.

    The block holds the app name, ``installed  yes (orphaned: no inventory
    defines it)`` (or ``excluded by 'LAYER'`` when layers define it but
    exclude it) and the ``managed`` line.
    """
    reason = orphan.excluded_text() or 'no inventory defines it'
    return _block(Text(orphan.name, style='bold yellow'), [
        ('installed', Text(f'yes (orphaned: {reason})', style='yellow')),
        ('managed', Text(managed_label(orphan, installed=True))),
    ])


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def list_header(*, shown: int, installed: int, all_apps: bool, hidden: bool = False) -> str:
    """Return the first line of ``aplet inv list``.

    Args:
        shown: Number of listed apps, orphans included.
        installed: Number of installed apps among them, orphans included.
        all_apps: Whether ``--all`` was given.
        hidden: Whether ``--hidden`` was given (only hidden apps are listed).
    """
    kind = 'hidden app' if hidden else 'app'
    if all_apps:
        return f"[*] Showing all {_plural(shown, kind)} ({installed} installed)"
    return f"[*] Showing {shown} installed {kind if shown == 1 else kind + 's'}"


def search_header(*, shown: int, installed: int) -> str:
    """Return the first line of ``aplet inv search``."""
    return f"[*] Showing {shown} matching {'app' if shown == 1 else 'apps'} ({installed} installed)"


def empty_hint(catalog_size: int, *, hidden: bool = False) -> str:
    """Return the line shown when the default listing finds no installed app.

    ``catalog_size`` counts the apps ``--all`` would show: visible apps, or
    hidden apps with ``hidden`` (``--hidden``).
    """
    if hidden:
        return (
            f"[*] No installed hidden apps; 'aplet inv list --hidden --all' shows all "
            f"{_plural(catalog_size, 'hidden app')}"
        )
    return f"[*] No installed apps; 'aplet inv list --all' shows all {_plural(catalog_size, 'app')}"


def override_note(names: list[str]) -> str | None:
    """Return the ``[!]`` note naming the user overrides with upstream changes, or ``None`` when there are none."""
    if not names:
        return None
    verb = 'has' if len(names) == 1 else 'have'
    return f"[!] {_plural(len(names), 'override')} {verb} upstream changes: {', '.join(names)} (run 'aplet inv overrides')"


def hidden_note(count: int, *, installed_only: bool) -> str | None:
    """Return the ``[i]`` note counting the hidden apps a listing left out, or ``None`` when there are none.

    Args:
        count: Number of hidden apps the listing would otherwise show.
        installed_only: Whether the listing shows installed apps only
            (``aplet inv list`` without ``--all``).
    """
    if not count:
        return None
    apps = _plural(count, 'installed app' if installed_only else 'app')
    verb = 'is' if count == 1 else 'are'
    return f"[i] {apps} {verb} hidden (run 'aplet inv list --hidden')"


def orphan_note(orphans: list[OrphanView]) -> str | None:
    """Return the ``[!]`` note naming the orphaned apps, or ``None`` when there are none.

    Each app is followed by its recorded origin and, when layers exclude it,
    ``excluded by 'LAYER'``.
    """
    if not orphans:
        return None

    def item(orphan: OrphanView) -> str:
        details = '; '.join(part for part in (orphan.origin(), orphan.excluded_text()) if part)
        return f'{orphan.name} ({details})' if details else orphan.name

    items = ', '.join(item(orphan) for orphan in orphans)
    return f"[!] {_plural(len(orphans), 'orphaned app')}: {items}"


def legend_entries(
    views: list[AppView], column_names: list[str] | None = None, *, symbols: Symbols | None = None,
) -> list[tuple[Text, str]]:
    """Return the ``(marker, meaning)`` pairs of the markers the listing shows, styled as in the table.

    The status marks come first when ``column_names`` holds :data:`STATUS`
    (drawn with ``symbols``, as for :func:`table`), each only when a row shows
    it. Then the ``x:`` and ``+`` method markers, each with the first label
    shown as its example (``x:linux``, ``+flatpak``). With ``column_names``
    (a table), only the methods shown in those columns count; without it
    (detail blocks), every method does.
    """
    entries: list[tuple[Text, str]] = []
    if column_names is not None and STATUS in column_names:
        symbols = symbols or Symbols()
        if any(view.installed for view in views):
            entries.append((Text(symbols['installed'], style='green'), 'installed'))
        if any(not view.installed for view in views):
            entries.append((Text(symbols['not installed'], style='dim'), 'not installed'))
    shown: list[Text] = []
    for view in views:
        if column_names is None or METHODS in column_names:
            shown.extend(_method_text(view, name) for name in (*view.methods, *view.unavailable_methods))
        elif METHOD in column_names and view.method:
            shown.append(_method_text(view, view.method))
    for prefix, meaning in METHOD_MARKERS.items():
        example = next((label for label in shown if label.plain.startswith(prefix)), None)
        if example is not None:
            entries.append((example, meaning))
    return entries


def legend(
    views: list[AppView], column_names: list[str] | None = None, *, symbols: Symbols | None = None,
) -> Panel | None:
    """Return the ``Legend`` panel of :func:`legend_entries`, one marker per line, or ``None`` without markers."""
    entries = legend_entries(views, column_names, symbols=symbols)
    if not entries:
        return None
    grid = Table.grid(padding=(0, 2))
    grid.add_column(no_wrap=True)
    grid.add_column(style='dim')
    for marker, meaning in entries:
        grid.add_row(marker, meaning)
    return Panel(grid, title='Legend', title_align='left', expand=False, border_style='dim', box=box.ROUNDED)


RECORD_KEYS = ('source', 'method', 'package', 'venv', 'version', 'version_value')


def _record_json(record) -> dict | None:
    if record is None:
        return None
    return {key: getattr(record, key) for key in RECORD_KEYS}


def app_json(view: AppView, *, record: bool = False) -> dict:
    """Return the JSON object of one app (see the json-output spec).

    With ``record`` (``aplet inv show``), the object also holds ``record``:
    the install record's ``source``, ``method``, ``package``, ``venv``,
    ``version`` and ``version_value``, or ``None`` without a record. When
    the view's installed versions were detected, ``installed_versions``
    lists them (``source``, ``package``, ``version``, ``active``).
    """
    result = {
        'name': view.name,
        'installed': view.installed,
        'managed': view.managed,
        'description': view.description,
        'homepage': view.homepage,
        'method': view.method,
        'methods': list(view.methods),
        'unavailable_methods': list(view.unavailable_methods),
        'custom_methods': [name for name in (*view.methods, *view.unavailable_methods) if name in view.custom_methods],
        'bootstrap': dict(view.bootstrap),
        'versions': {
            'declared': list(view.versions),
            'default': view.default_version,
            'pinned': view.pinned_version,
        },
        'managers': list(view.managers),
        'installers': list(view.installers),
        'uninstallers': list(view.uninstallers),
        'post_install': list(view.post_install),
        'probes': list(view.probes),
        'dependencies': list(view.dependencies),
        'provides': list(view.provides),
        'preference': list(view.preference),
        'category': list(view.category),
        'tags': list(view.tags),
        'commands': list(view.commands),
        'source': view.source,
        'overrides': list(view.overrides),
        'hidden': view.hidden_by,
    }
    if view.installed_versions is not None:
        result['installed_versions'] = [entry.to_json() for entry in view.installed_versions]
    if record:
        result['record'] = _record_json(view.record)
    return result


def to_json(views: list[AppView], orphans: list[OrphanView] | None = None) -> dict:
    """Return the ``result`` of the listing's JSON document; ``orphans`` only for ``inv list``.

    Each orphan object holds ``name``, ``source``, ``method``, ``package``
    and ``excluded_by`` (the layers that define the app but exclude it).
    """
    result: dict = {'apps': [app_json(view) for view in views]}
    if orphans is not None:
        result['orphans'] = [
            {
                'name': orphan.name, 'source': orphan.source, 'method': orphan.method, 'package': orphan.package,
                'excluded_by': list(orphan.excluded_by),
            }
            for orphan in orphans
        ]
    return result


def show_json(views: list[AppView], orphans: list[OrphanView], missing: dict[str, list[str]]) -> dict:
    """Return the ``result`` of the ``aplet inv show`` JSON document.

    Args:
        views: The named catalog apps, in the order given.
        orphans: The named orphaned apps.
        missing: Each unknown name mapped to its suggestions.

    Returns:
        ``apps`` (listing entries plus ``record``), ``orphans`` (``name``, the
        recorded provenance, and ``excluded_by``) and ``missing`` (``name``
        and ``suggestions``).
    """
    return {
        'apps': [app_json(view, record=True) for view in views],
        'orphans': [
            {'name': orphan.name, **_record_json(orphan), 'excluded_by': list(orphan.excluded_by)}
            for orphan in orphans
        ],
        'missing': [{'name': name, 'suggestions': suggestions} for name, suggestions in missing.items()],
    }
