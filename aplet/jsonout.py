"""The JSON envelope shared by every command that supports ``--json``.

With ``--json`` a command prints exactly one JSON document on standard
output::

    {
      "schema_version": 2,
      "command": "install",
      "status": "completed",
      "log": "/home/me/.local/state/aplet/log/sessions/2026-12-09T10-22-31_install.log",
      "result": {...}
    }

``status`` is ``completed``, ``failed`` or ``cancelled`` and matches the exit
status (0, 1, 130). ``log`` is the session log, or ``null`` for commands
without one. ``result`` holds the command's own data. Adding fields keeps
:data:`SCHEMA_VERSION`; renaming or removing fields, or changing their
meaning, increases it for every command.
"""

from pathlib import Path
import json
import sys


SCHEMA_VERSION = 2


def envelope(command: str, status: str, result: dict, log: Path | str | None = None) -> dict:
    """Return the JSON document for ``command``."""
    return {
        'schema_version': SCHEMA_VERSION,
        'command': command,
        'status': status,
        'log': str(log) if log is not None else None,
        'result': result,
    }


def emit(document: dict, stream=None) -> None:
    """Print ``document`` as indented JSON on ``stream`` (standard output by default)."""
    stream = stream or sys.stdout
    stream.write(json.dumps(document, indent=2) + '\n')
    stream.flush()
