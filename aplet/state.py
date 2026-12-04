"""Per-app install state stored outside the inventory.

Aplet records whether each app is installed in ``state.yml`` inside the
platform's user state directory (``~/.local/state/aplet`` on Linux). The file is
machine-written and keyed by app name, so the recorded state applies to every
inventory that defines an app with that name. The inventory itself stays a
human-authored document that install and uninstall never modify.

File format::

    apps:
      docker:
        installed: true
"""

import os
import tempfile
from pathlib import Path

import platformdirs
import yaml

from . import utils as ut


logger = ut.get_logger(__name__)

STATE_FILE_NAME = 'state.yml'


def default_state_path() -> Path:
    """Return the default state file path for the current platform."""
    return platformdirs.user_state_path('aplet').joinpath(STATE_FILE_NAME)


class StateStore:
    """Read and write recorded install state keyed by app name.

    Args:
        path: State file path. When omitted, :func:`default_state_path` is
            resolved on every access, so the location follows the current
            environment.
    """

    def __init__(self, path: str | Path | None = None):
        self._path = Path(path) if path is not None else None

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
        apps = self._read_apps()
        return {
            name: entry['installed']
            for name, entry in apps.items()
            if isinstance(entry, dict) and isinstance(entry.get('installed'), bool)
        }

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

    def _read_apps(self) -> dict[str, object]:
        path = self.path
        if not path.exists():
            return {}
        try:
            data = yaml.safe_load(path.read_text())
        except (yaml.YAMLError, OSError, UnicodeDecodeError) as exc:
            logger.warning(f"Ignoring unreadable state file '{path}': {exc}")
            return {}
        if data is None:
            return {}
        apps = data.get('apps') if isinstance(data, dict) else None
        if not isinstance(apps, dict):
            logger.warning(f"Ignoring state file '{path}': expected an 'apps' mapping")
            return {}
        return dict(apps)

    def _write(self, data: dict) -> None:
        path = self.path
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
