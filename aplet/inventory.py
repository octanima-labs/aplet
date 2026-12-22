from collections.abc import Callable
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
import shlex
from typing import NamedTuple
import shutil
import subprocess
from urllib.parse import urlsplit
import yaml

from .outcomes import BOOTSTRAP, DEPENDENCY, DEPENDENT, REQUESTED, AppResult, Outcome, RunResult
from .patterns import METADATA_TOKEN_PATTERN, AppPattern, parse_patterns
from .runners import SCRIPT_ERROR, SCRIPT_INTERRUPTED, SCRIPT_OK, InstallContext, Script, Probe, Status, VersionCheck, VersionContext
from .state import InstallRecord, OverrideStore, StateStore
from .versions import LATEST, ResolutionCache, ResolutionError, VersionRequest, VersionSpec
from . import placeholders as ph
from . import session
from . import utils as ut
from . import versions as vs


logger = ut.get_logger(__name__)


LEGACY_SPECIFIER_PATTERN = re.compile(r'^(?P<name>[^=<>!~]+?)\s*(?P<operator>==|>=|<=|~=|!=|<|>)\s*(?P<version>\S*)$')
INVENTORY_HEADERS = {'### APLET INVENTORY ###', '### APPLET INVENTORY ###'}
# Managers removed from Aplet, mapped to the manager that replaces them.
REMOVED_MANAGERS = {'git': 'gitnest'}


@dataclass(frozen=True)
class BootstrapPlan:
    """Whether a package manager missing on the host can be installed first.

    Attributes:
        manager: Package manager name.
        provider: Catalog app that installs the manager, or ``None``.
        ok: ``True`` when the manager is bootstrappable: it is unavailable,
            its provider is not installed, and the provider can be installed
            on this host, directly or by bootstrapping another manager.
        reason: Why the manager is not bootstrappable (``available``,
            ``no provider``, ``provider installed``, ``not installable``,
            or ``cycle``), or ``None`` when it is.
        cycle: Manager chain that leads back to itself, when ``reason`` is
            ``cycle``.
    """

    manager: str
    provider: 'App | None' = None
    ok: bool = False
    reason: str | None = None
    cycle: tuple[str, ...] | None = None


@dataclass(frozen=True)
class MethodChoice:
    """The method an install or uninstall of an app would use now.

    Attributes:
        method: Manager or custom installer/uninstaller name, or ``None``
            when Aplet would use none.
        recorded: ``True`` when the choice comes from the app's install
            record rather than from its current definition.
        bootstrap: For an install through a manager Aplet must install
            first, that manager's plan; ``None`` otherwise.
        reason: Why no method is used, when ``method`` is ``None``.
    """

    method: str | None
    recorded: bool = False
    bootstrap: BootstrapPlan | None = None
    reason: str | None = None


def entry_fingerprint(data) -> str:
    """Return the SHA-256 of an inventory entry's loaded YAML data.

    The data is serialized as JSON with sorted keys, so only content counts:
    comments, blank lines, indentation, quoting style, and mapping key order
    are already gone once YAML is loaded. Spelling the same thing two ways,
    such as ``apt:`` and ``apt: {}``, gives different fingerprints.
    """
    text = json.dumps(data, sort_keys=True, separators=(',', ':'), default=str)
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _dedupe_preserve_order(values: list[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        ordered.append(value)
    return ordered


def _get_managers():
    from .managers import MANAGERS
    return MANAGERS


def _get_implemented():
    from .managers import IMPLEMENTED
    return IMPLEMENTED


class TargetError(ValueError):
    """An install or uninstall target is written in a form Aplet does not accept."""


@dataclass
class SwitchPlan:
    """A planned move of an installed app to another version.

    Attributes:
        app: App to switch.
        request: Requested version (from the command line or a pin).
        method: Method that installs the requested version.
        value: Version value that method receives, or ``None``.
        record: Install state recorded for the app, when any.
        direction: :data:`aplet.versions.UPGRADE`, ``DOWNGRADE``, or ``UNKNOWN``.
    """

    app: 'App'
    request: VersionRequest
    method: str
    value: str | None
    record: InstallRecord | None
    direction: str

    @property
    def recorded_label(self) -> str:
        """The installed version as recorded, or ``unknown``."""
        if self.record is None:
            return 'unknown'
        return self.record.version_value or self.record.version or 'unknown'

    @property
    def requested_label(self) -> str:
        """The requested version: its value when the method receives one, else its name."""
        return self.value or self.request.name

    def describe(self) -> str:
        """Return one line such as ``nodejs: 20.18.0 -> 22.11.0 (upgrade)`` for confirmation lists."""
        direction = 'not comparable' if self.direction == vs.UNKNOWN else self.direction
        return f"{self.app.name}: {self.recorded_label} -> {self.requested_label} ({direction})"


# Log records that state an app's result carry this attribute, so a terminal
# renderer that shows the result itself can keep them off the console.
RESULT_RECORD = 'aplet_result'


def describe_result(result: AppResult) -> str:
    """Return a log line such as ``Skipped 'tmux': already installed via 'pacman'``."""
    label = {
        Outcome.SKIPPED: 'Skipped', Outcome.FAILED: 'Failed', Outcome.NOT_RUN: 'Not run',
        Outcome.INCOMPLETE: 'Incomplete', Outcome.SUCCESS: 'Done',
    }[Outcome(result.outcome)]
    reason = f": {result.reason}" if result.reason else ''
    return f"{label} '{result.name}'{reason}"


class RunAborted(Exception):
    """The approved plan cannot start; the message is the reason.

    Raised by a confirmation callback or a ``prepare`` hook (see
    :meth:`AppInventory.install`); the run fails without changing anything.
    """


class ConfirmationUnavailable(RunAborted):
    """No one can approve the plan (no interactive terminal, ``--json``) and ``--yes`` was not given.

    Raised by a confirmation callback; the run fails without changing anything.
    """


@dataclass
class PlanEntry:
    """One app of an install or uninstall plan.

    Attributes:
        app: App to install or remove.
        role: ``requested``, ``dependency``, ``bootstrap``, or ``dependent``
            (uninstall plans: an app installed through a manager that a
            provider later in the plan installs).
        request: Version to install (install plans only).
        method: Manager or custom installer chosen for the install, or the
            recorded method of an orphan.
        switch: Confirmed move to another version, when the app is installed.
        bootstrap: The missing manager ``method`` names, installed by a
            provider earlier in the plan.
        needs: Apps of the plan that must succeed before this one runs.
        installed_checked: Planning already found the app not installed.
        orphan: Install record of an orphan to remove (uninstall plans only).
        version_value: Value the method received, once the app ran.
        dependents: For a provider in an uninstall plan, each dependent it
            needs uninstalled first, mapped to the manager it was installed through.
    """

    app: 'App'
    role: str = REQUESTED
    request: VersionRequest | None = None
    method: str | None = None
    switch: SwitchPlan | None = None
    bootstrap: BootstrapPlan | None = None
    needs: list[str] = field(default_factory=list)
    installed_checked: bool = False
    orphan: InstallRecord | None = None
    version_value: str | None = None
    dependents: dict[str, str] = field(default_factory=dict)

    @property
    def label(self) -> str:
        """``APP@VERSION`` when a version was requested or pinned, else ``APP``."""
        if self.request is not None and self.request.explicit:
            return f"{self.app.name}@{self.request.name}"
        return self.app.name

    def describe(self, *, uninstall: bool = False) -> str:
        """Return one plan line such as ``pipx [dep] via linux`` or ``nodejs@22 [upgrade 20.18.0 -> 22] via npm``."""
        text = self.label
        if self.role == DEPENDENCY:
            text += ' [dep]'
        elif self.role == BOOTSTRAP:
            text += ' [bootstrap]'
        elif self.role == DEPENDENT:
            text += ' [dependent]'
        if self.switch is not None:
            direction = 'not comparable' if self.switch.direction == vs.UNKNOWN else self.switch.direction
            text += f" [{direction} {self.switch.recorded_label} -> {self.switch.requested_label}]"
        if self.orphan is not None:
            text += ' [orphan]'
        if self.method and not uninstall:
            text += f" via {self.method}"
        return text

    def header_label(self) -> str:
        """Return the plan-header form: ``pipx[dep]``, ``pyenv[bootstrap]``, ``sd[dependent]``, ``nodejs@22[upgrade 20.18.0 -> 22]``."""
        marks = []
        if self.role == DEPENDENCY:
            marks.append('dep')
        elif self.role == BOOTSTRAP:
            marks.append('bootstrap')
        elif self.role == DEPENDENT:
            marks.append('dependent')
        if self.switch is not None:
            direction = 'not comparable' if self.switch.direction == vs.UNKNOWN else self.switch.direction
            marks.append(f"{direction} {self.switch.recorded_label} -> {self.switch.requested_label}")
        if self.orphan is not None:
            marks.append('orphan')
        return self.label + ''.join(f"[{mark}]" for mark in marks)

    def result(self, outcome: Outcome, reason: str | None = None) -> AppResult:
        """Return an :class:`AppResult` for this entry with ``outcome``."""
        commands = None
        if outcome in (Outcome.SUCCESS, Outcome.INCOMPLETE) and self.orphan is None:
            commands = self.app.effective_commands(self.method)
        return AppResult(
            name=self.app.name,
            outcome=outcome,
            reason=reason,
            role=self.role,
            method=self.method,
            version_name=self.request.name if self.request is not None else None,
            version_value=self.version_value,
            commands=commands,
        )

    def result_from_status(self, status: Status) -> AppResult:
        """Return the result for a finished entry from its :class:`aplet.runners.Status`."""
        if status.outcome is not None:
            outcome = Outcome(status.outcome)
        elif status == SCRIPT_OK:
            outcome = Outcome.SUCCESS
        else:
            outcome = Outcome.FAILED
        reason = None if outcome == Outcome.SUCCESS else (status.reason or 'failed')
        return self.result(outcome, reason)


@dataclass
class InstallPlan:
    """An ordered install or uninstall plan.

    Attributes:
        entries: Apps to process, each after the apps it needs.
        results: Targets decided while planning (skipped or failed), with
            their reasons, in the order they were met.
        warning: Lines of the provider uninstall warning, empty when the
            plan has none; a plan with a warning is confirmed with no as the
            default answer.
    """

    entries: list[PlanEntry] = field(default_factory=list)
    results: list[AppResult] = field(default_factory=list)
    warning: list[str] = field(default_factory=list)

    def entry(self, name: str) -> PlanEntry | None:
        """Return the entry for app ``name``, or ``None``."""
        return next((entry for entry in self.entries if entry.app.name == name), None)

    def result(self, name: str) -> AppResult | None:
        """Return the planning decision for ``name``, or ``None``."""
        return next((decided for decided in self.results if decided.name == name), None)

    def add(self, entry: PlanEntry) -> None:
        self.entries.append(entry)

    def decide(
        self, name: str, outcome: Outcome, reason: str, *, role: str = REQUESTED, version_name: str | None = None
    ) -> None:
        """Record that ``name`` will not run, with ``outcome`` and ``reason``."""
        if self.result(name) is None:
            self.results.append(AppResult(name, outcome, reason, role=role, version_name=version_name))

    def mark_not_run(self, result: RunResult, reason: str) -> None:
        """Add every entry to ``result`` as ``not run`` with ``reason``, reporting each to the run."""
        for entry in self.entries:
            app_result = entry.result(Outcome.NOT_RUN, reason)
            result.apps.append(app_result)
            session.emit(session.AppFinished(result=app_result))

    def ready_event(self, *, uninstall: bool = False) -> 'session.PlanReady':
        """Return the :class:`aplet.session.PlanReady` event that announces this plan."""
        return session.PlanReady(
            lines=tuple(self.describe_lines(uninstall=uninstall) + self.warning),
            targets=tuple(entry.header_label() for entry in self.entries),
            names=tuple(entry.app.name for entry in self.entries),
            warning=tuple(self.warning),
        )

    def describe_lines(self, *, uninstall: bool = False) -> list[str]:
        """Return one line per skipped or failed target, then one per planned app."""
        lines = [f"{decided.name}: {decided.outcome} ({decided.reason})" for decided in self.results]
        lines += [entry.describe(uninstall=uninstall) for entry in self.entries]
        return lines


def parse_target(target: str, *, allow_version: bool = True) -> tuple[str, VersionRequest | None]:
    """Split ``APP@VERSION`` into the app name and the requested version.

    Args:
        target: Target as typed by the user.
        allow_version: ``False`` for uninstall, which takes app names only.

    Returns:
        ``(name, request)``; ``request`` is ``None`` when no version is given.

    Raises:
        TargetError: The version after ``@`` is empty or invalid, a version is
            given where none is allowed, or the target uses a pip-style
            specifier such as ``==`` (the message suggests ``APP@VERSION``).
    """
    legacy = LEGACY_SPECIFIER_PATTERN.fullmatch(target)
    if legacy is not None and '@' not in target:
        name, version = legacy.group('name').strip(), legacy.group('version')
        suggestion = f"'{name}@{version}'" if version and allow_version else f"'{name}'"
        raise TargetError(
            f"[-] Version specifiers such as '{legacy.group('operator')}' are not supported in '{target}'; "
            f"use {suggestion}"
        )
    if '@' not in target:
        return target, None
    name, _, version = target.rpartition('@')
    if not allow_version:
        raise TargetError(
            f"[-] '{target}': uninstall takes app names without a version; "
            f"it removes the installed app whatever its version (use '{name}')"
        )
    if not name:
        raise TargetError(f"[-] '{target}' has no app name")
    if not version:
        raise TargetError(f"[-] '{target}' has no version after '@'")
    if not vs.is_version_name(version):
        raise TargetError(f"[-] '{target}' has an invalid version '{version}'")
    return name, VersionRequest(version, origin='cli')


def _format_exception_output(exc: Exception) -> str:
    details: list[str] = []
    for label, attr in (('stderr', 'stderr'), ('stdout', 'output')):
        value = getattr(exc, attr, None)
        if not value:
            continue
        if isinstance(value, bytes):
            text = value.decode(errors='replace')
        else:
            text = str(value)
        text = text.strip()
        if text:
            details.append(f"{label}:\n{text}")
    return '\n'.join(details)


def _manager_failure_message(operation: str, app_name: str, manager_name: str, exc: Exception) -> str:
    message = f"Package-manager {operation} failed for '{app_name}' via '{manager_name}': {exc}"
    details = _format_exception_output(exc)
    if details:
        message = f"{message}\n{details}"
    return message


class App:
    """A single application entry from an Aplet inventory.

    Args:
        name: Inventory name used to reference the application.
        candidate: Default package or executable candidate. Defaults to
            ``name`` when omitted.
        preference: Per-app method preference order prepended to the global
            preference order.
        category: Hierarchical category path for browsing inventory entries.
        tags: Flat labels for filtering and discovery.
        installed: Recorded install state, populated from the state store
            (see :mod:`aplet.state`) rather than from the inventory. ``None``
            means no state is recorded.
        dependencies: Other inventory app names that should be installed first.
        provides: Package managers this app installs, besides the manager
            named like the app. A missing manager whose provider is
            installable can be bootstrapped (see
            :meth:`AppInventory.manager_provider`).
        commands: Executables the app puts on the ``PATH`` (``commands`` in
            the inventory), or ``None`` when the entry declares none; see
            :meth:`effective_commands`.
        description: What the app is, in one or a few lines, or ``None``
            when the entry declares none.
        homepage: The app's web page or source repository as an absolute
            ``http(s)`` URL, or ``None`` when the entry declares none.
        version_check: The read-only command that reports the installed
            version (``version_check`` in the inventory), or ``None``; it
            runs only when no package manager reports a version (see
            :meth:`AppInventory.installed_versions`).

    Install hooks have distinct scopes: a custom installer is an install
    method of its own, :attr:`manager_post_install` holds steps that run only
    after a given manager installs the app, and :attr:`post_install` holds
    configuration that runs after any successful install method.

    Attributes:
        source: Name of the inventory layer that defines this entry, set when
            the entry is loaded from an inventory file.
        hidden_sources: Lower-priority layers whose entries with the same name
            this entry hides, lowest priority first.
        fingerprint: SHA-256 of the entry's content as loaded from its
            inventory file (see :func:`entry_fingerprint`), or ``None`` when
            the app was not loaded from a file. Comments, blank lines,
            indentation, quoting style, and key order do not affect it.
        location: Where the entry starts, as ``file:line`` (1-based line,
            home directory shown as ``~``), or ``None`` when the app was not
            loaded from a file.
        versions: Declared versions by name (see :mod:`aplet.versions`).
        default_version: Version installed when none is requested;
            ``latest`` unless the entry sets ``default_version``.
        manager_versions: Per-manager values for version names, from
            ``managers.<manager>.versions``.
    """

    def __init__(
        self,
        name: str,
        candidate: str | None = None,
        preference: list[str] | None = None,
        category: list[str] | None = None,
        tags: list[str] | None = None,
        installed: bool | None = None,
        dependencies: list[str] | None = None,
        provides: list[str] | None = None,
        commands: list[str] | None = None,
        description: str | None = None,
        homepage: str | None = None,
    ):
        if installed is not None and not isinstance(installed, bool):
            raise TypeError("[-] App 'installed' must be true, false, or null")
        if dependencies is not None and (not isinstance(dependencies, list) or not all(isinstance(item, str) for item in dependencies)):
            raise TypeError("[-] App 'dependencies' must be a list of strings")
        normalized_dependencies = _dedupe_preserve_order(list(dependencies or []))
        if name in normalized_dependencies:
            raise ValueError(f"[-] App '{name}' cannot depend on itself")
        self.name: str = name
        self.candidate: str = candidate if candidate else name
        self.preference: list[str] = list(preference or [])
        self.category: list[str] = list(category or [])
        self.tags: list[str] = list(tags or [])
        self.installed: bool | None = installed
        self.dependencies: list[str] = normalized_dependencies
        self.provides: list[str] = _dedupe_preserve_order(list(provides or []))
        self.commands: list[str] | None = _dedupe_preserve_order(list(commands)) if commands else None
        self.description: str | None = description
        self.homepage: str | None = homepage
        self.source: str | None = None
        self.hidden_sources: list[str] = []
        self.fingerprint: str | None = None
        self.location: str | None = None
        self.versions: dict[str, VersionSpec] = {}
        self.default_version: str = LATEST
        self.manager_versions: dict[str, dict[str, str]] = {}
        self.version_check: VersionCheck | None = None
        self._inventory = None
        self._managers: dict[str, dict[str, str]] = dict()
        self._installers: dict[str, Script] = dict()
        self._uninstallers: dict[str, Script] = dict()
        self._post_install: dict[str, Script] = dict()
        self._manager_post_install: dict[str, dict[str, Script]] = dict()
        self._probes: dict[str, Probe | None] = dict()

    def __str__(self) -> str:
        return self.name

    def effective_commands(self, method: str | None = None) -> list[str]:
        """Return the commands the app provides once installed through ``method``.

        The declared :attr:`commands` come first; otherwise, for a gitnest
        install, the names of the entry's gitnest ``links`` (``NAME`` of
        ``NAME:PATH``); otherwise the app name.
        """
        if self.commands:
            return list(self.commands)
        if method == 'gitnest':
            links = (self._managers.get('gitnest') or {}).get('links') or []
            names = [str(link).split(':', 1)[0] for link in links if str(link).split(':', 1)[0]]
            if names:
                return _dedupe_preserve_order(names)
        return [self.name]

    def versions_label(self) -> str:
        """Return the declared version names with the default and the pin marked.

        For example ``lts (default), 22, 20 (pinned)``. The default comes
        first when it is not declared (``latest``); a pinned version that is
        not declared comes last. The pin is read from the ``VERSIONS`` setting.
        """
        pin = ut.Config.version_pin(self.name)
        names = list(self.versions)
        if self.default_version not in names:
            names.insert(0, self.default_version)
        if pin is not None and pin not in names:
            names.append(pin)

        def label(name: str) -> str:
            marks = [mark for mark, applies in (('default', name == self.default_version), ('pinned', name == pin)) if applies]
            return f"{name} ({', '.join(marks)})" if marks else name

        return ', '.join(label(name) for name in names)

    def declared_version_names(self) -> list[str]:
        """Return ``latest`` followed by every other declared version name."""
        return [LATEST, *(name for name in self.versions if name != LATEST)]

    def _set_inventory(self, inventory) -> None:
        self._inventory = inventory

    def _validate_dependency_name(self, app_name: str) -> None:
        if not isinstance(app_name, str):
            raise TypeError("[-] Dependency name must be a string")
        if app_name == self.name:
            raise ValueError(f"[-] App '{self.name}' cannot depend on itself")
        if self._inventory is None:
            raise RuntimeError(f"[-] Cannot validate dependency '{app_name}' without an inventory")
        if self._inventory.get_app(app_name) is None:
            raise ValueError(f"[-] App '{self.name}' dependency '{app_name}' is not declared")

    def add_dependency(self, app_name: str) -> None:
        self._validate_dependency_name(app_name)
        if app_name not in self.dependencies:
            self.dependencies.append(app_name)

    def rm_dependency(self, app_name: str) -> None:
        try:
            self.dependencies.remove(app_name)
        except ValueError:
            pass
    
    @property
    def managers(self) -> dict[str, dict[str, str]]:
        return self._managers

    @property
    def installers(self) -> dict[str, Script]:
        return self._installers

    @property
    def uninstallers(self) -> dict[str, Script]:
        return self._uninstallers

    @property
    def post_install(self) -> dict[str, Script]:
        """App-level post-install scripts by platform key; they run after any install method."""
        return self._post_install

    @property
    def manager_post_install(self) -> dict[str, dict[str, Script]]:
        """Manager post-install scripts: manager name to platform key to script.

        They run only after that manager installs the app, before the
        app-level :attr:`post_install`.
        """
        return self._manager_post_install

    @property
    def probes(self) -> dict[str, Probe | None]:
        return self._probes
    
    def add_manager(self, name: str, force: bool = False, **manager_data):
        """
        :param name: name of the manager. Must be one of: apt, pacman, yay, yum, dnf, zypper, apk, brew, choco, scoop, winget, flatpak, snap, npm, pip, pipx, cargo, gitnest
        :param manager_data: manager-specific configuration
        :param force: overwrite existing manager configuration
        """
        if name in self.managers and not force:
            logger.error(f"Manager '{name}' already defined")
            return
        self._managers[name] = {key: value for key, value in manager_data.items() if value is not None}
    
    def remove_manager(self, name: str) -> None:
        try:
            del self._managers[name]
        except KeyError:
            pass

    def add_installer(self, installer: Script, force: bool = False) -> None:
        if installer.name in self.installers and not force:
            logger.error(f"Installer '{installer.name}' already defined")
            return
        self._installers[installer.name] = installer

    def remove_installer(self, name: str) -> None:
        try:
            del self._installers[name]
        except KeyError:
            pass

    def add_uninstaller(self, uninstaller: Script, force: bool = False) -> None:
        if uninstaller.name in self.uninstallers and not force:
            logger.error(f"Uninstaller '{uninstaller.name}' already defined")
            return
        self._uninstallers[uninstaller.name] = uninstaller

    def remove_uninstaller(self, name: str) -> None:
        try:
            del self._uninstallers[name]
        except KeyError:
            pass

    def add_post_install(self, installer: Script, force: bool = False) -> None:
        if installer.name in self.post_install and not force:
            logger.error(f"Post-install '{installer.name}' already defined")
            return
        self._post_install[installer.name] = installer

    def remove_post_install(self, name: str) -> None:
        try:
            del self._post_install[name]
        except KeyError:
            pass

    def add_manager_post_install(self, manager: str, script: Script, force: bool = False) -> None:
        """Store ``script`` as the post-install that runs after ``manager`` installs the app.

        Args:
            manager: Manager the script belongs to.
            script: Post-install script; its name is the platform key.
            force: Replace an existing script with the same manager and name.
        """
        scripts = self._manager_post_install.setdefault(manager, {})
        if script.name in scripts and not force:
            logger.error(f"Post-install '{manager}/{script.name}' already defined")
            return
        scripts[script.name] = script

    def remove_manager_post_install(self, manager: str, name: str) -> None:
        """Remove the ``name`` post-install of ``manager``, if defined."""
        scripts = self._manager_post_install.get(manager)
        if scripts is None:
            return
        scripts.pop(name, None)
        if not scripts:
            del self._manager_post_install[manager]

    def add_probe(self, name: str, probe: Probe | None = None, force: bool = False) -> None:
        if name in self.probes and not force:
            logger.error(f"Probe '{name}' already defined")
            return
        self._probes[name] = probe

    def remove_probe(self, name: str) -> None:
        try:
            del self._probes[name]
        except KeyError:
            pass


@dataclass
class InventoryLayer:
    """One inventory file contributing apps to the combined catalog.

    Attributes:
        name: Layer name: a registered source name, or ``user`` for the user
            inventory.
        path: Location of the inventory file.
        read_only: Whether Aplet refuses to edit this file.
        status: ``ok`` when loaded, ``missing`` when the file does not exist,
            or ``invalid`` when it cannot be read as an Aplet inventory.
        apps: Valid app entries of this layer that its filters keep, by name.
        error: Reason the layer could not be loaded.
        include: App patterns (see :mod:`aplet.patterns`) the layer is
            limited to, or ``None`` to keep every app.
        exclude: App patterns the layer leaves out, even when ``include``
            matches them.
        excluded: Valid app entries the filters leave out, by name. They are
            not part of the catalog but stay available to uninstall apps
            installed from them.
        unmatched: Filter patterns that match no entry of the loaded layer.
            Name patterns count every entry, invalid ones included; ``tag:``
            and ``category:`` patterns count valid entries only.
        entries: Names of every app entry in the file, invalid ones
            included, in file order.
    """

    name: str
    path: Path
    read_only: bool = False
    status: str = 'ok'
    apps: dict[str, 'App'] = field(default_factory=dict)
    error: str | None = None
    include: tuple[str, ...] | None = None
    exclude: tuple[str, ...] = ()
    excluded: dict[str, 'App'] = field(default_factory=dict)
    unmatched: list[str] = field(default_factory=list)
    entries: list[str] = field(default_factory=list)
    _compiled: tuple | None = field(default=None, init=False, repr=False, compare=False)

    @property
    def loaded(self) -> bool:
        return self.status == 'ok'

    def _patterns(self) -> tuple[tuple[AppPattern, ...] | None, tuple[AppPattern, ...]]:
        if self._compiled is None:
            include = None if self.include is None else parse_patterns(self.include)
            self._compiled = (include, parse_patterns(self.exclude))
        return self._compiled

    def selects(self, name: str, app: 'App | None' = None) -> bool:
        """Return whether the filters keep the app called ``name``.

        Args:
            name: App name.
            app: The parsed entry, or ``None`` when it is invalid; ``tag:``
                and ``category:`` patterns only match parsed entries.
        """
        include, exclude = self._patterns()
        tags = app.tags if app is not None else None
        category = app.category if app is not None else None
        if include is not None and not any(pattern.matches(name, tags, category) for pattern in include):
            return False
        return not any(pattern.matches(name, tags, category) for pattern in exclude)

    def unmatched_patterns(self, names, apps) -> list[str]:
        """Return the filter patterns that match none of ``names`` (name patterns) or ``apps`` (other patterns)."""
        include, exclude = self._patterns()
        unmatched: dict[str, None] = {}
        for pattern in (*(include or ()), *exclude):
            if pattern.text in unmatched:
                continue
            if pattern.kind == 'name':
                found = any(pattern.matches(name) for name in names)
            else:
                found = any(pattern.matches_app(app) for app in apps)
            if not found:
                unmatched[pattern.text] = None
        return list(unmatched)


@dataclass(frozen=True)
class LoadIssue:
    """A problem found while loading the inventory layers, also logged as a warning.

    Attributes:
        kind: ``layer-missing`` (a source file does not exist),
            ``layer-invalid`` (the file is not a usable Aplet inventory),
            ``entry-invalid`` (an app entry the layer keeps is invalid,
            repeats a key, or is defined more than once in its file), or
            ``clash`` (several sources define the app).
        layer: Name of the layer at fault; for ``clash``, the source whose
            definition is used.
        app: App name for ``entry-invalid`` and ``clash``.
        message: The text logged for the problem.
        extra: Kind-specific details: ``path`` and ``reason`` for layer
            issues; ``reason`` and ``locations`` for invalid entries;
            ``hidden`` (the hidden sources, lowest priority first) for
            clashes. ``locations`` lists where the entry is defined as
            ``file:line`` (1-based, home directory shown as ``~``): one
            item, or one per definition when the file defines the app more
            than once.
    """

    kind: str
    layer: str
    app: str | None = None
    message: str = ''
    extra: dict = field(default_factory=dict, compare=False)


UNCHANGED = 'unchanged'
CHANGED = 'changed'


@dataclass(frozen=True)
class HiddenDefinition:
    """A definition from a registered source that a user override hides.

    Attributes:
        layer: Name of the source.
        status: ``changed`` when its fingerprint differs from the remembered
            one, ``unchanged`` otherwise.
        app: The hidden definition.
    """

    layer: str
    status: str
    app: 'App'


@dataclass(frozen=True)
class OverrideReview:
    """An app of the user inventory that hides definitions from registered sources.

    Attributes:
        name: App name.
        hidden: The hidden definitions, lowest priority first.
    """

    name: str
    hidden: tuple[HiddenDefinition, ...]

    @property
    def changed(self) -> bool:
        """Whether at least one hidden definition changed upstream."""
        return any(definition.status == CHANGED for definition in self.hidden)


class DependencyIssue(NamedTuple):
    """A dependency of a catalog app that the catalog does not define.

    Attributes:
        app: The catalog app declaring the dependency.
        dependency: The dependency name.
        excluded_by: Layers that define the dependency but exclude it,
            lowest priority first; empty when no layer defines it.
    """

    app: 'App'
    dependency: str
    excluded_by: list[str]


class AppInventory:
    """Load, query, render, install, and uninstall inventory entries.

    ``AppInventory`` is the main library object behind the CLI. It combines
    inventory layers into one catalog of :class:`App` instances, validates
    inventory data, resolves available install methods for the current host,
    and dispatches install or uninstall operations through backend adapters.

    Layers are the registered sources from the config, lowest priority first,
    followed by the user inventory. When several layers define an app with
    the same name, the whole entry from the highest-priority layer is used.

    Install state is read from and written to a :class:`~aplet.state.StateStore`;
    runtime operations never modify inventory files. Apps recorded as
    installed that no layer defines are exposed as :attr:`orphans`.

    Problems found by the last load (missing or invalid layers, invalid
    entries, clashes between sources) are logged and kept in
    :attr:`load_issues` as :class:`LoadIssue` values.

    Loading the configured layers also tracks user overrides: apps of the
    user inventory that hide definitions from registered sources. The
    fingerprint of each hidden definition is remembered in an
    :class:`~aplet.state.OverrideStore` the first time it is seen, and
    :meth:`override_reviews` tells which ones changed since.

    Args:
        state: State store for recorded install state. Defaults to the
            platform's user state file.
        overrides: Store of the remembered fingerprints of hidden
            definitions. Defaults to ``overrides.yml`` next to the state
            file; a read-only store makes loading record nothing.
    """

    def __init__(self, state: StateStore | None = None, overrides: OverrideStore | None = None) -> None:
        self._apps: list[App] = list()
        self._layers: list[InventoryLayer] = list()
        self._orphans: list[InstallRecord] = list()
        self.load_issues: list[LoadIssue] = list()
        self._state = state if state is not None else StateStore()
        self._overrides = overrides if overrides is not None else OverrideStore(self._state)
        self._override_reviews: list[OverrideReview] = []
        self._override_fingerprints: dict[str, dict[str, str]] = {}
        self._hidden: dict[str, str] = {}
        self._hidden_unmatched: list[str] = []
        self._load_args: tuple[str | Path | None, bool] = (None, False)
        self._providers: dict[str, App | None] | None = None
        self._bootstrap_cache: dict[str, BootstrapPlan] = {}
        self._provider_clashes_warned: set[str] = set()
        self._resolutions = ResolutionCache()

    @property
    def state(self) -> StateStore:
        return self._state

    @property
    def apps(self) -> list[App]:
        """Resolved catalog apps, in layer order."""
        return self._apps

    @property
    def layers(self) -> list[InventoryLayer]:
        """Loaded layers, lowest priority first."""
        return self._layers

    @property
    def orphans(self) -> list[InstallRecord]:
        """Apps recorded as installed that no layer defines, sorted by name."""
        return self._orphans

    def get_orphan(self, name: str) -> InstallRecord | None:
        """Return the orphan record called ``name``, if any."""
        for record in self._orphans:
            if record.name == name:
                return record
        return None

    def layer_for_path(self, path: str | Path) -> InventoryLayer | None:
        """Return the loaded layer whose file is ``path``, comparing resolved paths."""
        resolved = ut.Files.expand_path(path).resolve()
        for layer in self._layers:
            if layer.path.resolve() == resolved:
                return layer
        return None

    def preview_layer(
        self,
        name: str,
        path: str | Path,
        *,
        include: tuple[str, ...] | None = None,
        exclude: tuple[str, ...] = (),
    ) -> tuple[InventoryLayer, list[LoadIssue]]:
        """Load one inventory file as a detached layer, leaving the catalog unchanged.

        Used to show a source before it is registered or enabled (the TUI's
        Settings). Problems are returned instead of logged as warnings.

        Args:
            name: Layer name.
            path: Inventory file; a missing file gives an empty layer with
                the status ``missing``.
            include: Patterns the layer is limited to, or ``None``.
            exclude: Patterns the layer leaves out.

        Returns:
            The loaded layer and the problems found while loading it.
        """
        layer_path = ut.Files.expand_path(path)
        layer = InventoryLayer(
            name=name,
            path=layer_path,
            read_only=ut.Config.is_read_only_inventory(layer_path),
            include=include,
            exclude=tuple(exclude),
        )
        issues: list[LoadIssue] = []
        self._load_layer(layer, strict=False, warn=issues.append)
        return layer, issues

    @staticmethod
    def configured_layers() -> list[InventoryLayer]:
        """Return the unloaded layers from the config: enabled sources with their filters, then ``user``.

        The ``user`` layer gets the ``USER_INVENTORY.exclude`` patterns.
        """
        layers = [
            InventoryLayer(
                name=source.name,
                path=source.path,
                read_only=ut.Config.is_read_only_inventory(source.path),
                include=source.include,
                exclude=source.exclude,
            )
            for source in ut.Config.sources()
            if source.enabled
        ]
        layers.append(InventoryLayer(
            name=ut.Config.USER_LAYER,
            path=ut.Config.user_inventory_path(),
            exclude=ut.Config.user_inventory_exclude(),
        ))
        return layers

    def excluded_definition(self, name: str, source: str | None) -> 'App | None':
        """Return the definition of ``name`` that the layer called ``source`` defines but excludes."""
        for layer in self._layers:
            if layer.name == source:
                return layer.excluded.get(name)
        return None

    def excluded_by(self, name: str) -> list[str]:
        """Return the names of the layers that define ``name`` but exclude it, lowest priority first."""
        return [layer.name for layer in self._layers if name in layer.excluded]

    def dependency_issues(self, known: set[str] | None = None) -> list[DependencyIssue]:
        """Return every dependency of a catalog app that the catalog does not define.

        Args:
            known: Further app names that count as defined, such as the apps
                of another inventory.

        Returns:
            One :class:`DependencyIssue` per app and missing dependency, in
            catalog and declaration order. ``excluded_by`` names the layers
            that define the dependency but exclude it (see :meth:`excluded_by`).
        """
        defined = {app.name for app in self._apps} | (known or set())
        return [
            DependencyIssue(app, dependency, self.excluded_by(dependency))
            for app in self._apps
            for dependency in app.dependencies
            if dependency not in defined
        ]

    def defined_names(self) -> set[str]:
        """Return the names every loaded layer defines, entries their filters exclude included."""
        return {name for layer in self._layers for name in (*layer.apps, *layer.excluded)}

    def undefined_dependencies(self, dependencies, also_defined=()) -> list[str]:
        """Return the dependencies that no loaded layer defines, in order.

        This is the check ``aplet doctor --inventory`` reports as an error,
        for one entry being edited: a dependency counts as defined when a
        configured layer defines it (even if its filters exclude it) or when
        it is in ``also_defined``, such as the other apps of the file being
        edited.
        """
        defined = self.defined_names() | set(also_defined)
        return [name for name in dict.fromkeys(dependencies or ()) if name not in defined]

    #: Entry fields that :meth:`check_field` validates on their own; the
    #: others depend on further fields and are checked with the whole entry.
    STANDALONE_FIELDS = (
        'description', 'homepage', 'candidate', 'category', 'tags', 'dependencies', 'provides', 'commands', 'versions',
        'version_check',
    )

    def check_field(self, name: str, key: str, value) -> str | None:
        """Validate one field of the entry ``name`` as loading the inventory would, for editors.

        Args:
            name: App name (used in messages, and for self-dependencies).
            key: One of :attr:`STANDALONE_FIELDS`; other keys are not checked
                here and return ``None``.
            value: The field's value, as loaded from YAML.

        Returns:
            ``None`` when the value is acceptable, otherwise the reason.
        """
        if key not in self.STANDALONE_FIELDS or value is None:
            return None
        try:
            self.parse_app_item(name, {key: value})
        except (TypeError, ValueError) as exc:
            return ut.error_text(exc)
        return None

    def custom_installer_guard(self, name: str, layer: str) -> str | None:
        """Return the custom installer that only the entry of ``layer`` can uninstall ``name`` with, or ``None``.

        That is the case when ``name`` is recorded as installed from ``layer``
        through a custom installer: its uninstaller lives in that entry, so
        removing or renaming the entry strands the install. Package-manager
        installs are removed with the recorded package and return ``None``.
        """
        record = self._state.record(name)
        if record is None or not record.installed or record.source != layer:
            return None
        if record.via_manager or record.method is None or record.method in _get_managers():
            return None
        return record.method

    def recorded_definition(self, app: App) -> App:
        """Return the definition to uninstall ``app`` with.

        When ``app`` is recorded as installed from another layer, and that
        layer still defines the app but excludes it, that excluded definition
        is returned; otherwise ``app`` itself.
        """
        record = self._state.record(app.name)
        if record is None or not record.installed or record.source is None or record.source == app.source:
            return app
        return self.excluded_definition(app.name, record.source) or app

    def load(self, path: str | Path | None = None, *, strict: bool = False, quiet: bool = False):
        """Load the catalog and the recorded install state.

        Args:
            path: Inventory file to load as the only layer. When omitted, the
                configured layers are loaded: the registered sources followed
                by the user inventory.
            strict: Raise on the first invalid layer, invalid entry, or
                undeclared dependency instead of warning and skipping it.
            quiet: Log the problems found at debug level instead of as
                warnings; they are still kept in :attr:`load_issues`.

        Returns:
            This inventory, for chaining.
        """
        return self._load(path, strict=strict, quiet=quiet)

    def reload(self):
        """Load again with the arguments of the last :meth:`load` call.

        Warnings already reported by that call are logged at debug level.
        """
        path, strict = self._load_args
        return self._load(path, strict=strict, quiet=True)

    def _load(self, path: str | Path | None, *, strict: bool, quiet: bool):
        logger.debug("Loading inventory...")
        log = logger.debug if quiet else logger.warning
        issues: list[LoadIssue] = []

        def warn(issue: LoadIssue) -> None:
            issues.append(issue)
            log(issue.message)

        self.load_issues = issues
        self._load_args = (path, strict)
        if path is None:
            layers = self.configured_layers()
        else:
            layer_path = ut.Files.expand_path(path)
            name = (
                ut.Config.USER_LAYER
                if layer_path.resolve() == ut.Config.user_inventory_path().resolve()
                else layer_path.stem
            )
            layers = [InventoryLayer(name=name, path=layer_path, read_only=ut.Config.is_read_only_inventory(layer_path))]
        for layer in layers:
            self._load_layer(layer, strict=strict, warn=warn)
        self._layers = layers
        self._apps = self._resolve_layers(layers, warn=warn)
        self._providers = None
        self._bootstrap_cache = {}
        for app in self._apps:
            app._set_inventory(self)
        for layer in layers:
            for app in layer.excluded.values():
                app._set_inventory(self)
        logger.debug(f"{len(self._apps)} app(s) loaded")
        if strict:
            self._validate_dependencies()
        self._apply_recorded_state()
        if path is None:
            self._track_overrides()
        else:
            self._override_reviews, self._override_fingerprints = [], {}
        self._compute_hidden()
        return self

    def _compute_hidden(self) -> None:
        """Match ``HIDDEN_APPS`` against the resolved apps; the catalog itself is unchanged."""
        patterns = parse_patterns(ut.Config.hidden_apps())
        hidden: dict[str, str] = {}
        matched: set[str] = set()
        for app in self._apps:
            for pattern in patterns:
                if pattern.matches_app(app):
                    hidden.setdefault(app.name, pattern.text)
                    matched.add(pattern.text)
        self._hidden = hidden
        self._hidden_unmatched = list(dict.fromkeys(p.text for p in patterns if p.text not in matched))

    def refresh_hidden(self) -> None:
        """Match ``HIDDEN_APPS`` again, after the setting changed while the inventory stays loaded (the TUI)."""
        self._compute_hidden()

    def hidden_by(self, name: str) -> str | None:
        """Return the first ``HIDDEN_APPS`` pattern that hides the catalog app ``name``, or ``None``.

        Hiding only affects what listings and searches show: hidden apps stay
        in :attr:`apps` and install, satisfy dependencies, and provide
        package managers like any other app.
        """
        return self._hidden.get(name)

    @property
    def hidden_unmatched(self) -> list[str]:
        """``HIDDEN_APPS`` patterns that match no app of the catalog, in order."""
        return list(self._hidden_unmatched)

    # User overrides

    def _hidden_definitions(self) -> dict[str, list[App]]:
        """Return the definitions each user override hides, by app name, lowest priority first."""
        layers = {layer.name: layer for layer in self._layers}
        overrides: dict[str, list[App]] = {}
        for app in self._apps:
            if app.source != ut.Config.USER_LAYER or not app.hidden_sources:
                continue
            hidden = [layers[source].apps[app.name] for source in app.hidden_sources]
            for definition in hidden:
                definition._set_inventory(self)
            overrides[app.name] = hidden
        return overrides

    def _track_overrides(self) -> None:
        """Remember fingerprints of newly hidden definitions, forget stale ones, and compute the reviews.

        The store is written only when its content changes. A write error
        is logged at debug level and ignored: detection then starts over on
        the next load.
        """
        hidden = self._hidden_definitions()
        stored = self._overrides.load()
        current = {name: {app.source: app.fingerprint for app in apps} for name, apps in hidden.items()}
        remembered = {
            name: {layer: stored.get(name, {}).get(layer, fingerprint) for layer, fingerprint in layers.items()}
            for name, layers in current.items()
        }
        if remembered != stored:
            try:
                self._overrides.save(remembered)
            except OSError as exc:
                logger.debug(f"Unable to save override fingerprints to '{self._overrides.path}': {exc}")
        self._override_fingerprints = remembered
        self._override_reviews = [
            OverrideReview(name, tuple(
                HiddenDefinition(
                    app.source,
                    UNCHANGED if remembered[name][app.source] == app.fingerprint else CHANGED,
                    app,
                )
                for app in hidden[name]
            ))
            for name in sorted(hidden)
        ]

    def override_reviews(self) -> list[OverrideReview]:
        """Return the user overrides, sorted by name, with the status of every definition they hide.

        Computed once per load of the configured layers; empty after
        :meth:`load` with a path.
        """
        return self._override_reviews

    def mark_overrides_reviewed(self, names: list[str] | None = None) -> tuple[list[str], list[str]]:
        """Remember the current fingerprints of the definitions hidden by user overrides.

        Args:
            names: User overrides to mark. ``None`` marks every override with
                upstream changes.

        Returns:
            ``(marked, unknown)``: the overrides marked, and the given names
            that are not user overrides.

        Raises:
            OSError: The fingerprint file cannot be written.
        """
        reviews = {review.name: review for review in self._override_reviews}
        if names is None:
            marked, unknown = [name for name, review in reviews.items() if review.changed], []
        else:
            requested = list(dict.fromkeys(names))
            marked = [name for name in requested if name in reviews]
            unknown = [name for name in requested if name not in reviews]
        if marked:
            fingerprints = {name: dict(layers) for name, layers in self._override_fingerprints.items()}
            for name in marked:
                fingerprints[name] = {definition.layer: definition.app.fingerprint for definition in reviews[name].hidden}
            self._overrides.save(fingerprints)
            self._track_overrides()
        return marked, unknown

    def methods_here(self, app: App) -> list[str]:
        """Return the install methods ``app`` offers on this host: available managers, then installers."""
        available = self._available_methods(app)
        return [*available['managers'], *available['installers']]

    def user_only_installer(self, review: OverrideReview) -> str | None:
        """Return the custom installer the override is installed with when no hidden definition provides it.

        Only apps recorded as installed from the user inventory through a
        custom installer (not a package manager) qualify.
        """
        record = self._state.record(review.name)
        if record is None or not record.installed or record.via_manager or record.method is None:
            return None
        app = self.get_app(review.name)
        if record.source != ut.Config.USER_LAYER or app is None or record.method not in app.installers:
            return None
        if any(record.method in definition.app.installers for definition in review.hidden):
            return None
        return record.method

    def _load_layer(self, layer: InventoryLayer, *, strict: bool, warn) -> None:
        if not layer.path.exists():
            layer.status = 'missing'
            if strict:
                raise FileNotFoundError(f"[-] Inventory file not found: '{layer.path}'")
            if layer.name != ut.Config.USER_LAYER:
                warn(LoadIssue(
                    'layer-missing', layer.name,
                    message=f"Skipping inventory source '{layer.name}': file not found at '{layer.path}'",
                    extra={'path': layer.path, 'reason': 'file not found'},
                ))
            return
        document = None
        try:
            document = ut.Yaml.document(layer.path.read_text(encoding='utf-8'))
            data = document.data
        except (yaml.YAMLError, OSError, UnicodeDecodeError) as exc:
            data = exc
        apps_data = data.get('apps') if isinstance(data, dict) else None
        if isinstance(data, Exception) or not (data is None or isinstance(data, dict)) or not (apps_data is None or isinstance(apps_data, dict)):
            layer.status = 'invalid'
            layer.error = str(data) if isinstance(data, Exception) else "expected an 'apps' mapping"
            if strict:
                raise ValueError(f"[-] Inventory '{layer.path}' is not a valid Aplet inventory: {layer.error}")
            warn(LoadIssue(
                'layer-invalid', layer.name,
                message=f"Skipping inventory '{layer.name}' at '{layer.path}': {layer.error}",
                extra={'path': layer.path, 'reason': layer.error},
            ))
            return
        names = [str(app_name) for app_name in (apps_data or {})]
        layer.entries = names
        display_path = ut.Config._display_path(layer.path)
        valid_apps: list[App] = []
        for app_name, app_data in (apps_data or {}).items():
            app = None
            lines = document.app_lines.get(str(app_name), [])
            locations = [f"{display_path}:{line}" for line in lines]
            detail = None
            if len(lines) > 1:
                detail = f"defined {'twice' if len(lines) == 2 else f'{len(lines)} times'} in the same file"
                if strict:
                    raise ValueError(
                        f"[-] App '{app_name}' is defined more than once in '{layer.path}', "
                        f"at lines {', '.join(map(str, lines))}"
                    )
            elif repeated := document.duplicates_under(('apps', app_name)):
                detail = '; '.join(describe_repeated_key(duplicate, 2) for duplicate in repeated)
                if strict:
                    raise ValueError(f"[-] App '{app_name}' in '{layer.path}' {detail}")
            else:
                try:
                    app = self.parse_app_item(app_name, app_data)
                except (TypeError, ValueError) as exc:
                    if strict:
                        raise
                    detail = ut.error_text(exc)
            selected = layer.selects(str(app_name), app if detail is None else None)
            if detail is not None:
                message = (
                    f"Skipping app '{app_name}' in inventory '{layer.name}' ({format_locations(locations)}): {detail}"
                    if locations else f"Skipping app '{app_name}' in inventory '{layer.name}': {detail}"
                )
                # Excluding a broken entry is a legitimate way to silence it.
                if selected:
                    warn(LoadIssue(
                        'entry-invalid', layer.name, str(app_name), message,
                        {'reason': detail, 'locations': locations},
                    ))
                else:
                    logger.debug(message)
                continue
            app.source = layer.name
            app.fingerprint = entry_fingerprint(app_data)
            app.location = locations[0] if locations else None
            valid_apps.append(app)
            (layer.apps if selected else layer.excluded)[app_name] = app
        layer.unmatched = layer.unmatched_patterns(names, valid_apps)

    @staticmethod
    def _resolve_layers(layers: list[InventoryLayer], *, warn) -> list[App]:
        resolved: dict[str, App] = {}
        for layer in layers:
            for name, app in layer.apps.items():
                previous = resolved.get(name)
                app.hidden_sources = [] if previous is None else [*previous.hidden_sources, previous.source]
                resolved[name] = app
        for app in resolved.values():
            if app.hidden_sources and app.source != ut.Config.USER_LAYER:
                hidden = ', '.join(f"'{source}'" for source in app.hidden_sources)
                warn(LoadIssue(
                    'clash', app.source, app.name,
                    f"App '{app.name}' is defined by several sources: using '{app.source}', hiding {hidden}. "
                    f"Define it in your user inventory, exclude it from a source, or remove a source to settle it.",
                    {'hidden': list(app.hidden_sources)},
                ))
        return list(resolved.values())

    def _apply_recorded_state(self) -> None:
        records = self._state.records()
        defined = set()
        for app in self._apps:
            defined.add(app.name)
            record = records.get(app.name)
            if record is not None:
                app.installed = record.installed
        self._orphans = sorted(
            (record for name, record in records.items() if record.installed and name not in defined),
            key=lambda record: record.name,
        )

    def _normalize_metadata_token(self, token: str, *, field: str, subject: str = 'Inventory entry field') -> str:
        if not isinstance(token, str):
            raise TypeError(f"[-] {subject} '{field}' must contain only strings")
        normalized = token.strip()
        if not normalized or not METADATA_TOKEN_PATTERN.fullmatch(normalized):
            raise ValueError(f"[-] {subject} '{field}' has invalid token '{token}'")
        return normalized

    def _normalize_category(self, value: list[str] | None, *, subject: str = 'Inventory entry field') -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list):
            raise TypeError(f"[-] {subject} 'category' must be a list of strings")
        return [self._normalize_metadata_token(token, field='category', subject=subject) for token in value]

    def _normalize_tags(self, value: list[str] | None, *, subject: str = 'Inventory entry field') -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list):
            raise TypeError(f"[-] {subject} 'tags' must be a list of strings")
        return _dedupe_preserve_order([
            self._normalize_metadata_token(token, field='tags', subject=subject) for token in value
        ])

    def _normalize_dependencies(self, value: list[str] | None, *, subject: str = 'Inventory entry field') -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise TypeError(f"[-] {subject} 'dependencies' must be a list of strings")
        return _dedupe_preserve_order(list(value))

    def _normalize_provides(self, name: str, value) -> list[str]:
        """Validate the ``provides`` key of entry ``name``: a list of managers Aplet supports."""
        if value is None:
            return []
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise TypeError(f"[-] Inventory entry '{name}' field 'provides' must be a list of manager names")
        unknown = [item for item in value if item not in _get_managers()]
        if unknown:
            raise ValueError(
                f"[-] Inventory entry '{name}' field 'provides' names unsupported manager(s): {', '.join(unknown)}"
            )
        return _dedupe_preserve_order(list(value))

    @staticmethod
    def _normalize_commands(name: str, value) -> list[str] | None:
        """Validate ``commands``: one executable name or a list of them.

        Raises:
            TypeError: The value is not a string or a list of strings.
            ValueError: A name is empty or contains a path separator.
        """
        if value is None:
            return None
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise TypeError(f"[-] Inventory entry '{name}' field 'commands' must be a command name or a list of them")
        for item in value:
            if not item.strip() or '/' in item or '\\' in item:
                raise ValueError(
                    f"[-] Inventory entry '{name}' field 'commands' has an invalid name {item!r}: "
                    "use the executable name without a path"
                )
        return [item.strip() for item in value]

    @staticmethod
    def _normalize_description(name: str, value) -> str | None:
        """Validate ``description``: non-blank text, stripped, with its line breaks kept.

        Raises:
            TypeError: The value is not a string.
            ValueError: The value holds only blank space.
        """
        if value is None:
            return None
        if not isinstance(value, str):
            raise TypeError(f"[-] Inventory entry '{name}' field 'description' must be text")
        text = value.strip()
        if not text:
            raise ValueError(f"[-] Inventory entry '{name}' field 'description' is blank")
        return text

    @staticmethod
    def _normalize_homepage(name: str, value) -> str | None:
        """Validate ``homepage``: an absolute ``http://`` or ``https://`` URL with a host and no spaces.

        Raises:
            TypeError: The value is not a string.
            ValueError: The value is not such a URL.
        """
        if value is None:
            return None
        if not isinstance(value, str):
            raise TypeError(f"[-] Inventory entry '{name}' field 'homepage' must be a URL")
        url = value.strip()
        parts = urlsplit(url)
        if parts.scheme not in ('http', 'https') or not parts.netloc or any(char.isspace() for char in url):
            raise ValueError(
                f"[-] Inventory entry '{name}' field 'homepage' must be an absolute http:// or https:// URL; "
                f"got {value!r}"
            )
        return url

    def _validate_app_dependencies(self, app: App) -> None:
        for dependency in app.dependencies:
            if dependency == app.name:
                raise ValueError(f"[-] Inventory entry '{app.name}' cannot depend on itself")
            if self.get_app(dependency) is None:
                raise ValueError(f"[-] Inventory entry '{app.name}' dependency '{dependency}' is not declared")

    def _validate_dependencies(self) -> None:
        for app in self._apps:
            self._validate_app_dependencies(app)

    def _parse_category_filter(self, value: str) -> list[str]:
        if not isinstance(value, str):
            raise TypeError("[-] Search category filters must be strings")
        raw_segments = [segment.strip() for segment in value.split('>')]
        if any(segment == '' for segment in raw_segments):
            raise ValueError(f"[-] Search category filter '{value}' is invalid")
        return [
            self._normalize_metadata_token(segment, field='category', subject='Search category filter')
            for segment in raw_segments
        ]

    def _category_matches(self, app: App, filter_path: list[str]) -> bool:
        return len(filter_path) <= len(app.category) and app.category[: len(filter_path)] == filter_path

    def _name_matches(self, app: App, term: str) -> bool:
        lowered = term.lower()
        return lowered in app.name.lower() or lowered in app.candidate.lower()

    def parse_app_item(self, name: str, data: dict) -> App:
        """Validate one inventory entry and return it as an :class:`App`.

        Optional descriptive fields are checked too: ``description`` must be
        non-blank text and ``homepage`` an absolute ``http(s)`` URL.

        Raises:
            TypeError: A field has the wrong shape.
            ValueError: A field has an invalid value; the message names the
                app and the field.
        """
        if not isinstance(name, str) or '@' in name:
            raise ValueError(f"[-] Inventory entry '{name}' has an invalid name: app names cannot contain '@'")
        if not isinstance(data, dict):
            raise TypeError(f"[-] Inventory entry '{name}' must be a mapping")
        versions = vs.parse_versions(name, data.get('versions'))
        default_version = data.get('default_version', LATEST)
        if default_version is None:
            default_version = LATEST
        if not isinstance(default_version, str) or (default_version != LATEST and default_version not in versions):
            declared = ', '.join([LATEST, *(version for version in versions if version != LATEST)])
            raise ValueError(
                f"[-] Inventory entry '{name}' field 'default_version' must name a declared version "
                f"({declared}); got {default_version!r}"
            )
        managers_data = data.get('managers') or {}
        installers_data = data.get('installers') or {}
        uninstallers_data = data.get('uninstallers') or {}
        post_install_data = data.get('post_install') or {}
        probes_data = data.get('probes') or {}
        preference_data = data.get('preference') or []
        category_data = self._normalize_category(data.get('category'))
        tags_data = self._normalize_tags(data.get('tags'))
        dependencies_data = self._normalize_dependencies(data.get('dependencies'))
        provides_data = self._normalize_provides(name, data.get('provides'))
        commands_data = self._normalize_commands(name, data.get('commands'))
        version_check = VersionCheck.from_data(name, data['version_check']) if data.get('version_check') is not None else None
        description = self._normalize_description(name, data.get('description'))
        homepage = self._normalize_homepage(name, data.get('homepage'))
        if name in dependencies_data:
            raise ValueError(f"[-] Inventory entry '{name}' cannot depend on itself")
        if not isinstance(managers_data, dict):
            raise TypeError(f"[-] Inventory entry '{name}' field 'managers' must be a mapping")
        if not isinstance(installers_data, dict):
            raise TypeError(f"[-] Inventory entry '{name}' field 'installers' must be a mapping")
        if not isinstance(uninstallers_data, dict):
            raise TypeError(f"[-] Inventory entry '{name}' field 'uninstallers' must be a mapping")
        if not isinstance(post_install_data, dict):
            raise TypeError(f"[-] Inventory entry '{name}' field 'post_install' must be a mapping")
        if not isinstance(probes_data, dict):
            raise TypeError(f"[-] Inventory entry '{name}' field 'probes' must be a mapping")
        if not isinstance(preference_data, list) or not all(isinstance(item, str) for item in preference_data):
            raise TypeError(f"[-] Inventory entry '{name}' field 'preference' must be a list of strings")
        declared_manager_names = list(managers_data.keys())
        declared_installer_names = list(installers_data.keys())
        declared_uninstaller_names = list(uninstallers_data.keys())
        valid_preference_tokens = set(declared_manager_names) | set(declared_installer_names) | set(declared_uninstaller_names) | {'custom_installers'}
        invalid_preference = [item for item in preference_data if item not in valid_preference_tokens]
        if invalid_preference:
            raise ValueError(f"[-] Inventory entry '{name}' has invalid preference entries: {', '.join(invalid_preference)}")
        app = App(
            name=name,
            candidate=data.get('candidate'),
            preference=list(preference_data),
            category=category_data,
            tags=tags_data,
            dependencies=dependencies_data,
            provides=provides_data,
            commands=commands_data,
            description=description,
            homepage=homepage,
        )
        app.versions = versions
        app.default_version = default_version
        app.version_check = version_check
        implemented = _get_implemented()
        for manager_name, manager_data in managers_data.items():
            replacement = REMOVED_MANAGERS.get(manager_name)
            if replacement is not None:
                raise ValueError(
                    f"[-] Inventory entry '{name}' uses the removed manager '{manager_name}'; "
                    f"use the '{replacement}' manager instead (see the package manager documentation)"
                )
            manager_data = manager_data or {}
            if not isinstance(manager_data, dict):
                raise TypeError(f"[-] Inventory entry '{name}' manager '{manager_name}' must be a mapping")
            manager_data = dict(manager_data)
            manager_versions = self._normalize_manager_versions(name, manager_name, manager_data.pop('versions', None))
            if manager_versions:
                app.manager_versions[manager_name] = manager_versions
            manager_hooks = manager_data.pop('post_install', None) or {}
            if not isinstance(manager_hooks, dict):
                raise TypeError(
                    f"[-] Inventory entry '{name}' manager '{manager_name}' field 'post_install' must be a mapping"
                )
            for hook_name, hook_data in manager_hooks.items():
                app.add_manager_post_install(
                    manager_name,
                    self._parse_post_install(name, f'{manager_name}/{hook_name}', hook_name, hook_data, implemented),
                )
            validator = getattr(_get_managers().get(manager_name), 'validate_entry', None)
            if validator is not None:
                self._with_entry_context(name, 'manager', manager_name, lambda: validator(manager_data))
            app.add_manager(manager_name, **manager_data)
        for installer_name, installer_data in installers_data.items():
            if installer_data is None or not isinstance(installer_data, list):
                raise TypeError(f"[-] Inventory entry '{name}' installer '{installer_name}' expects a list of actions")
            ut.Platform.installer_tokens(installer_name)
            app.add_installer(
                self._with_entry_context(name, 'installer', installer_name, lambda: Script.from_data(
                    installer_name,
                    installer_data,
                    allowed_manager_actions=implemented,
                ))
            )
        for uninstaller_name, uninstaller_data in uninstallers_data.items():
            if uninstaller_data is None or not isinstance(uninstaller_data, list):
                raise TypeError(f"[-] Inventory entry '{name}' uninstaller '{uninstaller_name}' expects a list of actions")
            ut.Platform.installer_tokens(uninstaller_name)
            app.add_uninstaller(
                self._with_entry_context(name, 'uninstaller', uninstaller_name, lambda: Script.from_data(
                    uninstaller_name,
                    uninstaller_data,
                    allowed_manager_actions=implemented,
                ))
            )
        for post_install_name, installer_data in post_install_data.items():
            script = self._parse_post_install(name, post_install_name, post_install_name, installer_data, implemented)
            if script.has_install_placeholder():
                raise ValueError(
                    f"[-] Inventory entry '{name}' post-install '{post_install_name}': "
                    "'{{install:destination}}' is available only in manager post-install scripts; "
                    "move this step to 'managers.<manager>.post_install'"
                )
            app.add_post_install(script)
        for probe_name, probe_data in probes_data.items():
            if probe_name in implemented:
                if probe_name not in managers_data:
                    raise ValueError(
                        f"[-] Inventory entry '{name}' probe manager '{probe_name}' requires a matching manager entry"
                    )
                if probe_data not in ({}, None):
                    raise TypeError(
                        f"[-] Inventory entry '{name}' probe manager '{probe_name}' must be empty"
                    )
                app.add_probe(probe_name)
                continue
            if probe_data is None or not isinstance(probe_data, list):
                raise TypeError(f"[-] Inventory entry '{name}' probe '{probe_name}' expects a list of actions")
            ut.Platform.installer_tokens(probe_name)
            app.add_probe(
                probe_name,
                self._with_entry_context(name, 'probe', probe_name, lambda: Probe.from_data(probe_name, probe_data)),
            )
        self._validate_app_placeholders(app)
        return app

    @staticmethod
    def _normalize_manager_versions(app_name: str, manager_name: str, value) -> dict[str, str]:
        """Validate ``managers.<manager>.versions``: version name to the value that manager receives.

        Only managers that install exact versions accept names other than ``latest``.
        """
        if value is None:
            return {}
        subject = f"[-] Inventory entry '{app_name}' manager '{manager_name}' field 'versions'"
        if not isinstance(value, dict):
            raise TypeError(f"{subject} must be a mapping from version name to value")
        for version_name, version_value in value.items():
            if not vs.is_version_name(version_name):
                raise ValueError(f"{subject} has invalid version name {version_name!r}: use a quoted string without spaces or '@'")
            if not isinstance(version_value, str) or not version_value.strip():
                raise TypeError(f"{subject} value for '{version_name}' must be a non-empty string (quote version numbers)")
        manager = _get_managers().get(manager_name)
        if manager is not None and not manager.SUPPORTS_VERSION:
            unsupported = [version_name for version_name in value if version_name != LATEST]
            if unsupported:
                raise ValueError(
                    f"{subject}: '{manager_name}' cannot install a specific version, so it accepts only 'latest' "
                    f"(found {', '.join(unsupported)})"
                )
        return dict(value)

    @staticmethod
    def _validate_app_placeholders(app: App) -> None:
        """Reject unknown ``{{app:...}}`` keys, and ``{{app:version}}`` in installers when the default version has no value."""
        scripts: list[tuple[str, str, Script | Probe]] = [
            *(('installer', script_name, script) for script_name, script in app.installers.items()),
            *(('uninstaller', script_name, script) for script_name, script in app.uninstallers.items()),
            *(('post-install', script_name, script) for script_name, script in app.post_install.items()),
            *(
                ('post-install', f'{manager_name}/{script_name}', script)
                for manager_name, scripts in app.manager_post_install.items()
                for script_name, script in scripts.items()
            ),
            *(('probe', script_name, probe) for script_name, probe in app.probes.items() if probe is not None),
        ]
        for kind, script_name, script in scripts:
            for placeholder in script.placeholders():
                if placeholder.namespace == ph.APP and placeholder.key not in ph.KEYS[ph.APP]:
                    raise ValueError(
                        f"[-] Inventory entry '{app.name}' {kind} '{script_name}' uses the unknown placeholder "
                        f"'{placeholder.raw}'; available: {', '.join(f'{{{{app:{key}}}}}' for key in ph.KEYS[ph.APP])}"
                    )
        default = app.versions.get(app.default_version)
        if default is not None and default.has_value:
            return
        for script_name, script in app.installers.items():
            if script.uses_placeholder(ph.APP, 'version'):
                raise ValueError(
                    f"[-] Inventory entry '{app.name}' installer '{script_name}' uses '{ph.APP_VERSION}', but the "
                    f"default version '{app.default_version}' has no value: declare it in 'versions' or set 'default_version'"
                )

    def _parse_post_install(
        self,
        app_name: str,
        label: str,
        platform_key: str,
        data,
        implemented: set[str],
    ) -> Script:
        """Build one post-install script keyed by ``platform_key``.

        ``label`` names the script in errors: the platform key for app-level
        scripts, ``MANAGER/KEY`` for manager post-install scripts.
        """
        if data is None or not isinstance(data, list):
            raise TypeError(f"[-] Inventory entry '{app_name}' post-install '{label}' expects a list of actions")
        self._with_entry_context(app_name, 'post-install', label, lambda: ut.Platform.installer_tokens(platform_key))
        return self._with_entry_context(app_name, 'post-install', label, lambda: Script.from_data(
            platform_key,
            data,
            allowed_manager_actions=implemented,
        ))

    @staticmethod
    def _with_entry_context(app_name: str, kind: str, script_name: str, build):
        """Run ``build`` and prefix action errors with the inventory entry and script name."""
        try:
            return build()
        except (TypeError, ValueError) as exc:
            detail = ut.error_text(exc)
            raise type(exc)(f"[-] Inventory entry '{app_name}' {kind} '{script_name}': {detail}") from exc

    def search(self, name: str) -> App | None:
        for app in self._apps:
            if app.name == name or app.candidate == name:
                return app
        return None

    def search_apps(
        self,
        names: list[str] | None = None,
        categories: list[str] | None = None,
        tags: list[str] | None = None,
        exclusive: bool = False,
    ) -> list[App]:
        normalized_names = [name.lower() for name in (names or [])]
        normalized_categories = [self._parse_category_filter(category) for category in (categories or [])]
        normalized_tags = self._normalize_tags(tags, subject='Search tag filter')
        matches: list[App] = []

        for app in self._apps:
            group_matches: list[bool] = []
            if normalized_names:
                group_matches.append(any(self._name_matches(app, name) for name in normalized_names))
            if normalized_categories:
                group_matches.append(any(self._category_matches(app, category) for category in normalized_categories))
            if normalized_tags:
                app_tags = set(app.tags)
                group_matches.append(any(tag in app_tags for tag in normalized_tags))

            if not group_matches:
                continue
            if exclusive and all(group_matches):
                matches.append(app)
            elif not exclusive and any(group_matches):
                matches.append(app)

        return matches

    def manager_provider(self, name: str) -> App | None:
        """Return the catalog app that installs package manager ``name``, if any.

        An app named like the manager is its provider. Otherwise the single
        app listing the manager in ``provides`` is. When several apps list it
        and none is named like it, the manager has no provider and a warning
        naming them is logged once per run.
        """
        if self._providers is None:
            self._providers = self._build_providers()
        return self._providers.get(name)

    def _build_providers(self) -> dict[str, App | None]:
        by_name = {app.name: app for app in self._apps}
        declared: dict[str, list[App]] = {}
        for app in self._apps:
            for manager_name in app.provides:
                declared.setdefault(manager_name, []).append(app)
        providers: dict[str, App | None] = {}
        for manager_name in _get_managers():
            if manager_name in by_name:
                providers[manager_name] = by_name[manager_name]
                continue
            candidates = declared.get(manager_name, [])
            if len(candidates) == 1:
                providers[manager_name] = candidates[0]
            elif candidates:
                providers[manager_name] = None
                if manager_name not in self._provider_clashes_warned:
                    self._provider_clashes_warned.add(manager_name)
                    names = ', '.join(f"'{app.name}'" for app in candidates)
                    logger.warning(
                        f"Manager '{manager_name}' is provided by several apps ({names}); none is used to install it. "
                        f"Keep 'provides: [{manager_name}]' in only one app, or name one app '{manager_name}'"
                    )
        return providers

    def get_app(self, name: str) -> App | None:
        for app in self._apps:
            if app.name == name:
                return app
        return None

    def add_app(self, app: App, force: bool = False) -> bool:
        for index, existing in enumerate(self._apps):
            if existing.name == app.name:
                if not force:
                    logger.error(f"App '{app.name}' already defined")
                    return False
                previous_inventory = app._inventory
                app._set_inventory(self)
                try:
                    self._validate_app_dependencies(app)
                except Exception:
                    app._set_inventory(previous_inventory)
                    raise
                existing._set_inventory(None)
                self._apps[index] = app
                self._providers = None
                return True
        previous_inventory = app._inventory
        app._set_inventory(self)
        try:
            self._validate_app_dependencies(app)
        except Exception:
            app._set_inventory(previous_inventory)
            raise
        self._apps.append(app)
        self._providers = None
        return True

    def remove_app(self, app: App) -> App | None:
        for index, existing in enumerate(self._apps):
            if existing.name == app.name:
                removed = self._apps.pop(index)
                removed._set_inventory(None)
                self._providers = None
                return removed
        logger.error(f"No app match for '{app.name}'")
        return None

    def _get_manager_candidate(self, app: App, target_mgr: dict[str, str]) -> str:
        return target_mgr['candidate'] if 'candidate' in target_mgr else app.candidate

    def _flatten_targets(self, targets: tuple[str | App | list[str | App], ...]) -> list[str | App]:
        flattened: list[str | App] = []
        for target in targets:
            if isinstance(target, list):
                flattened.extend(target)
            else:
                flattened.append(target)
        return flattened

    def _resolve_app(self, target: str | App) -> App | None:
        return target if isinstance(target, App) else self.search(target)

    def _resolve_target_request(
        self, target: str | App, *, allow_version: bool = True
    ) -> tuple[App | None, VersionRequest | None, str | App]:
        """Return the app, the requested version, and the name looked up for ``target``.

        Raises:
            TargetError: See :func:`parse_target`.
        """
        if isinstance(target, App):
            return target, None, target
        lookup_target, request = parse_target(target, allow_version=allow_version)
        return self._resolve_app(lookup_target), request, lookup_target

    @staticmethod
    def effective_version(app: App, request: VersionRequest | None = None) -> VersionRequest:
        """Return the version to install for ``app``.

        In decreasing precedence: ``request`` (``APP@VERSION``), the pin in
        the ``VERSIONS`` setting, then the app's ``default_version``
        (``latest`` when unset).
        """
        if request is not None:
            return request
        pin = ut.Config.version_pin(app.name)
        if pin is not None:
            return VersionRequest(pin, origin='pin')
        return VersionRequest(app.default_version)

    def method_version_skip_reason(self, app: App, method: str, version_name: str) -> str | None:
        """Return why ``method`` cannot install ``version_name`` of ``app``, or ``None`` when it can.

        Package managers install ``latest``, and other versions only when
        they support exact versions. Custom installers install ``latest`` and
        declared versions; one whose steps never use ``{{app:version}}``
        installs the same thing whatever the request, so it installs only
        the default version.
        """
        if method in app.managers:
            if version_name == LATEST:
                return None
            manager = _get_managers().get(method)
            if manager is None:
                return f"'{method}' cannot install a specific version"
            return manager.exact_version_reason(app.managers[method])
        installer = app.installers.get(method)
        if installer is not None and not installer.uses_placeholder(ph.APP, 'version'):
            if version_name == app.default_version:
                return None
            return (
                f"installer '{method}' does not use {ph.APP_VERSION}, "
                f"so it installs only the default version '{app.default_version}'"
            )
        if version_name == LATEST or version_name in app.versions:
            return None
        return f"'{version_name}' is not declared for '{app.name}'"

    def version_value_for(self, app: App, method: str, version_name: str) -> str | None:
        """Return the value package manager ``method`` receives for ``version_name``.

        ``managers.<method>.versions`` wins; otherwise ``latest`` gives no
        value (the manager installs its newest) and any other name is passed
        unchanged. App-level version values never reach managers.
        """
        override = app.manager_versions.get(method, {}).get(version_name)
        if override is not None:
            return override
        return None if version_name == LATEST else version_name

    def _installer_version_value(self, app: App, version_name: str) -> str | None:
        """Return the fixed or resolved value a custom installer receives for ``version_name``.

        Raises:
            ResolutionError: The version's resolver fails.
        """
        spec = app.versions.get(version_name)
        if spec is None or not spec.has_value:
            return None
        return self._resolutions.resolve(app.name, spec)

    def _host_managers(self) -> set[str]:
        try:
            managers = ut.Platform.detect_package_managers(announce=False)
        except TypeError:
            managers = ut.Platform.detect_package_managers()
        return set(managers or [])

    def _host_install_tokens(self) -> set[str]:
        return ut.Platform.host_install_tokens()

    def _installer_available(self, installer_name: str) -> bool:
        tokens = ut.Platform.installer_tokens(installer_name)
        host_tokens = self._host_install_tokens()
        return any(token in host_tokens for token in tokens)

    def _probe_available(self, app: App, probe_name: str) -> bool:
        managers = _get_managers()
        if probe_name in managers:
            return probe_name in app.managers and managers[probe_name].available_on_host()
        probe = app.probes.get(probe_name)
        return probe is not None and self._installer_available(probe_name)

    def _candidate_for_path_probe(self, value: str) -> str | None:
        if not isinstance(value, str):
            return None
        candidate = value.strip()
        if not candidate:
            return None
        try:
            tokens = shlex.split(candidate)
        except ValueError:
            return None
        if len(tokens) != 1:
            return None
        token = tokens[0]
        if token.startswith('-'):
            return None
        if any(marker in token for marker in ('/', ':', '=', '@')):
            return None
        if token.count('.') >= 2:
            return None
        return token

    def _is_installed_via_path(self, app: App) -> bool:
        probe_targets = [app.name]
        candidate = self._candidate_for_path_probe(app.candidate)
        if candidate is not None and candidate not in probe_targets:
            probe_targets.append(candidate)
        return any(shutil.which(target) is not None for target in probe_targets if target)

    def _available_methods(self, app: App, include_installers: bool = True) -> dict[str, list[str]]:
        managers = _get_managers()
        available_managers = [
            name for name in app.managers
            if name in managers and managers[name].available_on_host()
        ]
        available_installers = [
            name for name in app.installers.keys()
            if include_installers and self._installer_available(name)
        ]
        return {'managers': available_managers, 'installers': available_installers}

    def _available_uninstall_methods(self, app: App) -> dict[str, list[str]]:
        managers = _get_managers()
        available_managers = [
            name for name in app.managers
            if name in managers and managers[name].available_on_host()
        ]
        available_uninstallers = [
            name for name in app.uninstallers.keys()
            if self._installer_available(name)
        ]
        return {'managers': available_managers, 'uninstallers': available_uninstallers}

    def _select_post_install(self, scripts: dict[str, Script]) -> str | None:
        """Return the first declared platform key in ``scripts`` that matches this host."""
        for post_install_name in scripts:
            if self._installer_available(post_install_name):
                return post_install_name
        return None

    def _effective_preference(self, app: App) -> list[str]:
        return _dedupe_preserve_order([*app.preference, *ut.Config.data['PREFERENCE']])

    def _ordered_available_methods(
        self, app: App, include_installers: bool = True, version_name: str | None = None
    ) -> list[str]:
        """Return the methods available on this host, in preference order.

        Args:
            include_installers: Include custom installers.
            version_name: Keep only methods that can install this version
                (see :meth:`method_version_skip_reason`); no filter when ``None``.
        """
        available = self._available_methods(app, include_installers=include_installers)
        available_managers = set(available['managers'])
        available_installers = list(available['installers'])
        explicit_installers = set(item for item in app.preference if item in app.installers)
        ordered: list[str] = []

        for token in self._effective_preference(app):
            if token == 'custom_installers':
                for installer_name in available_installers:
                    if installer_name in explicit_installers or installer_name in ordered:
                        continue
                    ordered.append(installer_name)
                continue
            if token in available_managers or token in available_installers:
                if token not in ordered:
                    ordered.append(token)

        if version_name is None:
            return ordered
        return [method for method in ordered if self.method_version_skip_reason(app, method, version_name) is None]

    def _ordered_defined_methods(self, app: App) -> list[str]:
        defined_managers = set(app.managers)
        defined_installers = list(app.installers)
        explicit_installers = set(item for item in app.preference if item in app.installers)
        ordered: list[str] = []

        for token in self._effective_preference(app):
            if token == 'custom_installers':
                for installer_name in defined_installers:
                    if installer_name in explicit_installers or installer_name in ordered:
                        continue
                    ordered.append(installer_name)
                continue
            if token in defined_managers or token in defined_installers:
                if token not in ordered:
                    ordered.append(token)

        return ordered

    def _available_method_names(self, app: App) -> set[str]:
        available = self._available_methods(app, include_installers=True)
        return set(available['managers']) | set(available['installers'])

    def _ordered_defined_uninstall_methods(self, app: App) -> list[str]:
        defined_managers = set(app.managers)
        defined_uninstallers = list(app.uninstallers)
        explicit_uninstallers = set(item for item in app.preference if item in app.uninstallers)
        ordered: list[str] = []

        for token in self._effective_preference(app):
            if token == 'custom_installers':
                for uninstaller_name in defined_uninstallers:
                    if uninstaller_name in explicit_uninstallers or uninstaller_name in ordered:
                        continue
                    ordered.append(uninstaller_name)
                continue
            if token in defined_managers or token in defined_uninstallers:
                if token not in ordered:
                    ordered.append(token)

        return ordered

    def _available_uninstall_method_names(self, app: App) -> set[str]:
        available = self._available_uninstall_methods(app)
        return set(available['managers']) | set(available['uninstallers'])

    def _ordered_available_uninstall_methods(self, app: App) -> list[str]:
        available = self._available_uninstall_methods(app)
        available_managers = set(available['managers'])
        available_uninstallers = list(available['uninstallers'])
        explicit_uninstallers = set(item for item in app.preference if item in app.uninstallers)
        ordered: list[str] = []

        for token in self._effective_preference(app):
            if token == 'custom_installers':
                for uninstaller_name in available_uninstallers:
                    if uninstaller_name in explicit_uninstallers or uninstaller_name in ordered:
                        continue
                    ordered.append(uninstaller_name)
                continue
            if token in available_managers or token in available_uninstallers:
                if token not in ordered:
                    ordered.append(token)

        return ordered

    def _select_method(self, app: App, include_installers: bool = True, version_name: str | None = None) -> str | None:
        methods = self._ordered_available_methods(app, include_installers=include_installers, version_name=version_name)
        return methods[0] if methods else None

    def _select_uninstall_method(self, app: App) -> str | None:
        methods = self._ordered_available_uninstall_methods(app)
        return methods[0] if methods else None

    def uninstall_choice(self, app: App) -> MethodChoice:
        """Return the method ``aplet uninstall`` would use for ``app`` now, without running anything.

        In order: the recorded package manager (``None`` with a reason when
        that manager is unavailable on this host); a refusal when the app was
        installed through a custom installer from another layer than the one
        defining it now, unless that layer still defines the app but excludes
        it (see :meth:`recorded_definition`); the recorded custom uninstaller;
        then the first available uninstall method in preference order.
        """
        record = self._state.record(app.name)
        if record is not None and record.installed and record.via_manager:
            reason = self._recorded_manager_unavailable(record)
            if reason is not None:
                return MethodChoice(None, recorded=True, reason=reason)
            return MethodChoice(record.method, recorded=True)
        if record is not None and record.installed and record.method is not None and record.source is not None:
            definition = self.recorded_definition(app)
            if record.source != definition.source:
                return MethodChoice(None, recorded=True, reason=(
                    f"installed from '{record.source}' through '{record.method}', "
                    f"but is now defined by '{app.source}'; no uninstaller was run"
                ))
            if record.method in definition.uninstallers:
                return MethodChoice(record.method, recorded=True)
        method = self._select_uninstall_method(app)
        if method is None:
            return MethodChoice(None, reason='no uninstallation method on this host')
        return MethodChoice(method)

    def install_choice(self, app: App) -> MethodChoice:
        """Return the method ``aplet install APP`` would use for ``app`` now, without running anything.

        The version is the one such an install would request (see
        :meth:`effective_version`). A manager Aplet must install first is
        returned with its :class:`BootstrapPlan`.
        """
        method, bootstrap = self._select_install_plan(app, version_name=self.effective_version(app).name)
        if method is None:
            return MethodChoice(None, reason='no installation method on this host')
        return MethodChoice(method, bootstrap=bootstrap)

    def method_overview(self, app: App, installed: bool) -> tuple[MethodChoice, list[str], list[str], dict[str, str]]:
        """Summarize the methods of ``app`` as listings show them.

        For an installed app every value describes uninstall methods;
        otherwise install methods.

        Returns:
            ``(choice, methods, unavailable, bootstrap)``: the method Aplet
            would use now (:meth:`uninstall_choice` or :meth:`install_choice`);
            the methods usable on this host in preference order, starting with
            the chosen one (managers Aplet can install first included); the
            other defined methods; and each manager Aplet would install first,
            mapped to the name of its provider app.
        """
        if installed:
            choice = self.uninstall_choice(app)
            defined = self._ordered_defined_uninstall_methods(app)
            usable = self._available_uninstall_method_names(app)
            bootstrap: dict[str, str] = {}
        else:
            choice = self.install_choice(app)
            defined = self._ordered_defined_methods(app)
            bootstrap = {name: self._bootstrap_plan(name).provider.name for name in self._bootstrap_methods(app)}
            usable = self._available_method_names(app) | set(bootstrap)
        methods = [name for name in defined if name in usable]
        if choice.method is not None:
            methods = [choice.method, *(name for name in methods if name != choice.method)]
        unavailable = [name for name in defined if name not in methods]
        return choice, methods, unavailable, bootstrap

    def _recorded_manager_unavailable(self, record: InstallRecord) -> str | None:
        """Explain why the manager recorded in ``record`` cannot run on this host, or return ``None``."""
        manager = _get_managers().get(record.method)
        if manager is None or manager.available_on_host():
            return None
        reason_for = getattr(manager, 'unavailable_reason', None)
        reason = (reason_for() if reason_for is not None else None) or 'it is not on the PATH'
        return (
            f"installed through '{record.method}', which is unavailable ({reason}). "
            f"If it is installed, open a new shell or add its directory to PATH, then rerun the command"
        )

    def _bootstrap_plan(self, manager_name: str, visiting: tuple[str, ...] = ()) -> BootstrapPlan:
        """Tell whether ``manager_name`` can be installed before it is used (see :class:`BootstrapPlan`).

        ``visiting`` is the chain of managers being bootstrapped that led
        here; meeting one of them again is a cycle. Top-level plans are
        memoized until the next install or load.
        """
        if not visiting and manager_name in self._bootstrap_cache:
            return self._bootstrap_cache[manager_name]
        plan = self._compute_bootstrap_plan(manager_name, visiting)
        if not visiting:
            self._bootstrap_cache[manager_name] = plan
        return plan

    def _compute_bootstrap_plan(self, manager_name: str, visiting: tuple[str, ...]) -> BootstrapPlan:
        manager = _get_managers().get(manager_name)
        provider = self.manager_provider(manager_name)
        if manager_name in visiting:
            return BootstrapPlan(manager_name, provider, reason='cycle', cycle=(*visiting, manager_name))
        if manager is None or manager.available_on_host():
            return BootstrapPlan(manager_name, provider, reason='available')
        if provider is None:
            return BootstrapPlan(manager_name, reason='no provider')
        if self.is_app_installed(provider):
            return BootstrapPlan(manager_name, provider, reason='provider installed')
        # The provider installs at its pinned or default version.
        provider_version = self.effective_version(provider).name
        if self._select_method(provider, include_installers=True, version_name=provider_version) is not None:
            return BootstrapPlan(manager_name, provider, ok=True)
        cycle = None
        for method in self._ordered_defined_methods(provider):
            if method not in provider.managers:
                continue
            if self.method_version_skip_reason(provider, method, provider_version) is not None:
                continue
            sub_plan = self._bootstrap_plan(method, (*visiting, manager_name))
            if sub_plan.ok:
                return BootstrapPlan(manager_name, provider, ok=True)
            cycle = cycle or sub_plan.cycle
        if cycle is not None:
            return BootstrapPlan(manager_name, provider, reason='cycle', cycle=cycle)
        return BootstrapPlan(manager_name, provider, reason='not installable')

    def _bootstrap_methods(self, app: App, version_name: str | None = None) -> list[str]:
        """Return the app's bootstrappable managers, in preference order.

        With ``version_name``, only managers that can install that version.
        """
        return [
            method for method in self._ordered_defined_methods(app)
            if method in app.managers
            and (version_name is None or self.method_version_skip_reason(app, method, version_name) is None)
            and self._bootstrap_plan(method).ok
        ]

    def _select_install_plan(self, app: App, version_name: str | None = None) -> tuple[str | None, BootstrapPlan | None]:
        """Choose how to install ``app``: a directly available method first, else a bootstrappable manager.

        Args:
            version_name: Consider only methods that can install this version;
                every method when ``None``.

        Returns:
            ``(method, None)`` for a directly available method,
            ``(manager, plan)`` when the manager must be installed first, or
            ``(None, None)`` when nothing can install the app on this host.
        """
        method = self._select_method(app, include_installers=True, version_name=version_name)
        if method is not None:
            return method, None
        for manager_name in self._bootstrap_methods(app, version_name=version_name):
            return manager_name, self._bootstrap_plan(manager_name)
        return None, None

    def _version_skip_report(self, app: App, version_name: str, origin: str = 'default') -> str:
        """Explain why no method installs ``version_name``: declared versions and each skipped method.

        ``origin`` ``pin`` adds that the version comes from the ``VERSIONS`` setting.
        """
        candidates = _dedupe_preserve_order([
            *self._ordered_available_methods(app),
            *self._bootstrap_methods(app),
        ])
        skipped = []
        for method in candidates:
            reason = self.method_version_skip_reason(app, method, version_name)
            if reason is not None:
                label = f"x:{method}" if method in app.installers else method
                skipped.append(f"{label}: {reason}")
        declared = ', '.join(app.declared_version_names())
        pinned = ' (pinned in the VERSIONS setting)' if origin == 'pin' else ''
        message = f"no method can install version '{version_name}'{pinned}. Declared versions: {declared}"
        if skipped:
            message += f". Skipped methods: {'; '.join(skipped)}"
        return message

    def installed_via_manager(self, app: App, manager_name: str) -> bool | None:
        """Return whether package manager ``manager_name`` finds ``app`` installed, or ``None`` when it cannot tell.

        Asks only that manager, from its installed-package list when one was
        read (see :meth:`prefetch_install_state`). ``None`` also when the app
        does not declare the manager, the manager is not available, or asking
        it fails. Only reads the host.
        """
        manager = _get_managers().get(manager_name)
        if manager is None or manager_name not in app.managers:
            return None
        try:
            if not manager.available_on_host():
                return None
            return self._is_installed_via_named_manager(app, manager_name)
        except Exception as exc:  # Unknown, not "not installed".
            logger.debug(f"Unable to ask {manager_name} whether '{app.name}' is installed: {exc}")
            return None

    def _is_installed_via_named_manager(self, app: App, manager_name: str) -> bool | None:
        managers = _get_managers()
        target_mgr = app.managers[manager_name]
        candidate = self._get_manager_candidate(app, target_mgr)
        return managers[manager_name].is_installed_target(target_mgr, candidate)

    def _probe_app_via_named_probe(self, app: App, probe_name: str) -> bool | None:
        managers = _get_managers()
        if probe_name in managers:
            if probe_name not in app.managers:
                return None
            return self._is_installed_via_named_manager(app, probe_name)
        probe = app.probes.get(probe_name)
        if probe is None:
            return None
        return probe.check(app.name)

    def _probe_app_via_probes(self, app: App) -> bool | None:
        if not app.probes:
            return None
        for probe_name in app.probes:
            if not self._probe_available(app, probe_name):
                continue
            try:
                if self._probe_app_via_named_probe(app, probe_name) is True:
                    return True
            except Exception:
                continue
        return self._is_installed_via_path(app)

    PREFETCH_WORKERS = 8

    def prefetch_install_state(self, apps, *, versions: bool = False) -> None:
        """Read, concurrently, the installed-package lists that checking ``apps`` will need.

        For apps without a recorded install state, the manager entries are
        grouped by manager and package scope; each group is handed to its
        manager's ``prefetch_installed`` once, in a worker thread that first
        checks the manager is available. Later checks
        (:meth:`is_app_installed`) then run no command for those managers.
        Failures are left to those checks, which ask per package as before.
        Only reads the host; meant for listings, not install runs.

        Args:
            apps: The apps the listing shows.
            versions: Also read the lists of apps with a recorded install
                state, which :meth:`installed_versions` asks every manager about.
        """
        import contextvars
        from concurrent.futures import ThreadPoolExecutor

        from .managers import DetectionCache

        managers = _get_managers()
        groups: dict[tuple[str, object], tuple[object, list[tuple[dict, str]]]] = {}
        for app in apps:
            if app.installed is not None and not versions:
                continue
            for manager_name, target_mgr in app.managers.items():
                manager = managers.get(manager_name)
                if manager is None:
                    continue
                candidate = self._get_manager_candidate(app, target_mgr)
                try:
                    scope = manager.snapshot_scope(target_mgr, candidate)
                except (TypeError, ValueError):
                    continue
                key = (manager_name, scope)
                if key not in groups and DetectionCache.is_cached(manager, scope):
                    continue
                groups.setdefault(key, (manager, []))[1].append((target_mgr, candidate))
        jobs = [self._prefetch_job(manager, entries) for manager, entries in groups.values()]
        if not jobs:
            return
        pool = ThreadPoolExecutor(max_workers=min(self.PREFETCH_WORKERS, len(jobs)), thread_name_prefix='aplet-detect')
        try:
            futures = [pool.submit(contextvars.copy_context().run, job) for job in jobs]
            for future in futures:
                future.result()
        except KeyboardInterrupt:
            pool.shutdown(wait=False, cancel_futures=True)
            raise
        pool.shutdown(wait=True)

    @staticmethod
    def _prefetch_job(manager, entries: list[tuple[dict, str]]) -> Callable[[], None]:
        def job() -> None:
            try:
                if manager.available_on_host():
                    manager.prefetch_installed(entries)
            except Exception as exc:  # The later check asks again and reports as before.
                logger.debug(f"Prefetching the installed {manager.NAME} packages failed: {exc}")

        return job

    def is_app_installed(self, app: App) -> bool:
        if app.installed is not None:
            return app.installed
        probe_state = self._probe_app_via_probes(app)
        if probe_state is not None:
            return probe_state
        checked_manager = False
        for manager_name in self._ordered_available_methods(app, include_installers=False):
            if manager_name not in app.managers:
                continue
            checked_manager = True
            try:
                if self._is_installed_via_named_manager(app, manager_name) is True:
                    return True
            except Exception:
                continue
        return self._is_installed_via_path(app)

    def installed_versions(
        self,
        app: App,
        *,
        installed: bool | None = None,
        run_version_check: str = 'fallback',
    ) -> list[vs.InstalledVersion]:
        """Return the versions of ``app`` installed on the host, from every source that finds it.

        Every available manager the app declares contributes the entries it
        reports (see :meth:`aplet.managers._PackageManager.installed_versions`),
        whatever the install record says: the recorded install method first,
        then the methods in preference order, then the other declared
        managers. The app's ``version_check`` command then runs and adds one
        entry, as ``run_version_check`` says. An app that is not installed
        has no installed versions. Nothing is stored.

        Args:
            app: The app.
            installed: Whether the app is installed, when the caller already
                knows; detected with :meth:`is_app_installed` otherwise.
            run_version_check: ``fallback`` runs ``version_check`` only when no
                manager reports a known version (listings); ``always`` runs it
                whenever the app declares it (``aplet doctor``, which compares
                both).

        Raises:
            ValueError: ``run_version_check`` is neither ``fallback`` nor ``always``.
        """
        if run_version_check not in ('fallback', 'always'):
            raise ValueError(f"[-] Unknown version_check mode '{run_version_check}'; expected 'fallback' or 'always'")
        if installed is None:
            installed = self.is_app_installed(app)
        if not installed:
            return []
        managers = _get_managers()
        record = self._state.record(app.name)
        recorded = [record.method] if record is not None and record.installed and record.method else []
        order = [*recorded, *self._ordered_available_methods(app, include_installers=False), *app.managers]
        entries: list[vs.InstalledVersion] = []
        for manager_name in dict.fromkeys(order):
            manager = managers.get(manager_name)
            if manager is None or manager_name not in app.managers:
                continue
            target_mgr = app.managers[manager_name]
            try:
                if not manager.available_on_host():
                    continue
                found = manager.installed_versions(target_mgr, self._get_manager_candidate(app, target_mgr))
            except Exception as exc:  # One manager failing leaves the others' answers.
                logger.debug(f"Unable to read the installed {manager_name} versions of '{app.name}': {exc}")
                continue
            entries.extend(found or [])
        if app.version_check is not None and (
            run_version_check == 'always' or not any(entry.version for entry in entries)
        ):
            entries.append(vs.InstalledVersion(vs.VERSION_CHECK_SOURCE, None, app.version_check.run(app.name)))
        return entries

    def _installed_state_for_method(self, app: App, method_name: str) -> bool | None:
        if app.installed is not None:
            return app.installed
        probe_state = self._probe_app_via_probes(app)
        if probe_state is not None:
            return probe_state
        if method_name in app.managers:
            return self._is_installed_via_named_manager(app, method_name)
        return self.is_app_installed(app)

    def _record_install(
        self,
        app: App,
        method_name: str,
        *,
        venv: str | None = None,
        version: str | None = None,
        version_value: str | None = None,
    ) -> None:
        """Record a successful install of ``app`` through ``method_name`` with its provenance.

        Args:
            venv: Virtual environment of a pip install.
            version: Version name installed (the default when none was requested).
            version_value: Value the method received, or ``None`` when unknown.
        """
        app.installed = True
        # Installs change which managers are available and which providers are installed.
        self._bootstrap_cache = {}
        if method_name in app.managers:
            target_mgr = app.managers[method_name]
            self._state.record_install(
                app.name,
                source=app.source,
                method=method_name,
                package=self._get_manager_candidate(app, target_mgr),
                manager=dict(target_mgr),
                venv=venv if method_name == 'pip' else None,
                version=version,
                version_value=version_value,
            )
            return
        self._state.record_install(
            app.name, source=app.source, method=method_name, version=version, version_value=version_value
        )

    def _record_uninstall(self, app: App) -> None:
        app.installed = False
        self._state.record_uninstall(app.name)

    def _warn_ignored_venv(self, method_name: str, warned_methods: set[str]) -> None:
        if method_name in warned_methods:
            return
        logger.error(f"Ignoring '--venv' for non-pip method '{method_name}'")
        warned_methods.add(method_name)

    def _run_manager_operation(self, operation: str, app: App, manager_name: str, action) -> tuple[Status, object]:
        """Run a package-manager ``action`` for ``app`` and return ``(status, value)``.

        A failure is logged with the manager's output; the returned status
        carries a one-line reason naming the manager and the failed command.
        """
        try:
            return Status(SCRIPT_OK), action()
        except KeyboardInterrupt:
            label = 'Install' if operation == 'install' else 'Uninstall'
            logger.warning(f"{label} interrupted by user")
            return Status(SCRIPT_INTERRUPTED, f"{label} interrupted by user"), None
        except Exception as exc:
            from .managers import ManagerError

            action_label = 'install' if operation == 'install' else 'remove'
            reason = f"{manager_name} {operation} failed: {ut.error_text(exc)}"
            logger.error(f"Failed to {action_label} '{app.name}'")
            if isinstance(exc, (subprocess.CalledProcessError, ManagerError)):
                # A known failure whose message explains it; a traceback adds nothing.
                logger.error(_manager_failure_message(operation, app.name, manager_name, exc))
            else:
                logger.exception(_manager_failure_message(operation, app.name, manager_name, exc))
            return Status(SCRIPT_ERROR, reason.splitlines()[0]), None
        finally:
            self._forget_detected_packages()

    def _install_via_named_manager(
        self,
        app: App,
        manager_name: str,
        force: bool = False,
        version: str | None = None,
        venv: str | None = None,
        replace: bool = False,
    ) -> object:
        """Install ``app`` with ``manager_name`` and return what the manager reports.

        Args:
            version: Exact version value for the manager; its newest when ``None``.
            venv: Virtual environment, for pip only.
            replace: Install over the installed version, downgrades included
                (managers with ``SWITCH_IN_PLACE``).

        Managers that know where they installed the app return an object with a
        ``destination`` attribute (see ``managers.InstallResult``); the others
        return ``None``.
        """
        managers = _get_managers()
        target_mgr = app.managers[manager_name]
        candidate = self._get_manager_candidate(app, target_mgr)
        manager = managers[manager_name]
        manager.prepare(target_mgr)
        extra = {'replace': True} if replace else {}
        if manager_name == 'pip':
            return manager.install_target(target_mgr, candidate, force=force, version=version, venv=venv, **extra)
        return manager.install_target(target_mgr, candidate, force=force, version=version, **extra)

    def _uninstall_via_named_manager(
        self,
        app: App,
        manager_name: str,
        remove_repo: bool = False,
        venv: str | None = None,
    ) -> None:
        target_mgr = app.managers[manager_name]
        candidate = self._get_manager_candidate(app, target_mgr)
        self._uninstall_via_manager_settings(
            manager_name,
            target_mgr,
            candidate,
            remove_repo=remove_repo,
            venv=venv,
        )

    def _uninstall_via_manager_settings(
        self,
        manager_name: str,
        target_mgr: dict[str, str],
        candidate: str,
        *,
        remove_repo: bool = False,
        venv: str | None = None,
    ) -> None:
        """Remove ``candidate`` with ``manager_name`` using explicit manager settings."""
        manager = _get_managers()[manager_name]
        if manager_name == 'pip':
            manager.uninstall_target(target_mgr, candidate, venv=venv)
        else:
            manager.uninstall_target(target_mgr, candidate)
        manager.cleanup(target_mgr, remove_repo=remove_repo)

    def _run_installer(self, app: App, installer_name: str, version: VersionContext | None = None) -> int:
        """Run custom installer ``installer_name``; ``version`` expands ``{{app:version}}``."""
        try:
            installer = app.installers[installer_name]
        except KeyError as exc:
            raise ValueError(f"[-] Installer '{installer_name}' not available for '{app.name}'") from exc
        try:
            return installer.run(app_name=app.name, manager_map=_get_managers(), version=version)
        finally:
            self._forget_detected_packages()

    def _run_uninstaller(self, app: App, uninstaller_name: str) -> int:
        try:
            uninstaller = app.uninstallers[uninstaller_name]
        except KeyError as exc:
            raise ValueError(f"[-] Uninstaller '{uninstaller_name}' not available for '{app.name}'") from exc
        try:
            return uninstaller.run(app_name=app.name, manager_map=_get_managers(), operation='uninstall')
        finally:
            self._forget_detected_packages()

    @staticmethod
    def _forget_detected_packages() -> None:
        """Forget the installed-package lists after Aplet changed the host, whatever the outcome.

        The next install-state check reads the lists again (see
        ``managers.DetectionCache``).
        """
        from .managers import DetectionCache

        DetectionCache.clear()

    def _run_post_install(
        self,
        app: App,
        post_install_name: str,
        script: Script,
        context: InstallContext | None = None,
    ) -> int:
        """Run one post-install ``script``; ``post_install_name`` is ``KEY`` or ``MANAGER/KEY``."""
        if context is None:
            context = InstallContext(method='unknown')
        manager_name, _, _ = post_install_name.rpartition('/')
        label = f'{manager_name} post-install' if manager_name else 'post-install'
        try:
            return script.run(app_name=app.name, manager_map=_get_managers(), label=label, context=context)
        finally:
            self._forget_detected_packages()

    def _warn_ignored_post_install_venv(self, post_install_name: str, warned_methods: set[str]) -> None:
        warning_key = f'post_install:{post_install_name}'
        if warning_key in warned_methods:
            return
        logger.error(f"Ignoring '--venv' for post-install '{post_install_name}'")
        warned_methods.add(warning_key)

    def _run_post_install_hook(
        self,
        app: App,
        scripts: dict[str, Script],
        *,
        prefix: str = '',
        venv: str | None = None,
        warned_methods: set[str],
        context: InstallContext | None = None,
    ) -> int:
        """Run the first script in ``scripts`` that matches this host, if any.

        Args:
            app: App that was just installed.
            scripts: One hook level, platform key to script.
            prefix: ``MANAGER/`` for a manager post-install, empty for the app one.
            venv: ``--venv`` value, which post-install scripts ignore with a warning.
            warned_methods: Warnings already shown in this run.
            context: What the install reported, for ``{{install:...}}``.

        Returns:
            ``SCRIPT_OK`` when no script matches or it succeeds, otherwise the
            script status; a failure is logged with the post-install name.
        """
        platform_key = self._select_post_install(scripts)
        if platform_key is None:
            return SCRIPT_OK
        post_install_name = f'{prefix}{platform_key}'
        if venv is not None:
            self._warn_ignored_post_install_venv(post_install_name, warned_methods)
        try:
            status = Status.of(self._run_post_install(app, post_install_name, scripts[platform_key], context))
        except Exception as exc:
            logger.error(f"Post-install '{post_install_name}' failed for '{app.name}': {ut.error_text(exc)}")
            logger.debug('Traceback of the failed post-install', exc_info=True)
            return Status(SCRIPT_ERROR, f"post-install '{post_install_name}' failed: {ut.error_text(exc)}")
        if status == SCRIPT_ERROR:
            logger.error(f"Post-install '{post_install_name}' failed for '{app.name}'")
            return Status(SCRIPT_ERROR, status.reason or f"post-install '{post_install_name}' failed")
        return status

    def _run_post_install_hooks(
        self,
        app: App,
        *,
        manager: str | None = None,
        venv: str | None = None,
        warned_methods: set[str] | None = None,
        context: InstallContext | None = None,
    ) -> int:
        """Run the post-install hooks after a successful install.

        After a manager install (``manager`` given), that manager's
        post-install runs first and the app post-install second; the app one
        is skipped when the manager one fails. After a custom installer only
        the app post-install runs.
        """
        if warned_methods is None:
            warned_methods = set()
        if manager is not None:
            status = self._run_post_install_hook(
                app,
                app.manager_post_install.get(manager, {}),
                prefix=f'{manager}/',
                venv=venv,
                warned_methods=warned_methods,
                context=context,
            )
            if status != SCRIPT_OK:
                return status
        return self._run_post_install_hook(
            app, app.post_install, venv=venv, warned_methods=warned_methods, context=context
        )

    def _unavailable_manager_notes(self, app: App) -> list[str]:
        """Explain why each manager the app declares is unavailable and cannot be bootstrapped.

        Each note gives the manager's own reason when it reports one (for
        example a gitnest that is too old), otherwise "not installed", and the
        state of the app that provides it: installed but unusable, not
        installable on this host, or part of a provider cycle.
        """
        managers = _get_managers()
        notes: list[str] = []
        for name in app.managers:
            manager = managers.get(name)
            if manager is None or manager.available_on_host():
                continue
            reason_for = getattr(manager, 'unavailable_reason', None)
            reason = (reason_for() if reason_for is not None else None) or 'not installed'
            note = f"Manager '{name}' is unavailable: {reason}"
            plan = self._bootstrap_plan(name)
            provider = plan.provider.name if plan.provider is not None else None
            if plan.reason == 'provider installed':
                note += f"; its provider '{provider}' is installed, so update or repair '{name}' yourself"
            elif plan.reason == 'not installable':
                note += f"; its provider '{provider}' cannot be installed on this host"
            elif plan.reason == 'cycle':
                note += f"; its provider '{provider}' cannot be installed: provider cycle {' -> '.join(plan.cycle)}"
            notes.append(note)
        return notes

    def _finish_bootstrap(self, app: App, plan: BootstrapPlan, *, warned_methods: set[str]) -> Status | None:
        """Make the manager that ``plan.provider`` just installed usable for ``app``.

        Adds the known user tool directories to this process's ``PATH``,
        forgets what was cached about the manager, and checks it again.

        Returns:
            ``None`` when the manager is available and the install of ``app``
            can go on, otherwise the failed status for ``app``.
        """
        manager_name = plan.manager
        provider = plan.provider
        for directory in ut.Platform.extend_process_path(ut.Platform.user_tool_dirs()):
            key = f'path:{directory}'
            if key not in warned_methods:
                warned_methods.add(key)
                logger.warning(
                    f"Added '{directory}' to Aplet's PATH for this run: your shell does not include it. "
                    f"Add it to your shell profile to use the tools installed there outside Aplet"
                )
        manager = _get_managers()[manager_name]
        manager.refresh()
        self._bootstrap_cache = {}
        self._forget_detected_packages()
        if manager.available_on_host():
            return None
        reason_for = getattr(manager, 'unavailable_reason', None)
        reason = (reason_for() if reason_for is not None else None) or 'it is not on the PATH'
        message = (
            f"'{app.name}' was not installed: the '{manager_name}' manager is still unavailable "
            f"after installing '{provider.name}' ({reason})"
        )
        if shutil.which(manager_name) is None:
            message += "; open a new shell and rerun the command"
        logger.error(message)
        return Status(SCRIPT_ERROR, message.split(': ', 1)[1])

    def _prepare_switch(
        self,
        app: App,
        method: str,
        record: InstallRecord | None,
        *,
        warned_methods: set[str],
    ) -> tuple[int, bool]:
        """Get the installed version of ``app`` out of the way before installing another one through ``method``.

        - Same manager, and it switches in place: nothing to remove; install with ``replace``.
        - Otherwise a manager install is removed through the recorded manager.
        - A custom-installer install is removed with the uninstaller of the
          same name, while the same layer defines the app; without one, the
          new install goes over it with a warning.
        - Without a recorded method, a manager that switches in place
          replaces it; otherwise the new install goes over it with a warning.

        Returns:
            ``(status, replace)``: ``SCRIPT_OK`` to go on, and whether the
            manager install must replace the installed version. A removal is
            recorded as an uninstall, so a failed install afterwards leaves
            the app recorded as not installed.
        """
        managers = _get_managers()
        selected_manager = managers.get(method) if method in app.managers else None
        install_over = (
            f"'{app.name}': installing over the installed version; the previous version may remain on the system"
        )
        if record is None or record.method is None:
            if selected_manager is not None and selected_manager.SWITCH_IN_PLACE:
                return SCRIPT_OK, True
            logger.warning(f"{install_over} (no install method was recorded)")
            return SCRIPT_OK, False
        if record.method in managers:
            if record.method == method and selected_manager is not None and selected_manager.SWITCH_IN_PLACE:
                return SCRIPT_OK, True
            logger.info(f"Removing '{app.name}' installed through '{record.method}' before switching versions")
            if record.via_manager:
                status = self._uninstall_recorded_package(
                    app.name, record, remove_repo=False, venv=None, warned_methods=warned_methods
                )
            elif record.method in app.managers:
                status, _ = self._run_manager_operation(
                    'uninstall', app, record.method, lambda: self._uninstall_via_named_manager(app, record.method)
                )
            else:
                logger.warning(f"{install_over} ('{record.method}' settings were not recorded)")
                return SCRIPT_OK, False
        elif record.method in (definition := self.recorded_definition(app)).uninstallers and (
            record.source is None or record.source == definition.source
        ):
            logger.info(f"Removing '{app.name}' with the uninstaller '{record.method}' before switching versions")
            status = Status.of(self._run_uninstaller(definition, record.method))
        else:
            logger.warning(f"{install_over} (the custom installer '{record.method}' has no uninstaller)")
            return SCRIPT_OK, False
        if status != SCRIPT_OK:
            if status == SCRIPT_ERROR:
                logger.error(f"'{app.name}' was not switched: removing the installed version failed")
                reason = 'not switched: removing the installed version failed'
                status = Status(SCRIPT_ERROR, f"{reason}: {status.reason}" if getattr(status, 'reason', None) else reason)
            return status, False
        self._record_uninstall(app)
        return SCRIPT_OK, False

    def _plan_target(
        self,
        app: App,
        request: VersionRequest,
        *,
        installer: str | None,
        force: bool,
        method: str | None = None,
    ) -> tuple[str, SwitchPlan | None, str | None]:
        """Decide what installing ``request`` of ``app`` means, before anything is installed.

        Returns:
            ``(kind, plan, reason)`` where ``kind`` is ``install`` (the usual
            install flow, which also reports an app already installed),
            ``noop`` (the requested version is installed), ``switch`` (move to
            another version, pending confirmation), ``refused`` (a downgrade
            or an unknown direction without ``force``), or ``error`` (the
            version could not be resolved). ``plan`` describes the switch,
            when any; ``reason`` explains ``noop``, ``refused`` and ``error``.
        """
        if not request.explicit or not self.is_app_installed(app):
            return 'install', None, None
        if installer is not None:
            if installer not in app.installers or self.method_version_skip_reason(app, installer, request.name):
                return 'install', None, None
            method = installer
        elif method is not None:
            if self.method_version_skip_reason(app, method, request.name):
                return 'install', None, None
        else:
            method, _ = self._select_install_plan(app, version_name=request.name)
            if method is None:
                return 'install', None, None
        if method in app.managers:
            value = self.version_value_for(app, method, request.name)
        else:
            try:
                value = self._installer_version_value(app, request.name)
            except ResolutionError as exc:
                return 'error', None, ut.error_text(exc)
        record = self._state.record(app.name)
        direction = vs.compare_versions(
            record.version_value if record is not None else None,
            value,
            recorded_name=record.version if record is not None else None,
            requested_name=request.name,
        )
        plan = SwitchPlan(app, request, method, value, record, direction)
        if direction == vs.EQUAL:
            if force:
                return 'install', plan, None
            return 'noop', plan, f"already installed at version '{plan.requested_label}'"
        if direction == vs.UPGRADE or force:
            return 'switch', plan, None
        pinned = ' (pinned in the VERSIONS setting)' if request.origin == 'pin' else ''
        if direction == vs.DOWNGRADE:
            reason = f"it would downgrade it from {plan.recorded_label} to {plan.requested_label}"
        elif record is None or record.version_value is None:
            reason = f"the installed version is unknown ({plan.recorded_label} -> {plan.requested_label})"
        else:
            reason = f"versions {plan.recorded_label} and {plan.requested_label} cannot be compared"
        return (
            'refused',
            plan,
            f"not switching to version '{request.name}'{pinned}: {reason}; rerun with --force to switch",
        )

    @staticmethod
    def _version_suffix(version_name: str, version_value: str | None) -> str:
        """Return `` version NAME (VALUE)`` for messages, or nothing for a plain ``latest``."""
        if version_name == LATEST and version_value is None:
            return ''
        if version_value is None or version_value == version_name:
            return f" version '{version_name}'"
        return f" version '{version_name}' ({version_value})"

    def _unresolved_dependencies_reason(self, unresolved: list[str]) -> str:
        """Explain dependencies missing from the catalog: excluded ones name the layers excluding them."""
        undefined = [name for name in unresolved if not self.excluded_by(name)]
        parts = []
        if undefined:
            parts.append(f"depends on app(s) that no inventory defines: {', '.join(undefined)}")
        for name in unresolved:
            layers = self.excluded_by(name)
            if layers:
                verb = 'excludes' if len(layers) == 1 else 'exclude'
                parts.append(f"depends on '{name}', which {', '.join(f'{layer!r}' for layer in layers)} {verb}")
        return '; '.join(parts)

    def _missing_dependencies(self, app: App) -> tuple[list[App], list[str]]:
        missing: list[App] = []
        unresolved: list[str] = []
        for dependency_name in app.dependencies:
            dependency = self.get_app(dependency_name)
            if dependency is None:
                unresolved.append(dependency_name)
                continue
            if not self.is_app_installed(dependency):
                missing.append(dependency)
        return missing, unresolved

    # Planning

    def reset_resolutions(self) -> None:
        """Forget the version values resolved so far, so the next plan resolves them again.

        :meth:`install` does it before planning; a front end that previews a
        plan with :meth:`plan_install` calls it first.
        """
        self._resolutions = ResolutionCache()

    def plan_install(
        self,
        *targets: str | App | list[str | App],
        installer: str | None = None,
        force: bool = False,
        needed: bool = False,
        method: str | None = None,
    ) -> 'InstallPlan':
        """Resolve ``targets`` into an ordered :class:`InstallPlan` without changing anything.

        ``method`` installs the requested targets with that package manager
        or custom installer instead of the one Aplet would choose; it must be
        defined by the app and usable on this host (directly, or through a
        manager Aplet can install first), otherwise the target fails.

        Each requested target that needs work becomes a plan entry. With
        ``needed``, each missing dependency and each provider of a missing
        package manager is planned too (at its pinned or default version),
        following provider chains to their end. Every app appears once, after
        the apps it needs, otherwise in the order of ``targets``. Targets that
        need no work, or that cannot be installed, end up in
        :attr:`InstallPlan.results` with their reason.

        Package managers may be queried to tell whether an app is installed;
        nothing is installed or recorded.
        """
        plan = InstallPlan()
        for target in self._flatten_targets(targets):
            try:
                app, version, _lookup = self._resolve_target_request(target)
            except TargetError as exc:
                plan.decide(str(target), Outcome.FAILED, ut.error_text(exc))
                continue
            if app is None:
                plan.decide(str(target), Outcome.FAILED, 'no inventory defines it')
                continue
            existing = plan.entry(app.name)
            if existing is not None:
                existing.role = REQUESTED
                continue
            if plan.result(app.name) is not None:
                continue
            self._plan_app(
                plan,
                app,
                self.effective_version(app, version),
                role=REQUESTED,
                installer=installer,
                force=force,
                needed=needed,
                stack=(),
                method=method,
            )
        return plan

    def _plan_app(
        self,
        plan: 'InstallPlan',
        app: App,
        request: VersionRequest,
        *,
        role: str,
        installer: str | None,
        force: bool,
        needed: bool,
        stack: tuple[str, ...],
        method: str | None = None,
    ) -> tuple[Outcome | None, str | None]:
        """Add ``app`` (after what it needs) to ``plan``.

        Returns:
            ``(None, None)`` when the app is in the plan, otherwise the
            outcome decided for it and the reason.
        """
        name = app.name
        if plan.entry(name) is not None:
            return None, None
        decided = plan.result(name)
        if decided is not None:
            return decided.outcome, decided.reason
        if name in stack:
            return Outcome.FAILED, f"dependency cycle: {' -> '.join((*stack, name))}"
        stack = (*stack, name)

        def decide(outcome: Outcome, reason: str) -> tuple[Outcome, str]:
            plan.decide(name, outcome, reason, role=role, version_name=request.name)
            return outcome, reason

        switch = None
        if role == REQUESTED:
            kind, switch, reason = self._plan_target(app, request, installer=installer, force=force, method=method)
            if kind in ('refused', 'error'):
                return decide(Outcome.FAILED, reason)
            if kind == 'noop':
                return decide(Outcome.SKIPPED, reason)
            if kind != 'switch':
                switch = None

        bootstrap = None
        if installer is not None and role == REQUESTED:
            if installer not in app.installers:
                return decide(Outcome.FAILED, f"no installer named '{installer}'")
            reason = self.method_version_skip_reason(app, installer, request.name)
            if reason is not None:
                return decide(
                    Outcome.FAILED,
                    f"installer '{installer}' cannot install version '{request.name}': {reason}",
                )
            method = installer
        elif method is not None and role == REQUESTED:
            if method not in app.installers and method not in app.managers:
                return decide(Outcome.FAILED, f"'{method}' is not a method of '{name}'")
            reason = self.method_version_skip_reason(app, method, request.name)
            if reason is not None:
                return decide(Outcome.FAILED, f"'{method}' cannot install version '{request.name}': {reason}")
            if method not in self._available_method_names(app):
                if method not in self._bootstrap_methods(app, version_name=request.name):
                    return decide(Outcome.FAILED, f"'{method}' is not usable on this host")
                bootstrap = self._bootstrap_plan(method)
        else:
            method, bootstrap = self._select_install_plan(app, version_name=request.name)
            if method is None and self._select_install_plan(app)[0] is not None:
                return decide(Outcome.FAILED, self._version_skip_report(app, request.name, request.origin))
            if method is None:
                notes = self._unavailable_manager_notes(app)
                reason = '; '.join(['no installation method on this host', *notes])
                cycle = any('provider cycle' in note for note in notes)
                return decide(Outcome.FAILED if cycle else Outcome.SKIPPED, reason)

        needs: list[str] = []
        if bootstrap is not None:
            provider = bootstrap.provider
            if not needed:
                return decide(
                    Outcome.SKIPPED,
                    f"needs the '{bootstrap.manager}' manager, which the '{provider.name}' app provides; "
                    f"run 'aplet install --needed {name}' or 'aplet install {provider.name}'",
                )
            outcome, reason = self._plan_app(
                plan, provider, self.effective_version(provider),
                role=BOOTSTRAP, installer=None, force=False, needed=True, stack=stack,
            )
            if outcome is not None:
                return decide(
                    Outcome.FAILED,
                    f"the '{bootstrap.manager}' manager cannot be installed: "
                    f"{reason}",
                )
            needs.append(provider.name)

        checked = False
        if switch is None:
            if bootstrap is None:
                status, installed = self._installed_for_plan(app, method)
                if status != SCRIPT_OK:
                    return decide(Outcome.FAILED, status.reason or 'could not check whether it is installed')
                checked = True
            else:
                # The manager is not there yet: only the recorded state and the probes can tell.
                installed = app.installed if app.installed is not None else self._probe_app_via_probes(app)
            if installed is True and not force:
                return decide(Outcome.SKIPPED, f"already installed via '{method}'")

        missing, unresolved = self._missing_dependencies(app)
        if unresolved:
            return decide(Outcome.FAILED, self._unresolved_dependencies_reason(unresolved))
        if missing and not needed:
            return decide(
                Outcome.SKIPPED,
                f"missing dependencies: {', '.join(dependency.name for dependency in missing)}; "
                f"run 'aplet install --needed {name}' to install them first",
            )
        for dependency in missing:
            outcome, reason = self._plan_app(
                plan, dependency, self.effective_version(dependency),
                role=DEPENDENCY, installer=None, force=force, needed=True, stack=stack,
            )
            if outcome is not None:
                return decide(Outcome.FAILED, f"needs '{dependency.name}', which cannot be installed: {reason}")
            if dependency.name not in needs:
                needs.append(dependency.name)

        plan.add(PlanEntry(
            app=app, role=role, request=request, method=method, switch=switch,
            bootstrap=bootstrap, needs=needs, installed_checked=checked,
        ))
        return None, None

    def _installed_for_plan(self, app: App, method: str) -> tuple[Status, bool | None]:
        """Tell whether ``app`` is installed, asking ``method`` when it is a manager."""
        if method in app.managers:
            return self._run_manager_operation(
                'install', app, method, lambda: self._installed_state_for_method(app, method)
            )
        return Status(SCRIPT_OK), self._installed_state_for_method(app, method)

    @staticmethod
    def _approve(
        plan: 'InstallPlan',
        result: RunResult,
        *,
        noun: str,
        yes: bool,
        confirm: 'Callable[[InstallPlan], bool] | None',
        prepare: 'Callable[[InstallPlan], None] | None' = None,
    ) -> bool:
        """Ask for the plan's approval, then run ``prepare``; on refusal, mark every planned app as not run."""
        try:
            if yes:
                approved, answer = True, '--yes'
            elif confirm is None:
                approved, answer = True, 'approved by the caller'
            else:
                approved, answer = confirm(plan), 'confirmed'
            if approved and prepare is not None:
                prepare(plan)
        except RunAborted as exc:
            reason = ut.error_text(exc)
            logger.error(f"Nothing was {noun}: {reason}")
            result.failure = reason
            session.emit(session.PlanAnswered(approved=False, answer=reason))
            plan.mark_not_run(result, reason)
            return False
        if approved:
            session.emit(session.PlanAnswered(approved=True, answer=answer))
            return True
        logger.warning(f"Cancelled: nothing was {noun}")
        result.cancelled = True
        session.emit(session.PlanAnswered(approved=False, answer='declined'))
        plan.mark_not_run(result, 'the plan was declined')
        return False

    @staticmethod
    def _log_decisions(results: list[AppResult]) -> None:
        """Log each target decided while planning and report its result to the run."""
        for decided in results:
            message = describe_result(decided)
            if decided.outcome == Outcome.FAILED:
                logger.error(message, extra={RESULT_RECORD: True})
            else:
                logger.warning(message, extra={RESULT_RECORD: True})
            session.emit(session.AppFinished(result=decided))

    # Installing

    def _execute_entry(
        self,
        entry: 'PlanEntry',
        *,
        force: bool,
        venv: str | None,
        warned_methods: set[str],
    ) -> Status:
        """Install one planned app and return its status.

        A status with ``outcome`` ``skipped`` means the app turned out to be
        installed already; ``incomplete`` means it installed but a
        post-install script failed.
        """
        app, selected_method = entry.app, entry.method
        version_name = entry.request.name
        if entry.bootstrap is not None:
            status = self._finish_bootstrap(app, entry.bootstrap, warned_methods=warned_methods)
            if status is not None:
                return status

        if entry.switch is None and not entry.installed_checked:
            status, installed = self._installed_for_plan(app, selected_method)
            if status != SCRIPT_OK:
                return status
            if installed is True and not force:
                logger.warning(f"'{app.name}' is already installed via '{selected_method}'")
                return Status(SCRIPT_OK, f"already installed via '{selected_method}'", outcome=Outcome.SKIPPED)

        if selected_method in app.managers:
            version_value = self.version_value_for(app, selected_method, version_name)
        else:
            try:
                version_value = self._installer_version_value(app, version_name)
            except ResolutionError as exc:
                message = ut.error_text(exc)
                logger.error(message)
                return Status(SCRIPT_ERROR, message)
        entry.version_value = version_value

        replace = False
        if entry.switch is not None:
            status, replace = self._prepare_switch(
                app, selected_method, entry.switch.record, warned_methods=warned_methods
            )
            if status != SCRIPT_OK:
                return Status.of(status)

        if selected_method in app.managers:
            if venv is not None and selected_method != 'pip':
                self._warn_ignored_venv(selected_method, warned_methods)
            status, result = self._run_manager_operation(
                'install',
                app,
                selected_method,
                lambda: self._install_via_named_manager(
                    app,
                    selected_method,
                    force=force,
                    version=version_value,
                    venv=venv,
                    **({'replace': True} if replace else {}),
                ),
            )
            if status != SCRIPT_OK:
                return status
            self._record_install(
                app, selected_method, venv=venv, version=version_name, version_value=version_value
            )
            logger.success(f"Installed '{app.name}'{self._version_suffix(version_name, version_value)}")
            context = InstallContext(
                method=selected_method,
                destination=getattr(result, 'destination', None),
                version_name=version_name,
                version_value=version_value,
            )
            return self._post_install_status(self._run_post_install_hooks(
                app, manager=selected_method, venv=venv, warned_methods=warned_methods, context=context
            ))

        if venv is not None:
            self._warn_ignored_venv(selected_method, warned_methods)
        status = Status.of(
            self._run_installer(app, selected_method, version=VersionContext(version_name, version_value))
        )
        if status != SCRIPT_OK:
            if status == SCRIPT_ERROR:
                logger.error(f"Failed to install '{app.name}'")
            return status
        self._record_install(app, selected_method, version=version_name, version_value=version_value)
        logger.success(f"Installed '{app.name}'{self._version_suffix(version_name, version_value)}")
        context = InstallContext(method=selected_method, version_name=version_name, version_value=version_value)
        return self._post_install_status(
            self._run_post_install_hooks(app, venv=venv, warned_methods=warned_methods, context=context)
        )

    @staticmethod
    def _post_install_status(status) -> Status:
        """Turn a failed post-install into an ``incomplete`` install (the app stays recorded)."""
        status = Status.of(status)
        if status == SCRIPT_ERROR:
            return Status(SCRIPT_ERROR, status.reason or 'a post-install script failed', outcome=Outcome.INCOMPLETE)
        return status

    @staticmethod
    def _blocked_reason(entry: 'PlanEntry', blocker: str, outcome: Outcome | None) -> str:
        if entry.bootstrap is not None and entry.bootstrap.provider.name == blocker:
            return f"the '{entry.bootstrap.manager}' manager could not be installed"
        if blocker in entry.dependents:
            return f"'{blocker}' is still installed through '{entry.dependents[blocker]}'"
        what = 'failed' if outcome == Outcome.FAILED else 'did not run'
        return f"needs '{blocker}', which {what}"

    def _run_plan(
        self,
        plan: 'InstallPlan',
        result: RunResult,
        execute: 'Callable[[PlanEntry], Status]',
        *,
        fail_fast: bool,
    ) -> None:
        """Run the approved ``plan`` entries in order, recording each outcome in ``result``."""
        outcomes: dict[str, Outcome] = {}
        stop_reason: str | None = None
        for entry in plan.entries:
            name = entry.app.name
            if stop_reason is None and session.cancelled():
                result.cancelled = True
                stop_reason = 'the run was cancelled'
            if stop_reason is not None:
                app_result = entry.result(Outcome.NOT_RUN, stop_reason)
            else:
                blocker = next(
                    (need for need in entry.needs if outcomes.get(need) not in (Outcome.SUCCESS, Outcome.INCOMPLETE)),
                    None,
                )
                if blocker is not None:
                    app_result = entry.result(Outcome.NOT_RUN, self._blocked_reason(entry, blocker, outcomes.get(blocker)))
                    logger.error(describe_result(app_result), extra={RESULT_RECORD: True})
                else:
                    session.emit(session.AppStarted(
                        name=name, label=entry.label, role=entry.role, method=entry.method
                    ))
                    try:
                        status = execute(entry)
                    except KeyboardInterrupt:
                        logger.warning('Execution interrupted by user')
                        status = Status(SCRIPT_INTERRUPTED, 'interrupted by user')
                    app_result = entry.result_from_status(status)
                    if status == SCRIPT_INTERRUPTED:
                        app_result.outcome = Outcome.FAILED
                        app_result.reason = status.reason or 'interrupted by user'
                        result.cancelled = True
                        stop_reason = 'the run was cancelled'
                    elif fail_fast and app_result.outcome == Outcome.FAILED:
                        stop_reason = f"--fail-fast stopped the run after '{name}' failed"
            outcomes[name] = app_result.outcome
            result.apps.append(app_result)
            session.emit(session.AppFinished(result=app_result))

    def install(
        self,
        *targets: str | App | list[str | App],
        installer: str | None = None,
        force: bool = False,
        venv: str | None = None,
        needed: bool = False,
        yes: bool = False,
        confirm: 'Callable[[InstallPlan], bool] | None' = None,
        fail_fast: bool = False,
        prepare: 'Callable[[InstallPlan], None] | None' = None,
        plan: 'InstallPlan | None' = None,
        method: str | None = None,
    ) -> RunResult:
        """Plan the targets, get the plan approved, and install it.

        Every target is planned before anything is installed (see
        :meth:`plan_install`). An installed app whose requested version comes
        from ``APP@VERSION`` or a pin is compared with the recorded version
        (see :func:`aplet.versions.compare_versions`): the same version is
        skipped, an upgrade is a switch, and a downgrade or an unknown
        direction is a switch only with ``force`` (otherwise it fails).

        The plan is approved once: ``yes`` approves it; otherwise ``confirm``
        is called with the plan and returns whether it may run, or raises
        :class:`ConfirmationUnavailable` when no one can answer (the run
        fails and nothing is installed). Without ``confirm`` the caller
        approves the plan by calling this method. Once approved, ``prepare``
        is called with the plan (to obtain administrator rights, for
        example); it raises :class:`RunAborted` to stop the run before
        anything is installed.

        Apps then install in plan order. An app whose dependency or provider
        did not succeed is not run; with ``fail_fast`` the first failure stops
        the run. Ctrl+C stops the current app and cancels the rest.

        Args:
            targets: App names, optionally as ``APP@VERSION``, or
                :class:`App` objects, possibly nested in lists. Without a
                version, each app installs its pinned or default version.
            installer: Custom installer to use for the requested targets.
            method: Package manager or custom installer to use for the
                requested targets (see :meth:`plan_install`).
            force: Reinstall apps that are already installed, and allow
                downgrades and switches whose direction is unknown.
            venv: Virtual environment for pip-managed targets.
            needed: Plan missing dependencies and the providers of missing
                package managers; without it, such apps are skipped and the
                user is told what is missing.
            yes: Approve the plan without asking.
            confirm: Asks the user to approve the plan.
            fail_fast: Stop at the first failed app.
            prepare: Runs after approval, before the first app.
            plan: A plan already made with :meth:`plan_install` (after
                :meth:`reset_resolutions`) and shown to the user, for front
                ends that preview plans before a run starts. ``targets``,
                ``installer``, and ``needed`` are then ignored; ``force`` and
                ``venv`` must match the ones used for the preview. The plan
                is reported and approved as if it had just been made.

        Returns:
            The :class:`aplet.outcomes.RunResult` of the run.
        """
        result = RunResult('install')
        if plan is None:
            flattened = self._flatten_targets(targets)
            if len(flattened) == 0:
                logger.warning("Specify a package to install")
                return result
            self.reset_resolutions()
            plan = self.plan_install(flattened, installer=installer, force=force, needed=needed, method=method)
        self._log_decisions(plan.results)
        result.apps.extend(plan.results)
        session.emit(plan.ready_event())
        if not plan.entries:
            return result
        if not self._approve(plan, result, noun='installed', yes=yes, confirm=confirm, prepare=prepare):
            return result
        warned_methods: set[str] = set()
        self._run_plan(
            plan,
            result,
            lambda entry: self._execute_entry(entry, force=force, venv=venv, warned_methods=warned_methods),
            fail_fast=fail_fast,
        )
        return result

    # Uninstalling

    def plan_uninstall(self, *targets: str | App | list[str | App]) -> 'InstallPlan':
        """Resolve uninstall ``targets`` into a plan: one entry per installed app or orphan.

        Targets with a version, unknown targets, and apps that are not
        installed end up in :attr:`InstallPlan.results` with their reason. An
        orphan whose recorded layer still defines it but excludes it is
        planned as a normal entry with that excluded definition, so its
        custom uninstaller can run. Apps installed through a package manager
        that a planned app provides are planned before it as dependents, and
        the plan gets the provider uninstall warning (see
        :meth:`_add_dependents`).
        """
        plan = InstallPlan()
        for target in self._flatten_targets(targets):
            try:
                app, _, lookup_target = self._resolve_target_request(target, allow_version=False)
            except TargetError as exc:
                plan.decide(str(target), Outcome.FAILED, ut.error_text(exc))
                continue
            if app is None:
                orphan = self.get_orphan(lookup_target) if isinstance(lookup_target, str) else None
                if orphan is None:
                    plan.decide(str(target), Outcome.FAILED, 'no inventory defines it')
                    continue
                if plan.entry(orphan.name) is None:
                    # The layer it was installed from may still define it while excluding it.
                    definition = self.excluded_definition(orphan.name, orphan.source)
                    if definition is not None:
                        plan.add(PlanEntry(app=definition, role=REQUESTED))
                    else:
                        plan.add(PlanEntry(app=App(orphan.name), role=REQUESTED, method=orphan.method, orphan=orphan))
                continue
            if plan.entry(app.name) is not None or plan.result(app.name) is not None:
                continue
            if not self.is_app_installed(app):
                plan.decide(app.name, Outcome.SKIPPED, 'not installed')
                continue
            plan.add(PlanEntry(app=app, role=REQUESTED))
        self._add_dependents(plan)
        return plan

    def _add_dependents(self, plan: 'InstallPlan') -> None:
        """Plan, before each provider of a package manager, the apps recorded as installed through that manager.

        Dependents are followed transitively (a dependent that provides a
        manager brings the apps recorded through it), orphans included; apps
        recorded through a custom installer are not dependents. Each app
        appears once, and an app the user named keeps the role
        ``requested``. The provider ``needs`` its dependents, so it runs only
        after they are uninstalled. ``plan.warning`` gets the provider
        uninstall warning of each provider that has dependents or whose
        manager holds packages no app is recorded through.
        """
        records = [record for record in self._state.records().values() if record.installed and record.via_manager]
        by_name = {entry.app.name: entry for entry in plan.entries}
        ordered: list[PlanEntry] = []
        placed: set[str] = set()
        warning: list[str] = []

        def visit(entry: PlanEntry, stack: frozenset[str]) -> None:
            name = entry.app.name
            if name in placed:
                return
            stack = stack | {name}
            for manager_name in self._provided_managers(entry):
                dependents = [record for record in records if record.method == manager_name and record.name != name]
                warning.extend(self._provider_warning(name, manager_name, dependents, records))
                for record in dependents:
                    if record.name in stack:
                        continue
                    dependent = by_name.get(record.name)
                    if dependent is None:
                        dependent = self._dependent_entry(record)
                        if dependent is None:
                            continue
                        by_name[record.name] = dependent
                    entry.dependents[record.name] = manager_name
                    if record.name not in entry.needs:
                        entry.needs.append(record.name)
                    visit(dependent, stack)
            placed.add(name)
            ordered.append(entry)

        for entry in list(plan.entries):
            visit(entry, frozenset())
        plan.entries[:] = ordered
        plan.warning = warning

    def _provided_managers(self, entry: 'PlanEntry') -> list[str]:
        """Return the package managers whose provider is the app of ``entry`` (none for an orphan)."""
        if entry.orphan is not None:
            return []
        provided = []
        for manager_name in _get_managers():
            provider = self.manager_provider(manager_name)
            if provider is not None and provider.name == entry.app.name:
                provided.append(manager_name)
        return provided

    def _dependent_entry(self, record: InstallRecord) -> 'PlanEntry | None':
        """Return the uninstall entry of the dependent ``record``: its definition, else its orphan record."""
        app = self.get_app(record.name)
        if app is not None:
            return PlanEntry(app=app, role=DEPENDENT)
        orphan = self.get_orphan(record.name)
        if orphan is None:
            return None
        definition = self.excluded_definition(orphan.name, orphan.source)
        if definition is not None:
            return PlanEntry(app=definition, role=DEPENDENT)
        return PlanEntry(app=App(orphan.name), role=DEPENDENT, method=orphan.method, orphan=orphan)

    def _provider_warning(
        self, provider: str, manager_name: str, dependents: list[InstallRecord], records: list[InstallRecord]
    ) -> list[str]:
        """Return the warning lines for uninstalling ``provider``, which provides ``manager_name``.

        Empty when no app is recorded through the manager and the manager
        holds no other package.
        """
        unmanaged = self._unmanaged_packages(manager_name, records)
        if not dependents and not unmanaged:
            return []
        lines = [f"Uninstalling '{provider}' removes the '{manager_name}' manager. This cannot be undone."]
        if dependents:
            names = ', '.join(
                record.name + (' (orphaned)' if self.get_orphan(record.name) is not None else '') for record in dependents
            )
            lines.append(f"  Uninstalled first, through {manager_name}: {names}")
        if unmanaged:
            lines.append(f"  Also installed through {manager_name}, not managed by Aplet: {', '.join(unmanaged)}")
            lines.append(f"  Aplet leaves them as they are; they may stop working or be deleted with '{provider}'.")
        return lines

    def _unmanaged_packages(self, manager_name: str, records: list[InstallRecord]) -> list[str]:
        """Return the packages ``manager_name`` reports installed that no app is recorded through it, sorted.

        Empty when the manager is unavailable or cannot list its packages.
        """
        from .managers import DetectionCache

        manager = _get_managers().get(manager_name)
        if manager is None or not manager.available_on_host():
            return []
        packages = DetectionCache.packages(manager)
        if not isinstance(packages, (set, frozenset)):
            return []
        known: set[str] = set()
        for record in records:
            if record.method == manager_name:
                known.update(shlex.split(record.package or record.name))
        return sorted(package for package in packages if isinstance(package, str) and package not in known)

    def uninstall(
        self,
        *targets: str | App | list[str | App],
        remove_repo: bool = False,
        venv: str | None = None,
        yes: bool = False,
        confirm: 'Callable[[InstallPlan], bool] | None' = None,
        fail_fast: bool = False,
        prepare: 'Callable[[InstallPlan], None] | None' = None,
        plan: 'InstallPlan | None' = None,
    ) -> RunResult:
        """Plan, approve, and uninstall each target, following the recorded install method when known.

        Targets are app names; one written with a version (``APP@VERSION``)
        fails on its own, since uninstall removes the app whatever its version.
        Targets that no layer defines are matched against :attr:`orphans`;
        orphans installed through a package manager are removed with the
        recorded package name and manager settings. Apps that are not
        installed are skipped. Approval works as in :meth:`install`, and so
        does ``plan``: a plan made with :meth:`plan_uninstall` and already
        shown to the user runs instead of planning ``targets`` again.

        Returns:
            The :class:`aplet.outcomes.RunResult` of the run.
        """
        result = RunResult('uninstall')
        if plan is None:
            flattened = self._flatten_targets(targets)
            if len(flattened) == 0:
                logger.warning("Specify a package to uninstall")
                return result
            plan = self.plan_uninstall(flattened)
        self._log_decisions(plan.results)
        result.apps.extend(plan.results)
        session.emit(plan.ready_event(uninstall=True))
        if not plan.entries:
            return result
        if not self._approve(plan, result, noun='uninstalled', yes=yes, confirm=confirm, prepare=prepare):
            return result
        warned_methods: set[str] = set()

        def execute(entry: PlanEntry) -> Status:
            if entry.orphan is not None:
                return Status.of(self._uninstall_orphan(
                    entry.orphan, remove_repo=remove_repo, venv=venv, warned_methods=warned_methods
                ))
            return Status.of(self._uninstall_app(
                entry.app, remove_repo=remove_repo, venv=venv, warned_methods=warned_methods
            ))

        self._run_plan(plan, result, execute, fail_fast=fail_fast)
        return result

    def _uninstall_app(
        self,
        app: App,
        *,
        remove_repo: bool,
        venv: str | None,
        warned_methods: set[str],
    ) -> int:
        record = self._state.record(app.name)
        if record is not None and record.installed and record.via_manager:
            if record.source is not None and record.source != app.source:
                logger.info(
                    f"'{app.name}' was installed from '{record.source}' through '{record.method}'; "
                    f"removing that installation"
                )
            status = self._uninstall_recorded_package(
                app.name,
                record,
                remove_repo=remove_repo,
                venv=venv,
                warned_methods=warned_methods,
            )
            if status == SCRIPT_OK:
                self._record_uninstall(app)
                logger.success(f"Removed '{app.name}'")
            return status

        choice = self.uninstall_choice(app)
        selected_method = choice.method
        if selected_method is None:
            if choice.recorded:
                logger.error(f"'{app.name}' was {choice.reason}")
            else:
                logger.error(f"No uninstallation method available for '{app.name}' on this host")
            return Status(SCRIPT_ERROR, choice.reason)
        if venv is not None and selected_method != 'pip':
            self._warn_ignored_venv(selected_method, warned_methods)
        # A recorded method runs from the definition it was installed from, even when that one is excluded now.
        definition = self.recorded_definition(app) if choice.recorded else app
        if selected_method in definition.managers:
            status, _ = self._run_manager_operation(
                'uninstall',
                definition,
                selected_method,
                lambda: self._uninstall_via_named_manager(
                    definition, selected_method, remove_repo=remove_repo, venv=venv
                ),
            )
            if status != SCRIPT_OK:
                return status
        else:
            status = Status.of(self._run_uninstaller(definition, selected_method))
            if status != SCRIPT_OK:
                if status == SCRIPT_ERROR:
                    logger.error(f"Failed to remove '{app.name}'")
                return status
        self._record_uninstall(app)
        self._orphans = [record for record in self._orphans if record.name != app.name]
        logger.success(f"Removed '{app.name}'")
        return SCRIPT_OK

    def _uninstall_recorded_package(
        self,
        app_name: str,
        record: InstallRecord,
        *,
        remove_repo: bool,
        venv: str | None,
        warned_methods: set[str],
    ) -> int:
        """Remove the package recorded in ``record`` without using any inventory definition.

        When the recorded manager is unavailable (for example a manager
        installed by a bootstrap, in a shell whose ``PATH`` does not include
        it yet), nothing runs and the reason is reported.
        """
        short = self._recorded_manager_unavailable(record)
        if short is not None:
            logger.error(f"'{app_name}' was {short}")
            return Status(SCRIPT_ERROR, short)
        if venv is not None and record.method != 'pip':
            self._warn_ignored_venv(record.method, warned_methods)
        status, _ = self._run_manager_operation(
            'uninstall',
            App(app_name),
            record.method,
            lambda: self._uninstall_via_manager_settings(
                record.method,
                dict(record.manager or {}),
                record.package or app_name,
                remove_repo=remove_repo,
                venv=venv if venv is not None else record.venv,
            ),
        )
        return status

    def _uninstall_orphan(
        self,
        orphan: InstallRecord,
        *,
        remove_repo: bool,
        venv: str | None,
        warned_methods: set[str],
    ) -> int:
        if not orphan.via_manager:
            origin = f" from '{orphan.source}'" if orphan.source else ''
            method = f" through '{orphan.method}'" if orphan.method else ''
            reason = f"no inventory defines it; it was installed{origin}{method}, so nothing was uninstalled"
            logger.error(f"'{orphan.name}': {reason}")
            return Status(SCRIPT_ERROR, reason)
        status = self._uninstall_recorded_package(
            orphan.name,
            orphan,
            remove_repo=remove_repo,
            venv=venv,
            warned_methods=warned_methods,
        )
        if status == SCRIPT_OK:
            self._state.remove(orphan.name)
            self._orphans = [record for record in self._orphans if record.name != orphan.name]
            logger.success(f"Removed '{orphan.name}'")
        return status


def format_locations(locations: list[str] | tuple[str, ...]) -> str:
    """Return ``file:line`` locations as text, naming a shared file once.

    ``['~/alice.yml:12', '~/alice.yml:88']`` reads ``~/alice.yml:12, :88``.
    """
    parts: list[str] = []
    previous = None
    for location in locations:
        path, separator, line = location.rpartition(':')
        parts.append(f":{line}" if separator and path == previous else location)
        previous = path if separator else None
    return ', '.join(parts)


def _lines_text(lines) -> str:
    return f"line {lines[0]}" if len(lines) == 1 else f"lines {', '.join(map(str, lines))}"


def describe_repeated_key(duplicate: 'ut.Duplicate', depth: int = 0) -> str:
    """Describe a repeated key relative to an entry, as ``repeats the key 'apt' in 'managers' at line 9 (first at line 8)``.

    Args:
        duplicate: The repeated key.
        depth: Length of the entry's own path, such as 2 for
            ``('apps', name)``; those leading keys are left out of the text.
    """
    inner = '.'.join(str(part) for part in duplicate.path[depth:])
    where = f" in '{inner}'" if inner else ''
    return (
        f"repeats the key '{duplicate.key}'{where} at {_lines_text(duplicate.lines[1:])} "
        f"(first at line {duplicate.lines[0]})"
    )


def repeated_keys_problem(document: 'ut.YamlDocument') -> str | None:
    """Return the first repeated key of a parsed inventory, described with its lines, or ``None``.

    An app defined more than once comes first, then a key repeated inside an
    app entry, then any other repeated key, each in file order.
    """
    for name, lines in document.app_lines.items():
        if len(lines) > 1:
            return f"App '{name}' is defined more than once, at {_lines_text(lines)}"
    inside, other = [], []
    for duplicate in document.duplicates:
        (inside if len(duplicate.path) >= 2 and duplicate.path[0] == 'apps' else other).append(duplicate)
    if inside:
        duplicate = inside[0]
        return f"App '{duplicate.path[1]}' {describe_repeated_key(duplicate, 2)}"
    if other:
        duplicate = other[0]
        where = f" in '{'.'.join(map(str, duplicate.path))}'" if duplicate.path else ''
        return f"The key '{duplicate.key}'{where} is repeated at {_lines_text(duplicate.lines)}"
    return None


def is_inventory_file(path: str | Path) -> bool:
    """Return whether a path looks like an Aplet inventory YAML file.

    A valid inventory file must be readable YAML and start with an Aplet
    inventory header such as ``### APLET INVENTORY ###``.

    Args:
        path: File path to inspect.

    Returns:
        ``True`` when the file is an Aplet inventory, otherwise ``False``.
    """
    path = Path(path)
    try:
        text = path.read_text(encoding='utf-8')
        if ut.Yaml.loads(text) is None:  # empty YAML file
            return False
    except (yaml.YAMLError, UnicodeDecodeError, OSError):
        # Ignore parsing, permission, and binary file errors
        return False
    lines = text.splitlines()
    return bool(lines) and lines[0].strip() in INVENTORY_HEADERS


def _inventory_structure_problem(text: str, data) -> str | None:
    """Return why parsed inventory ``text`` lacks the header or the ``apps`` mapping, or ``None``."""
    first_line = text.lstrip('﻿').splitlines()[0].strip() if text.strip() else ''
    if first_line not in INVENTORY_HEADERS:
        return "The first line must be the Aplet inventory header '### APLET INVENTORY ###'"
    if not isinstance(data, dict) or 'apps' not in data:
        return "The inventory needs an 'apps' mapping"
    if data['apps'] is not None and not isinstance(data['apps'], dict):
        return "'apps' must be a mapping of app names to entries"
    return None


def inventory_file_problem(path: str | Path) -> str | None:
    """Check that the file at ``path`` is readable YAML with the inventory header and an ``apps`` mapping.

    App entries are not checked; loading the file reports invalid entries.

    Returns:
        ``None`` when the structure is acceptable, otherwise the reason.
    """
    try:
        text = Path(path).read_text(encoding='utf-8')
        data = ut.Yaml.loads(text)
    except (OSError, UnicodeDecodeError) as exc:
        return f"Cannot read the file: {exc}"
    except yaml.YAMLError as exc:
        return f"Invalid YAML: {exc}"
    return _inventory_structure_problem(text, data)


def check_inventory_text(text: str) -> str | None:
    """Check inventory text, for example in an editor before it is saved.

    This is the validation that editors which save inventory text exactly as
    written run before saving. The text must be
    valid YAML, start with an Aplet inventory header, define ``apps`` as a
    mapping, define each app once, and contain only valid app entries
    (including no self-dependency) and no repeated keys. Repeated apps are
    reported first, then keys repeated inside an entry, both with their
    lines. No file is read. Dependencies on apps from other
    inventories are not checked; ``aplet doctor`` reports them for configured
    layers and for ``aplet doctor --inventory PATH``.

    Args:
        text: Candidate inventory file contents.

    Returns:
        ``None`` when the text is acceptable, otherwise the reason it is not,
        naming the app when one entry is at fault.
    """
    try:
        document = ut.Yaml.document(text)
    except yaml.YAMLError as exc:
        return f"Invalid YAML: {exc}"
    data = document.data
    problem = _inventory_structure_problem(text, data)
    if problem is None:
        problem = repeated_keys_problem(document)
    if problem is not None:
        return problem
    apps = data['apps']
    if apps is None:
        return None
    checker = AppInventory()
    for name, entry in apps.items():
        try:
            checker.parse_app_item(name, entry)
        except (TypeError, ValueError) as exc:
            return ut.error_text(exc)
    return None
