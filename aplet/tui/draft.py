"""Pending changes to the configuration, as Settings collects them before saving.

:class:`ConfigDraft` holds the values of the user config file for the settings
Settings edits (:attr:`aplet.utils.Config.EDITABLE_KEYS`), never the effective
values: an operation changes what the user file would say, so saving writes
the user's own entries and never copies those of the system config file or
the built-in default. :meth:`ConfigDraft.changes` gives what
:meth:`aplet.utils.Config.save_changes` writes.

The module has no Textual dependency.
"""

import copy
from dataclasses import dataclass, field
from pathlib import Path

from .. import utils as ut
from ..inventory import is_inventory_file


SOURCES = ut.Config.SOURCES_KEY
HIDDEN = ut.Config.HIDDEN_KEY
USER_EXCLUDE = ut.Config.USER_EXCLUDE_KEY
VERSIONS = ut.Config.VERSIONS_KEY
PREFERENCE = ut.Config.PREFERENCE_KEY
DEFAULT_MANAGER = ut.Config.DEFAULT_MANAGER_KEY
ELEVATION = ut.Config.ELEVATION_KEY
DELETE = ut.Config.DELETE

#: Settings sections, by the setting they hold.
INVENTORIES_SECTION = 'inventories'
HIDDEN_SECTION = 'hidden'
PINS_SECTION = 'pins'
PREFERENCE_SECTION = 'preference'
KEY_SECTIONS = {
    SOURCES: INVENTORIES_SECTION,
    USER_EXCLUDE: INVENTORIES_SECTION,
    HIDDEN: HIDDEN_SECTION,
    VERSIONS: PINS_SECTION,
    PREFERENCE: PREFERENCE_SECTION,
    DEFAULT_MANAGER: PREFERENCE_SECTION,
    ELEVATION: PREFERENCE_SECTION,
}
#: Fields that may be omitted, ``include`` excepted (an empty ``include`` is invalid).
_MISSING = object()


class DraftError(ValueError):
    """An operation the draft refuses; the message says why, for the user."""


@dataclass(frozen=True)
class LowerValues:
    """What the configuration says without the user config file.

    Attributes:
        sources: The sources of the system config file and the built-in
            default, by name, combined.
        default_manager: Their ``DEFAULT_PACKAGE_MANAGER``, or ``None``.
        pins: Their ``VERSIONS`` pins.
        elevation_tool: Their ``ELEVATION_TOOL``: ``auto``, ``sudo``, or ``doas``.
    """

    sources: dict[str, ut.InventorySource] = field(default_factory=dict)
    default_manager: str | None = None
    pins: dict[str, str] = field(default_factory=dict)
    elevation_tool: str = 'auto'

    @classmethod
    def load(cls) -> 'LowerValues':
        """Return the values of the system config file and the built-in default."""
        settings = ut.Config.preview({
            SOURCES: DELETE, DEFAULT_MANAGER: DELETE, VERSIONS: DELETE, ELEVATION: DELETE,
        }).settings
        return cls(
            sources={source.name: source for source in settings[SOURCES]},
            default_manager=settings.get(DEFAULT_MANAGER) or None,
            pins=dict(settings.get(VERSIONS) or {}),
            elevation_tool=settings.get(ELEVATION) or 'auto',
        )


class ConfigDraft:
    """The user config file's values of the settings Settings edits, with the pending changes.

    Args:
        values: The user file's values, as :meth:`aplet.utils.Config.user_values`
            returns them.
        lower: What the system config file and the built-in default say.
    """

    def __init__(self, values: dict[str, object], lower: LowerValues):
        self._loaded = copy.deepcopy(values)
        self.values: dict[str, object] = copy.deepcopy(values)
        self.lower = lower
        #: Inventory files to create on save, by the name of the new source.
        self.new_files: dict[str, Path] = {}

    @classmethod
    def load(cls) -> 'ConfigDraft':
        """Return a draft without pending changes, from the loaded configuration."""
        values, _lower_names = ut.Config.user_values()
        return cls(values, LowerValues.load())

    # State

    def changes(self) -> dict[str, object]:
        """Return the pending changes, as :meth:`aplet.utils.Config.save_changes` takes them.

        A removed value is :data:`DELETE`. Pins are given one per app as
        ``VERSIONS.<app>``.
        """
        changes: dict[str, object] = {}
        for key in ut.Config.EDITABLE_KEYS:
            if key == VERSIONS:
                continue
            before, after = self._loaded.get(key, _MISSING), self.values.get(key, _MISSING)
            if key == SOURCES:
                before = before if before else _MISSING
                after = after if after else _MISSING
            if before != after:
                changes[key] = DELETE if after is _MISSING else copy.deepcopy(after)
        before_pins = self._loaded.get(VERSIONS) or {}
        after_pins = self.values.get(VERSIONS) or {}
        for app in sorted(set(before_pins) | set(after_pins)):
            if app not in after_pins:
                changes[f"{VERSIONS}.{app}"] = DELETE
            elif before_pins.get(app) != after_pins[app]:
                changes[f"{VERSIONS}.{app}"] = after_pins[app]
        return changes

    @property
    def dirty(self) -> bool:
        """Whether there are pending changes."""
        return bool(self.changes()) or bool(self.new_files)

    def pending_sections(self) -> set[str]:
        """Return the sections with pending changes (see :data:`KEY_SECTIONS`)."""
        sections = {KEY_SECTIONS[key.split('.', 1)[0] if key.startswith(f"{VERSIONS}.") else key] for key in self.changes()}
        if self.new_files:
            sections.add(INVENTORIES_SECTION)
        return sections

    def preview(self) -> ut.ConfigPreview:
        """Return the configuration saving the draft would produce (see :meth:`aplet.utils.Config.preview`)."""
        return ut.Config.preview(self.changes())

    # Sources

    def _entries(self) -> list[dict]:
        return self.values.setdefault(SOURCES, [])

    def entry(self, name: str) -> dict | None:
        """Return the user file's entry for the source ``name``, or ``None``."""
        return next((entry for entry in self.values.get(SOURCES) or [] if entry.get('name') == name), None)

    def _tidy(self, name: str) -> None:
        """Drop the entry of a lower source when only its name is left."""
        entry = self.entry(name)
        if entry is not None and name in self.lower.sources and set(entry) == {'name'}:
            self._entries().remove(entry)

    def is_own(self, name: str) -> bool:
        """Whether only the user config file declares the source ``name``."""
        return name not in self.lower.sources and self.entry(name) is not None

    def own_sources(self) -> list[str]:
        """Return the sources only the user config file declares, lowest priority first."""
        return [entry['name'] for entry in self.values.get(SOURCES) or [] if entry.get('name') not in self.lower.sources]

    def source_names(self) -> list[str]:
        """Return every registered source name, the user's own last, lowest priority first."""
        return [*self.lower.sources, *self.own_sources()]

    def register(self, name: str, path: str) -> dict:
        """Register a new source after every other one, with the highest source priority.

        A missing file is created, empty, when the change is saved.

        Raises:
            DraftError: The name is invalid, reserved, or already listed, or
                the path is empty, a directory, or not an Aplet inventory.
        """
        try:
            ut.Config.validate_source_name(name)
        except ValueError as exc:
            raise DraftError(ut.error_text(exc)) from exc
        if name in self.source_names():
            raise DraftError(f"'{name}' is already listed; enable it from the list instead")
        if not path or not str(path).strip():
            raise DraftError('Give the path of an inventory file')
        expanded = ut.Files.expand_path(str(path).strip())
        if expanded.is_dir():
            raise DraftError(f"'{path}' is a directory; give the path of an inventory file")
        if expanded.exists():
            if not is_inventory_file(expanded):
                raise DraftError(f"'{path}' is not an Aplet inventory file")
        else:
            self.new_files[name] = expanded
        entry = {'name': name, 'path': ut.Config._display_path(expanded.resolve())}
        self._entries().append(entry)
        return entry

    def move(self, name: str, delta: int) -> bool:
        """Move one of the user's own sources ``delta`` steps up in priority (negative: down).

        Returns:
            Whether the source moved.

        Raises:
            DraftError: The source is not one of the user's own sources.
        """
        own = self.own_sources()
        if name not in own:
            raise DraftError('Only your own sources can be reordered')
        index = own.index(name)
        target = max(0, min(len(own) - 1, index + delta))
        if target == index:
            return False
        entries = self._entries()
        slots = [position for position, entry in enumerate(entries) if entry.get('name') in own]
        ordered = [self.entry(other) for other in own]
        ordered.insert(target, ordered.pop(index))
        for position, entry in zip(slots, ordered):
            entries[position] = entry
        return True

    def unregister(self, name: str) -> None:
        """Remove one of the user's own sources; its file and installed apps are left alone.

        Raises:
            DraftError: The source comes from the system config file or the
                built-in default.
        """
        if name in self.lower.sources:
            raise DraftError(f"'{name}' can be disabled but not unregistered")
        entry = self.entry(name)
        if entry is None:
            raise DraftError(f"No source named '{name}'")
        self._entries().remove(entry)
        self.new_files.pop(name, None)

    def enabled(self, name: str) -> bool:
        """Return whether the source ``name`` is enabled in the draft."""
        entry = self.entry(name) or {}
        if 'enabled' in entry:
            return bool(entry['enabled'])
        lower = self.lower.sources.get(name)
        return lower.enabled if lower is not None else True

    def set_enabled(self, name: str, enabled: bool) -> None:
        """Enable or disable the source ``name``, writing only what that needs to the user file."""
        lower = self.lower.sources.get(name)
        entry = self.entry(name)
        if lower is None and entry is None:
            raise DraftError(f"No source named '{name}'")
        if entry is None:
            entry = {'name': name}
            self._entries().append(entry)
        if enabled == (lower.enabled if lower is not None else True):
            entry.pop('enabled', None)
        else:
            entry['enabled'] = enabled
        self._tidy(name)

    def patterns(self, name: str, field_name: str) -> list[str] | None:
        """Return the draft's ``include`` or ``exclude`` patterns of the source ``name``.

        ``include`` is ``None`` when every app is let through.
        """
        entry = self.entry(name) or {}
        lower = self.lower.sources.get(name)
        if field_name in entry:
            value = list(entry[field_name])
        elif lower is not None:
            value = None if field_name == 'include' and lower.include is None else list(getattr(lower, field_name) or [])
        else:
            value = None if field_name == 'include' else []
        if field_name == 'include' and value == ['*']:
            return None
        return value

    def set_patterns(self, name: str, field_name: str, patterns: list[str] | None) -> None:
        """Set the ``include`` or ``exclude`` patterns of the source ``name``.

        Empty ``include`` patterns let every app through: the field is
        dropped, or set to ``['*']`` when a lower place sets ``include``, since
        the user file cannot unset it.
        """
        if field_name not in ('include', 'exclude'):
            raise ValueError(f"Unknown source field '{field_name}'")
        lower = self.lower.sources.get(name)
        entry = self.entry(name)
        if entry is None:
            if lower is None:
                raise DraftError(f"No source named '{name}'")
            entry = {'name': name}
            self._entries().append(entry)
        patterns = list(patterns or [])
        lower_value = None if lower is None else getattr(lower, field_name)
        if not patterns and field_name == 'include':
            if lower_value is not None:
                entry['include'] = ['*']
            else:
                entry.pop('include', None)
        elif not patterns and not lower_value:
            entry.pop(field_name, None)
        else:
            entry[field_name] = patterns
        self._tidy(name)

    def reset_source_field(self, name: str, field_name: str) -> None:
        """Remove the user's value of a field of the lower source ``name``, so the lower value applies."""
        entry = self.entry(name)
        if entry is not None:
            entry.pop(field_name, None)
            self._tidy(name)

    # Plain settings

    def user_value(self, key: str, default=None):
        """Return the user file's value of ``key`` in the draft, or ``default``."""
        return copy.deepcopy(self.values.get(key, default))

    def set_value(self, key: str, value) -> None:
        """Set the user file's value of ``key`` (``HIDDEN_APPS``, ``USER_INVENTORY.exclude``, ``PREFERENCE``)."""
        self.values[key] = copy.deepcopy(value)

    def reset(self, key: str) -> None:
        """Remove the user file's value of ``key``, so the system file or the built-in default applies."""
        self.values.pop(key, None)

    def set_default_manager(self, name: str | None) -> None:
        """Set ``DEFAULT_PACKAGE_MANAGER``; ``None`` is automatic detection.

        Automatic detection writes ``null`` when a lower place sets a manager,
        and removes the user's value otherwise.
        """
        if name is None and self.lower.default_manager is None:
            self.values.pop(DEFAULT_MANAGER, None)
        else:
            self.values[DEFAULT_MANAGER] = name

    def set_elevation_tool(self, tool: str) -> None:
        """Set ``ELEVATION_TOOL`` (``auto``, ``sudo``, or ``doas``).

        ``auto`` removes the user's value when the system file and the
        built-in default say ``auto`` too, and writes ``auto`` otherwise.

        Raises:
            DraftError: ``tool`` is not one of the accepted values.
        """
        if tool not in ut.Config.ELEVATION_TOOLS:
            raise DraftError(f"{ELEVATION} accepts auto, sudo, or doas")
        if tool == 'auto' and self.lower.elevation_tool == 'auto':
            self.values.pop(ELEVATION, None)
        else:
            self.values[ELEVATION] = tool

    # Pins

    def user_pins(self) -> dict[str, str]:
        """Return the pins of the user config file in the draft."""
        return dict(self.values.get(VERSIONS) or {})

    def set_pin(self, app: str, version: str) -> None:
        """Pin ``app`` to ``version`` in the user file.

        Raises:
            DraftError: The version is not a valid version name, or the app
                name holds a dot.
        """
        if '.' in app:
            raise DraftError(f"Cannot pin '{app}' here: app names with a dot need 'aplet conf'")
        try:
            ut.Config._normalize_versions({app: version})
        except (TypeError, ValueError) as exc:
            raise DraftError(ut.error_text(exc)) from exc
        self.values.setdefault(VERSIONS, {})[app] = version

    def remove_pin(self, app: str) -> None:
        """Remove the user's pin of ``app``; a system pin then applies again.

        Raises:
            DraftError: Only the system config file pins ``app``.
        """
        pins = self.values.get(VERSIONS) or {}
        if app not in pins:
            if app in self.lower.pins:
                raise DraftError(
                    f"The system config file pins '{app}': it can be changed but not removed"
                )
            raise DraftError(f"'{app}' is not pinned")
        del pins[app]
