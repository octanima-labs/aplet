"""Comment-preserving edits of an inventory file.

The inventory is a human-authored YAML document. Commands that modify it
(``aplet inv add`` and ``aplet inv rm``) go through :class:`InventoryFile`, which
uses ``ruamel.yaml`` in round-trip mode so comments, blank lines, block scalars,
and entry order survive the edit. Indentation is normalized to the bundled
inventory style on the first edit; later edits are stable. Editors that save
validated text exactly as written, such as the planned TUI, use
:meth:`InventoryFile.install_text` after checking it with
:func:`aplet.check_inventory_text`.

Entries are not validated here: callers validate them with
:class:`~aplet.inventory.AppInventory` before writing, and check
:meth:`InventoryFile.problem` first, since the round-trip writer rejects
repeated keys.
"""

import io
import os
import tempfile
import textwrap
from pathlib import Path

import yaml
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap

from . import utils as ut
from .inventory import repeated_keys_problem


def _round_trip_yaml() -> YAML:
    yaml = YAML()
    yaml.preserve_quotes = True
    yaml.width = 4096
    yaml.indent(mapping=2, sequence=4, offset=2)
    return yaml


class InventoryFile:
    """Round-trip editor for one inventory YAML file.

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

    def add_from_source(self, app_name: str, source_path: str | Path) -> None:
        """Insert ``app_name`` from a single-item source file, keeping its comments.

        A new app is appended to the end of ``apps``. An existing app is
        replaced in its original position.
        """
        source_text = Path(source_path).read_text()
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
        document = _round_trip_yaml().load(self.path.read_text())
        return document if document is not None else CommentedMap()

    @staticmethod
    def _apps(document: CommentedMap) -> CommentedMap:
        apps = document.get('apps')
        if not isinstance(apps, CommentedMap):
            apps = CommentedMap()
            document['apps'] = apps
        apps.fa.set_block_style()
        return apps

    def _dump(self, document: CommentedMap) -> None:
        apps = document.get('apps')
        if isinstance(apps, CommentedMap) and not apps:
            apps.fa.set_flow_style()  # write `apps: {}` so the file still loads as a mapping
        buffer = io.StringIO()
        _round_trip_yaml().dump(document, buffer)
        self.path.write_text(buffer.getvalue())
