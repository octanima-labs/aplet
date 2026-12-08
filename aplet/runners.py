from dataclasses import dataclass
from pathlib import Path
import platform
import re
import shlex

from . import utils as ut


logger = ut.get_logger(__name__)
SCRIPT_OK = 0
SCRIPT_ERROR = 1
SCRIPT_INTERRUPTED = 2

ActionPayload = str | list[str] | dict[str, str]
INSTALL_PLACEHOLDER = re.compile(r'\{\{install:([^{}]*)\}\}')
INSTALL_PLACEHOLDER_KEYS = ('destination',)


class PlaceholderError(ValueError):
    """An ``{{install:...}}`` placeholder cannot be expanded for this script."""


@dataclass(frozen=True)
class InstallContext:
    """What a post-install script knows about the install that just finished.

    Attributes:
        method: Manager or custom installer that installed the app.
        destination: Directory the method installed the app into, or ``None``
            when the method reports none. Expands ``{{install:destination}}``.
    """

    method: str
    destination: Path | None = None


class Action:
    """One executable action inside an installer, uninstaller, or probe.

    Payload shapes by action type:

    - ``cmd`` as a list of strings: independent steps. Each step runs in its own
      shell, so state such as the working directory or variables is not shared,
      and the script stops at the first step that fails.
    - ``cmd`` as a string (single-line or multiline): one script run in a single
      shell session. Lines share state, ``#`` comments are allowed, and the script
      stops at the first failing command (``set -e`` on POSIX;
      ``$ErrorActionPreference = 'Stop'`` on Windows, where Windows PowerShell 5.1
      only stops on failing cmdlets).
    - ``patch_file`` as a mapping with ``path``, ``id`` and ``content``: each line
      of ``content`` is written verbatim inside the Aplet-managed block.
    - Package-manager actions as a space-separated string or a list of package
      names; both are normalized to a list.

    In manager post-install scripts, ``{{install:destination}}`` in ``cmd``
    steps and ``patch_file`` content expands to the directory the installing
    manager reported (shell-quoted in ``cmd``, verbatim in ``patch_file``).
    App-level post-install scripts reject it at inventory load time. See
    :meth:`with_install_context`.

    Args:
        type: Action type, such as ``cmd``, ``patch_file``, or a package-manager
            adapter name.
        payload: Normalized action payload (see shapes above).
    """

    BUILTIN_ACTIONS: set[str] = {'cmd', 'patch_file'}
    PATCH_FILE_KEYS: tuple[str, ...] = ('path', 'id', 'content')
    POSIX_SCRIPT_PREAMBLE = 'set -e'
    WINDOWS_SCRIPT_PREAMBLE = "$ErrorActionPreference = 'Stop'; $PSNativeCommandUseErrorActionPreference = $true"

    def __init__(self, type: str, payload: ActionPayload):
        self._type = type
        self._payload = self._copy_payload(payload)

    @property
    def type(self) -> str:
        return self._type

    @property
    def payload(self) -> ActionPayload:
        return self._payload

    def __str__(self) -> str:
        if isinstance(self._payload, dict):
            preview = self._payload['path']
        elif isinstance(self._payload, str):
            preview = next(iter(self._payload.strip().splitlines()), '')
        else:
            preview = ' '.join(self._payload)
        return f"{self.type}({preview[:30]}...)"

    def __repr__(self) -> str:
        if isinstance(self._payload, dict):
            return f"<{self.type}(path={self._payload['path']!r}, id={self._payload['id']!r})>"
        if isinstance(self._payload, str):
            return f"<{self.type}(script, lines={len(self._payload.splitlines())})>"
        return f"<{self.type}(steps={len(self._payload)})>"

    def to_dict(self) -> dict[str, ActionPayload]:
        """Return the action in its authored inventory shape."""
        return {self.type: self._copy_payload(self._payload)}

    @staticmethod
    def _copy_payload(payload: ActionPayload) -> ActionPayload:
        if isinstance(payload, dict):
            return dict(payload)
        if isinstance(payload, str):
            return payload
        return list(payload)

    @classmethod
    def script_command(cls, script: str) -> str:
        """Return ``script`` prefixed with the platform's stop-on-failure preamble."""
        preamble = cls.WINDOWS_SCRIPT_PREAMBLE if platform.system() == 'Windows' else cls.POSIX_SCRIPT_PREAMBLE
        return f"{preamble}\n{script}"

    def _placeholder_texts(self) -> list[str]:
        if self._type == 'cmd':
            return [self._payload] if isinstance(self._payload, str) else list(self._payload)
        if self._type == 'patch_file':
            return [self._payload['content']]
        return []

    def has_install_placeholder(self) -> bool:
        """Return whether a ``cmd`` step or ``patch_file`` content uses ``{{install:...}}``."""
        return any(INSTALL_PLACEHOLDER.search(text) for text in self._placeholder_texts())

    def with_install_context(self, context: 'InstallContext | None', *, app_name: str) -> 'Action':
        """Return this action with ``{{install:...}}`` placeholders expanded from ``context``.

        Actions without placeholders are returned unchanged.

        Raises:
            PlaceholderError: ``context`` is ``None`` (the script is not a
                post-install), the key is unknown, or the installing method
                reported no destination.
        """
        if not self.has_install_placeholder():
            return self
        if context is None:
            raise PlaceholderError(
                "[-] '{{install:destination}}' is available only in manager post-install scripts"
            )

        def value_for(match: re.Match, quote: bool) -> str:
            key = match.group(1).strip()
            if key not in INSTALL_PLACEHOLDER_KEYS:
                raise PlaceholderError(f"[-] Unknown placeholder '{match.group(0)}' in '{app_name}'")
            if context.destination is None:
                raise PlaceholderError(
                    f"[-] '{match.group(0)}' cannot be expanded for '{app_name}': "
                    f"method '{context.method}' reports no install destination"
                )
            path = str(context.destination)
            return ut.Shell.quote(path) if quote else path

        def expand(text: str, quote: bool) -> str:
            return INSTALL_PLACEHOLDER.sub(lambda match: value_for(match, quote), text)

        if self._type == 'cmd':
            if isinstance(self._payload, str):
                return Action('cmd', expand(self._payload, True))
            return Action('cmd', [expand(step, True) for step in self._payload])
        patch = dict(self._payload)
        patch['content'] = expand(patch['content'], False)
        return Action('patch_file', patch)

    def execute(self, **kwargs) -> None:
        manager_map = kwargs['manager_map']
        operation = kwargs.get('operation', 'install')
        if self._type == 'cmd':
            if isinstance(self._payload, str):
                logger.trace(f"cmd: {self._payload}")
                ut.Shell.run(self.script_command(self._payload))
                return
            for command in self._payload:
                logger.trace(f"cmd: {command}")
                ut.Shell.run(command)
            return
        if self._type == 'patch_file':
            patch = self._payload
            logger.trace(f"patch_file: {patch['path']} {patch['id']}")
            ut.Files.patch_file(patch['path'], patch['id'], patch['content'].splitlines(), app_name=kwargs['app_name'])
            return
        if operation == 'uninstall':
            manager_map[self._type].uninstall(*self._payload)
            return
        manager_map[self._type].install(*self._payload)

    @classmethod
    def from_dict(
        cls,
        data: dict,
        allowed_manager_actions: set[str] | None = None,
        allowed_builtin_actions: set[str] | None = None,
    ) -> 'Action':
        if len(data) != 1:
            raise ValueError('[-] Actions must define exactly one key')
        action_type, payload = next(iter(data.items()))
        builtin_actions = cls.BUILTIN_ACTIONS if allowed_builtin_actions is None else set(allowed_builtin_actions)
        allowed_actions = builtin_actions | set(allowed_manager_actions or ())
        if action_type not in allowed_actions:
            allowed = ', '.join(sorted(allowed_actions))
            raise ValueError(f"[-] Unknown action '{action_type}'. Allowed: {allowed}")
        return cls(action_type, cls._normalize_payload(action_type, payload))

    @classmethod
    def _normalize_payload(cls, action_type: str, payload) -> ActionPayload:
        if action_type == 'patch_file':
            return cls._normalize_patch_file(payload)
        if action_type == 'cmd':
            if isinstance(payload, str):
                return payload
            if isinstance(payload, list) and all(isinstance(step, str) for step in payload):
                return list(payload)
            raise TypeError("[-] 'cmd' expects a string or list of strings")
        if isinstance(payload, str):
            return shlex.split(payload)
        if isinstance(payload, list) and all(isinstance(step, str) for step in payload):
            return list(payload)
        raise TypeError(f"[-] '{action_type}' expects a string or list of strings")

    @classmethod
    def _normalize_patch_file(cls, payload) -> dict[str, str]:
        expected = "[-] 'patch_file' expects a mapping with 'path', 'id' and 'content'"
        if not isinstance(payload, dict):
            raise TypeError(expected)
        unknown = [key for key in payload if key not in cls.PATCH_FILE_KEYS]
        if unknown:
            raise ValueError(f"[-] 'patch_file' has unknown key(s): {', '.join(map(str, unknown))}")
        missing = [key for key in cls.PATCH_FILE_KEYS if key not in payload]
        if missing:
            raise ValueError(f"[-] 'patch_file' is missing required key(s): {', '.join(missing)}")
        for key in cls.PATCH_FILE_KEYS:
            if not isinstance(payload[key], str) or not payload[key].strip():
                raise ValueError(f"[-] 'patch_file' key '{key}' must be a non-empty string")
        return {key: payload[key] for key in cls.PATCH_FILE_KEYS}


class Script:
    """A named sequence of installer, uninstaller, or post-install actions.

    Actions run in order and the script stops at the first failing action. See
    :class:`Action` for the accepted payload shapes and their semantics.

    Args:
        name: Script name, usually a platform or custom installer token.
        actions: Optional actions to execute in order.
    """

    def __init__(self, name: str, actions: list[Action] | None = None):
        self.name = name
        self._actions = list(actions or [])

    @property
    def actions(self) -> list[Action]:
        return self._actions

    def add_action(self, action: Action) -> None:
        self._actions.append(action)

    def has_install_placeholder(self) -> bool:
        """Return whether any action uses an ``{{install:...}}`` placeholder."""
        return any(action.has_install_placeholder() for action in self.actions)

    def to_data(self) -> list[dict[str, ActionPayload]]:
        return [action.to_dict() for action in self.actions]

    def run(
        self,
        *,
        app_name: str,
        manager_map: dict[str, object],
        operation: str = 'install',
        label: str | None = None,
        context: InstallContext | None = None,
    ) -> int:
        """Run the actions in order and return a ``SCRIPT_*`` status.

        A failing action is reported in one line naming the script, the app,
        and the step; the traceback is logged only at debug level (``-v``).

        ``context`` is given only for post-install scripts; it expands
        ``{{install:...}}`` placeholders before any step runs, so a
        placeholder that cannot be expanded fails the script without side
        effects.
        """
        if label is None:
            label = 'uninstaller' if operation == 'uninstall' else 'installer'
        try:
            actions = [action.with_install_context(context, app_name=app_name) for action in self.actions]
        except PlaceholderError as exc:
            logger.error(f"{label.capitalize()} '{self.name}' for '{app_name}': {ut.error_text(exc)}")
            return SCRIPT_ERROR
        total = len(actions)
        index, action = 0, None
        try:
            logger.info(f"Running {label} '{self.name}' for '{app_name}'")
            for index, action in enumerate(actions, 1):
                logger.debug(f"({index}/{total}) {action.type}")
                action.execute(app_name=app_name, manager_map=manager_map, operation=operation)
            logger.success(f"{label.capitalize()} completed")
            return SCRIPT_OK
        except KeyboardInterrupt:
            logger.warning(f"{label.capitalize()} '{self.name}' interrupted by user")
            return SCRIPT_INTERRUPTED
        except Exception as exc:
            step = f" at step {index}/{total} ({action.type})" if action is not None else ''
            logger.error(f"{label.capitalize()} '{self.name}' for '{app_name}' failed{step}: {ut.error_text(exc)}")
            logger.debug('Traceback of the failed step', exc_info=True)
            return SCRIPT_ERROR

    @classmethod
    def from_data(
        cls,
        name: str,
        data: list[dict],
        allowed_manager_actions: set[str] | None = None,
    ) -> 'Script':
        if not isinstance(data, list):
            raise TypeError(f"[-] Installer '{name}' expects a list of actions")
        actions = [
            Action.from_dict(action, allowed_manager_actions=allowed_manager_actions)
            for action in data
        ]
        return cls(name=name, actions=actions)


class Probe:
    """A named read-only check used to detect installed applications.

    Probes accept only ``cmd`` actions, in list or string form, with the same
    semantics as installers. The probe succeeds only when every command succeeds.

    Args:
        name: Probe name, usually a manager or platform token.
        actions: Optional command actions to execute in order.
    """

    def __init__(self, name: str, actions: list[Action] | None = None):
        self.name = name
        self._actions = list(actions or [])

    @property
    def actions(self) -> list[Action]:
        return self._actions

    def add_action(self, action: Action) -> None:
        self._actions.append(action)

    def to_data(self) -> list[dict[str, ActionPayload]]:
        return [action.to_dict() for action in self.actions]

    def check(self) -> bool:
        if any(action.has_install_placeholder() for action in self.actions):
            logger.error(f"Probe '{self.name}': '{{{{install:destination}}}}' is available only in manager post-install scripts")
            return False
        try:
            for action in self.actions:
                action.execute(app_name=self.name, manager_map={})
        except Exception:
            return False
        return True

    @classmethod
    def from_data(cls, name: str, data: list[dict]) -> 'Probe':
        if not isinstance(data, list):
            raise TypeError(f"[-] Probe '{name}' expects a list of actions")
        actions = [
            Action.from_dict(action, allowed_builtin_actions={'cmd'})
            for action in data
        ]
        return cls(name=name, actions=actions)
