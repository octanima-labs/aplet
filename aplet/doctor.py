"""Diagnosis behind ``aplet doctor``.

:func:`run` checks the configuration, the inventory layers, the recorded
install state, and the package managers, and returns a :class:`Report` of
:class:`Finding` values. It changes nothing: it writes no file (the
diagnostic log that every command writes aside), installs, uninstalls, or
bootstraps nothing, and never prompts. It only reads the host:
the package managers of the apps Aplet installed and their read-only
``version_check`` commands (see :func:`check_managed_versions`). The problems that
loading the configuration and the inventory log as warnings on other commands
are logged at debug level here and reported as findings instead.

Checks belong to one of :data:`GROUPS` and are registered with
:func:`register`; other modules can add their own::

    from aplet import doctor

    @doctor.register('inventories')
    def check_something(ctx: doctor.DoctorContext):
        if ctx.inventory is not None:
            yield doctor.Finding('inventories', 'warning', 'docker', 'what is wrong', 'how to fix it')

A check that raises becomes an ``error`` finding naming it, so one faulty
check does not hide the other results. :func:`render_text` prints a report
for humans and :meth:`Report.to_dict` gives the ``result`` of
``aplet doctor --json``.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path

from rich.console import Console
from rich.markup import escape

from . import elevation
from . import sysinfo
from . import utils as ut
from . import versions as vs
from .inventory import AppInventory, format_locations, inventory_file_problem
from .state import OverrideStore, StateStore


logger = ut.get_logger(__name__)

GROUPS = ('config', 'inventories', 'state', 'managers')
"""Check groups, in report order."""
ERROR = 'error'
WARNING = 'warning'
SEVERITIES = (ERROR, WARNING)
CONFIG_SKIP_REASON = 'the configuration cannot be loaded'


@dataclass(frozen=True)
class Finding:
    """One problem found by a check.

    Attributes:
        group: One of :data:`GROUPS`.
        severity: ``error`` for problems that make a configured part of
            Aplet unusable, ``warning`` for problems Aplet works around or
            that only affect some apps.
        subject: What the finding is about: a file, a layer, an app, a
            pattern, or a package manager.
        message: The problem.
        hint: How to fix it, such as a command to run.
        locations: The places in files the finding refers to, as
            ``file:line``; empty when it has none.
    """

    group: str
    severity: str
    subject: str
    message: str
    hint: str | None = None
    locations: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        """Return the finding as a JSON-compatible mapping."""
        return {
            'group': self.group,
            'severity': self.severity,
            'subject': self.subject,
            'message': self.message,
            'hint': self.hint,
            'locations': list(self.locations),
        }


Check = Callable[['DoctorContext'], Iterable[Finding]]
_CHECKS: dict[str, list[Check]] = {group: [] for group in GROUPS}


def register(group: str) -> Callable[[Check], Check]:
    """Return a decorator that adds a check to ``group``.

    A check takes the :class:`DoctorContext` and yields :class:`Finding`
    values. Checks of a group run in registration order.

    Raises:
        ValueError: ``group`` is not one of :data:`GROUPS`.
    """
    if group not in _CHECKS:
        raise ValueError(f"[-] Unknown doctor group '{group}'; expected one of: {', '.join(GROUPS)}")

    def decorator(check: Check) -> Check:
        _CHECKS[group].append(check)
        return check

    return decorator


@dataclass
class DoctorContext:
    """What the checks inspect.

    Attributes:
        config_error: Why the user config file could not be loaded, or
            ``None``. When set, the settings are the built-in defaults.
        config_warnings: Problems with the system config files.
        obsolete_keys: ``(key, problem, hint)`` for each obsolete config key
            (see :meth:`aplet.utils.Config.obsolete_key_notes`).
        inventory: The loaded inventory the inventory and state checks
            inspect: the configured catalog, or the single file with
            ``--inventory``. ``None`` when it could not be loaded.
        catalog: With ``--inventory``, the configured catalog used to resolve
            dependencies, or ``None`` when the configuration is invalid.
            Without it, the same object as ``inventory``.
        target: The file given with ``--inventory``, or ``None``.
    """

    config_error: ut.ConfigError | None = None
    config_warnings: list[str] = field(default_factory=list)
    obsolete_keys: list[tuple[str, str, str]] = field(default_factory=list)
    inventory: AppInventory | None = None
    catalog: AppInventory | None = None
    target: Path | None = None

    @cached_property
    def managers(self) -> dict:
        """The package manager report of :func:`aplet.sysinfo.package_managers_report`, with versions."""
        return sysinfo.package_managers_report(include_versions=True, quiet=True)


@dataclass
class Report:
    """Result of :func:`run`.

    Attributes:
        findings: Every finding, in group order, errors first within a group.
        groups: The groups the report covers, in order.
        skipped: Groups that did not run, mapped to the reason.
        managers: Available package managers in preference order, each with
            ``name``, ``version`` (or ``None``), and ``default``.
        strict: Whether warnings fail the run.
    """

    findings: list[Finding] = field(default_factory=list)
    groups: tuple[str, ...] = GROUPS
    skipped: dict[str, str] = field(default_factory=dict)
    managers: list[dict] = field(default_factory=list)
    strict: bool = False

    @property
    def errors(self) -> int:
        return sum(finding.severity == ERROR for finding in self.findings)

    @property
    def warnings(self) -> int:
        return sum(finding.severity == WARNING for finding in self.findings)

    @property
    def failed(self) -> bool:
        """Whether the run fails: an error, or a warning with ``strict``."""
        return self.errors > 0 or (self.strict and self.warnings > 0)

    @property
    def status(self) -> str:
        """``failed`` or ``completed``, for the JSON envelope."""
        return 'failed' if self.failed else 'completed'

    @property
    def exit_code(self) -> int:
        return 1 if self.failed else 0

    def group_findings(self, group: str) -> list[Finding]:
        return [finding for finding in self.findings if finding.group == group]

    def to_dict(self) -> dict:
        """Return the ``result`` of ``aplet doctor --json``."""
        return {
            'findings': [finding.to_dict() for finding in self.findings],
            'skipped': [{'group': group, 'reason': reason} for group, reason in self.skipped.items()],
            'managers': [dict(entry) for entry in self.managers],
            'summary': {'errors': self.errors, 'warnings': self.warnings},
        }


def run(
    inventory_path: str | Path | None = None,
    *,
    strict: bool = False,
    catalog: AppInventory | None = None,
) -> Report:
    """Run every check and return the report; nothing is changed.

    The configuration is loaded here, so it must not be loaded before with
    its warnings reported, unless ``catalog`` is given.

    Args:
        inventory_path: Check only this inventory file (``--inventory``):
            only the inventories group runs, and dependencies count as
            defined when the file or the configured catalog defines them.
        strict: Make warnings fail the run.
        catalog: An already loaded catalog to check (the TUI's). The
            configuration is then not loaded again: the checks use
            :attr:`aplet.utils.Config.data` and its load warnings as they
            are, so a front end that keeps them loaded sees the findings of
            exactly what it shows.
    """
    ctx = DoctorContext()
    if catalog is not None:
        ctx.config_warnings = list(ut.Config.load_warnings)
        ctx.obsolete_keys = ut.Config.obsolete_key_notes()
        ctx.catalog = catalog
    else:
        ut.Config.load_warnings = []
        try:
            ut.Config.load()
        except ut.ConfigError as exc:
            ctx.config_error = exc
            ut.Config.data.clear()  # the remaining checks use the built-in defaults
        ctx.config_warnings = list(ut.Config.load_warnings)
    if ctx.config_error is None and catalog is None:
        ctx.obsolete_keys = ut.Config.obsolete_key_notes()
        state = StateStore(quiet=True)
        # A read-only store: overrides seen for the first time are not recorded.
        ctx.catalog = AppInventory(state=state, overrides=OverrideStore(state, read_only=True)).load(quiet=True)

    report = Report(strict=strict)
    if inventory_path is not None:
        ctx.target = ut.Files.expand_path(inventory_path)
        if ctx.target.exists():
            ctx.inventory = AppInventory(state=StateStore(quiet=True)).load(ctx.target, quiet=True)
        report.groups = ('inventories',)
    else:
        ctx.inventory = ctx.catalog
        if ctx.config_error is not None:
            report.skipped = {'inventories': CONFIG_SKIP_REASON, 'state': CONFIG_SKIP_REASON}

    for group in report.groups:
        if group in report.skipped:
            continue
        found: list[Finding] = []
        for check in _CHECKS[group]:
            found.extend(_run_check(group, check, ctx))
        found.sort(key=lambda finding: finding.severity != ERROR)
        report.findings.extend(found)
    if 'managers' in report.groups:
        report.managers = _manager_list(ctx)
    return report


def _run_check(group: str, check: Check, ctx: DoctorContext) -> list[Finding]:
    """Run one check; an unexpected exception becomes an error finding naming it."""
    name = getattr(check, '__name__', repr(check))
    try:
        return list(check(ctx) or ())
    except Exception as exc:  # one faulty check must not hide the others
        logger.debug(f"Doctor check '{name}' failed", exc_info=True)
        return [Finding(
            group, ERROR, name,
            f"the check failed unexpectedly: {ut.error_text(exc) or type(exc).__name__}",
            "Report this as an Aplet bug, with the output of 'aplet -v doctor'",
        )]


def _manager_list(ctx: DoctorContext) -> list[dict]:
    try:
        report = ctx.managers
    except Exception:  # already reported by the manager checks
        return []
    return [
        {'name': entry['name'], 'version': entry.get('version'), 'default': entry['name'] == report['default']}
        for entry in report['managers']
        if entry['available']
    ]


def _path(path: Path | str) -> str:
    return ut.Config._display_path(Path(path))


def _quoted(names: Iterable[str]) -> str:
    return ', '.join(f"'{name}'" for name in names)


# Config


@register('config')
def check_config_file(ctx: DoctorContext) -> Iterable[Finding]:
    """Report an invalid user config file."""
    if ctx.config_error is not None:
        yield Finding(
            'config', ERROR, _path(ctx.config_error.path),
            f"invalid config file: {ctx.config_error.reason}",
            "Fix it with 'aplet conf'",
        )


@register('config')
def check_system_config_files(ctx: DoctorContext) -> Iterable[Finding]:
    """Report system config files Aplet skipped."""
    files = [str(path) for path in ut.Config.system_files()]
    for message in ctx.config_warnings:
        subject = next((path for path in files if path in message), 'system config file')
        yield Finding(
            'config', WARNING, subject, message,
            'Ask your administrator to fix the file; Aplet ignores it meanwhile',
        )


@register('config')
def check_obsolete_keys(ctx: DoctorContext) -> Iterable[Finding]:
    """Report config keys Aplet no longer uses."""
    for key, problem, hint in ctx.obsolete_keys:
        yield Finding('config', WARNING, key, problem, hint)


# Inventories


def _layer_path(ctx: DoctorContext, name: str) -> Path | None:
    layer = next((layer for layer in ctx.inventory.layers if layer.name == name), None)
    return layer.path if layer is not None else None


def _entry_locations(ctx: DoctorContext, app: str, layers: Iterable[str]) -> tuple[str, ...]:
    """Return the locations of the definitions of ``app`` in ``layers``, in the given order."""
    by_name = {layer.name: layer for layer in ctx.inventory.layers}
    locations = []
    for name in layers:
        layer = by_name.get(name)
        definition = layer.apps.get(app) if layer is not None else None
        if definition is not None and definition.location:
            locations.append(definition.location)
    return tuple(locations)


def _is_source(ctx: DoctorContext, name: str) -> bool:
    return ctx.target is None and name != ut.Config.USER_LAYER


@register('inventories')
def check_inventory_files(ctx: DoctorContext) -> Iterable[Finding]:
    """Report inventory files that are missing or are not usable Aplet inventories."""
    if ctx.target is not None and ctx.inventory is None:
        yield Finding('inventories', ERROR, _path(ctx.target), 'file not found', 'Check the path')
        return
    if ctx.inventory is None:
        return
    for issue in ctx.inventory.load_issues:
        if issue.kind not in ('layer-missing', 'layer-invalid'):
            continue
        path = issue.extra.get('path')
        yield Finding(
            'inventories', ERROR, issue.layer,
            f"{issue.extra.get('reason')}: '{_path(path)}'",
            _file_hint(ctx, issue.layer, path, missing=issue.kind == 'layer-missing'),
        )
    for layer in ctx.inventory.layers:
        if not layer.loaded:
            continue
        problem = inventory_file_problem(layer.path)
        if problem is not None:
            yield Finding(
                'inventories', ERROR, layer.name,
                f"not a valid Aplet inventory: '{_path(layer.path)}': {problem}",
                _file_hint(ctx, layer.name, layer.path, missing=False),
            )


def _file_hint(ctx: DoctorContext, layer: str, path, *, missing: bool) -> str:
    if layer == ut.Config.BUILTIN_SOURCE and ut.Config.is_read_only_inventory(path):
        return 'Reinstall Aplet to restore its built-in inventory'
    action = 'Restore the file' if missing else f"Fix the file '{_path(path)}'"
    if _is_source(ctx, layer):
        return f"{action}, or unregister the source with 'aplet inv source rm {layer}'"
    return action


@register('inventories')
def check_inventory_entries(ctx: DoctorContext) -> Iterable[Finding]:
    """Report invalid app entries that a layer keeps."""
    if ctx.inventory is None:
        return
    for issue in ctx.inventory.load_issues:
        if issue.kind != 'entry-invalid':
            continue
        path = _layer_path(ctx, issue.layer)
        hint = f"Fix the entry in '{_path(path)}'" if path is not None else 'Fix the entry'
        if _is_source(ctx, issue.layer):
            hint += f", or leave it out with an 'exclude' pattern for '{issue.layer}' in 'aplet conf'"
        yield Finding(
            'inventories', ERROR, issue.app, f"invalid entry in '{issue.layer}': {issue.extra.get('reason')}", hint,
            tuple(issue.extra.get('locations') or ()),
        )


@register('inventories')
def check_dependencies(ctx: DoctorContext) -> Iterable[Finding]:
    """Report dependencies that no layer defines (error) or that every layer excludes (warning)."""
    if ctx.inventory is None:
        return
    known: set[str] = set()
    if ctx.target is not None and ctx.catalog is not None:
        known = {app.name for app in ctx.catalog.apps}
    for issue in ctx.inventory.dependency_issues(known):
        excluded_by = issue.excluded_by
        if ctx.target is not None and ctx.catalog is not None:
            excluded_by = excluded_by or ctx.catalog.excluded_by(issue.dependency)
        app, dependency = issue.app, issue.dependency
        locations = (app.location,) if app.location else ()
        if excluded_by:
            verb = 'excludes' if len(excluded_by) == 1 else 'exclude'
            yield Finding(
                'inventories', WARNING, app.name,
                f"depends on '{dependency}', which {_quoted(excluded_by)} {verb} (entry in '{app.source}')",
                f"Change the filters of {_quoted(excluded_by)} with 'aplet conf', or define '{dependency}' "
                "in your user inventory",
                locations,
            )
        else:
            yield Finding(
                'inventories', ERROR, app.name,
                f"depends on '{dependency}', which no inventory defines (entry in '{app.source}')",
                f"Define '{dependency}' in an inventory, or remove it from the dependencies of '{app.name}'",
                locations,
            )


@register('inventories')
def check_clashes(ctx: DoctorContext) -> Iterable[Finding]:
    """Report apps that several registered sources define."""
    if ctx.inventory is None:
        return
    for issue in ctx.inventory.load_issues:
        if issue.kind != 'clash':
            continue
        yield Finding(
            'inventories', WARNING, issue.app,
            f"defined by several sources: using '{issue.layer}', hiding {_quoted(issue.extra.get('hidden', []))}",
            'Define it in your user inventory, exclude it from a source, or remove a source to settle it',
            _entry_locations(ctx, issue.app, [issue.layer, *issue.extra.get('hidden', [])]),
        )


@register('inventories')
def check_unmatched_patterns(ctx: DoctorContext) -> Iterable[Finding]:
    """Report filter patterns that match no app of their loaded layer."""
    if ctx.inventory is None:
        return
    for layer in ctx.inventory.layers:
        if not layer.loaded:
            continue
        for pattern in layer.unmatched:
            yield Finding(
                'inventories', WARNING, pattern,
                f"filter pattern of '{layer.name}' matches no app",
                "Fix or remove the pattern with 'aplet conf'",
            )


@register('inventories')
def check_unmatched_hidden_patterns(ctx: DoctorContext) -> Iterable[Finding]:
    """Report ``HIDDEN_APPS`` patterns that match no app of the catalog."""
    if ctx.inventory is None or ctx.target is not None:
        return
    for pattern in ctx.inventory.hidden_unmatched:
        yield Finding(
            'inventories', WARNING, pattern,
            'hidden pattern matches no app',
            f"Remove it with \"aplet inv unhide '{pattern}'\" or fix it with 'aplet conf'",
        )


@register('inventories')
def check_overrides_with_upstream_changes(ctx: DoctorContext) -> Iterable[Finding]:
    """Report user overrides whose hidden definitions changed since they were first seen."""
    if ctx.inventory is None or ctx.target is not None:
        return
    for review in ctx.inventory.override_reviews():
        if not review.changed:
            continue
        changed = [definition.layer for definition in review.hidden if definition.status == 'changed']
        yield Finding(
            'inventories', WARNING, review.name,
            f"your user inventory overrides it, and the definition from {_quoted(changed)} changed since",
            f"Review it with 'aplet inv overrides', then keep your entry with "
            f"'aplet inv overrides --reviewed {review.name}' or remove it with 'aplet inv rm {review.name}'",
            _entry_locations(ctx, review.name, [ut.Config.USER_LAYER, *changed]),
        )


# State


@register('state')
def check_state_file(ctx: DoctorContext) -> Iterable[Finding]:
    """Report a state file Aplet cannot read."""
    if ctx.inventory is None:
        return
    problem = ctx.inventory.state.problem()
    if problem is not None:
        yield Finding(
            'state', ERROR, _path(ctx.inventory.state.path),
            f"unreadable state file, ignored: {problem}",
            'Fix the file, or remove it to forget which apps Aplet installed',
        )


@register('state')
def check_orphans(ctx: DoctorContext) -> Iterable[Finding]:
    """Report apps recorded as installed that no layer defines."""
    if ctx.inventory is None:
        return
    for record in ctx.inventory.orphans:
        message = 'recorded as installed, but no inventory defines it'
        origin = []
        if record.source:
            origin.append(f"from '{record.source}'")
        if record.method:
            origin.append(f"through '{record.method}'")
        if origin:
            message += f" (installed {' '.join(origin)})"
        excluded_by = ctx.inventory.excluded_by(record.name)
        if excluded_by:
            message += f"; {_quoted(excluded_by)} {'excludes' if len(excluded_by) == 1 else 'exclude'} it"
        yield Finding(
            'state', WARNING, record.name, message,
            f"Uninstall it with 'aplet uninstall {record.name}', or restore its definition",
        )


@register('state')
def check_recorded_managers(ctx: DoctorContext) -> Iterable[Finding]:
    """Report apps installed through a package manager that is not available on the host."""
    if ctx.inventory is None:
        return
    records = [record for record in ctx.inventory.state.records().values() if record.installed and record.via_manager]
    if not records:
        return
    available = {entry['name'] for entry in ctx.managers['managers'] if entry['available']}
    for record in records:
        if record.method in available:
            continue
        yield Finding(
            'state', WARNING, record.name,
            f"installed through '{record.method}', which is not available on this host; "
            "uninstalling it will fail until it is",
            f"Install '{record.method}' or add its directory to PATH",
        )


@register('state')
def check_managed_versions(ctx: DoctorContext) -> Iterable[Finding]:
    """Compare the versions found on the host with the install record and the pin of each managed app.

    Only catalog apps Aplet recorded as installed are checked. Their declared
    package managers are read once, in parallel, and their ``version_check``
    commands run whether or not a manager reports a version (see
    :meth:`aplet.inventory.AppInventory.installed_versions`). Versions are
    compared with :func:`aplet.versions.versions_match`; a comparison that
    cannot tell reports nothing. Reports, as warnings: version drift, pin
    drift, an app installed by several managers, a record whose manager no
    longer finds the app, and a command shadowed by another copy. Apps
    recorded through a manager that is not available are left to
    :func:`check_recorded_managers`.
    """
    if ctx.inventory is None:
        return
    inventory = ctx.inventory
    records = inventory.state.records()
    available = {entry['name'] for entry in ctx.managers['managers'] if entry['available']}
    checked = []
    for app in inventory.apps:
        record = records.get(app.name)
        if record is None or not record.installed or not record.method:
            continue
        via_manager = record.via_manager or record.method in app.managers
        if via_manager and record.method not in available:
            continue
        checked.append((app, record, via_manager))
    if not checked:
        return
    inventory.prefetch_install_state([app for app, _, _ in checked], versions=True)
    for app, record, via_manager in checked:
        entries = inventory.installed_versions(app, installed=True, run_version_check='always')
        yield from _version_findings(inventory, app, record, via_manager, entries)


def _version_label(name: str | None, value: str) -> str:
    """Return ``'3.2.3'``, or ``'20' (v20.18.1)`` when the version name differs from its value."""
    if name is None or name == value:
        return f"'{value}'"
    return f"'{name}' ({value})"


def _version_findings(inventory: AppInventory, app, record, via_manager: bool, entries: list) -> Iterable[Finding]:
    """Yield the version findings of one managed app from the versions found on the host (``entries``)."""
    name, method = app.name, record.method
    command = next((entry.version for entry in entries if entry.source == vs.VERSION_CHECK_SOURCE), None)
    if via_manager:
        own = [entry for entry in entries if entry.source == method]
        primary = next((entry for entry in own if entry.active), own[0] if own else None)
        detected = primary.version if primary is not None else None
        compared_with = method
    else:
        own, detected, compared_with = [], command, None

    # Version drift
    if record.version_value and detected and vs.versions_match(record.version_value, detected, manager=compared_with) is False:
        label = _version_label(record.version, record.version_value)
        if via_manager:
            message = f"'{method}' reports version '{detected}', but Aplet installed version {label}"
        else:
            message = f"its version command reports '{detected}', but Aplet installed version {label} with '{method}'"
        inactive = next((
            entry for entry in own
            if not entry.active and vs.versions_match(record.version_value, entry.version, manager=method)
        ), None)
        if inactive is not None:
            message += f"; '{record.version_value}' is still installed but inactive"
            # gitnest refuses to install a tag it already has: activate it instead.
            hint = f"Make it active again with 'gitnest switch {inactive.package} {inactive.version}'"
        else:
            # --force: version switching compares with the record, which still says this version.
            hint = f"Return to it with 'aplet install --force {name}@{record.version or record.version_value}'"
        yield Finding('state', WARNING, name, message, hint)

    # Pin drift
    pin = ut.Config.version_pin(name)
    if pin is not None and pin != record.version and detected:
        if via_manager:
            expected = inventory.version_value_for(app, method, pin)
        else:
            spec = app.versions.get(pin)
            expected = spec.value if spec is not None and spec.resolver is None else None  # resolvers need the network
        if expected and vs.versions_match(expected, detected, manager=compared_with) is False:
            yield Finding(
                'state', WARNING, name,
                f"VERSIONS pins it to version '{pin}', but the installed version is '{detected}'",
                # --force: the switch from the recorded version may be a downgrade or of unknown direction.
                f"Apply the pin with 'aplet install --force {name}'",
            )

    # Installed twice
    sources = list(dict.fromkeys(entry.source for entry in entries if entry.source != vs.VERSION_CHECK_SOURCE))
    if len(sources) > 1:
        found = []
        for source in sources:
            versions = [entry for entry in entries if entry.source == source]
            version = next((entry.version for entry in versions if entry.active and entry.version), None)
            found.append(f"'{source}' ({version or 'unknown version'})")
        yield Finding(
            'state', WARNING, name,
            f"installed by several package managers: {', '.join(found)}",
            f"Remove the copies you do not want with their package managers (Aplet installed it with '{method}')",
        )

    # Record without install
    if via_manager and not own and inventory.installed_via_manager(app, method) is False:
        yield Finding(
            'state', WARNING, name,
            f"recorded as installed through '{method}', but '{method}' does not find it",
            f"Install it again with 'aplet install --force {name}'",
        )

    # Shadowed command
    if via_manager and detected and command and vs.versions_match(detected, command, manager=method) is False:
        yield Finding(
            'state', WARNING, name,
            f"its command reports version '{command}', but '{method}' reports '{detected}'; "
            "another copy of the command probably comes first on PATH",
            f"Remove the other copy, or put the directory of the '{method}' copy first on PATH",
        )


# Managers


@register('managers')
def check_managers(ctx: DoctorContext) -> Iterable[Finding]:
    """Report a host without usable managers, a missing default, and managers Aplet should not use."""
    report = ctx.managers
    default = report['default']
    if default is None:
        yield Finding(
            'managers', ERROR, 'package managers', 'no supported package manager is available on this host',
            "Install a supported package manager; 'aplet info' lists the ones Aplet looks for",
        )
    configured = report['configured_default']
    if configured and default is not None and configured.lower() != default:
        yield Finding(
            'managers', WARNING, configured,
            f"DEFAULT_PACKAGE_MANAGER is '{configured}', which is not available; Aplet uses '{default}' instead",
            "Install it, or change DEFAULT_PACKAGE_MANAGER with 'aplet conf'",
        )
    for entry in report['managers']:
        name, path = entry['name'], entry['path']
        if entry['unavailable_reason']:
            yield Finding(
                'managers', WARNING, name,
                f"found at '{path}' but unusable: {entry['unavailable_reason']}",
                f"Install a supported version of '{name}'; Aplet does not use it meanwhile",
            )
        if not entry['available']:
            continue
        if entry['virtualenv']:
            yield Finding(
                'managers', WARNING, name,
                f"comes from the active virtual environment: '{path}'",
                f"Aplet installs into that environment while it is active; deactivate it to use the system '{name}'",
            )
        if entry['wsl_interop']:
            yield Finding(
                'managers', WARNING, name,
                f"is a Windows binary reached through WSL interop: '{path}'",
                f"Install '{name}' inside WSL, or remove the Windows directories from PATH",
            )


@register('managers')
def check_elevation(ctx: DoctorContext) -> Iterable[Finding]:
    """Report an ``ELEVATION_TOOL`` that names a tool that is not installed, and what Aplet uses instead.

    POSIX only (the setting has no effect on Windows); runs no elevation tool
    and asks for no password (see :func:`aplet.elevation.resolve`).
    """
    chosen, missing = elevation.resolve()
    if missing is not None:
        yield Finding(
            'managers', WARNING, missing, elevation.missing_message(missing, chosen),
            f"Install {missing}, or set ELEVATION_TOOL to auto with 'aplet conf'",
        )


# Text output


GROUP_TITLES = {
    'config': 'Config',
    'inventories': 'Inventories',
    'state': 'State',
    'managers': 'Managers',
}
SEVERITY_STYLES = {ERROR: 'bold red', WARNING: 'yellow'}


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def summary_line(report: Report) -> str:
    """Return ``N errors, M warnings``."""
    return f"{_plural(report.errors, 'error')}, {_plural(report.warnings, 'warning')}"


def render_text(report: Report, console: Console | None = None) -> None:
    """Print ``report`` grouped by check group, ending with the summary line.

    Each finding shows its severity word, subject, and problem, followed by
    its ``file:line`` locations in parentheses, with the hint on the next line. Colors only reinforce the words; they are left out when
    stdout is not a terminal or ``NO_COLOR`` is set.
    """
    color = ut.Display.supports_color()
    console = console or Console(no_color=not color, highlight=False)
    width = max(len(word) for word in SEVERITIES)

    def styled(text: str, style: str) -> str:
        return f"[{style}]{text}[/{style}]" if color else text

    for index, group in enumerate(report.groups):
        if index:
            console.print()
        console.print(styled(GROUP_TITLES.get(group, group), 'bold'), soft_wrap=True)
        findings = report.group_findings(group)
        if group in report.skipped:
            console.print(f"  skipped: {escape(report.skipped[group])}", soft_wrap=True)
        elif not findings:
            console.print(f"  {styled('ok', 'green')}{' ' * (width - 2)}  no problems found", soft_wrap=True)
        for finding in findings:
            word = styled(finding.severity, SEVERITY_STYLES[finding.severity]) + ' ' * (width - len(finding.severity))
            message = finding.message
            if finding.locations:
                message += f" ({format_locations(finding.locations)})"
            console.print(f"  {word}  {escape(finding.subject)}: {escape(message)}", soft_wrap=True)
            if finding.hint:
                console.print(f"  {' ' * width}  {styled('hint: ' + escape(finding.hint), 'dim')}", soft_wrap=True)
        if group == 'managers' and report.managers:
            console.print('  Available, in preference order:', soft_wrap=True)
            name_width = max(len(entry['name']) for entry in report.managers)
            for entry in report.managers:
                line = f"    {escape(entry['name']).ljust(name_width)}  {escape(entry['version'] or sysinfo.UNKNOWN)}"
                if entry['default']:
                    line += f"  {styled('default', 'bold')}"
                console.print(line.rstrip(), soft_wrap=True)
    console.print()
    summary = summary_line(report)
    style = 'bold red' if report.errors else ('yellow' if report.warnings else 'green')
    console.print(styled(summary, style), soft_wrap=True)


# Problems met while loading

#: Checks that report what loading the configuration, the inventories, and the
#: install state found, with their groups. They read only what is already
#: loaded (and the inventory files), and query no package manager.
LOAD_CHECKS: tuple[tuple[str, Check], ...] = (
    ('config', check_system_config_files),
    ('config', check_obsolete_keys),
    ('inventories', check_inventory_files),
    ('inventories', check_inventory_entries),
    ('inventories', check_clashes),
    ('state', check_state_file),
)


def load_problems(inventory: AppInventory | None) -> list[Finding]:
    """Return the problems found while loading, as findings, for front ends that do not print warnings.

    The TUI shows these instead of the warnings that commands print while
    loading: skipped system config files, obsolete keys, missing or invalid
    inventory files, invalid entries (with their ``file:line``), clashes
    between sources, and an unreadable state file. Unlike :func:`run`, the
    configuration and ``inventory`` must already be loaded; nothing is loaded
    again and no package manager is queried.

    Args:
        inventory: The loaded catalog, or ``None`` when it could not be loaded.

    Returns:
        The findings, errors first.
    """
    ctx = DoctorContext(
        config_warnings=list(ut.Config.load_warnings),
        obsolete_keys=ut.Config.obsolete_key_notes(),
        inventory=inventory,
        catalog=inventory,
    )
    findings: list[Finding] = []
    for group, check in LOAD_CHECKS:
        findings.extend(_run_check(group, check, ctx))
    findings.sort(key=lambda finding: finding.severity != ERROR)
    return findings
