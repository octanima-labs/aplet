"""Renaming an app: every place that names it, and an all-or-nothing update of the ones Aplet controls.

:func:`plan_rename` lists the references to an app (its entry, its install
record, settings of the user config file, and dependencies in every layer),
each marked as updated or not with the reason, plus the reasons the rename is
refused. :func:`apply_rename` then writes the inventory files, the user
config file, and the install state, restoring the files it already wrote
when a later step fails.

Only an app that no other layer defines can be renamed, so references always
follow the new name.
"""

from dataclasses import dataclass, field
from pathlib import Path

import yaml

from . import utils as ut
from .inventory import repeated_keys_problem
from .inventory_file import InventoryFile, editable_layers, rename_dependency, rename_entry
from .patterns import parse_pattern
from .state import StateStore

logger = ut.get_logger(__name__)


@dataclass(frozen=True)
class Reference:
    """One place that names the app being renamed.

    Attributes:
        kind: ``entry``, ``state``, ``pin``, ``icon``, ``hidden``,
            ``user-exclude``, ``include``, ``exclude``, or ``dependency``.
        where: Where it is, ready to show (``HIDDEN_APPS``, ``alice: stack``).
        detail: What changes or what was found (a pattern, a version).
        updated: Whether the rename updates it.
        reason: Why it is not updated.
    """

    kind: str
    where: str
    detail: str
    updated: bool
    reason: str | None = None


@dataclass
class RenamePlan:
    """What renaming ``old`` to ``new`` changes, or why it is refused.

    Attributes:
        old: Current name.
        new: New name.
        layer: Layer whose entry is renamed.
        refusals: Reasons the rename is refused; empty when it may proceed.
        references: Every place that names the app.
        warnings: Notes to confirm, such as a shared inventory.
        config_changes: Changes for :meth:`aplet.utils.Config.save_changes`.
        dependency_layers: Editable layers whose dependencies on ``old`` change.
    """

    old: str
    new: str
    layer: str | None = None
    refusals: list[str] = field(default_factory=list)
    references: list[Reference] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    config_changes: dict[str, object] = field(default_factory=dict)
    dependency_layers: list[str] = field(default_factory=list)
    _paths: dict[str, Path] = field(default_factory=dict, repr=False)
    _state_record: bool = field(default=False, repr=False)

    @property
    def allowed(self) -> bool:
        return not self.refusals


def _pattern_effect(text: str, old: str, new: str, app) -> str | None:
    """Return ``rename`` for the exact name, a reason when the pattern's match changes, or ``None``."""
    try:
        pattern = parse_pattern(text)
    except ValueError:
        return None
    if pattern.kind == 'name' and text == old:
        return 'rename'
    tags = app.tags if app is not None else None
    category = app.category if app is not None else None
    before, after = pattern.matches(old, tags, category), pattern.matches(new, tags, category)
    if before and not after:
        return f"it matches '{old}' but not '{new}'"
    if after and not before:
        return f"it matches '{new}' but not '{old}'"
    return None


def rename_refusals(inventory, old: str) -> list[str]:
    """Return why the catalog app ``old`` cannot be renamed at all, whatever the new name; empty when it can.

    The app must come from an editable inventory, must not be recorded as
    installed, and no other layer may define it (excluded entries count).
    """
    app = inventory.get_app(old)
    if app is None:
        return [f"No inventory defines '{old}'"]
    refusals = []
    layer = app.source
    reason = editable_layers(inventory).get(layer, 'it is not loaded')
    if reason is not None:
        refusals.append(f"'{old}' comes from '{layer}', which is read-only: {reason}")
    record = inventory.state.record(old)
    if record is not None and record.installed:
        refusals.append(
            f"'{old}' is installed. Uninstall it ('aplet uninstall {old}'), rename it, and install it again"
        )
    others = [item.name for item in inventory.layers if item.name != layer and (old in item.apps or old in item.excluded)]
    if others:
        refusals.append(f"'{', '.join(others)}' also defines '{old}'. Remove your entry, or create a new app instead")
    return refusals


def plan_rename(inventory, old: str, new: str) -> RenamePlan:
    """List what renaming the catalog app ``old`` to ``new`` would change, and whether it is allowed.

    Args:
        inventory: The loaded :class:`~aplet.inventory.AppInventory`.
        old: The app to rename.
        new: Its new name.

    Returns:
        The plan; :attr:`RenamePlan.refusals` is empty when it may proceed.
    """
    new = new.strip()
    plan = RenamePlan(old, new)
    app = inventory.get_app(old)
    plan.refusals.extend(rename_refusals(inventory, old))
    if app is None:
        return plan
    layer = app.source
    plan.layer = layer
    editable = editable_layers(inventory)
    if not new:
        plan.refusals.append('The new name is empty')
    elif new == old:
        plan.refusals.append(f"'{old}' already has that name")
    elif '@' in new:
        plan.refusals.append("App names cannot contain '@'")
    record = inventory.state.record(old)
    taken = [item.name for item in inventory.layers if new and (new in item.entries or new in item.apps or new in item.excluded)]
    if taken:
        plan.refusals.append(f"'{taken[0]}' already defines '{new}'")

    values, _lower = ut.Config.user_values()
    user_pins = values.get(ut.Config.VERSIONS_KEY) or {}
    user_icons = values.get(ut.Config.APP_ICONS_KEY) or {}
    if '.' in new and (old in user_pins or old in user_icons):
        plan.refusals.append(
            f"'{new}' contains a dot, and '{old}' has a version pin or an icon in your config file; "
            "app names with a dot need 'aplet conf'"
        )

    plan.references.append(Reference('entry', layer, f"{old} → {new}", True))
    plan._paths[layer] = next(item.path for item in inventory.layers if item.name == layer)
    if record is not None:
        plan._state_record = True
        plan.references.append(Reference('state', 'install state', 'not installed', True))

    _plan_mapping(
        plan, 'pin', ut.Config.VERSIONS_KEY, ut.Config.data.get('VERSIONS') or {}, user_pins,
    )
    _plan_mapping(
        plan, 'icon', ut.Config.APP_ICONS_KEY, (ut.Config.data.get('ICON_OVERRIDES') or {}).get('apps') or {}, user_icons,
    )
    _plan_patterns(plan, app, 'hidden', ut.Config.HIDDEN_KEY, ut.Config.hidden_apps(), values.get(ut.Config.HIDDEN_KEY))
    user_exclude = values.get(ut.Config.USER_EXCLUDE_KEY)
    _plan_patterns(
        plan, app, 'user-exclude', ut.Config.USER_EXCLUDE_KEY, ut.Config.user_inventory_exclude(), user_exclude,
    )
    _plan_sources(plan, app, values.get(ut.Config.SOURCES_KEY))

    for item in inventory.layers:
        dependents = [
            name for name, definition in (*item.apps.items(), *item.excluded.items())
            if old in definition.dependencies
        ]
        for name in dependents:
            if editable.get(item.name) is None:
                plan.references.append(Reference('dependency', f"{item.name}: {name}", f"{old} → {new}", True))
            else:
                plan.references.append(Reference(
                    'dependency', f"{item.name}: {name}", old, False, f"'{item.name}' is read-only",
                ))
        if dependents and editable.get(item.name) is None and item.name not in plan.dependency_layers:
            plan.dependency_layers.append(item.name)
            plan._paths[item.name] = item.path

    if layer != ut.Config.USER_LAYER:
        plan.warnings.append(f"'{layer}' may be shared: other people's configurations may still use '{old}'")
    return plan


def _plan_mapping(plan: RenamePlan, kind: str, key: str, effective: dict, user: dict) -> None:
    """Plan a per-app setting (pins, icons): the user's value moves; another file's value is listed."""
    old, new = plan.old, plan.new
    if old not in effective:
        return
    value = effective[old]
    if old in user:
        if '.' in old:
            plan.references.append(Reference(kind, key, str(value), False, "app names with a dot need 'aplet conf'"))
            return
        plan.references.append(Reference(kind, key, f"{old}: {value}", True))
        plan.config_changes[f"{key}.{old}"] = ut.Config.DELETE
        plan.config_changes[f"{key}.{new}"] = user[old]
    else:
        plan.references.append(Reference(kind, key, f"{old}: {value}", False, 'the system config file sets it'))


def _rename_patterns(plan: RenamePlan, app, patterns, *, where: str, kind: str, own: bool) -> tuple[list[str], bool]:
    """Return the patterns with the exact name renamed when ``own``, listing every affected pattern."""
    result, changed = [], False
    for text in patterns:
        effect = _pattern_effect(text, plan.old, plan.new, app)
        if effect == 'rename' and own:
            plan.references.append(Reference(kind, where, f"{plan.old} → {plan.new}", True))
            result.append(plan.new)
            changed = True
            continue
        if effect == 'rename':
            plan.references.append(Reference(kind, where, text, False, 'the system config file sets it'))
        elif effect is not None:
            plan.references.append(Reference(kind, where, text, False, effect))
        result.append(text)
    return result, changed


def _plan_patterns(plan: RenamePlan, app, kind: str, key: str, effective, user) -> None:
    """Plan a pattern list: the user file's list is rewritten; a list from another file is only listed."""
    own = user is not None
    patterns, changed = _rename_patterns(plan, app, list(user if own else effective), where=key, kind=kind, own=own)
    if changed:
        plan.config_changes[key] = patterns


def _plan_sources(plan: RenamePlan, app, user_entries) -> None:
    """Plan the include and exclude patterns of every source."""
    entries = [dict(entry) for entry in (user_entries or [])]
    by_name = {entry.get('name'): entry for entry in entries}
    changed = False
    for source in ut.Config.sources():
        for field_name in ('include', 'exclude'):
            effective = getattr(source, field_name) or ()
            entry = by_name.get(source.name)
            own = entry is not None and field_name in entry
            texts = entry[field_name] if own else effective
            renamed, field_changed = _rename_patterns(
                plan, app, list(texts), where=f"{source.name}.{field_name}", kind=field_name, own=own,
            )
            if field_changed:
                entry[field_name] = renamed
                changed = True
    if changed:
        plan.config_changes[ut.Config.SOURCES_KEY] = entries


def _check_text(path: Path, text: str) -> None:
    try:
        document = ut.Yaml.document(text)
    except yaml.YAMLError as exc:
        raise ValueError(f"[-] The rename would make '{path}' invalid YAML: {exc}") from exc
    problem = repeated_keys_problem(document)
    if problem is not None:
        raise ValueError(f"[-] The rename would make '{path}' invalid: {problem}")


def apply_rename(plan: RenamePlan, state: StateStore | None = None) -> None:
    """Apply an allowed plan: inventory files, then the user config file, then the install state.

    When a step fails, the inventory files already written get their
    previous content back, the install record is moved back, and the error
    is raised again; the user config file is written in one save, so it is
    either fully updated or unchanged.

    Raises:
        ValueError: The plan is refused, or a file would become invalid.
        OSError: A file cannot be written.
        confease.ConfigRejected: The config changes are rejected.
    """
    if not plan.allowed:
        raise ValueError(f"[-] {plan.refusals[0]}")
    texts: dict[Path, tuple[str, str]] = {}
    for layer in dict.fromkeys([plan.layer, *plan.dependency_layers]):
        path = plan._paths[layer]
        before = InventoryFile(path).read_text()
        text = texts.get(path, (before, before))[1]
        if layer == plan.layer:
            text = rename_entry(text, plan.old, plan.new)
        text, _changed = rename_dependency(text, plan.old, plan.new)
        _check_text(path, text)
        texts[path] = (before, text)
    written: list[Path] = []
    state = state if state is not None else StateStore()
    state_moved = False
    try:
        for path, (_before, text) in texts.items():
            InventoryFile(path).write_text(text)
            written.append(path)
        if plan.config_changes:
            ut.Config.save_changes(plan.config_changes)
        if plan._state_record:
            state_moved = state.rename(plan.old, plan.new)
    except BaseException:
        for path in written:
            try:
                InventoryFile(path).write_text(texts[path][0])
            except OSError as exc:  # keep the original failure; report this one
                logger.error(f"Could not restore '{path}' after a failed rename: {exc}")
        if state_moved:
            state.rename(plan.new, plan.old)
        raise
