"""The app entry being edited in the TUI's app editor (no Textual imports).

:class:`EntryDraft` wraps :class:`~aplet.inventory_file.EntryBlocks`: form
fields rewrite only their own key, and YAML sections replace their key's block
as typed, so every untouched field keeps its text and comments. Each change is
validated with the loader's rules, and errors are kept per section and field
for the editor to highlight.
"""

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from .. import utils as ut
from ..inventory_file import EntryBlocks

GENERAL = 'General'
VERSIONS = 'Versions'
OTHER = 'Other'
YAML_SECTIONS = {
    'Managers': 'managers',
    'Installers': 'installers',
    'Uninstallers': 'uninstallers',
    'Post-install': 'post_install',
    'Probes': 'probes',
}
SECTIONS = (GENERAL, VERSIONS, *YAML_SECTIONS, OTHER)

TEXT_FIELDS = ('description', 'homepage', 'candidate')
TOKEN_FIELDS = ('category', 'tags', 'dependencies', 'provides', 'commands', 'preference')
VERSION_CHECK = 'version_check'
GENERAL_FIELDS = (*TEXT_FIELDS, *TOKEN_FIELDS, VERSION_CHECK)
KNOWN_KEYS = frozenset((*GENERAL_FIELDS, 'versions', 'default_version', *YAML_SECTIONS.values()))
NAME = 'name'
ENTRY = None  # field of errors that concern the whole section

_SECTION_OF_KEY = {
    **{key: GENERAL for key in GENERAL_FIELDS},
    'versions': VERSIONS,
    'default_version': VERSIONS,
    **{key: section for section, key in YAML_SECTIONS.items()},
}
_KIND_SECTIONS = (
    (re.compile(r"' (manager|probe manager) '|uses the removed manager"), None),
    (re.compile(r"' installer '"), 'Installers'),
    (re.compile(r"' uninstaller '"), 'Uninstallers'),
    (re.compile(r"' post-install '"), 'Post-install'),
    (re.compile(r"' probe '"), 'Probes'),
    (re.compile(r"' version '"), VERSIONS),
)
_FIELD = re.compile(r"field '(\w+)'")


def field_of(message: str) -> tuple[str, str | None]:
    """Return the editor section and field a loader error is about.

    Args:
        message: The text of a ``parse_app_item`` error.

    Returns:
        ``(section, field)``: ``field`` is an entry key (``'homepage'``), the
        name field (``'name'``), or ``None`` for the section as a whole.
        Messages that name no known field belong to ``General`` as a whole,
        shown as a banner.
    """
    if 'invalid name' in message:
        return GENERAL, NAME
    if 'cannot depend on itself' in message:
        return GENERAL, 'dependencies'
    if 'invalid preference entries' in message:
        return GENERAL, 'preference'
    if 'probe manager' in message:
        return 'Probes', ENTRY
    for pattern, section in _KIND_SECTIONS:
        if pattern.search(message):
            return (section or 'Managers'), ('versions' if section == VERSIONS else ENTRY)
    match = _FIELD.search(message)
    if match and match.group(1) in _SECTION_OF_KEY:
        key = match.group(1)
        section = _SECTION_OF_KEY[key]
        return section, (key if section in (GENERAL, VERSIONS) else ENTRY)
    return GENERAL, ENTRY


@dataclass(frozen=True)
class FieldError:
    """An error shown in the editor.

    Attributes:
        section: Editor section.
        field: Entry key, ``'name'``, or ``None`` for the section as a whole.
        message: The reason, ready to show.
        line: 1-based line in the section's text, for YAML sections.
    """

    section: str
    field: str | None
    message: str
    line: int | None = None


class EntryDraft:
    """One app entry being created or edited.

    Args:
        inventory: The loaded catalog, whose validation rules apply.
        text: The entry as :func:`~aplet.inventory_file.entry_text` returns
            it, or ``None`` for a new app.
        layer: Name of the inventory the save writes to.
        path: File of that inventory.
        copied_from: Layer the entry was copied from, for a copy that the
            save adds to the user inventory as an override.
        file_names: Apps the target file defines, to refuse a new app's name
            and to count dependencies as defined.
    """

    def __init__(
        self,
        inventory,
        text: str | None,
        *,
        layer: str,
        path: Path,
        copied_from: str | None = None,
        file_names: list[str] | tuple[str, ...] = (),
    ):
        self.inventory = inventory
        self.layer = layer
        self.path = Path(path)
        self.copied_from = copied_from
        self.new = text is None
        self.blocks = EntryBlocks.new('') if text is None else EntryBlocks(text)
        self.original_name = None if self.new else self.blocks.name
        self.file_names = tuple(file_names)
        self.original_text = None if text is None else text
        self._pending: dict[str, str] = {}  # section -> invalid text kept as typed
        self._field_errors: dict[tuple[str, str | None], FieldError] = {}
        self._entry_errors: list[FieldError] = []
        self.validate()

    # Reading

    @property
    def name(self) -> str:
        return self.blocks.name

    @property
    def dirty(self) -> bool:
        """Whether the draft differs from what it was opened on (a copy is a change by itself)."""
        if self.new or self.copied_from is not None:
            return True
        return self.blocks.dirty or bool(self._pending)

    @property
    def edited(self) -> bool:
        """Whether the user changed anything, so leaving should ask first (an untouched copy has nothing to lose)."""
        if self.new:
            return bool(self.name) or bool(self.blocks.blocks) or bool(self._pending)
        return self.blocks.dirty or bool(self._pending)

    def data(self) -> dict:
        """Return the entry's current value."""
        try:
            return self.blocks.data()
        except yaml.YAMLError:
            return {}

    def value(self, key: str):
        """Return the current value of ``key``, or ``None``."""
        return self.data().get(key)

    def render(self) -> str:
        """Return the entry text the save writes."""
        return self.blocks.render()

    def section_text(self, section: str) -> str:
        """Return the YAML text of a YAML section (``Managers``… or ``Other``), as typed when invalid."""
        if section in self._pending:
            return self._pending[section]
        if section == OTHER:
            return ''.join(self.blocks.block_text(key) for key in self.other_keys())
        return self.blocks.block_text(YAML_SECTIONS[section])

    def other_keys(self) -> list[str]:
        """Return the entry's keys that the editor has no field for, in order."""
        return [key for key in self.blocks.keys() if key not in KNOWN_KEYS]

    # Errors

    @property
    def errors(self) -> list[FieldError]:
        """Every current error: field errors first, then whole-entry errors."""
        return [*self._field_errors.values(), *self._entry_errors]

    @property
    def valid(self) -> bool:
        return not self.errors

    def error_for(self, section: str, field: str | None = ENTRY) -> FieldError | None:
        """Return the first error of ``field`` in ``section`` (``None`` for section-wide errors)."""
        for error in self.errors:
            if error.section == section and error.field == field:
                return error
        return None

    def sections_with_errors(self) -> set[str]:
        return {error.section for error in self.errors}

    # Editing

    def set_name(self, name: str) -> None:
        """Set the name of a new app."""
        name = name.strip()
        if name != self.name:
            self.blocks.rename(name)
            self.validate()

    def set_field(self, key: str, value) -> None:
        """Set a General or Versions field from the form; ``''``, ``[]``, and ``None`` clear it."""
        if value in ('', [], {}, None):
            value = None
        problem = self.inventory.check_field(self.name or '_', key, value)
        section = _SECTION_OF_KEY.get(key, GENERAL)
        self._field_errors.pop((section, key), None)
        if problem is not None:
            self._field_errors[(section, key)] = FieldError(section, key, problem)
        else:
            self.blocks.set_value(key, value)
        self.validate()

    def version_check_parts(self) -> tuple[str, str]:
        """Return the ``version_check`` command and pattern for the form; empty strings when not set."""
        value = self.value(VERSION_CHECK)
        if isinstance(value, dict):
            command, pattern = value.get('cmd'), value.get('pattern')
            return (command if isinstance(command, str) else '', pattern if isinstance(pattern, str) else '')
        return (value if isinstance(value, str) else '', '')

    def set_version_check(self, command: str, pattern: str) -> None:
        """Set ``version_check`` from the form: the command alone, ``{cmd, pattern}`` with a pattern, or nothing.

        A pattern without a command keeps the mapping, so the loader reports
        the missing command.
        """
        command, pattern = command.strip(), pattern.strip()
        if pattern:
            value = {'cmd': command, 'pattern': pattern} if command else {'pattern': pattern}
        else:
            value = command or None
        self.set_field(VERSION_CHECK, value)

    def set_versions(self, rows: list[tuple[str, object]]) -> None:
        """Set ``versions`` from the table rows ``(name, value)``; ``value`` is ``None`` for an empty value."""
        names = [name for name, _ in rows]
        duplicates = sorted({name for name in names if names.count(name) > 1})
        self._field_errors.pop((VERSIONS, 'versions'), None)
        if any(not name for name in names):
            self._field_errors[(VERSIONS, 'versions')] = FieldError(VERSIONS, 'versions', 'Every version needs a name')
        elif duplicates:
            self._field_errors[(VERSIONS, 'versions')] = FieldError(
                VERSIONS, 'versions', f"The version '{duplicates[0]}' is declared twice",
            )
        else:
            self.set_field('versions', {name: value for name, value in rows} or None)
            return
        self.validate()

    def set_section_text(self, section: str, text: str) -> None:
        """Replace a YAML section with ``text`` as typed; invalid text is kept and reported, not applied."""
        problem = self._section_problem(section, text)
        self._field_errors = {k: v for k, v in self._field_errors.items() if k[0] != section}
        if problem is not None:
            self._pending[section] = text
            self._field_errors[(section, ENTRY)] = problem
            self.validate()
            return
        self._pending.pop(section, None)
        if section == OTHER:
            for key in self.other_keys():
                self.blocks.set_block(key, None)
            for key, block in self._split_other(text):
                self.blocks.set_block(key, block)
        else:
            self.blocks.set_block(YAML_SECTIONS[section], text)
        self.validate()

    def _section_problem(self, section: str, text: str) -> FieldError | None:
        if not text.strip():
            return None
        try:
            document = ut.Yaml.document(text)
        except yaml.YAMLError as exc:
            mark = getattr(exc, 'problem_mark', None)
            reason = getattr(exc, 'problem', None) or str(exc)
            return FieldError(section, ENTRY, f"Invalid YAML: {reason}", mark.line + 1 if mark else None)
        if document.duplicates:
            duplicate = document.duplicates[0]
            where = f" in '{'.'.join(map(str, duplicate.path))}'" if duplicate.path else ''
            lines = ', '.join(map(str, duplicate.lines))
            return FieldError(
                section, ENTRY, f"The key '{duplicate.key}'{where} is repeated at lines {lines}", duplicate.lines[-1],
            )
        data = document.data
        if not isinstance(data, dict):
            expected = 'keys the editor has no field for' if section == OTHER else f"'{YAML_SECTIONS[section]}:'"
            return FieldError(section, ENTRY, f"This section must be a mapping starting with {expected}")
        if section == OTHER:
            known = [str(key) for key in data if str(key) in KNOWN_KEYS]
            if known:
                return FieldError(section, ENTRY, f"'{known[0]}' has its own section; move it there")
            return None
        key = YAML_SECTIONS[section]
        extra = [str(name) for name in data if name != key]
        if extra:
            return FieldError(section, ENTRY, f"This section defines only '{key}'; '{extra[0]}' belongs elsewhere")
        return None

    @staticmethod
    def _split_other(text: str) -> list[tuple[str, str]]:
        blocks = EntryBlocks('_:\n' + '\n'.join('  ' + line if line.strip() else line for line in text.rstrip('\n').split('\n')) + '\n')
        return [(key, blocks.block_text(key)) for key in blocks.keys()]

    # Validation

    def validate(self) -> list[FieldError]:
        """Check the name and the whole entry with the loader's rules; return every error."""
        errors: list[FieldError] = []
        name = self.name
        if self.new:
            if not name:
                errors.append(FieldError(GENERAL, NAME, 'The app needs a name'))
            elif '@' in name:
                errors.append(FieldError(GENERAL, NAME, "App names cannot contain '@'"))
            elif name in self.file_names:
                errors.append(FieldError(GENERAL, NAME, f"{self.target_label()} already defines '{name}'"))
        if name and not self._pending:
            try:
                self.inventory.parse_app_item(name, self.data())
            except (TypeError, ValueError) as exc:
                message = ut.error_text(exc)
                section, field = field_of(message)
                if (section, field) not in self._field_errors:
                    errors.append(FieldError(section, field, message))
        self._entry_errors = errors
        return self.errors

    def save_problems(self, file_names: list[str]) -> list[FieldError]:
        """Return what blocks the save besides :attr:`errors`: dependencies no inventory defines.

        Args:
            file_names: Apps the target file defines now.
        """
        missing = self.inventory.undefined_dependencies(self.value('dependencies') or [], file_names)
        if not missing:
            return []
        names = ', '.join(f"'{name}'" for name in missing)
        return [FieldError(GENERAL, 'dependencies', f"No inventory defines {names}")]

    def target_label(self) -> str:
        return 'Your user inventory' if self.layer == ut.Config.USER_LAYER else f"The inventory '{self.layer}'"
