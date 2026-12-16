"""Per-app install state stored outside the inventory.

Aplet records whether each app is installed in ``state.yml`` inside the
platform's user state directory (``~/.local/state/aplet`` on Linux). The file is
machine-written and keyed by app name, so the recorded state applies to
whichever inventory layer currently defines an app with that name. The
inventory itself stays a human-authored document that install and uninstall
never modify.

Besides the installed flag, a successful install records its provenance: the
inventory layer whose definition was used, the install method, the version
name installed, and the version value the method received (absent when the
method received none, such as a manager installing its newest version). For
package-manager methods it also records the package name and the manager
settings, so the package can be removed even when no layer defines the app
anymore.

File format::

    apps:
      htop:
        installed: true
        source: builtin
        method: apt
        package: htop
        manager: {}
        version: latest
      mytool:
        installed: true
        source: user
        method: linux
        version: '2.0'
        version_value: v2.0.1

:class:`OverrideStore` keeps, in ``overrides.yml`` next to the state file,
the fingerprints of the definitions that apps of the user inventory hide, so
upstream changes to them can be reported.
"""

from dataclasses import dataclass, field
import os
import tempfile
from pathlib import Path

import platformdirs
import yaml

from . import utils as ut


logger = ut.get_logger(__name__)

STATE_FILE_NAME = 'state.yml'
OVERRIDES_FILE_NAME = 'overrides.yml'
PROVENANCE_KEYS = ('source', 'method', 'package', 'manager', 'venv', 'version', 'version_value')


def default_state_path() -> Path:
    """Return the default state file path for the current platform."""
    return platformdirs.user_state_path('aplet').joinpath(STATE_FILE_NAME)


@dataclass(frozen=True)
class InstallRecord:
    """Recorded install state and provenance for one app.

    Attributes:
        name: App name.
        installed: Recorded installed flag.
        source: Inventory layer whose definition was used, when recorded.
        method: Package manager or custom installer used, when recorded.
        package: Package name passed to the package manager.
        manager: Snapshot of the app's manager settings for ``method``.
            ``None`` for custom installers.
        venv: Virtual environment used for pip installs.
        version: Version name installed, when recorded.
        version_value: Version value the method received; ``None`` when
            unknown (not recorded, or the method received none).
    """

    name: str
    installed: bool
    source: str | None = None
    method: str | None = None
    package: str | None = None
    manager: dict | None = field(default=None, compare=False)
    venv: str | None = None
    version: str | None = None
    version_value: str | None = None

    @property
    def via_manager(self) -> bool:
        """Whether the app was installed through a package manager."""
        return self.method is not None and self.manager is not None


class StateStore:
    """Read and write recorded install state keyed by app name.

    The parsed file is kept in memory and parsed again only when the file
    changes (another path, inode, modification time or size), so the many
    lookups of one command parse it once and an unreadable file is reported
    once. Writes replace the file atomically and update the kept copy.

    Args:
        path: State file path. When omitted, :func:`default_state_path` is
            resolved on every access, so the location follows the current
            environment.
        quiet: Log an unreadable file at debug level instead of as a warning;
            :meth:`problem` still reports it.
    """

    def __init__(self, path: str | Path | None = None, *, quiet: bool = False):
        self._path = Path(path) if path is not None else None
        self._quiet = quiet
        self._cache: tuple[tuple, dict[str, object], str | None] | None = None

    @property
    def path(self) -> Path:
        """Path of the state file."""
        return self._path if self._path is not None else default_state_path()

    def load(self) -> dict[str, bool]:
        """Return the recorded install state per app name.

        A missing file yields an empty mapping. A file that cannot be read or
        parsed, or that does not follow the expected format, logs a warning
        naming the file and also yields an empty mapping.
        """
        return {name: record.installed for name, record in self.records().items()}

    def records(self) -> dict[str, InstallRecord]:
        """Return the full recorded state per app name, provenance included.

        Entries written before provenance was recorded yield records whose
        provenance fields are ``None``.
        """
        records: dict[str, InstallRecord] = {}
        for name, entry in self._read_apps().items():
            if not isinstance(entry, dict) or not isinstance(entry.get('installed'), bool):
                continue
            manager = entry.get('manager')
            records[name] = InstallRecord(
                name=name,
                installed=entry['installed'],
                source=_optional_str(entry.get('source')),
                method=_optional_str(entry.get('method')),
                package=_optional_str(entry.get('package')),
                manager=dict(manager) if isinstance(manager, dict) else None,
                venv=_optional_str(entry.get('venv')),
                version=_optional_str(entry.get('version')),
                version_value=_optional_str(entry.get('version_value')),
            )
        return records

    def problem(self) -> str | None:
        """Return why the state file was ignored, or ``None`` when it is missing or usable.

        Uses the same cached parse as the lookups, so the warning logged for
        an unreadable file is not repeated.
        """
        self._read_apps()
        return self._cache[2] if self._cache is not None else None

    def record(self, app_name: str) -> InstallRecord | None:
        """Return the record for ``app_name``, or ``None`` when nothing is recorded."""
        return self.records().get(app_name)

    def set_installed(self, app_name: str, installed: bool) -> None:
        """Record ``installed`` for ``app_name`` and persist the file atomically.

        The state directory is created on first write. Other fields stored for
        the app are kept.
        """
        apps = self._read_apps()
        entry = apps.get(app_name)
        entry = dict(entry) if isinstance(entry, dict) else {}
        entry['installed'] = installed
        apps[app_name] = entry
        self._write({'apps': apps})

    def record_install(
        self,
        app_name: str,
        *,
        source: str | None,
        method: str,
        package: str | None = None,
        manager: dict | None = None,
        venv: str | None = None,
        version: str | None = None,
        version_value: str | None = None,
    ) -> None:
        """Record a successful install of ``app_name`` with its provenance.

        Args:
            app_name: App name.
            source: Inventory layer whose definition was used.
            method: Package manager or custom installer used.
            package: Package name passed to the package manager.
            manager: Manager settings used; omit for custom installers.
            venv: Virtual environment used for pip installs.
            version: Version name installed.
            version_value: Version value the method received; omitted when
                ``None`` (unknown).
        """
        apps = self._read_apps()
        entry = apps.get(app_name)
        entry = {
            key: value for key, value in (entry.items() if isinstance(entry, dict) else ())
            if key not in PROVENANCE_KEYS
        }
        entry['installed'] = True
        provenance = {
            'source': source,
            'method': method,
            'package': package,
            'manager': manager,
            'venv': venv,
            'version': version,
            'version_value': version_value,
        }
        entry.update({key: value for key, value in provenance.items() if value is not None})
        apps[app_name] = entry
        self._write({'apps': apps})

    def record_uninstall(self, app_name: str) -> None:
        """Record ``app_name`` as not installed and drop its provenance."""
        apps = self._read_apps()
        entry = apps.get(app_name)
        entry = {
            key: value for key, value in (entry.items() if isinstance(entry, dict) else ())
            if key not in PROVENANCE_KEYS
        }
        entry['installed'] = False
        apps[app_name] = entry
        self._write({'apps': apps})

    def remove(self, app_name: str) -> None:
        """Drop every recorded field for ``app_name``."""
        apps = self._read_apps()
        if apps.pop(app_name, None) is not None:
            self._write({'apps': apps})

    def rename(self, old: str, new: str) -> bool:
        """Move the record of ``old`` to ``new`` atomically; return whether there was one.

        A record already stored for ``new`` is replaced. Renaming an app in
        the inventory calls this so its recorded state follows it.
        """
        apps = self._read_apps()
        if old not in apps:
            return False
        apps[new] = apps.pop(old)
        self._write({'apps': apps})
        return True

    def reload(self) -> None:
        """Forget the parsed file, so the next lookup reads it again."""
        self._cache = None

    @staticmethod
    def _signature(path: Path) -> tuple | None:
        """Return what identifies one version of the file at ``path``, or ``None`` when it is missing."""
        try:
            stat = path.stat()
        except OSError:
            return None
        return (str(path), stat.st_ino, stat.st_mtime_ns, stat.st_size)

    def _read_apps(self) -> dict[str, object]:
        """Return a copy of the recorded apps, parsing the file only when it changed."""
        path = self.path
        signature = self._signature(path)
        if signature is None:
            self._cache = None
            return {}
        if self._cache is None or self._cache[0] != signature:
            self._cache = (signature, *self._parse(path, logger.debug if self._quiet else logger.warning))
        return dict(self._cache[1])

    @staticmethod
    def _parse(path: Path, warn) -> tuple[dict[str, object], str | None]:
        """Return the recorded apps of ``path`` and why the file was ignored (``None`` when usable)."""
        try:
            data = ut.Yaml.load(path)
        except (yaml.YAMLError, OSError, UnicodeDecodeError) as exc:
            warn(f"Ignoring unreadable state file '{path}': {exc}")
            return {}, str(exc)
        if data is None:
            return {}, None
        apps = data.get('apps') if isinstance(data, dict) else None
        if not isinstance(apps, dict):
            reason = "expected an 'apps' mapping"
            warn(f"Ignoring state file '{path}': {reason}")
            return {}, reason
        return dict(apps), None

    def _write(self, data: dict) -> None:
        path = self.path
        write_yaml_atomic(path, data)
        signature = self._signature(path)
        self._cache = (signature, dict(data.get('apps') or {}), None) if signature is not None else None


class OverrideStore:
    """Fingerprints of the definitions that apps of the user inventory hide.

    Kept in ``overrides.yml`` next to the state file of ``state``, keyed by
    app name and then by hidden layer name::

        apps:
          docker:
            builtin: 3f5a...e1

    Comparing a hidden definition's current fingerprint with the remembered
    one tells whether it changed upstream (see
    :meth:`aplet.inventory.AppInventory.override_reviews`).

    Args:
        state: The state store whose directory holds the file. Defaults to
            the platform's user state file.
        read_only: Skip writes, so loading never records anything
            (``aplet doctor``).
    """

    def __init__(self, state: StateStore | None = None, *, read_only: bool = False):
        self._state = state if state is not None else StateStore()
        self.read_only = read_only

    @property
    def path(self) -> Path:
        """Path of the fingerprint file, next to the state file."""
        return self._state.path.parent.joinpath(OVERRIDES_FILE_NAME)

    def load(self) -> dict[str, dict[str, str]]:
        """Return the remembered fingerprints as ``{app: {layer: sha256}}``.

        A missing file yields an empty mapping. A file that cannot be read or
        parsed logs a warning naming it (at debug level when the state store
        is quiet) and also yields an empty mapping; malformed items are
        ignored.
        """
        path = self.path
        if not path.exists():
            return {}
        warn = logger.debug if self._state._quiet else logger.warning
        try:
            data = ut.Yaml.load(path)
        except (yaml.YAMLError, OSError, UnicodeDecodeError) as exc:
            warn(f"Ignoring unreadable override file '{path}': {exc}")
            return {}
        apps = data.get('apps') if isinstance(data, dict) else None
        if data is not None and not isinstance(apps, dict):
            warn(f"Ignoring override file '{path}': expected an 'apps' mapping")
            return {}
        return {
            str(name): {str(layer): value for layer, value in layers.items() if isinstance(value, str)}
            for name, layers in (apps or {}).items()
            if isinstance(layers, dict)
        }

    def save(self, fingerprints: dict[str, dict[str, str]]) -> bool:
        """Replace the remembered fingerprints atomically; return whether the file was written.

        Nothing is written for a read-only store.

        Raises:
            OSError: The file cannot be written.
        """
        if self.read_only:
            return False
        write_yaml_atomic(self.path, {'apps': fingerprints})
        return True


def write_yaml_atomic(path: Path, data: dict) -> None:
    """Write ``data`` as YAML to ``path``, replacing it atomically and creating its directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    content = yaml.safe_dump(data, sort_keys=True)
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix='.tmp')
    try:
        with os.fdopen(fd, 'w') as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None
