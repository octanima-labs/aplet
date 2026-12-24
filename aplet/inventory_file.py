"""Comment-preserving edits of an inventory file.

The inventory is a human-authored YAML document, and every edit keeps it so.

- ``aplet inv add`` and ``aplet inv rm`` go through :class:`InventoryFile`'s
  round-trip methods (:meth:`InventoryFile.add_from_source`,
  :meth:`InventoryFile.remove`), which use ``ruamel.yaml`` so comments, blank
  lines, block scalars, and entry order survive. Indentation is normalized to
  the bundled inventory style on the first such edit; later edits are stable.
- Editors that change one entry (the TUI's app editor, renames) use the text
  functions of this module: :func:`entry_text`, :func:`put_entry`,
  :func:`remove_entry`, :func:`rename_entry`, and :func:`rename_dependency`.
  They locate entries through the YAML node marks and splice lines, so every
  line outside the changed entry stays byte for byte. :class:`EntryBlocks`
  does the same inside one entry, one top-level key at a time.

Every write replaces the file atomically (:meth:`InventoryFile.install_text`),
so readers never see a partial file, and keeps the file's line endings.

Entries are not validated here: callers validate them with
:class:`~aplet.inventory.AppInventory` or :func:`aplet.check_inventory_text`
before writing, and check :meth:`InventoryFile.problem` first, since a file
that repeats an app cannot be edited safely.
"""

import io
import os
import tempfile
import textwrap
from dataclasses import dataclass
from pathlib import Path

import yaml
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap

from . import utils as ut
from .inventory import repeated_keys_problem

ENTRY_KEY_ORDER = (
    'description', 'homepage', 'candidate', 'category', 'tags', 'dependencies', 'provides', 'commands',
    'version_check', 'preference', 'versions', 'default_version', 'managers', 'installers', 'uninstallers', 'post_install',
    'probes',
)
"""Canonical order of the keys of an inventory entry; new keys are inserted following it."""


def _round_trip_yaml() -> YAML:
    yaml = YAML()
    yaml.preserve_quotes = True
    yaml.width = 4096
    yaml.indent(mapping=2, sequence=4, offset=2)
    return yaml


class _FieldDumper(yaml.SafeDumper):
    """Dump entry fields in the bundled inventory style: flow lists of scalars, empty nulls."""


def _represent_none(dumper, _value):
    return dumper.represent_scalar('tag:yaml.org,2002:null', '')


def _represent_list(dumper, value):
    flow = all(isinstance(item, (str, int, float, bool)) for item in value)
    return dumper.represent_sequence('tag:yaml.org,2002:seq', value, flow_style=flow)


def _represent_str(dumper, value):
    style = '|' if '\n' in value else None
    return dumper.represent_scalar('tag:yaml.org,2002:str', value, style=style)


_FieldDumper.add_representer(type(None), _represent_none)
_FieldDumper.add_representer(list, _represent_list)
_FieldDumper.add_representer(str, _represent_str)


def dump_field(key: str, value) -> str:
    """Return ``key: value`` as YAML text in the bundled inventory style.

    Lists of scalars are written in flow style (``tags: [cli, essential]``),
    mappings in block style, multi-line text as a ``|`` block, and null
    mapping values as nothing (``'20':``). The text ends with a newline.
    """
    return yaml.dump(
        {key: value}, Dumper=_FieldDumper, sort_keys=False, default_flow_style=False,
        allow_unicode=True, width=4096,
    )


def format_key(name: str) -> str:
    """Return ``name`` as a YAML mapping key: plain when it reads back as itself, quoted otherwise."""
    text = dump_field(name, None).rstrip('\n')
    return text[:-1] if text.endswith(':') else text


# Text layout


def _indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(' '))


def _is_blank(line: str) -> bool:
    return not line.strip()


def _is_comment(line: str) -> bool:
    return line.lstrip(' ').startswith('#')


@dataclass(frozen=True)
class EntrySpan:
    """Where one key of a block mapping sits in a text.

    Attributes:
        name: The key, as text.
        start: 0-based first line, the comment lines right above the key
            included.
        key: 0-based line of the key.
        end: 0-based line after the entry. Trailing blank lines and comment
            lines no deeper than the key belong to what follows.
        column: Column of the key.
        key_end: Column right after the key token (quotes included).
    """

    name: str
    start: int
    key: int
    end: int
    column: int
    key_end: int


def _spans(lines: list[str], pairs, region_start: int, region_end: int) -> list[EntrySpan]:
    """Split the lines of a block mapping into one span per key.

    Lines between two spans (blank lines, comments not right above a key)
    belong to neither.

    Args:
        lines: The text's lines, without line endings.
        pairs: ``(key_node, value_node)`` of the mapping, in order.
        region_start: 0-based first line the mapping may claim (the line
            after its parent key).
        region_end: 0-based line after the mapping's last content.
    """
    keys = [(str(key_node.value), key_node) for key_node, _ in pairs]
    spans: list[EntrySpan] = []
    previous_end = region_start
    for index, (name, key_node) in enumerate(keys):
        line, column = key_node.start_mark.line, key_node.start_mark.column
        start = line
        while start > previous_end and _is_comment(lines[start - 1]) and _indent_of(lines[start - 1]) == column:
            start -= 1
        end = keys[index + 1][1].start_mark.line if index + 1 < len(keys) else region_end
        while end > line + 1 and (_is_blank(lines[end - 1]) or (_is_comment(lines[end - 1]) and _indent_of(lines[end - 1]) <= column)):
            end -= 1
        spans.append(EntrySpan(name, start, line, end, column, key_node.end_mark.column))
        previous_end = end
    return spans


@dataclass(frozen=True)
class _Layout:
    lines: list[str]
    apps_line: int | None
    apps_style: str  # 'block', 'flow', 'empty' (null or {}), or 'missing'
    entries: dict[str, EntrySpan]
    apps_end: int
    column: int


def _layout(text: str) -> _Layout:
    lines = text.split('\n')
    root = ut.Yaml.compose(text)
    apps_key = apps = None
    if isinstance(root, yaml.MappingNode):
        for key_node, value_node in root.value:
            if isinstance(key_node, yaml.ScalarNode) and key_node.value == 'apps':
                apps_key, apps = key_node, value_node
    if apps_key is None:
        return _Layout(lines, None, 'missing', {}, len(lines), 2)
    apps_line = apps_key.start_mark.line
    apps_end = len(lines)
    for index in range(apps_line + 1, len(lines)):
        line = lines[index]
        if not _is_blank(line) and not _is_comment(line) and _indent_of(line) == 0:
            apps_end = index
            break
    if isinstance(apps, yaml.MappingNode) and apps.value and not apps.flow_style:
        spans = _spans(lines, apps.value, apps_line + 1, apps_end)
        return _Layout(lines, apps_line, 'block', {span.name: span for span in spans}, apps_end, spans[0].column)
    empty = (isinstance(apps, yaml.ScalarNode) and apps.tag.endswith(':null')) or (
        isinstance(apps, yaml.MappingNode) and not apps.value
    )
    return _Layout(lines, apps_line, 'empty' if empty else 'flow', {}, apps_end, 2)


def _dedent(lines: list[str], column: int) -> list[str]:
    return [line[min(column, _indent_of(line)):] for line in lines]


def _indent_lines(lines: list[str], column: int) -> list[str]:
    prefix = ' ' * column
    return [prefix + line if line.strip() else line for line in lines]


def _indent(text: str, column: int) -> list[str]:
    return _indent_lines(text.rstrip('\n').split('\n'), column)


def _to_block_apps(text: str) -> str:
    """Rewrite a flow-style ``apps`` mapping in block style (rare: hand-written ``apps: {a: {}}``)."""
    document = _round_trip_yaml().load(text)
    document['apps'].fa.set_block_style()
    buffer = io.StringIO()
    _round_trip_yaml().dump(document, buffer)
    return buffer.getvalue()


def entry_names(text: str) -> list[str]:
    """Return the app names of inventory ``text``, in file order."""
    return list(_layout(text).entries)


def entry_text(text: str, name: str) -> str | None:
    """Return the entry ``name`` of inventory ``text``, or ``None`` when it is not defined.

    The entry starts with the comment lines right above it and is dedented so
    its key is at column 0. It ends with a newline.
    """
    layout = _layout(text)
    if layout.apps_style == 'flow':
        layout = _layout(_to_block_apps(text))
    span = layout.entries.get(name)
    if span is None:
        return None
    return '\n'.join(_dedent(layout.lines[span.start:span.end], span.column)) + '\n'


def put_entry(text: str, name: str, entry: str) -> str:
    """Return inventory ``text`` with the entry ``name`` replaced in place, or appended when new.

    Args:
        text: Inventory text.
        name: App name the entry replaces; the entry text may define another
            name (a rename).
        entry: The entry as :func:`entry_text` returns it: key at column 0,
            comment lines above it included.
    """
    layout = _layout(text)
    if layout.apps_style == 'flow':
        layout = _layout(_to_block_apps(text))
    lines = list(layout.lines)
    span = layout.entries.get(name)
    if span is not None:
        lines[span.start:span.end] = _indent(entry, span.column)
        return '\n'.join(lines)
    if layout.apps_style == 'missing':
        body = text if text.endswith('\n') or not text else text + '\n'
        return body + 'apps:\n' + '\n'.join(_indent(entry, 2)) + '\n'
    if layout.apps_style == 'empty':
        lines[layout.apps_line] = 'apps:'
        lines[layout.apps_line + 1:layout.apps_line + 1] = _indent(entry, 2)
        return '\n'.join(lines)
    last = list(layout.entries.values())[-1]
    lines[last.end:last.end] = _indent(entry, layout.column)
    return '\n'.join(lines)


def remove_entry(text: str, name: str) -> str:
    """Return inventory ``text`` without the entry ``name`` and the comment lines right above it.

    Raises:
        KeyError: ``text`` does not define ``name``.
    """
    layout = _layout(text)
    if layout.apps_style == 'flow':
        layout = _layout(_to_block_apps(text))
    span = layout.entries.get(name)
    if span is None:
        raise KeyError(name)
    lines = list(layout.lines)
    del lines[span.start:span.end]
    if len(layout.entries) == 1:
        lines[layout.apps_line] = 'apps: {}'
    return '\n'.join(lines)


def rename_entry(text: str, old: str, new: str) -> str:
    """Return inventory ``text`` with the key of the entry ``old`` changed to ``new``; nothing else changes.

    Raises:
        KeyError: ``text`` does not define ``old``.
    """
    layout = _layout(text)
    if layout.apps_style == 'flow':
        layout = _layout(_to_block_apps(text))
    span = layout.entries.get(old)
    if span is None:
        raise KeyError(old)
    lines = list(layout.lines)
    line = lines[span.key]
    lines[span.key] = line[:span.column] + format_key(new) + line[span.key_end:]
    return '\n'.join(lines)


def rename_dependency(text: str, old: str, new: str) -> tuple[str, list[str]]:
    """Return inventory ``text`` with every dependency on ``old`` renamed to ``new``, and the apps changed.

    Only the ``dependencies`` field of those apps is rewritten.
    """
    changed: list[str] = []
    for name in entry_names(text):
        blocks = EntryBlocks(entry_text(text, name))
        dependencies = blocks.data().get('dependencies')
        if isinstance(dependencies, list) and old in dependencies:
            blocks.set_value('dependencies', [new if item == old else item for item in dependencies])
            text = put_entry(text, name, blocks.render())
            changed.append(name)
    return text, changed


class EntryBlocks:
    """One inventory entry split into its top-level keys, for edits that keep every untouched line.

    Each key's block holds the comment lines right above the key, the key,
    and its value, as written. Rendering joins the blocks again, so a block
    that was not replaced comes out byte for byte.

    Args:
        text: The entry as :func:`entry_text` returns it, or ``name: {}``
            for a new app.

    Raises:
        yaml.YAMLError: The text is not valid YAML.
        ValueError: The text does not define exactly one entry.
    """

    def __init__(self, text: str):
        lines = text.rstrip('\n').split('\n')
        root = ut.Yaml.compose(text)
        if not isinstance(root, yaml.MappingNode) or len(root.value) != 1:
            raise ValueError('An entry must define exactly one app')
        key_node, value = root.value[0]
        self.name = str(key_node.value)
        key_line = key_node.start_mark.line
        self.header = lines[:key_line]
        self.blocks: dict[str, list[str]] = {}
        self.indent = 2
        if isinstance(value, yaml.MappingNode) and value.value and not value.flow_style:
            spans = _spans(lines, value.value, key_line + 1, len(lines))
            self.indent = spans[0].column
            self._key_line = lines[key_line]
            for index, span in enumerate(spans):
                # Lines up to the next key's span (blank lines, stray comments) stay with this block.
                end = spans[index + 1].start if index + 1 < len(spans) else len(lines)
                block = lines[span.start:end]
                if index + 1 == len(spans):
                    while block and not block[-1].strip():
                        block.pop()
                self.blocks[span.name] = _dedent(block, span.column)
        else:
            self._key_line = f"{format_key(self.name)}:"
            data = ut.Yaml.loads(text)[self.name]
            for key, field_value in (data or {}).items() if isinstance(data, dict) else ():
                self.blocks[str(key)] = dump_field(str(key), field_value).rstrip('\n').split('\n')
        self._initial = self.render()

    @classmethod
    def new(cls, name: str) -> 'EntryBlocks':
        """Return an empty entry called ``name``."""
        return cls(f"{format_key(name)}: {{}}\n")

    def rename(self, name: str) -> None:
        """Change the entry's key to ``name``, keeping a comment on the key line."""
        _key, _colon, rest = self._key_line.partition(':')
        prefix = self._key_line[:len(self._key_line) - len(self._key_line.lstrip(' '))]
        self._key_line = f"{prefix}{format_key(name)}:{rest}"
        self.name = name

    def keys(self) -> list[str]:
        """Return the entry's keys, in order."""
        return list(self.blocks)

    def block_text(self, key: str) -> str:
        """Return the block of ``key`` (comment lines above it included) at column 0, or ``''``.

        Blank lines that separate the block from the next key are left out;
        replacing the block keeps them.
        """
        block = self.blocks.get(key)
        if not block:
            return ''
        return '\n'.join(block[:len(block) - self._trailing_blanks(block)]) + '\n'

    @staticmethod
    def _trailing_blanks(block: list[str]) -> int:
        count = 0
        while count < len(block) and not block[len(block) - 1 - count].strip():
            count += 1
        return count

    def _replace(self, key: str, lines: list[str]) -> None:
        block = self.blocks.get(key)
        if block is None:
            self._insert(key, lines)
            return
        self.blocks[key] = lines + [''] * self._trailing_blanks(block)

    def set_block(self, key: str, text: str | None) -> None:
        """Replace the block of ``key`` with ``text`` as written; ``None`` or blank text removes the key."""
        if text is None or not text.strip():
            self.blocks.pop(key, None)
            return
        self._replace(key, text.rstrip('\n').split('\n'))

    def set_value(self, key: str, value) -> None:
        """Set ``key`` to ``value``, rewriting only that block; ``None`` removes the key.

        Setting the value the entry already holds changes nothing, so the
        block keeps its formatting and comments. A replaced block keeps the
        comment lines above its key.
        """
        if value is None:
            self.blocks.pop(key, None)
            return
        current = self.data()
        if key in current and current[key] == value:
            return
        lines = dump_field(key, value).rstrip('\n').split('\n')
        comments = []
        for line in self.blocks.get(key, ()):
            if not _is_comment(line) or _indent_of(line) != 0:
                break
            comments.append(line)
        self._replace(key, comments + lines)

    def _insert(self, key: str, lines: list[str]) -> None:
        """Add a new key at its canonical position among the existing keys (unknown keys last)."""
        order = {name: index for index, name in enumerate(ENTRY_KEY_ORDER)}
        rank = order.get(key, len(order))
        items = list(self.blocks.items())
        position = len(items)
        for index, (existing, _) in enumerate(items):
            if order.get(existing, len(order)) > rank:
                position = index
                break
        if position > 0:
            # The blank lines that separated the previous key from the next now follow the new key.
            previous_key, previous = items[position - 1]
            blanks = self._trailing_blanks(previous)
            if blanks:
                items[position - 1] = (previous_key, previous[:len(previous) - blanks])
                lines = lines + [''] * blanks
        items.insert(position, (key, lines))
        self.blocks = dict(items)

    def render(self) -> str:
        """Return the entry text, key at column 0, ending with a newline."""
        if not self.blocks:
            key = self._key_line.split(':', 1)[0] if ':' in self._key_line else format_key(self.name)
            return '\n'.join([*self.header, f"{key}: {{}}"]) + '\n'
        body = [line for block in self.blocks.values() for line in _indent_lines(block, self.indent)]
        key_line = self._key_line
        if ':' in key_line and key_line.split(':', 1)[1].strip().startswith(('{', '~', 'null')):
            key_line = key_line.split(':', 1)[0] + ':'
        return '\n'.join([*self.header, key_line, *body]) + '\n'

    @property
    def dirty(self) -> bool:
        """Whether the rendered entry differs from the text it was built from."""
        return self.render() != self._initial

    def data(self) -> dict:
        """Return the entry's loaded value (``{}`` for an empty entry).

        Raises:
            yaml.YAMLError: A replaced block made the entry invalid YAML.
        """
        loaded = ut.Yaml.loads(self.render())
        value = loaded.get(self.name) if isinstance(loaded, dict) else None
        return value if isinstance(value, dict) else {}


class InventoryFile:
    """Editor for one inventory YAML file.

    Args:
        path: Inventory file to edit.
    """

    HEADER = '### APLET INVENTORY ###'

    def __init__(self, path: str | Path):
        self.path = Path(path)

    @classmethod
    def create(cls, path: str | Path) -> 'InventoryFile':
        """Create an empty inventory file with the Aplet header.

        Parent directories are created as needed.

        Raises:
            FileExistsError: ``path`` already exists.
        """
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open('x', encoding='utf-8') as handle:
            handle.write(cls.initial_text())
        return cls(target)

    @classmethod
    def initial_text(cls) -> str:
        """Return the contents of a new, empty inventory file."""
        return f'{cls.HEADER}\napps: {{}}\n'

    @classmethod
    def install_text(cls, path: str | Path, text: str, *, create_only: bool = False) -> 'InventoryFile':
        """Replace ``path`` with ``text`` exactly as given, atomically.

        The text is written to a temporary file in the same directory, which
        then replaces the target, so readers never see a partial file. Parent
        directories are created as needed.

        Args:
            path: Inventory file to write.
            text: Complete file contents; no reformatting is applied.
            create_only: Refuse to replace a file that already exists, for
                example one created while the user was editing.

        Raises:
            FileExistsError: ``create_only`` is true and ``path`` exists.
        """
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=target.parent, prefix=f'.{target.name}.', suffix='.tmp')
        try:
            with os.fdopen(descriptor, 'w', encoding='utf-8', newline='') as handle:
                handle.write(text)
            if target.exists():
                if create_only:
                    raise FileExistsError(f"'{target}' was created while it was being edited")
                os.chmod(temporary, target.stat().st_mode & 0o7777)
            else:
                umask = os.umask(0)
                os.umask(umask)
                os.chmod(temporary, 0o666 & ~umask)
            if create_only:
                # link() fails when the target appeared meanwhile, unlike replace().
                try:
                    os.link(temporary, target)
                except OSError as exc:
                    if isinstance(exc, FileExistsError) or target.exists():
                        raise FileExistsError(f"'{target}' was created while it was being edited") from exc
                    os.replace(temporary, target)  # file system without hard links
            else:
                os.replace(temporary, target)
        finally:
            Path(temporary).unlink(missing_ok=True)
        return cls(target)

    def read_text(self) -> str:
        """Return the file's text with ``\\n`` line endings; a missing file reads as :meth:`initial_text`."""
        if not self.path.exists():
            return self.initial_text()
        return self.path.read_bytes().decode('utf-8').replace('\r\n', '\n')

    def write_text(self, text: str) -> None:
        """Replace the file with ``text`` atomically, keeping the file's ``\\r\\n`` line endings when it uses them.

        ``text`` uses ``\\n`` line endings, as :meth:`read_text` returns them.
        The file and its parent directories are created when missing.
        """
        if self.path.exists() and b'\r\n' in self.path.read_bytes():
            text = text.replace('\n', '\r\n')
        self.install_text(self.path, text)

    def problem(self) -> str | None:
        """Return why the file cannot be edited safely, or ``None``.

        The round-trip writer rejects repeated keys, so an app defined more
        than once or a key repeated anywhere is reported here, with its
        lines, before any edit. A missing file has no problem; unreadable or
        invalid YAML is left to the edit itself.
        """
        if not self.path.exists():
            return None
        try:
            document = ut.Yaml.document(self.path.read_text(encoding='utf-8'))
        except (OSError, UnicodeDecodeError, yaml.YAMLError):
            return None
        return repeated_keys_problem(document)

    def app_names(self) -> list[str]:
        """Return the app names defined in the file, or an empty list when it does not exist."""
        if not self.path.exists():
            return []
        apps = self._load().get('apps')
        return list(apps) if isinstance(apps, dict) else []

    def entry_text(self, name: str) -> str | None:
        """Return the entry ``name`` with the comment lines above it (see :func:`entry_text`), or ``None``."""
        if not self.path.exists():
            return None
        return entry_text(self.read_text(), name)

    def add_from_source(self, app_name: str, source_path: str | Path) -> None:
        """Insert ``app_name`` from a single-item source file, keeping its comments.

        A new app is appended to the end of ``apps``. An existing app is
        replaced in its original position.
        """
        source_text = Path(source_path).read_text(encoding='utf-8')
        # Load the item nested under `apps:` so its comments keep the right column.
        source = _round_trip_yaml().load('apps:\n' + textwrap.indent(source_text, '  '))
        source_apps = source['apps']
        document = self._load()
        apps = self._apps(document)
        apps[app_name] = source_apps[app_name]
        # ruamel attaches comments that precede the first key of an entry to the
        # parent mapping, so replace that attachment too.
        key_comment = source_apps.ca.items.get(app_name)
        if key_comment is not None:
            apps.ca.items[app_name] = key_comment
        else:
            apps.ca.items.pop(app_name, None)
        self._dump(document)

    def remove(self, app_name: str) -> None:
        """Remove ``app_name`` from ``apps``, keeping the rest of the document."""
        document = self._load()
        apps = self._apps(document)
        if app_name not in apps:
            raise KeyError(app_name)
        del apps[app_name]
        self._dump(document)

    def _load(self) -> CommentedMap:
        document = _round_trip_yaml().load(self.path.read_text(encoding='utf-8'))
        return document if document is not None else CommentedMap()

    @staticmethod
    def _apps(document: CommentedMap) -> CommentedMap:
        apps = document.get('apps')
        if not isinstance(apps, CommentedMap):
            apps = CommentedMap()
            document['apps'] = apps
        apps.fa.set_block_style()
        return apps

    @staticmethod
    def render(document: CommentedMap) -> str:
        """Return a round-trip document as text (an empty ``apps`` is written as ``apps: {}``)."""
        apps = document.get('apps')
        if isinstance(apps, CommentedMap) and not apps:
            apps.fa.set_flow_style()  # write `apps: {}` so the file still loads as a mapping
        buffer = io.StringIO()
        _round_trip_yaml().dump(document, buffer)
        return buffer.getvalue()

    def _dump(self, document: CommentedMap) -> None:
        self.write_text(self.render(document))


def editable_layers(inventory) -> dict[str, str | None]:
    """Tell, for each loaded layer, whether the TUI may edit its file.

    The user inventory is editable, even before its file exists. A source is
    editable when only the user config file declares it, it loaded, it is
    not the built-in inventory, and Aplet can write its file and directory
    (an atomic write replaces the file through its directory).

    Args:
        inventory: The loaded :class:`~aplet.inventory.AppInventory`.

    Returns:
        Layer name to ``None`` when editable, or the reason it is read-only.
    """
    values, lower = ut.Config.user_values()
    own = {entry.get('name') for entry in values.get(ut.Config.SOURCES_KEY) or ()} - set(lower)
    result: dict[str, str | None] = {}
    for layer in inventory.layers:
        if layer.name == ut.Config.USER_LAYER:
            result[layer.name] = _write_problem(layer.path, missing_ok=True)
        elif layer.read_only:
            result[layer.name] = 'the built-in inventory is read-only'
        elif layer.name not in own:
            result[layer.name] = 'it is declared by the system config file or the built-in default'
        elif not layer.loaded:
            result[layer.name] = 'its file is missing' if layer.status == 'missing' else 'its file is not a usable inventory'
        else:
            result[layer.name] = _write_problem(layer.path)
    return result


def _write_problem(path: Path, *, missing_ok: bool = False) -> str | None:
    if path.exists():
        if not os.access(path, os.W_OK):
            return 'its file cannot be written'
        directory = path.parent
    elif missing_ok:
        directory = path.parent
        while not directory.exists() and directory.parent != directory:
            directory = directory.parent
    else:
        return 'its file is missing'
    if not os.access(directory, os.W_OK):
        return 'its directory cannot be written'
    return None
